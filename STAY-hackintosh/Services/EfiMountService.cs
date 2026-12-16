using System.Diagnostics;
using System.Text.Json;
using Microsoft.UI.Xaml;

namespace StayHackintosh.Services;

/// <summary>
/// EFI 系统分区（ESP）枚举 / 挂载 / 打开。
/// 列出本机所有磁盘的所有分区（GPT 与 MBR、含 U 盘），把疑似 EFI 的排前面，
/// 给无盘符的分区临时分配盘符挂载，然后可直接打开目录或 config.plist。
/// 程序以管理员权限运行，所有磁盘操作走 PowerShell cmdlet，返回 JSON。
/// </summary>
public static class EfiMountService
{
    public sealed class PartitionInfo
    {
        public int Disk { get; set; }
        public int Partition { get; set; }
        public string Type { get; set; } = "";
        public string DriveLetter { get; set; } = "";
        public long SizeMB { get; set; }
        public string Guid { get; set; } = "";
        public string DiskModel { get; set; } = "";
        public string FileSystem { get; set; } = "";
        public string Style { get; set; } = "";
        // 真 ESP（System 类型）或小体积 FAT32 分区（U 盘上的 EFI 常见这种）。
        public bool IsEsp => string.Equals(Type, "System", StringComparison.OrdinalIgnoreCase)
            || (string.Equals(FileSystem, "FAT32", StringComparison.OrdinalIgnoreCase) && SizeMB <= 2048);
        public string DriveDisplay => string.IsNullOrWhiteSpace(DriveLetter) ? "未挂载" : DriveLetter + @":\";
        // ComboBox / ToString 显示用的可读文本，避免显示成类名。
        public string DisplayText =>
            $"磁盘 {Disk} 分区 {Partition} · {(IsEsp ? "EFI 分区 · " : "")}{SizeMB} MB · {DriveDisplay} · {DiskModel}";
        public override string ToString() => DisplayText;
    }

    public sealed class OpResult
    {
        public bool Ok { get; set; }
        public string Message { get; set; } = "";
        public string DriveLetter { get; set; } = "";
    }

    /// <summary>枚举所有磁盘的所有分区（GPT 与 MBR、含 U 盘），标记出疑似 EFI 的分区。</summary>
    public static Task<List<PartitionInfo>> ListPartitionsAsync() => Task.Run(() =>
    {
        const string ps = @"
$ErrorActionPreference='Stop'
$diskModel = @{}
$diskStyle = @{}
Get-Disk | ForEach-Object { $diskModel[$_.Number] = [string]$_.FriendlyName; $diskStyle[$_.Number] = [string]$_.PartitionStyle }
$fsByLetter = @{}
try { Get-CimInstance Win32_LogicalDisk | ForEach-Object { $fsByLetter[[string]$_.DeviceID] = [string]$_.FileSystem } } catch {}
$rows = @()
Get-Disk | ForEach-Object {
  $dn = $_.Number
  Get-Partition -DiskNumber $dn -ErrorAction SilentlyContinue | ForEach-Object {
    $letter = [string]$_.DriveLetter
    # 无盘符分区返回的是 NUL 字符，不是空串；统一规整为 ''。
    $letter = ($letter -replace '[^\x20-\x7E]','')
    $fs = if ($letter -and $fsByLetter.ContainsKey($letter + ':')) { $fsByLetter[$letter + ':'] } elseif ([string]$_.Type -eq 'System') { 'FAT32' } else { '' }
    $rows += [pscustomobject]@{
      disk=$dn; partition=$_.PartitionNumber; type=[string]$_.Type;
      letter=$letter; sizeMB=[math]::Round($_.Size/1MB);
      guid=([string]$_.Guid); fs=$fs; model=([string]$diskModel[$dn]); style=([string]$diskStyle[$dn])
    }
  }
}
$rows | ConvertTo-Json -Compress -Depth 3
";
        var json = RunPowerShell(ps);
        var list = new List<PartitionInfo>();
        if (string.IsNullOrWhiteSpace(json)) return list;
        using var doc = JsonDocument.Parse(json);
        var arr = doc.RootElement;
        // 单行 JSON 对象（只有一个分区）不是数组，包一层。
        if (arr.ValueKind == JsonValueKind.Object)
        {
            var one = ParsePartition(arr);
            if (one != null) list.Add(one);
            return list;
        }
        if (arr.ValueKind == JsonValueKind.Array)
            foreach (var el in arr.EnumerateArray())
            {
                var p = ParsePartition(el);
                if (p != null) list.Add(p);
            }
        return list;
    });

