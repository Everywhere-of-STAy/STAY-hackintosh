using System.Diagnostics;
using System.IO.Compression;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using StayHackintosh.Models;

namespace StayHackintosh.Services;

/// <summary>一次硬件扫描的结果：自研采集器导出的 Report.json 与 ACPI 转储。</summary>
public sealed class EngineSession
{
    public required string WorkRoot { get; init; }
    public required string ReportJson { get; init; }
    public required string AcpiDir { get; init; }
}

/// <summary>
/// 调用 STAY 独立 EFI 引擎生成 EFI。
///
/// 引擎目录按职责分类：
///   - efi/      独立 EFI 生成引擎（不调用 STAY EFI 引擎）
///   - boot/     启动盘制作
///   - tools/    EFI 编辑、SSDT、USBMap、主题
///   - net/      国内下载加速
///   - hw/       自研硬件采集器（仅系统 CIM/WMI，无第三方依赖）
///   - assets/   内置 OpenCorePkg 官方资产
/// </summary>
public static class EngineRunner
{
    private static string? _pythonCache;
    private static string? _engineRootCache;
    private static readonly object EngineRootLock = new();

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNameCaseInsensitive = true,
        ReadCommentHandling = JsonCommentHandling.Skip,
        AllowTrailingCommas = true
    };

    /// <summary>
    /// 定位引擎目录：优先内嵌资源释放出的目录（发布版），
    /// 其次是开发目录（本机 dotnet run 调试用）。
    /// </summary>
    public static string? ResolveEngineRoot()
    {
        // 引擎根目录在一次进程内不变（路径固定、内容由 BundledRuntime 的版本戳控制）。
        // 缓存起来，避免 analyze / build / 各工具每次都做一串 Path.GetFullPath + File.Exists。
        if (_engineRootCache != null) return _engineRootCache;
        lock (EngineRootLock)
        {
            if (_engineRootCache != null) return _engineRootCache;

            var candidates = new[]
            {
                BundledRuntime.EngineDir,
                Path.Combine(AppContext.BaseDirectory, "engine"),
                Path.Combine(AppContext.BaseDirectory, "..", "..", "..", "..", "..", "STAY-hackintosh", "engine")
            };

            foreach (var candidate in candidates)
            {
                var full = Path.GetFullPath(candidate);
                if (File.Exists(Path.Combine(full, "STAY_efi", "cli.py")) &&
                    File.Exists(Path.Combine(full, "STAY_collect", "scanner.py")) &&
                    File.Exists(Path.Combine(full, "STAY_collect", "collect.ps1")))
                {
                    _engineRootCache = full;
                    return full;
                }
            }
            return null;
        }
    }

    /// <summary>缓存失效（自动装完新 Python / 新引擎后调用）。</summary>
    public static void ResetPythonCache()
    {
        _pythonCache = null;
        lock (EngineRootLock) _engineRootCache = null;
    }

    /// <summary>
    /// 只认随exe内置、已释放到本地的 Python。
    /// 不再用系统 Python —— 版本/依赖不可控，正是"硬件采集失败退出码1"的来源。
    /// </summary>
    public static async Task<string?> FindPythonAsync(IProgress<string>? log = null)
    {
        if (_pythonCache != null) return _pythonCache;

        var candidates = new[] { BundledRuntime.PythonExe, PythonInstaller.PythonExe };
        foreach (var candidate in candidates.Distinct(StringComparer.OrdinalIgnoreCase))
        {
            try
            {
                var (code, output) = await CaptureAsync(candidate, "--version", null, CancellationToken.None);
                if (code == 0 && output.Contains("Python 3", StringComparison.OrdinalIgnoreCase))
                {
                    _pythonCache = candidate;
                    return candidate;
                }
            }
            catch { /* 试下一个 */ }
        }
        return null;
    }

    /// <summary>
    /// 生成 runpy 启动参数：embeddable Python 的 ._pth 模式不把脚本目录加入 sys.path，
    /// 直接 python script.py 会 import 不到同目录模块（嵌入运行时常见坑）。
    /// 这里显式把脚本目录插到 sys.path[0]，再用 runpy 执行。
    /// </summary>
    internal static string WrapScript(string script, string args)
    {
        // embeddable Python 的 ._pth 模式不会把脚本目录加入 sys.path，直接
        // python script.py 会 import 不到同目录模块（嵌入运行时常见坑）。
        // 这里用 runpy 执行，并把脚本目录插到 sys.path[0]。
        // 路径与参数全部 Base64 编码后传进 -c 代码，彻底避开引号/空格/括号的转义问题；
        // 代码本身是固定 ASCII，不含任何用户输入。
        var pyDir = (Path.GetDirectoryName(Path.GetFullPath(script)) ?? ".")
            .Replace('\\', '/');
        var pyScript = Path.GetFullPath(script).Replace('\\', '/');
        var b64 = (string s) => Convert.ToBase64String(System.Text.Encoding.UTF8.GetBytes(s));
        // 注意：必须用列表字面量 [..]；写成 (x) 不是元组而是字符串，会被逐字符迭代。
        var argv = SplitArgs(args).Select(a => "'" + b64(a) + "'");
        var code = "import sys,runpy,base64;"
                 + "D=base64.b64decode;"
                 + "d=D('" + b64(pyDir) + "').decode();"
                 + "s=D('" + b64(pyScript) + "').decode();"
                 + "sys.path.insert(0,d);"
                 + "sys.argv=[s]+[D(x).decode() for x in [" + string.Join(",", argv) + "]];"
                 + "runpy.run_path(s,run_name='__main__')";
        return "-c \"" + code + "\"";
    }

    /// <summary>按空格拆分命令行参数，但保留引号内的空格（路径）。</summary>
    private static List<string> SplitArgs(string s)
    {
        var result = new List<string>();
        var cur = new System.Text.StringBuilder();
        var quoted = false;
        foreach (var c in s)
        {
            if (c == '"') { quoted = !quoted; continue; }
            if (char.IsWhiteSpace(c) && !quoted)
            {
                if (cur.Length > 0) { result.Add(cur.ToString()); cur.Clear(); }
            }
            else cur.Append(c);
        }
        if (cur.Length > 0) result.Add(cur.ToString());
        return result;
    }

    public static async Task<string> ProbeAsync(IProgress<string>? log = null)
    {
        // 这里就会触发自动安装：用户点「检查引擎」时如果没有 Python，会看到下载/安装进度。
        var python = await PythonInstaller.EnsureAsync(log, CancellationToken.None);
        if (python == null) return "内置运行时释放失败 —— 请检查磁盘空间后重试。";

        var engine = ResolveEngineRoot();
        if (engine == null) return "内置引擎不可用（缺少 STAY_efi/cli.py）。请重新下载本程序。";

        var script = Path.Combine(engine, "STAY_efi", "cli.py");
        var (code, output) = await CaptureAsync(python, WrapScript(script, "--help"), engine, CancellationToken.None);
        if (code != 0) return $"引擎无法运行：{FirstLine(output)}";

        return $"就绪 · 内置 Python {PythonInstaller.Version} · STAY EFI 引擎已就位 · 缓存 {CacheDir()}";
    }

    public static string CacheDir() =>
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "STAY-hackintosh", "OCK_Files");

    /// <summary>服务器整包地址。地址留空 = 只用本地整包；填好后工具只下载这一个包，不逐个驱动联网。</summary>
    private const string OfflinePackUrl = "";

    private static bool EnsureOfflinePack(IProgress<string>? log = null)
    {
        if (FindOfflinePack() != null) return true;
        if (string.IsNullOrWhiteSpace(OfflinePackUrl)) return false;

        var dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "STAY-hackintosh");
        Directory.CreateDirectory(dir);
        var dest = Path.Combine(dir, "STAY-offline-resources.zip");
        var tmp = dest + ".part";
        using (var client = new HttpClient { Timeout = TimeSpan.FromMinutes(30) })
        using (var resp = client.GetAsync(OfflinePackUrl, HttpCompletionOption.ResponseHeadersRead).GetAwaiter().GetResult())
        {
            resp.EnsureSuccessStatusCode();
            using var src = resp.Content.ReadAsStreamAsync().GetAwaiter().GetResult();
            using var dst = new FileStream(tmp, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20, true);
            src.CopyTo(dst);
        }
        File.Move(tmp, dest, overwrite: true);
        log?.Report("[离线资源] 已下载完整资源包。");
        return true;
    }

    /// <summary>
    /// 查找 exe 旁边的离线资源包：STAY-offline-resources.zip 或 OCK_Files 目录。
    /// </summary>
    private static (string Path, bool IsZip)? FindOfflinePack()
    {
        var bases = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var exeDir = Path.GetDirectoryName(Environment.ProcessPath);
        if (!string.IsNullOrEmpty(exeDir)) bases.Add(exeDir);
        bases.Add(AppContext.BaseDirectory);
        bases.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "STAY-hackintosh"));

        foreach (var b in bases)
        {
            var zip = Path.Combine(b, "STAY-offline-resources.zip");
            if (File.Exists(zip)) return (zip, true);
            // 缓存目录（%LOCALAPPDATA%\STAY-hackintosh\OCK_Files）不是离线包，不能在这里匹配，
            // 否则只有零散在线缓存时也会误开 --offline-pack，导致缺失的驱动不再补下。
            if (string.Equals(b, Path.GetDirectoryName(CacheDir()), StringComparison.OrdinalIgnoreCase)) continue;
            var dir = Path.Combine(b, "OCK_Files");
            if (Directory.Exists(dir) && File.Exists(Path.Combine(dir, "history.json"))) return (dir, false);
            var nested = Path.Combine(b, "STAY-offline-resources", "OCK_Files");
            if (Directory.Exists(nested) && File.Exists(Path.Combine(nested, "history.json"))) return (nested, false);
        }
        return null;
    }

    private static Dictionary<string, string> ReadHistory(string cache)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var path = Path.Combine(cache, "history.json");
        if (!File.Exists(path)) return result;
        try
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(path));
            if (doc.RootElement.ValueKind != JsonValueKind.Array) return result;
            foreach (var item in doc.RootElement.EnumerateArray())
            {
                if (item.ValueKind == JsonValueKind.Object &&
                    item.TryGetProperty("product_name", out var name) &&
                    name.ValueKind == JsonValueKind.String &&
                    !string.IsNullOrWhiteSpace(name.GetString()))
                {
                    result[name.GetString()!] = item.GetRawText();
                }
            }
        }
        catch (JsonException) { }
        return result;
    }

    private static void MergeHistory(string cache, string? offlineJson, List<string> imported,
        Dictionary<string, string> current, IProgress<string>? log)
    {
        // 只看 imported 会在「驱动目录已解压、history.json 却只剩 OpenCorePkg 一条」
        // 时永远补不回记录：EnsureOfflineCache 见目录已在就跳过复制，imported 为空，
        // 这里直接返回，引擎按缺失历史逐个驱动重新联网下载，离线整包等于失效。
        // 改为按本地缓存目录是否存在补齐历史，本地已有记录仍优先不覆盖。
        if (string.IsNullOrEmpty(offlineJson)) return;
        var added = 0;
        try
        {
            using var doc = JsonDocument.Parse(offlineJson);
            if (doc.RootElement.ValueKind == JsonValueKind.Array)
            {
                foreach (var item in doc.RootElement.EnumerateArray())
                {
                    if (item.ValueKind == JsonValueKind.Object &&
                        item.TryGetProperty("product_name", out var name) &&
                        name.ValueKind == JsonValueKind.String)
                    {
                        var key = name.GetString()!;
                        if (!current.ContainsKey(key) &&
                            (imported.Contains(key, StringComparer.OrdinalIgnoreCase) ||
                             Directory.Exists(Path.Combine(cache, key))))
                        {
                            current[key] = item.GetRawText();
                            added++;
                        }
                    }
                }
            }
        }
        catch (JsonException) { }
        if (added == 0) return;
        Directory.CreateDirectory(cache);
        var tmp = Path.Combine(cache, "history.json." + Guid.NewGuid().ToString("N") + ".tmp");
        File.WriteAllText(tmp, "[\n" + string.Join(",\n", current.Values.OrderBy(x => x, StringComparer.Ordinal)) + "\n]\n", Encoding.UTF8);
        File.Move(tmp, Path.Combine(cache, "history.json"), overwrite: true);
        log?.Report($"[离线资源] 已写入 {added} 条缓存记录。");
    }

    /// <summary>
    /// 把离线资源包导入引擎缓存目录。只补缓存里还没有的产品目录，
    /// 不覆盖已在线更新的缓存；history.json 按产品合并，本地记录优先。
    /// </summary>
    public static bool EnsureOfflineCache(IProgress<string>? log = null)
    {
        if (!EnsureOfflinePack(log)) return false;
        var pack = FindOfflinePack();
        if (pack == null) return false;
        var cache = CacheDir();
        var current = ReadHistory(cache);
        var imported = new List<string>();
        const string prefix = "OCK_Files/";

        if (!pack.Value.IsZip)
        {
            // FindOfflinePack 在目录分支返回的已经是 OCK_Files 目录本身。
            var baseDir = pack.Value.Path;
            if (!Directory.Exists(baseDir)) return false;
            foreach (var product in Directory.GetDirectories(baseDir))
            {
                var name = Path.GetFileName(product);
                if (current.ContainsKey(name) && Directory.Exists(Path.Combine(cache, name))) continue;
                CopyDirectory(product, Path.Combine(cache, name));
                imported.Add(name);
            }
            var historyFile = Path.Combine(baseDir, "history.json");
            MergeHistory(cache, File.Exists(historyFile) ? File.ReadAllText(historyFile) : null, imported, current, log);
        }
        else
        {
            using var zip = ZipFile.OpenRead(pack.Value.Path);
            var products = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var entry in zip.Entries)
            {
                var rel = entry.FullName.Replace('\\', '/');
                if (!rel.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) continue;
                var rest = rel[prefix.Length..];
                var slash = rest.IndexOf('/');
                if (slash > 0) products.Add(rest[..slash]);
            }
            foreach (var name in products)
            {
                if (current.ContainsKey(name) && Directory.Exists(Path.Combine(cache, name))) continue;
                var targetDir = Path.Combine(cache, name);
                var fullTarget = Path.GetFullPath(targetDir);
                Directory.CreateDirectory(fullTarget);
                var itemPrefix = prefix + name + "/";
                foreach (var entry in zip.Entries)
                {
                    var rel = entry.FullName.Replace('\\', '/');
                    if (!rel.StartsWith(itemPrefix, StringComparison.OrdinalIgnoreCase) || entry.Length == 0) continue;
                    var sub = rel[itemPrefix.Length..];
                    if (string.IsNullOrWhiteSpace(sub) || sub.Contains("..")) continue;
                    var dst = Path.GetFullPath(Path.Combine(fullTarget, sub));
                    if (!dst.StartsWith(fullTarget + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase)) continue;
                    Directory.CreateDirectory(Path.GetDirectoryName(dst)!);
                    entry.ExtractToFile(dst, overwrite: true);
                }
                imported.Add(name);
            }
            string? offlineJson = null;
            var historyEntry = zip.GetEntry(prefix + "history.json");
            if (historyEntry != null)
            {
                using var reader = new StreamReader(historyEntry.Open(), Encoding.UTF8);
                offlineJson = reader.ReadToEnd();
            }
            MergeHistory(cache, offlineJson, imported, current, log);
        }

        if (imported.Count > 0)
            log?.Report($"[离线资源] 已导入 {imported.Count} 个驱动缓存，无需联网下载。");
        return true;
    }

    // ── 1. 采集硬件报告（STAY 自研采集器） ───────────────────────────────────
    public static async Task<EngineSession> ScanHardwareAsync(IProgress<string>? log = null, CancellationToken ct = default)
    {
        var python = await PythonInstaller.EnsureAsync(log, ct)
                     ?? throw new InvalidOperationException("内置运行时释放失败。请检查磁盘空间后重试。");
        var engine = ResolveEngineRoot()
                     ?? throw new InvalidOperationException("内置引擎不可用。请重新下载本程序。");

        var scanner = Path.Combine(engine, "STAY_collect", "scanner.py");
        if (!File.Exists(scanner))
            throw new FileNotFoundException("缺少 STAY_collect/scanner.py", scanner);

        var work = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "STAY-hackintosh", "scan-" + DateTime.Now.ToString("yyyyMMdd-HHmmss"));
        Directory.CreateDirectory(work);

        log?.Report(LocalizationService.L("[1/3] 采集硬件（自研采集器，需要管理员权限才能 dump ACPI）…"));

        // 自研采集器用 engine/assets 下的绝对路径找 acpidump.exe，工作目录用 engine 即可。
        var args = WrapScript(scanner, $"-e -o \"{work}\"");
        var (code, output) = await RunWithOutputAsync(python, args, engine, log, ct);

        if (code != 0)
        {
            // 自研采集器的退出码：1 参数/启动、3 采集、4 报告、5 ACPI。
            // 只有 5 才是权限问题。
            var hint = code switch
            {
                1 => "脚本启动失败（内置运行时或引擎文件异常）",
                3 => "硬件信息采集出错",
                4 => "报告写入失败",
                5 => "ACPI 转储失败，需要管理员权限",
                _ => "未知错误"
            };
            throw new InvalidOperationException(
                $"硬件采集失败（退出码 {code}：{hint}）。\n{Tail(output, 12)}");
        }

        // 只保留最近一次扫描目录，避免每次检测都在本地攒一份完整硬件报告与 ACPI 转储。
        CleanupOldScans(work);

        var reportJson = Directory.EnumerateFiles(work, "Report.json", SearchOption.AllDirectories).FirstOrDefault()
                         ?? Directory.EnumerateFiles(work, "*.json", SearchOption.AllDirectories).FirstOrDefault()
                         ?? throw new FileNotFoundException("自研采集器没有生成 Report.json。");

        var acpiDir = Directory.EnumerateDirectories(work, "ACPI", SearchOption.AllDirectories).FirstOrDefault()
                      ?? throw new DirectoryNotFoundException("自研采集器没有导出 ACPI 目录。");

        log?.Report(LocalizationService.Lf("    报告 : {0}", reportJson));
        log?.Report($"    ACPI : {acpiDir}");

        return new EngineSession { WorkRoot = work, ReportJson = reportJson, AcpiDir = acpiDir };
    }

    // ── 2. 兼容性分析（独立 EFI 引擎） ─────────────────────────────────────
    public static Task<EnginePlan> AnalyzeAsync(
        EngineSession session, string? macosDarwin = null,
        IProgress<string>? log = null, CancellationToken ct = default,
        EngineOptions? options = null)
        => RunDriverAsync("analyze", session, null, macosDarwin, options, log, ct);

    // ── 3. 生成 EFI（独立 EFI 引擎） ───────────────────────────────────────
    public static async Task<EnginePlan> BuildAsync(
        EngineSession session, string outputRoot, string? macosDarwin = null,
        IProgress<string>? log = null, CancellationToken ct = default,
        EngineOptions? options = null)
    {
        Directory.CreateDirectory(outputRoot);

        var temp = Path.Combine(Path.GetTempPath(), "STAY-hackintosh", "build-" + Guid.NewGuid().ToString("N")[..8]);

        var plan = await RunDriverAsync("build", session, temp, macosDarwin, options, log, ct);

        var produced = Directory.Exists(Path.Combine(temp, "EFI"))
            ? Path.Combine(temp, "EFI")
            : Directory.EnumerateDirectories(temp, "EFI", SearchOption.AllDirectories).FirstOrDefault()
              ?? throw new InvalidOperationException("EFI 引擎没有产出 EFI 目录。");

        log?.Report(LocalizationService.L("    复制 EFI 到输出目录…"));
        var target = Path.Combine(outputRoot, "EFI");
        try
        {
            // 重复生成到同一目录时，先清空旧的 EFI 产物：否则上次下载的 kext / UEFI 驱动
            // 会残留在 Kexts / Drivers 目录里（CopyDirectory 只覆盖、不删除），
            // 造成「台式机却躺着一堆笔记本专用 kext」的四不像。
            if (Directory.Exists(target))
                Directory.Delete(target, recursive: true);
            CopyDirectory(produced, target);

            var configPath = Path.Combine(target, "OC", "config.plist");
            await File.WriteAllTextAsync(Path.Combine(outputRoot, "生成说明.txt"), BuildSummary(plan, configPath), ct);
        }
        finally
        {
            // 临时 EFI 已经复制完毕；不清理会每次生成都在 %TEMP% 留一整份。
            try { Directory.Delete(temp, recursive: true); } catch { }
        }

        plan.EfiDir = target;
        return plan;
    }

    private static async Task<EnginePlan> RunDriverAsync(
        string command, EngineSession session, string? outDir, string? macosDarwin,
        EngineOptions? options, IProgress<string>? log, CancellationToken ct)
    {
        // 硬件报告/ACPI 是某次扫描的临时产物。多开程序、清理软件、重启后都可能失效；
        // 与其把底层 Python 的 "硬件报告无效或不存在" 原样抛给用户，不如在这里拦下来
        // 并给出可操作的提示。
        if (!File.Exists(session.ReportJson) || !Directory.Exists(session.AcpiDir))
        {
            throw new InvalidOperationException(
                "本次检测生成的硬件报告已失效（可能被其他窗口的重新检测清理，或被清理软件删除）。\n" +
                "请回到「硬件检测」页重新检测一次，再继续生成 EFI。");
        }

        var python = await PythonInstaller.EnsureAsync(log, ct)
                     ?? throw new InvalidOperationException("内置运行时释放失败。请检查磁盘空间后重试。");
        var engine = ResolveEngineRoot()
                     ?? throw new InvalidOperationException("内置引擎不可用。请重新下载本程序。");
        var hasOfflinePack = EnsureOfflineCache(log);

        var jsonOut = Path.Combine(Path.GetTempPath(), "STAY-hackintosh", $"stay_engine-{Guid.NewGuid():N}.json");
        Directory.CreateDirectory(Path.GetDirectoryName(jsonOut)!);

        var scriptArgs = new StringBuilder();
        scriptArgs.Append(command);
        scriptArgs.Append(" --report \"").Append(session.ReportJson).Append('"');
        scriptArgs.Append(" --acpi \"").Append(session.AcpiDir).Append('"');
        scriptArgs.Append(" --json \"").Append(jsonOut).Append('"');
        // 显式传缓存目录，避免引擎回退到旧工具名/旧品牌的 OCK_Files。
        scriptArgs.Append(" --cache \"").Append(CacheDir()).Append('"');
        if (hasOfflinePack) scriptArgs.Append(" --offline-pack");
        if (!string.IsNullOrWhiteSpace(outDir)) scriptArgs.Append(" --out \"").Append(outDir).Append('"');
        if (!string.IsNullOrWhiteSpace(macosDarwin)) scriptArgs.Append(" --macos ").Append(macosDarwin);

        // 用户自定义选项写成临时 JSON 交给独立引擎应用。
        var optionsFile = "";
        if (options != null && options.HasAny)
        {
            optionsFile = Path.Combine(Path.GetTempPath(), "STAY-hackintosh", $"stay_engine-options-{Guid.NewGuid():N}.json");
            Directory.CreateDirectory(Path.GetDirectoryName(optionsFile)!);
            await File.WriteAllTextAsync(optionsFile, JsonSerializer.Serialize(options, JsonOptions), ct);
            scriptArgs.Append(" --options \"").Append(optionsFile).Append('"');
        }
        var args = WrapScript(Path.Combine(engine, "STAY_efi", "cli.py"), scriptArgs.ToString());

        log?.Report(command == "build"
            ? "[3/3] 调用 STAY EFI 引擎生成 EFI（OpenCore 已内置，仅下载 kext）…"
            : "[2/3] 调用 STAY EFI 引擎做兼容性判定…");

        var (code, output) = await RunWithOutputAsync(python, args.ToString(), engine, log, ct);

        EnginePlan? plan = null;
        if (File.Exists(jsonOut))
        {
            try
            {
                plan = JsonSerializer.Deserialize<EnginePlan>(await File.ReadAllTextAsync(jsonOut, ct), JsonOptions);
            }
            catch (JsonException ex)
            {
                throw new InvalidOperationException("无法解析 EFI 引擎的输出：" + ex.Message);
            }
            finally
            {
                try { File.Delete(jsonOut); } catch { }
                if (!string.IsNullOrEmpty(optionsFile))
                {
                    try { File.Delete(optionsFile); } catch { }
                }
            }
        }

        if (plan == null)
            throw new InvalidOperationException($"EFI 引擎没有返回结果（退出码 {code}）：\n{Tail(output, 15)}");

        if (!plan.Ok || code != 0)
            throw new InvalidOperationException("EFI 引擎执行失败："
                + (string.IsNullOrWhiteSpace(plan.Error) ? $"退出码 {code}" : plan.Error));

        log?.Report(LocalizationService.Lf("    目标系统 : {0}", plan.MacOsDisplay));
        log?.Report($"    SMBIOS   : {plan.Smbios}");

        return plan;
    }

    /// <summary>调用主题引擎（inspect / apply / create / pack / import-efi）。</summary>
    public static async Task<int> RunThemeStudioAsync(string args,
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        var python = await PythonInstaller.EnsureAsync(log, ct)
                     ?? throw new InvalidOperationException("未找到 Python 3，且自动安装失败。");
        var engine = ResolveEngineRoot() ?? throw new InvalidOperationException("未找到引擎目录（engine/）。");
        var script = Path.Combine(engine, "STAY_tools", "theme_studio.py");
        if (!File.Exists(script)) throw new FileNotFoundException("缺少 engine/STAY_tools/theme_studio.py", script);
        return await RunAsync(python, WrapScript(script, args), engine, log, ct);
    }

    /// <summary>把 OC Theme Studio 主题包应用到已生成的 EFI（只写 Resources 与 Picker 设置）。</summary>
    public static async Task ApplyThemeAsync(string package, string buildDir,
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        var code = await RunThemeStudioAsync($"apply \"{package}\" \"{buildDir}\"", log, ct);
        if (code != 0) throw new InvalidOperationException("主题应用失败（退出码 " + code + "）。");
    }

    /// <summary>
    /// 调用 USBMap 装配脚本：apply 把生成的 kext 装进 EFI，inspect 检查当前映射状态。
    /// 脚本只依赖 Python 标准库（plistlib/zipfile），不碰 EFI 引擎本身。
    /// </summary>
    public static async Task<int> RunUsbMapAsync(string args,
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        var python = await PythonInstaller.EnsureAsync(log, ct)
                     ?? throw new InvalidOperationException("内置运行时释放失败。请检查磁盘空间后重试。");
        var engine = ResolveEngineRoot()
                     ?? throw new InvalidOperationException("未找到引擎目录（engine/）。");
        var script = Path.Combine(engine, "STAY_tools", "usbmap.py");
        if (!File.Exists(script)) throw new FileNotFoundException("缺少 engine/STAY_tools/usbmap.py", script);
        return await RunAsync(python, WrapScript(script, args), engine, log, ct);
    }

    /// <summary>运行 SSDT 工具：list / extract / compile / apply，结果从临时 JSON 读回。</summary>
    public static async Task<string> RunSsdtAsync(string args,
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        var python = await PythonInstaller.EnsureAsync(log, ct)
                     ?? throw new InvalidOperationException("内置运行时释放失败。请检查磁盘空间后重试。");
        var engine = ResolveEngineRoot()
                     ?? throw new InvalidOperationException("未找到引擎目录（engine/）。");
        var script = Path.Combine(engine, "STAY_tools", "ssdt.py");
        if (!File.Exists(script)) throw new FileNotFoundException("缺少 engine/STAY_tools/ssdt.py", script);

        var resultFile = Path.Combine(Path.GetTempPath(), $"stay-ssdt-{Guid.NewGuid():N}.json");
        try
        {
            var fullArgs = $"{args} --json \"{resultFile}\"";
            var (code, output) = await RunWithOutputAsync(python, WrapScript(script, fullArgs), engine, log, ct);
            if (!File.Exists(resultFile))
                throw new InvalidOperationException($"SSDT 工具没有返回结果（退出码 {code}）：{FirstLine(output)}");
            var json = await File.ReadAllTextAsync(resultFile, ct);
            using var doc = JsonDocument.Parse(json);
            if (doc.RootElement.TryGetProperty("ok", out var ok) && !ok.GetBoolean())
            {
                var error = doc.RootElement.TryGetProperty("error", out var err)
                    ? err.GetString() ?? "未知错误" : "未知错误";
                throw new InvalidOperationException("SSDT 工具失败：" + error);
            }
            return json;
        }
        finally
        {
            try { File.Delete(resultFile); } catch { }
        }
    }

    /// <summary>
    /// 调用统一网络引擎（STAY_net/net_accel.py）。界面侧所有候选地址、文本读取和
    /// 文件下载都从这里进，C# 不再维护第二套镜像表。返回 (退出码, 完整输出)。
    /// </summary>
    public static async Task<(int Code, string Output)> RunNetEngineAsync(
        string args, IProgress<string>? log = null, CancellationToken ct = default)
    {
        var python = await PythonInstaller.EnsureAsync(log, ct)
                     ?? throw new InvalidOperationException("内置运行时释放失败。");
        var engine = ResolveEngineRoot()
                     ?? throw new InvalidOperationException("未找到引擎目录（engine/）。");
        var script = Path.Combine(engine, "STAY_net", "net_accel.py");
        if (!File.Exists(script)) throw new FileNotFoundException("缺少统一网络引擎", script);
        return await RunWithOutputAsync(python, WrapScript(script, args), engine, log, ct)
            .ConfigureAwait(false);
    }

    // ── 进程执行 ────────────────────────────────────────────────────────────

    /// <summary>
    /// 剥掉终端控制序列再推给界面。部分上游工具会打印
    /// "\033[8;30;100t" 设置终端大小；exe 的子进程没有真实终端，ESC 被吞后只剩
    /// "[8;30;100t" 漏到状态栏，看起来就像卡在这一行（别人机器上反馈过）。
    /// 这里在 C# 侧兜底再清一遍，Python 侧即使漏了也不会显示乱码。
    /// </summary>
    private static readonly Regex AnsiPattern =
        new(@"\x1B\[[0-9;?]*[ -/]*[@-~]", RegexOptions.Compiled);

    // 引擎会在缓存里的旧脚本与新版脚本之间切换；界面统一把残留的英文提示
    // 翻成中文，并隐藏纯 URL 噪声，操作日志不再混着上一代工具的口吻。
    private static readonly (Regex Pattern, string Replacement)[] LogRewriteRules =
    {
        (new(@"^Building OpenCore EFI$", RegexOptions.Compiled), "[生成] 正在创建 EFI…"),
        (new(@"^(\s*\[✓\]\s+)Copying EFI base to results folder$", RegexOptions.Compiled), "$1正在复制 EFI 基础文件"),
        (new(@"^(\s*\[✓\]\s+)Applying ACPI patches$", RegexOptions.Compiled), "$1正在应用 ACPI 补丁"),
        (new(@"^(\s*\[✓\]\s+)Copying kexts and snapshotting to config\.plist$", RegexOptions.Compiled), "$1正在复制驱动并写入配置"),
        (new(@"^(\s*\[✓\]\s+)Generating config\.plist$", RegexOptions.Compiled), "$1正在生成 config.plist"),
        (new(@"^(\s*\[✓\]\s+)Cleaning up unused drivers, resources, and tools$", RegexOptions.Compiled), "$1正在清理未使用的文件"),
        (new(@"^(\s*)\[STAY 增强\]", RegexOptions.Compiled), "$1[增强]"),
        (new(@"^Gathering Files$", RegexOptions.Compiled), "[准备] 正在整理引导程序与驱动…"),
        (new(@"^Please wait for download OpenCorePkg, kexts and macserial \(parallel\)\.\.\.$", RegexOptions.Compiled), "[准备] 正在并行获取引导程序与驱动…"),
        (new(@"^Latest version of (.+?) already downloaded\.$", RegexOptions.Compiled), "[缓存] $1 已是最新版本。"),
        (new(@"^Using bundled official package for (.+?) \(no download\)\.$", RegexOptions.Compiled), "[内置] $1 使用随程序附带的官方包。"),
        (new(@"^Using bundled OcBinaryData \(no download\)\.$", RegexOptions.Compiled), "[内置] 图形资源包已在本地。"),
        (new(@"^Please wait for download OcBinaryData\.\.\.$", RegexOptions.Compiled), "[下载] 正在获取图形资源包…"),
        (new(@"^Please wait for download (.+?)\.\.\.$", RegexOptions.Compiled), "[下载] 正在获取 $1 …"),
        (new(@"^Updating (.+?)\.\.\.$", RegexOptions.Compiled), "[更新] 正在获取 $1 …"),
        (new(@"^from https?://\S+$", RegexOptions.Compiled), ""),
        (new(@"^Verifying SHA256 checksum\.\.\.$", RegexOptions.Compiled), "[校验] 正在核对文件完整性…"),
        (new(@"^Checksum verified successfully\.$", RegexOptions.Compiled), "[校验] 文件完整。"),
        (new(@"^Checksum mismatch! Removing file and retrying download\.\.\.$", RegexOptions.Compiled), "[校验] 文件校验不一致，正在重新下载…"),
        (new(@"^No SHA256 hash provided\. Downloading file without verification\.$", RegexOptions.Compiled), "[校验] 官方未提供校验值，跳过校验。"),
        (new(@"^Failed to decompress .*", RegexOptions.Compiled), "[校验] 解压缩失败，正在重试…"),
        (new(@"^(Timeout error|SSL error|Connection error|Request failed):.*$", RegexOptions.Compiled), "[网络] 连接异常，正在切换节点…"),
        (new(@"^Failed to fetch content from .*", RegexOptions.Compiled), "[网络] 获取失败，正在重试…"),
        (new(@"^Failed to download .*", RegexOptions.Compiled), "[下载] 文件获取失败，正在重试…"),
        (new(@"^Error parsing content as .*", RegexOptions.Compiled), "[解析] 数据格式异常，正在重试…"),
    };

    private static string CleanLog(string? line)
    {
        if (string.IsNullOrWhiteSpace(line)) return "";
        var text = AnsiPattern.Replace(line, "").TrimEnd();
        foreach (var (pattern, replacement) in LogRewriteRules)
        {
            if (!pattern.IsMatch(text)) continue;
            text = pattern.Replace(text, replacement).TrimEnd();
            if (text.Length == 0) return "";
        }
        return text;
    }

    /// <summary>
    /// 机器可读的结果 JSON（引擎写到 stdout 的那份）不显示到界面日志。
    /// 真正的结果已从 --json 文件读回，stdout 这份只是冗余，贴出来又长又没用。
    /// 仅判断"以 { 或 [ 开头且含引号"，不会误伤中文进度/提示文字。
    /// </summary>
    private static bool IsMachineJson(string s)
    {
        if (s.Length < 2) return false;
        var c = s[0];
        return (c == '{' || c == '[') && s.Contains('"');
    }

    // 两次输出之间允许的最长空档：分析/采集阶段 3 分钟。
    // 正常下载会持续打印进度，不会触发；节点连上后不返回数据的挂起则能被兜住。
    private static readonly TimeSpan IdleTimeout = TimeSpan.FromMinutes(3);

    /// <summary>
    /// 等待进程退出，但设一个"无输出看门狗"：连续 IdleTimeout 没有任何输出才算卡死。
    /// 正常下载/采集会持续打印进度，不会被误杀。
    /// 返回值：Exited=正常退出；Idle=空闲超时；Canceled=用户取消。
    /// 三种情况都不在这里杀进程，由调用方统一处理（取消时也必须 Kill，否则 Python
    /// 子进程会留在后台继续下载/写文件）。
    /// </summary>
    private enum WaitOutcome { Exited, Idle, Canceled }

    private static async Task<WaitOutcome> WaitForExitAsync(
        Process process, Func<long> lastOutputTicksUtc, TimeSpan idleTimeout, CancellationToken ct)
    {
        var startedTicks = DateTime.UtcNow.Ticks;
        var noOutputTicks = startedTicks;
        using var poll = CancellationTokenSource.CreateLinkedTokenSource(ct);
        try
        {
            while (!process.HasExited)
            {
                await Task.Delay(500, poll.Token).ConfigureAwait(false);
                // stdout/stderr 回调在线程池线程写，这里在另一个线程读，必须用原子读写，
                // 否则极端情况下读到旧值，把正常下载误判成卡死并 Kill。
                var last = lastOutputTicksUtc();
                if (last > noOutputTicks) noOutputTicks = last;
                // 从启动算起给足宽限期；之后按最后一次输出算空闲。
                var baseline = noOutputTicks == startedTicks ? startedTicks : noOutputTicks;
                if (DateTime.UtcNow.Ticks - baseline >= idleTimeout.Ticks)
                    return WaitOutcome.Idle;                // 空闲超时：判定卡死
            }
            return WaitOutcome.Exited;
        }
        catch (OperationCanceledException)
        {
            return WaitOutcome.Canceled;                    // 用户取消，交由调用方 Kill 并抛
        }
    }

    /// <summary>
    /// 杀掉整棵进程树并等待真正退出。Kill 是异步的，不等待的话 Python 子进程可能仍在
    /// 写文件/占用端口，紧接着启动新一轮任务会撞上残留进程。等待本身要设上限，
    /// 避免极端情况下反向把界面卡死。
    /// </summary>
    private static void KillTreeAndWait(Process process)
    {
        try
        {
            if (process.HasExited) return;
            process.Kill(entireProcessTree: true);
            process.WaitForExit(milliseconds: 5000);
        }
        catch { /* 进程已退出或无权限：都不影响调用方继续 */ }
    }

    private static async Task<int> RunAsync(
        string exe, string args, string? workDir,
        IProgress<string>? log, CancellationToken ct)
    {
        var psi = new ProcessStartInfo(exe, args)
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };

        if (workDir != null) psi.WorkingDirectory = workDir;

        // 避免中文输出乱码
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUTF8"] = "1";

        using var process = new Process { StartInfo = psi, EnableRaisingEvents = true };

        long lastOutputTicks = DateTime.UtcNow.Ticks;
        void Note(string? line)
        {
            var s = CleanLog(line);
            if (s.Length == 0) return;
            Interlocked.Exchange(ref lastOutputTicks, DateTime.UtcNow.Ticks);
            if (IsMachineJson(s)) return; // 结果 JSON 不贴到界面日志
            log?.Report(s);
        }
        process.OutputDataReceived += (_, e) => Note(e.Data);
        process.ErrorDataReceived += (_, e) => Note(e.Data);

        if (!process.Start()) throw new InvalidOperationException($"无法启动进程：{exe}");

        process.BeginOutputReadLine();
        process.BeginErrorReadLine();

        var outcome = await WaitForExitAsync(process, () => Interlocked.Read(ref lastOutputTicks), IdleTimeout, ct);
        if (outcome == WaitOutcome.Canceled)
        {
            // 与旧版行为一致：用户取消时杀掉整棵进程树，否则 Python 会继续下载/写文件。
            KillTreeAndWait(process);
            throw new OperationCanceledException(ct);
        }
        if (outcome == WaitOutcome.Idle)
        {
            KillTreeAndWait(process);
            log?.Report($"进程连续 {IdleTimeout.TotalMinutes:0} 分钟没有输出，已停止（可能是网络节点卡住）。请重试或换网络。");
            return -1;
        }

        return process.ExitCode;
    }

    /// <summary>
    /// 与 RunAsync 一样跑进程并把日志推给界面，但额外保留完整输出，
    /// 供失败时把真实错误（而不是笼统提示）交给用户。
    /// </summary>
    private static async Task<(int Code, string Output)> RunWithOutputAsync(
        string exe, string args, string? workDir,
        IProgress<string>? log, CancellationToken ct)
    {
        var psi = new ProcessStartInfo(exe, args)
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };

        if (workDir != null) psi.WorkingDirectory = workDir;
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUTF8"] = "1";

        var output = new StringBuilder();
        long lastOutputTicks = DateTime.UtcNow.Ticks;
        void Collect(string? line)
        {
            var clean = CleanLog(line);
            if (clean.Length == 0) return;
            // output 保留完整原文（含 JSON，失败时可解析真实错误）；界面日志过滤掉机器 JSON。
            lock (output) { output.AppendLine(clean); }
            Interlocked.Exchange(ref lastOutputTicks, DateTime.UtcNow.Ticks);
            if (IsMachineJson(clean)) return;
            log?.Report(clean);
        }

        using var process = new Process { StartInfo = psi, EnableRaisingEvents = true };
        process.OutputDataReceived += (_, e) => Collect(e.Data);
        process.ErrorDataReceived += (_, e) => Collect(e.Data);

        if (!process.Start()) throw new InvalidOperationException($"无法启动进程：{exe}");
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();

        var outcome = await WaitForExitAsync(process, () => Interlocked.Read(ref lastOutputTicks), IdleTimeout, ct);
        if (outcome == WaitOutcome.Canceled)
        {
            KillTreeAndWait(process);
            throw new OperationCanceledException(ct);
        }
        if (outcome == WaitOutcome.Idle)
        {
            KillTreeAndWait(process);
            log?.Report($"进程连续 {IdleTimeout.TotalMinutes:0} 分钟没有输出，已停止（可能是网络节点卡住）。请重试或换网络。");
            return (-1, output.ToString());
        }

        return (process.ExitCode, output.ToString());
    }

    private static async Task<(int Code, string Output)> CaptureAsync(
        string exe, string args, string? workDir, CancellationToken ct)
    {
        var psi = new ProcessStartInfo(exe, args)
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };

        if (workDir != null) psi.WorkingDirectory = workDir;
        psi.Environment["PYTHONIOENCODING"] = "utf-8";

        using var p = new Process { StartInfo = psi };
        if (!p.Start()) return (-1, "无法启动进程：" + exe);

        var stdout = p.StandardOutput.ReadToEndAsync(ct);
        var stderr = p.StandardError.ReadToEndAsync(ct);

        // --version 这类探测理应秒级返回；加超时兜底，避免异常解释器把探测阶段挂死。
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(15));
        try
        {
            await p.WaitForExitAsync(timeout.Token);
            return (p.ExitCode, (await stdout) + (await stderr));
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            KillTreeAndWait(p);
            return (-1, "探测超时（15 秒无响应）");
        }
    }

    private static void CleanupOldScans(string keep)
    {
        try
        {
            var root = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "STAY-hackintosh");
            var keepFull = Path.GetFullPath(keep);
            var cutoff = DateTime.Now.AddHours(-2);
            foreach (var dir in Directory.EnumerateDirectories(root, "scan-*"))
            {
                if (string.Equals(Path.GetFullPath(dir), keepFull,
                        StringComparison.OrdinalIgnoreCase)) continue;
                try
                {
                    // 只清理 2 小时前的旧扫描。此前"只留最近一次"的策略会在
                    // 多开程序时把另一个窗口正在用的报告删掉，导致生成 EFI 报
                    // "硬件报告无效或不存在"。
                    var info = new DirectoryInfo(dir);
                    if (info.LastWriteTime < cutoff)
                        info.Delete(recursive: true);
                }
                catch { }
            }
        }
        catch { }
    }

    private static string FirstLine(string text)
    {
        var line = text.Split('\n').FirstOrDefault(l => !string.IsNullOrWhiteSpace(l)) ?? text;
        return line.Length > 200 ? line[..200] : line.Trim();
    }

    /// <summary>取输出的最后几行：Traceback 的根因通常就在末尾。</summary>
    private static string Tail(string text, int lines)
    {
        var parts = text.Split('\n')
            .Select(l => l.TrimEnd('\r'))
            .Where(l => !string.IsNullOrWhiteSpace(l))
            .ToArray();
        if (parts.Length == 0) return "（进程没有输出任何错误信息）";
        var tail = parts.Skip(Math.Max(0, parts.Length - lines));
        var joined = string.Join("\n", tail);
        return joined.Length > 1200 ? joined[^1200..] : joined;
    }

    private static void CopyDirectory(string source, string destination)
    {
        Directory.CreateDirectory(destination);

        foreach (var dir in Directory.EnumerateDirectories(source, "*", SearchOption.AllDirectories))
            Directory.CreateDirectory(dir.Replace(source, destination));

        foreach (var file in Directory.EnumerateFiles(source, "*", SearchOption.AllDirectories))
        {
            var target = file.Replace(source, destination);
            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            File.Copy(file, target, true);
        }
    }

    private static string BuildSummary(EnginePlan plan, string configPath)
    {
        var sb = new StringBuilder();
        sb.AppendLine(LocalizationService.L("OpenCore EFI 生成记录"));
        sb.AppendLine("========================");
        sb.AppendLine($"时间            : {DateTime.Now:yyyy-MM-dd HH:mm:ss}");
        sb.AppendLine(LocalizationService.L("生成引擎       : STAY 独立 EFI 引擎2.0"));
        sb.AppendLine();
        sb.AppendLine(LocalizationService.Lf("目标 macOS      : {0}", plan.MacOsDisplay));
        sb.AppendLine($"SMBIOS          : {plan.Smbios}");
        sb.AppendLine($"需要 OCLP       : {(plan.NeedsOclp ? "是" : "否")}");
        sb.AppendLine(LocalizationService.Lf("原生支持区间     : {0}", plan.NativeRangeText));
        sb.AppendLine(LocalizationService.Lf("OCLP 支持区间    : {0}", plan.OclpRangeText));
        sb.AppendLine();
        sb.AppendLine($"config.plist    : {(File.Exists(configPath) ? configPath : "（未找到）")}");
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("被禁用的设备："));
        if (plan.DisabledDevices.Count == 0) sb.AppendLine("  （无）");
        foreach (var item in plan.DisabledDevices) sb.AppendLine("  - " + item);
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("载入的 kext："));
        foreach (var item in plan.Kexts) sb.AppendLine("  - " + item);
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("ACPI 补丁："));
        foreach (var item in plan.AcpiPatches) sb.AppendLine("  - " + item);
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("网卡驱动：由独立引擎按硬件特征选择"));
        return sb.ToString();
    }
}
