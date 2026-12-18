using System.Diagnostics;

namespace StayHackintosh.Services;

public sealed record DownloadProgress(long Received, long? Total, double BytesPerSecond)
{
    public double Percent => Total is > 0 and var t ? Math.Clamp(Received * 100.0 / t, 0, 100) : 0;

    public string SpeedText => BytesPerSecond switch
    {
        > 1024 * 1024 => $"{BytesPerSecond / 1024 / 1024:0.0} MB/s",
        > 1024 => $"{BytesPerSecond / 1024:0} KB/s",
        _ => $"{BytesPerSecond:0} B/s"
    };

    public string SizeText => Total is > 0
        ? $"{Received / 1024d / 1024d:0.0} / {Total.Value / 1024d / 1024d:0.0} MB"
        : $"{Received / 1024d / 1024d:0.0} MB";
}

/// <summary>
/// 界面侧下载入口：所有候选地址、回退、续传、分片、校验都由
/// STAY_net/net_accel.py 统一网络引擎完成。这里只做参数传递和进度转换，
/// 不再自带 HttpClient、镜像表或第二套下载逻辑。
/// </summary>
public sealed class HttpDownloader : IDisposable
{
    public static bool IsGitHub(string url) =>
        Uri.TryCreate(url, UriKind.Absolute, out var uri) &&
        (uri.Host.Equals("github.com", StringComparison.OrdinalIgnoreCase) ||
         uri.Host.EndsWith("githubusercontent.com", StringComparison.OrdinalIgnoreCase) ||
         uri.Host.Equals("githubassets.com", StringComparison.OrdinalIgnoreCase));

    /// <summary>候选地址完全由统一网络引擎决定（含 CDN、快节点、坏节点过滤）。</summary>
    public static List<string> BuildCandidates(string url)
    {
        try
        {
            var (code, output) = EngineRunner.RunNetEngineAsync(
                $"candidates {Q(url)} --download").GetAwaiter().GetResult();
            if (code == 0)
            {
                var line = output.Split('\n', StringSplitOptions.RemoveEmptyEntries)
                    .Select(x => x.Trim()).LastOrDefault(x => x.StartsWith('['));
                if (line != null)
                {
                    var list = System.Text.Json.JsonSerializer.Deserialize<List<string>>(line);
                    if (list is { Count: > 0 }) return list;
                }
            }
        }
        catch { /* 引擎不可用时退回原始地址，不让界面卡死 */ }
        return new List<string> { url };
    }

    public async Task<string> DownloadAsync(
        string url,
        string destPath,
        IProgress<DownloadProgress>? progress = null,
        IProgress<string>? log = null,
        CancellationToken ct = default)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(destPath))!);
        var args = $"download {Q(url)} {Q(destPath)}";
        var sw = Stopwatch.StartNew();
        long lastReceived = 0;
        var (code, output) = await EngineRunner.RunNetEngineAsync(args, log, ct).ConfigureAwait(false);

        if (progress != null)
        {
            foreach (var line in output.Split('\n', StringSplitOptions.RemoveEmptyEntries))
            {
                var text = line.Trim();
                if (!text.StartsWith("PROGRESS|", StringComparison.Ordinal)) continue;
                var parts = text.Split('|');
                if (parts.Length < 3 || !long.TryParse(parts[1], out var received)) continue;
                if (!long.TryParse(parts[2], out var total)) total = 0;
                var seconds = Math.Max(0.1, sw.Elapsed.TotalSeconds);
                var speed = Math.Max(0, (received - lastReceived) / seconds);
                lastReceived = received;
                progress.Report(new DownloadProgress(received, total > 0 ? total : null, speed));
                sw.Restart();
            }
        }

        if (code != 0)
            throw new IOException($"下载失败（统一网络引擎退出码 {code}）。{Tail(output)}");
        return url;
    }

    public async Task<string> GetStringAsync(string url, CancellationToken ct = default)
    {
        var temp = Path.Combine(Path.GetTempPath(), "stay-net-" + Guid.NewGuid().ToString("N") + ".bin");
        try
        {
            var (code, output) = await EngineRunner.RunNetEngineAsync(
                $"text {Q(url)} --out {Q(temp)}", null, ct).ConfigureAwait(false);
            if (code != 0 || !File.Exists(temp))
                throw new IOException($"读取失败（统一网络引擎退出码 {code}）。{Tail(output)}");
            return await File.ReadAllTextAsync(temp, ct).ConfigureAwait(false);
        }
        finally
        {
            try { File.Delete(temp); } catch { /* 临时文件清理失败不影响结果 */ }
        }
    }

    private static string Q(string value) => "\"" + value.Replace("\"", "") + "\"";

    private static string Tail(string output)
    {
        var lines = output.Split('\n', StringSplitOptions.RemoveEmptyEntries);
        return string.Join(" | ", lines.TakeLast(3));
    }

    public void Dispose() { }
}
