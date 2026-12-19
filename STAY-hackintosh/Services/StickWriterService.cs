using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace StayHackintosh.Services;

public sealed class StickDisk
{
    [JsonPropertyName("number")] public int Number { get; set; }
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("size")] public long Size { get; set; }
    [JsonPropertyName("size_text")] public string SizeText { get; set; } = "";
    [JsonPropertyName("bus")] public string Bus { get; set; } = "";
    [JsonPropertyName("serial")] public string Serial { get; set; } = "";
    [JsonPropertyName("unique_id")] public string UniqueId { get; set; } = "";
    [JsonPropertyName("is_usb")] public bool IsUsb { get; set; }
    [JsonPropertyName("eligible")] public bool Eligible { get; set; }
    [JsonPropertyName("reasons")] public List<string> Reasons { get; set; } = new();

    // 写盘前的安全判定（是不是系统盘 / 启动盘）。选 U 盘时引擎已经算过一次，
    // 写盘时直接回传，不用再跑一次 Get-Disk。
    [JsonPropertyName("is_boot")] public bool IsBoot { get; set; }
    [JsonPropertyName("is_system")] public bool IsSystem { get; set; }
    [JsonPropertyName("is_offline")] public bool IsOffline { get; set; }
    [JsonPropertyName("is_read_only")] public bool IsReadOnly { get; set; }
    [JsonPropertyName("partition_style")] public string PartitionStyle { get; set; } = "";
    [JsonPropertyName("via")] public string Via { get; set; } = "";
}

public sealed class StickVersion
{
    [JsonPropertyName("major")] public int Major { get; set; }
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("board")] public string Board { get; set; } = "";
    [JsonPropertyName("marketing")] public string Marketing { get; set; } = "";

    public override string ToString() => Name;
}

public sealed class StickProbe
{
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("product")] public string Product { get; set; } = "";
    [JsonPropertyName("size_text")] public string SizeText { get; set; } = "";
    [JsonPropertyName("chunks")] public int Chunks { get; set; }
}

/// <summary>
/// 调用 engine/STAY_usbboot/stick.py 制作启动盘。镜像下载走引擎内置的 OpenCorePkg macrecovery 协议，
/// EFI 直接取自本工具刚生成的结果；本类不含任何磁盘判断逻辑。
/// </summary>
public static class StickWriterService
{
    private static readonly JsonSerializerOptions Json = new()
    {
        PropertyNameCaseInsensitive = true
    };

    private static async Task<(string Python, string Engine)> PrepareAsync(
        IProgress<string>? log, CancellationToken ct)
    {
        var python = await PythonInstaller.EnsureAsync(log, ct)
                     ?? throw new InvalidOperationException("内置运行时释放失败。请检查磁盘空间后重试。");
        var engine = EngineRunner.ResolveEngineRoot()
                     ?? throw new InvalidOperationException("内置引擎不可用。请重新下载本程序。");
        var script = Path.Combine(engine, "STAY_usbboot", "stick.py");
        if (!File.Exists(script)) throw new FileNotFoundException("缺少 engine/STAY_usbboot/stick.py", script);
        return (python, engine);
    }

    private static async Task<string> CaptureJsonAsync(
        string scriptArgs, IProgress<string>? log, CancellationToken ct)
    {
        var (python, engine) = await PrepareAsync(log, ct);
        var args = EngineRunner.WrapScript(Path.Combine(engine, "STAY_usbboot", "stick.py"), scriptArgs);
        var psi = NewPsi(python, args, engine);
        using var p = new Process { StartInfo = psi };
        p.Start();
        var stdout = p.StandardOutput.ReadToEndAsync(ct);
        var stderr = p.StandardError.ReadToEndAsync(ct);
        await p.WaitForExitAsync(ct);
        var text = await stdout;
        var start = text.IndexOf('[');
        var end = text.LastIndexOf(']');
        if (start < 0 || end <= start)
        {
            var err = (await stderr).Trim();
            // 从末尾截取诊断信息：^ 才是"倒数第 N 个字符"，写成 -N 会变成负索引并再次抛错。
            var tail = err.Length > 400 ? err[^400..] : err;
            throw new InvalidOperationException(
                "引擎没有返回 JSON（退出码 " + p.ExitCode + "）：" +
                (string.IsNullOrWhiteSpace(tail) ? "无错误输出" : tail));
        }
        return text[start..(end + 1)];
    }

    public static async Task<List<StickDisk>> ListDisksAsync(IProgress<string>? log, CancellationToken ct)
    {
        var json = await CaptureJsonAsync("disks", log, ct);
        return JsonSerializer.Deserialize<List<StickDisk>>(json, Json) ?? new();
    }