    private static PartitionInfo? ParsePartition(JsonElement el)
    {
        int GetInt(string name) => el.TryGetProperty(name, out var v) && v.TryGetInt32(out var i) ? i : 0;
        string GetStr(string name)
        {
            if (!el.TryGetProperty(name, out var v) || v.ValueKind != JsonValueKind.String) return "";
            var s = v.GetString() ?? "";
            // 无盘符分区从 PowerShell 返回 NUL(\u0000)，这里再清一遍控制字符。
            return new string(s.Where(c => !char.IsControl(c)).ToArray());
        }
        return new PartitionInfo
        {
            Disk = GetInt("disk"),
            Partition = GetInt("partition"),
            Type = GetStr("type"),
            DriveLetter = GetStr("letter"),
            SizeMB = GetInt("sizeMB"),
            Guid = GetStr("guid"),
            DiskModel = GetStr("model"),
            FileSystem = GetStr("fs"),
            Style = GetStr("style"),
        };
    }

    /// <summary>给指定分区分配一个空闲盘符并挂载；已有盘符则直接返回。</summary>
    public static Task<OpResult> MountAsync(PartitionInfo p, string preferredLetter = "S") => Task.Run(() =>
    {
        try
        {
            if (!string.IsNullOrWhiteSpace(p.DriveLetter))
                return new OpResult { Ok = true, DriveLetter = p.DriveLetter, Message = "该分区已挂载：" + p.DriveLetter + @":\" };

            var letter = FindFreeLetter(preferredLetter);
            // 只做 Set-Partition：不再依赖 Get-Volume 的 JSON（卷_SERVICE 偶尔拿不到，
            // 明明挂载成功却误报失败）。盘符是否真的可用，由下面的轮询 Directory.Exists 判断。
            // 注意：PowerShell 脚本里的 @{...} 是哈希字面量，含花括号。绝不能用 string.Format
            // 拼这个模板——@{ 会被当成格式项解析并抛 "Input string was not in a correct format"。
            // 改用占位符逐段替换，彻底避开花括号冲突。
            var script = @"
$ErrorActionPreference='Stop'
$p = Get-Partition -DiskNumber __DISK__ -PartitionNumber __PART__
$p | Set-Partition -NewDriveLetter '__LETTER__' -ErrorAction Stop
ConvertTo-Json -Compress @{ ok=$true; letter='__LETTER__' }
"
                .Replace("__DISK__", p.Disk.ToString(System.Globalization.CultureInfo.InvariantCulture))
                .Replace("__PART__", p.Partition.ToString(System.Globalization.CultureInfo.InvariantCulture))
                .Replace("__LETTER__", letter);
            var json = RunPowerShell(script);
            if (string.IsNullOrWhiteSpace(json))
                return new OpResult { Ok = false, Message = "挂载命令没有返回结果。请确认以管理员身份运行本程序。" };
            using var doc = JsonDocument.Parse(json);
            var ok = doc.RootElement.TryGetProperty("ok", out var o) && o.GetBoolean();
            if (!ok)
                return new OpResult { Ok = false, Message = "挂载失败：PowerShell 未确认盘符分配。" };

            // Set-Partition 返回后，卷可能要几百毫秒才出现在文件系统里；轮询等待。
            var root = letter + @":\";
            for (var i = 0; i < 40 && !Directory.Exists(root); i++)
                System.Threading.Thread.Sleep(250);
            if (!Directory.Exists(root))
                return new OpResult { Ok = false, Message = "盘符 " + letter + @": 已分配但暂时无法访问，请稍后重试或换个盘符。" };

            return new OpResult { Ok = true, DriveLetter = letter,
                Message = $"已挂载到 {root}（{p.SizeMB} MB）" };
        }
        catch (Exception ex)
        {
            var msg = ex.Message;
            var hint = msg.IndexOf("denied", StringComparison.OrdinalIgnoreCase) >= 0 || msg.Contains("权限")
                ? "（需要以管理员身份运行本程序）" : "";
            return new OpResult { Ok = false, Message = "挂载失败：" + msg + hint };
        }
    });

    /// <summary>移除分区盘符（取消挂载）。</summary>
    public static Task<OpResult> UnmountAsync(PartitionInfo p) => Task.Run(() =>
    {
        try
        {
            if (string.IsNullOrWhiteSpace(p.DriveLetter))
                return new OpResult { Ok = true, Message = "该分区未挂载。" };
            // 同 MountAsync：用占位符替换，避开 @{ } 与 string.Format 的花括号冲突。
            var script = @"
$ErrorActionPreference='Stop'
Remove-PartitionAccessPath -DiskNumber __DISK__ -PartitionNumber __PART__ -AccessPath '__LETTER__:\' -ErrorAction Stop
ConvertTo-Json -Compress @{ ok=$true }
"
                .Replace("__DISK__", p.Disk.ToString(System.Globalization.CultureInfo.InvariantCulture))
                .Replace("__PART__", p.Partition.ToString(System.Globalization.CultureInfo.InvariantCulture))
                .Replace("__LETTER__", p.DriveLetter.TrimEnd(':', '\\'));
            var json = RunPowerShell(script);
            return new OpResult { Ok = true, Message = $"已取消 {p.DriveLetter}: 的挂载。" };
        }
        catch (Exception ex)
        {
            return new OpResult { Ok = false, Message = "取消挂载失败：" + ex.Message };
        }
    });

    /// <summary>在已挂载的盘符下定位 EFI/OC/config.plist，返回 EFI 根目录。</summary>
    public static string? FindEfiRoot(string driveLetter)
    {
        if (string.IsNullOrWhiteSpace(driveLetter)) return null;
        var root = driveLetter.TrimEnd(':', '\\') + @":\";
        foreach (var cand in new[]
        {
            root,
            Path.Combine(root, "EFI"),
            Path.Combine(root, "EFI", "OC"),
        })
        {
            try
            {
                if (File.Exists(Path.Combine(cand, "EFI", "OC", "config.plist")) ||
                    File.Exists(Path.Combine(cand, "config.plist")))
                    return cand;
            }
            catch { }
        }
        return null;
    }

    /// <summary>用资源管理器打开目录。非打包应用（单文件 exe）不能用 LaunchFolderPathAsync，
    /// 必须走 explorer.exe，否则静默失败，看起来像"挂载了却打不开"。</summary>
    public static Task OpenFolderAsync(string path) => Task.Run(() =>
    {
        try
        {
            // 去掉结尾反斜杠再交给 explorer：S:\ 以 \ 结尾时，拼进 Arguments 的 \" 会被
            // Windows 命令行解析成转义引号，explorer 收到畸形路径而打不开。
            // 去掉 \ 变成 S: 同样能打开根目录；再用 ArgumentList 逐参数传，避免所有转义坑。
            var clean = path.TrimEnd('\\', '/');
            if (string.IsNullOrWhiteSpace(clean)) clean = path;
            var psi = new ProcessStartInfo("explorer.exe") { UseShellExecute = true };
            psi.ArgumentList.Add(clean);
            Process.Start(psi);
        }
        catch { }
    });

    /// <summary>用系统默认程序打开文件（非打包应用用 UseShellExecute）。</summary>
    public static Task OpenFileAsync(string path) => Task.Run(() =>
    {
        try
        {
            if (!File.Exists(path)) return;
            Process.Start(new ProcessStartInfo(path) { UseShellExecute = true });
        }
        catch { }
    });

    private static string FindFreeLetter(string preferred)
    {
        var used = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        try { foreach (var d in DriveInfo.GetDrives()) used.Add(d.Name.TrimEnd('\\')); } catch { }
        // 优先用用户习惯的 S:，再退到 T-Z，最后从 D 往上找。
        var order = new List<string>();
        if (!string.IsNullOrWhiteSpace(preferred)) order.Add(preferred.ToUpperInvariant());
        foreach (var c in "TUVWXYZ") order.Add(c.ToString());
        foreach (var c in "DEFGHIJKLMNOPQR") order.Add(c.ToString());
        foreach (var c in order)
            if (!used.Contains(c)) return c;
        return "S"; // 实在没有空闲盘符，交给 Set-Partition 报错提示用户。
    }

    private static string RunPowerShell(string script)
    {
        // PS 脚本里含中文注释与 $ 变量，用 -EncodedCommand 避免引号/转义问题。
        var psi = new ProcessStartInfo
        {
            FileName = "powershell.exe",
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        psi.ArgumentList.Add("-NoProfile");
        psi.ArgumentList.Add("-NonInteractive");
        psi.ArgumentList.Add("-ExecutionPolicy");
        psi.ArgumentList.Add("Bypass");
        psi.ArgumentList.Add("-EncodedCommand");
        psi.ArgumentList.Add(Convert.ToBase64String(System.Text.Encoding.Unicode.GetBytes(script)));
        using var proc = Process.Start(psi)
            ?? throw new InvalidOperationException("无法启动 PowerShell。");
        var stdout = proc.StandardOutput.ReadToEnd();
        var stderr = proc.StandardError.ReadToEnd();
        proc.WaitForExit(30000);
        if (proc.ExitCode != 0 && string.IsNullOrWhiteSpace(stdout))
            throw new InvalidOperationException(string.IsNullOrWhiteSpace(stderr) ? "PowerShell 执行失败。" : stderr.Trim());
        var trimmed = stdout.Trim();
        if (string.IsNullOrWhiteSpace(trimmed)) return "";
        var nl = trimmed.IndexOf('\n');
        var line = (nl >= 0 ? trimmed.Substring(0, nl) : trimmed).Trim();
        return line.StartsWith("{") || line.StartsWith("[") ? line : "";
    }
}
