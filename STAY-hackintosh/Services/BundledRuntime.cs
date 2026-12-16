using System.IO.Compression;
using System.Reflection;
using System.Text.Json;

namespace StayHackintosh.Services;

/// <summary>
/// 内嵌运行时：Python 3.11.9（含 wmi/pywin32/certifi）与引擎代码都打进了本 exe。
///
/// 首次运行时释放到 %LOCALAPPDATA%\STAY-hackintosh\ 下的 runtime\Python 与 runtime\engine，
/// 之后直接复用；只有当 exe 内的资源版本变化（升级）时才重新释放。
/// 用户机器不需要安装 Python，也不需要联网下载任何运行时。
/// </summary>
public static class BundledRuntime
{
    private const string ResourcePrefix = "StayHackintosh.Resources.";

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNameCaseInsensitive = true
    };

    public static string Root => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "STAY-hackintosh", "runtime");

    public static string PythonDir => Path.Combine(Root, "Python");
    public static string PythonExe => Path.Combine(PythonDir, "python.exe");
    public static string EngineDir => Path.Combine(Root, "engine");

    // 释放流程含"备份旧目录→移动新目录"的非原子步骤，两个操作同时进入会互相踩踏
    // （例如硬件检测在后台，切到启动盘页又触发版本表读取）。串行化整个 EnsureAsync。
    private static readonly SemaphoreSlim ReleaseGate = new(1, 1);

    private sealed class Manifest
    {
        public string RuntimeVersion { get; set; } = "";
        public string RuntimeHash { get; set; } = "";
        public string EngineHash { get; set; } = "";
    }

    // 运行时和引擎分开记录戳：引擎每次升级都变，但 Python 运行时（7 秒 / 360 文件）几乎不变。
    // 分开后升级只解压 3.9 MB 的引擎（约 0.25 秒），不再反复释放整个运行时。
    private const string RuntimeStampName = "runtime-installed.json";
    private const string EngineStampName = "engine-installed.json";

    private static string ReadEmbeddedText(string name)
    {
        var full = ResourcePrefix + name;
        using var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(full)
            ?? throw new InvalidOperationException("exe 缺少内嵌资源：" + full);
        using var reader = new StreamReader(stream);
        return reader.ReadToEnd();
    }

    private static Stream OpenEmbedded(string name)
    {
        var full = ResourcePrefix + name;
        return Assembly.GetExecutingAssembly().GetManifestResourceStream(full)
            ?? throw new InvalidOperationException("exe 缺少内嵌资源：" + full);
    }

    /// <summary>
    /// 确保 Python 运行时与引擎已释放到用户目录。返回 Python 解释器路径。
    /// 用 manifest 里的 SHA-256 判断是否需要重新释放（升级 exe 后自动更新）。
    /// </summary>
    public static async Task<string> EnsureAsync(
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        await ReleaseGate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            return await EnsureCoreAsync(log, ct).ConfigureAwait(false);
        }
        finally
        {
            ReleaseGate.Release();
        }
    }

    private static async Task<string> EnsureCoreAsync(
        IProgress<string>? log, CancellationToken ct)
    {
        var manifest = JsonSerializer.Deserialize<Manifest>(
            ReadEmbeddedText("manifest.json"), JsonOptions)
            ?? throw new InvalidOperationException("内嵌资源清单无法解析。");

        var runtimeStamp = Path.Combine(Root, RuntimeStampName);
        var engineStamp = Path.Combine(Root, EngineStampName);
        var rt = ReadStamp(runtimeStamp);
        var en = ReadStamp(engineStamp);

        // 旧版只有一个 installed.json，里面有新旧两个哈希：把它拆成两个戳，
        // 这样这次升级不会误判成「运行时已就绪」而漏掉引擎更新。
        var legacy = ReadStamp(Path.Combine(Root, "installed.json"));
        if (legacy != null && (rt == null || en == null))
        {
            if (rt == null) rt = new Manifest { RuntimeHash = legacy.RuntimeHash, RuntimeVersion = legacy.RuntimeVersion };
            if (en == null) en = new Manifest { EngineHash = legacy.EngineHash };
        }

        bool needRuntime = rt?.RuntimeHash != manifest.RuntimeHash || !File.Exists(PythonExe);
        bool needEngine = en?.EngineHash != manifest.EngineHash || !File.Exists(Path.Combine(EngineDir, "STAY_efi", "cli.py"));
        if (!needRuntime && !needEngine)
        {
            return PythonExe;
        }

        log?.Report(needRuntime
            ? "[环境] 首次运行：正在释放内置运行时（仅此一次）…"
            : "[环境] 引擎已更新，正在替换引擎文件…");
        Directory.CreateDirectory(Root);

        // 用临时目录释放，全部成功后再原子替换，避免中途失败留下半套文件
        var tmp = Path.Combine(Root, "pending-" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(tmp);
        try
        {
            var tmpPython = Path.Combine(tmp, "Python");
            var tmpEngine = Path.Combine(tmp, "engine");

            if (needRuntime)
            {
                log?.Report(LocalizationService.L("       释放 Python 运行时…"));
                using var zip = OpenEmbedded("PythonRuntime.zip");
                await ExtractAsync(zip, tmpPython, ct);
            }
            if (needEngine)
            {
                log?.Report(LocalizationService.L("       释放引擎…"));
                using var zip = OpenEmbedded("Engine.zip");
                await ExtractAsync(zip, tmpEngine, ct);
            }

            ct.ThrowIfCancellationRequested();

            // 只替换变化的那一半；另一半留在原地继续用，避免反复写 360 个文件。
            var backup = Path.Combine(Root, "backup-" + Guid.NewGuid().ToString("N")[..8]);
            var movedPython = false;
            var movedEngine = false;
            if (needRuntime && Directory.Exists(PythonDir))
            {
                Directory.CreateDirectory(backup);
                movedPython = MoveIfExists(PythonDir, Path.Combine(backup, "Python"));
            }
            if (needEngine && Directory.Exists(EngineDir))
            {
                Directory.CreateDirectory(backup);
                movedEngine = MoveIfExists(EngineDir, Path.Combine(backup, "engine"));
            }

            try
            {
                if (needRuntime) Directory.Move(tmpPython, PythonDir);
                if (needEngine) Directory.Move(tmpEngine, EngineDir);
                if (needRuntime)
                    await File.WriteAllTextAsync(runtimeStamp, JsonSerializer.Serialize(manifest), ct);
                if (needEngine)
                    await File.WriteAllTextAsync(engineStamp, JsonSerializer.Serialize(manifest), ct);
            }
            catch
            {
                // 回滚：只动刚才移走的目录，不碰用户正在用的另一半
                if (movedPython)
                {
                    try { Directory.Delete(PythonDir, true); } catch { }
                    MoveIfExists(Path.Combine(backup, "Python"), PythonDir);
                }
                if (movedEngine)
                {
                    try { Directory.Delete(EngineDir, true); } catch { }
                    MoveIfExists(Path.Combine(backup, "engine"), EngineDir);
                }
                throw;
            }

            if (movedPython || movedEngine)
            {
                try { Directory.Delete(backup, true); } catch { }
            }

            log?.Report(LocalizationService.Lf("       内置运行时已就绪：{0}", PythonExe));
        }
        finally
        {
            try { if (Directory.Exists(tmp)) Directory.Delete(tmp, true); } catch { }
            CleanupStaleDirs();
        }

        return PythonExe;
    }

    private static Manifest? ReadStamp(string path)
    {
        try
        {
            if (!File.Exists(path)) return null;
            return JsonSerializer.Deserialize<Manifest>(File.ReadAllText(path), JsonOptions);
        }
        catch { return null; }
    }

    private static async Task ExtractAsync(Stream zipStream, string dest, CancellationToken ct)
    {
        // ZipArchive 要求可寻址流；复制到 MemoryStream 再解压（17 MB，内存开销可接受）
        using var ms = new MemoryStream();
        await zipStream.CopyToAsync(ms, ct);
        ms.Position = 0;

        Directory.CreateDirectory(dest);
        using var archive = new ZipArchive(ms, ZipArchiveMode.Read);
        foreach (var entry in archive.Entries)
        {
            ct.ThrowIfCancellationRequested();
            if (string.IsNullOrEmpty(entry.Name)) continue; // 目录项

            var target = Path.GetFullPath(Path.Combine(dest, entry.FullName.Replace('/', Path.DirectorySeparatorChar)));
            if (!target.StartsWith(dest, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("内嵌资源包含非法路径：" + entry.FullName);

            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            await using var src = entry.Open();
            await using var dst = new FileStream(target, FileMode.Create, FileAccess.Write, FileShare.None);
            await src.CopyToAsync(dst, ct);
        }
    }

    /// <summary>返回是否真的搬走了；失败不能当作成功，否则回滚会误删仍在使用的旧目录。</summary>
    private static bool MoveIfExists(string src, string dst)
    {
        if (!Directory.Exists(src)) return false;
        try { Directory.Move(src, dst); return true; }
        catch { return false; }
    }

    /// <summary>清掉历史遗留的 pending-/backup- 目录。</summary>
    private static void CleanupStaleDirs()
    {
        try
        {
            foreach (var d in Directory.EnumerateDirectories(Root, "pending-*"))
                try { Directory.Delete(d, true); } catch { }
            foreach (var d in Directory.EnumerateDirectories(Root, "backup-*"))
                try { Directory.Delete(d, true); } catch { }
        }
        catch { }
    }
}