    /// <summary>与引擎boot/stayboot/apple.py 的 TARGETS 一致；引擎未就绪时也保证下拉框有版本可选。</summary>
    private static readonly List<StickVersion> FallbackVersions = new()
    {
        new() { Major = 25, Name = "macOS 26 Tahoe",      Board = "Mac-CFF7D910A743CAAF", Marketing = "26" },
        new() { Major = 24, Name = "macOS 15 Sequoia",    Board = "Mac-937A206F2EE63C01", Marketing = "15" },
        new() { Major = 23, Name = "macOS 14 Sonoma",     Board = "Mac-827FAC58A8FDFA22", Marketing = "14" },
        new() { Major = 22, Name = "macOS 13 Ventura",    Board = "Mac-4B682C642B45593E", Marketing = "13" },
        new() { Major = 21, Name = "macOS 12 Monterey",   Board = "Mac-FFE5EF870D7BA81A", Marketing = "12" },
        new() { Major = 20, Name = "macOS 11 Big Sur",    Board = "Mac-42FD25EABCABB274", Marketing = "11" },
        new() { Major = 19, Name = "macOS 10.15 Catalina", Board = "Mac-00BE6ED71E35EB86", Marketing = "10.15" },
        new() { Major = 18, Name = "macOS 10.14 Mojave",  Board = "Mac-7BA5B2D9E42DDD94", Marketing = "10.14" },
        new() { Major = 17, Name = "macOS 10.13 High Sierra", Board = "Mac-7BA5B2D9E42DDD94", Marketing = "10.13" },
        new() { Major = 16, Name = "macOS 10.12 Sierra",  Board = "Mac-77F17D7DA9285301", Marketing = "10.12" },
        new() { Major = 15, Name = "OS X 10.11 El Capitan", Board = "Mac-FFE5EF870D7BA81A", Marketing = "10.11" },
        new() { Major = 14, Name = "OS X 10.10 Yosemite", Board = "Mac-E43C1C25D4880AD6", Marketing = "10.10" },
        new() { Major = 13, Name = "OS X 10.9 Mavericks", Board = "Mac-F60DEB81FF30ACF6", Marketing = "10.9" },
        new() { Major = 12, Name = "OS X 10.8 Mountain Lion", Board = "Mac-7DF2A3B5E5D671ED", Marketing = "10.8" },
        new() { Major = 11, Name = "Mac OS X 10.7 Lion",  Board = "Mac-2E6FAB96566FE58C", Marketing = "10.7" },
    };

    public static async Task<List<StickVersion>> ListVersionsAsync(IProgress<string>? log, CancellationToken ct)
    {
        try
        {
            var json = await CaptureJsonAsync("versions", log, ct);
            var list = JsonSerializer.Deserialize<List<StickVersion>>(json, Json) ?? new();
            if (list.Count > 0) return list;
        }
        catch (Exception ex)
        {
            log?.Report(LocalizationService.L("读取引擎版本表失败，改用内置表：") + ex.Message);
        }
        return new List<StickVersion>(FallbackVersions);
    }

    public static async Task<StickProbe> ProbeAsync(int major, IProgress<string>? log, CancellationToken ct)
    {
        var (python, engine) = await PrepareAsync(log, ct);
        var args = EngineRunner.WrapScript(Path.Combine(engine, "STAY_usbboot", "stick.py"), $"probe {major}");
        var (code, output) = await CaptureAsync(python, args, engine, ct);
        if (code != 0 || !output.Contains('{'))
            throw new InvalidOperationException(output.Split('\n').FirstOrDefault(l => l.StartsWith("STOP")) ?? "镜像探测失败");
        var start = output.IndexOf('{');
        var end = output.LastIndexOf('}');
        return JsonSerializer.Deserialize<StickProbe>(output[start..(end + 1)], Json)
               ?? throw new InvalidOperationException("无法解析镜像探测结果");
    }

    public static async Task<int> WriteAsync(StickDisk disk, string buildDir, int darwin,
        string? recoveryDir, bool allowLarge, bool eraseOs, bool skipVerify,
        IProgress<string> log, CancellationToken ct)
    {
        var (python, engine) = await PrepareAsync(log, ct);
        var scriptArgs = new StringBuilder();
        scriptArgs.Append("write ").Append(disk.Number).Append(" \"").Append(buildDir).Append("\" ").Append(darwin);
        if (!string.IsNullOrWhiteSpace(recoveryDir)) scriptArgs.Append(" --recovery-dir \"").Append(recoveryDir).Append('"');
        if (allowLarge) scriptArgs.Append(" --allow-large");
        if (eraseOs) scriptArgs.Append(" --erase-os");
        if (skipVerify) scriptArgs.Append(" --skip-verify");
        if (!string.IsNullOrWhiteSpace(disk.UniqueId)) scriptArgs.Append(" --stick-id \"").Append(disk.UniqueId).Append('"');
        scriptArgs.Append(" --stick-size ").Append(disk.Size);
        if (!string.IsNullOrWhiteSpace(disk.Name)) scriptArgs.Append(" --stick-name \"").Append(disk.Name).Append('"');

        // 磁盘信息写成临时文件回传给引擎：引擎就不必再跑一次 Get-Disk，
        // 省掉一次 PowerShell 冷启动（约 1~3 s）。写盘前的身份核对
        // （序列号 + 容量 + 型号 + 是不是系统盘）仍然在 PowerShell 里做。
        var diskFile = Path.Combine(Path.GetTempPath(), "stay-disk-" + Guid.NewGuid().ToString("N") + ".json");
        try
        {
            await File.WriteAllTextAsync(diskFile, JsonSerializer.Serialize(disk, Json), ct);
            scriptArgs.Append(" --disk-file \"").Append(diskFile).Append('"');
            var args = EngineRunner.WrapScript(Path.Combine(engine, "STAY_usbboot", "stick.py"), scriptArgs.ToString());
            return await RunAsync(python, args, engine, log, ct);
        }
        finally
        {
            try { File.Delete(diskFile); } catch { /* 临时文件删不掉也无所谓 */ }
        }
    }

    private static ProcessStartInfo NewPsi(string exe, string args, string workDir)
    {
        var psi = new ProcessStartInfo(exe, args)
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
            WorkingDirectory = workDir
        };
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUTF8"] = "1";
        return psi;
    }

    private static async Task<(int Code, string Output)> CaptureAsync(
        string exe, string args, string dir, CancellationToken ct)
    {
        using var p = new Process { StartInfo = NewPsi(exe, args, dir) };
        p.Start();
        var stdout = p.StandardOutput.ReadToEndAsync(ct);
        var stderr = p.StandardError.ReadToEndAsync(ct);
        await p.WaitForExitAsync(ct);
        return (p.ExitCode, (await stdout) + "\n" + (await stderr));
    }

    private static async Task<int> RunAsync(
        string exe, string args, string dir, IProgress<string> log, CancellationToken ct)
    {
        // 用锁保护输出缓存：OutputDataReceived / ErrorDataReceived 是线程池回调，
        // 进程退出时最后几行（尤其 STOP <失败原因>）常因异步flush竞态丢失，
        // 导致界面显示「制作失败 / 请查看下方日志」而日志区一片空白。
        var lines = new System.Collections.Generic.List<string>();
        var gate = new object();
        void Collect(string? s)
        {
            if (string.IsNullOrWhiteSpace(s)) return;
            lock (gate) { lines.Add(s.TrimEnd()); }
            log.Report(s);
        }
        using var p = new Process { StartInfo = NewPsi(exe, args, dir) };
        p.OutputDataReceived += (_, e) => Collect(e.Data);
        p.ErrorDataReceived += (_, e) => Collect(e.Data);
        p.Start();
        p.BeginOutputReadLine();
        p.BeginErrorReadLine();
        try { await p.WaitForExitAsync(ct); }
        catch (OperationCanceledException) { try { p.Kill(entireProcessTree: true); } catch { } throw; }
        // 等异步读取真正排空，避免最后几行还没进缓存。
        try { p.WaitForExit(2000); } catch { /* 已退出 */ }

        if (p.ExitCode != 0)
        {
            // 从缓存里挑出最能说明失败原因的一行，补发到日志（若之前已显示则跳过重复）。
            string[] keys = { "STOP ", "FAIL_CHECK ", "FAIL_FORMAT ", "Error:", "Exception:", "Traceback" };
            string? reason = null;
            lock (gate)
            {
                foreach (var key in keys)
                {
                    reason = lines.LastOrDefault(l => l.StartsWith(key, StringComparison.OrdinalIgnoreCase));
                    if (!string.IsNullOrWhiteSpace(reason)) break;
                }
                if (string.IsNullOrWhiteSpace(reason))
                    reason = lines.LastOrDefault(l => !l.StartsWith("PHASE ") && !l.StartsWith("PROGRESS "));
            }
            if (!string.IsNullOrWhiteSpace(reason))
                log.Report(LocalizationService.L("失败原因：") + reason);
        }
        return p.ExitCode;
    }
}
