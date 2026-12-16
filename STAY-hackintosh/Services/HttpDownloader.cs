using System.Net;
using System.Net.Http.Headers;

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
/// 带多镜像回退与断点续传的下载器。加速通道由 DownloadAccelerator 统一提供，
/// 这里只负责按候选顺序拉取、续传和校验。
/// </summary>
public sealed class HttpDownloader : IDisposable
{
    // 兼容既有调用：实际顺序见 DownloadAccelerator.Mirrors。
    public static readonly string[] DefaultMirrors = DownloadAccelerator.Mirrors;
    // null = 按 URL 形态自动选节点；只有显式指定时才覆盖。
    public static string[]? MirrorOverride { get; set; }

    private readonly HttpClient _http;

    public HttpDownloader()
    {
        var handler = new HttpClientHandler
        {
            AutomaticDecompression = DecompressionMethods.All,
            AllowAutoRedirect = true,
            MaxAutomaticRedirections = 10
        };

        _http = new HttpClient(handler) { Timeout = Timeout.InfiniteTimeSpan };
        _http.DefaultRequestHeaders.UserAgent.ParseAdd("STAY-hackintosh/1.0");
        _http.DefaultRequestHeaders.Accept.ParseAdd("*/*");
    }

    public static bool IsGitHub(string url) => DownloadAccelerator.IsGitHub(url);

    /// <summary>构造候选 URL 列表：加速前缀 + 直连兜底。</summary>
    public static List<string> BuildCandidates(string url) =>
        DownloadAccelerator.BuildCandidates(url, MirrorOverride);

    private static Task<List<string>> BuildCandidatesAsync(string url, CancellationToken ct) =>
        Task.FromResult(BuildCandidates(url));

    /// <summary>依次尝试候选源下载到本地，支持续传。返回实际生效的源。</summary>
    public async Task<string> DownloadAsync(
        string url,
        string destPath,
        IProgress<DownloadProgress>? progress = null,
        IProgress<string>? log = null,
        CancellationToken ct = default)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(destPath)!);

        var candidates = await BuildCandidatesAsync(url, ct).ConfigureAwait(false);
        Exception? last = null;

        for (var i = 0; i < candidates.Count; i++)
        {
            var candidate = candidates[i];
            ct.ThrowIfCancellationRequested();

            try
            {
                log?.Report(LocalizationService.Lf("下载源 [{0}/{1}]: {2}", i + 1, candidates.Count, Shorten(candidate)));
                // HttpClient 设的是无限超时（大文件需要），但镜像连上后可能停止返回数据。
                // 真正的判定应该看「多久没有字节进展」，不能给几百 MB 的驱动包固定 45 秒总时限。
                // DownloadFromAsync 内部按 20 秒空闲换源；这里只留 10 分钟硬上限兜底。
                using var sourceTimeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
                sourceTimeout.CancelAfter(TimeSpan.FromMinutes(10));
                await DownloadFromAsync(candidate, destPath, progress, sourceTimeout.Token).ConfigureAwait(false);
                return candidate;
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                throw;
            }
            catch (HttpRequestException ex) when (ex.StatusCode == HttpStatusCode.RequestedRangeNotSatisfiable && File.Exists(destPath))
            {
                // 上次留下的残缺文件比源文件还长时，所有镜像都会返回 416。
                // 删掉重下，而不是让每个源都重复失败且没有自愈路径。
                log?.Report(LocalizationService.L("  续传文件长度异常（416），删除后从头重下。"));
                try { File.Delete(destPath); } catch { /* 下一次 DownloadFromAsync 会报更明确的错 */ }
                try
                {
                    using var retryTimeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
                    retryTimeout.CancelAfter(TimeSpan.FromMinutes(10));
                    await DownloadFromAsync(candidate, destPath, progress, retryTimeout.Token).ConfigureAwait(false);
                    return candidate;
                }
                catch (Exception retryEx)
                {
                    last = retryEx;
                    log?.Report(LocalizationService.Lf("  重下失败：{0}", retryEx.Message));
                }
            }
            catch (Exception ex)
            {
                last = ex;
                log?.Report(LocalizationService.Lf("  该源失败：{0}", ex.Message));
            }
        }

        throw new IOException($"所有下载源均失败。最后错误：{last?.Message}", last);
    }

    private async Task DownloadFromAsync(
        string url,
        string destPath,
        IProgress<DownloadProgress>? progress,
        CancellationToken ct)
    {
        var existing = File.Exists(destPath) ? new FileInfo(destPath).Length : 0;

        // 空闲超时：只要 20 秒内还有字节进来就不打断大文件；卡住的节点则快速换源。
        using var idle = CancellationTokenSource.CreateLinkedTokenSource(ct);
        idle.CancelAfter(TimeSpan.FromSeconds(20));

        using var request = new HttpRequestMessage(HttpMethod.Get, url);
        if (existing > 0)
            request.Headers.Range = new RangeHeaderValue(existing, null);

        using var response = await _http
            .SendAsync(request, HttpCompletionOption.ResponseHeadersRead, idle.Token)
            .ConfigureAwait(false);
        idle.CancelAfter(TimeSpan.FromSeconds(20));

        // 有些镜像不支持 Range，会直接回 200，此时从头写
        var append = existing > 0 && response.StatusCode == HttpStatusCode.PartialContent;
        if (response.StatusCode != HttpStatusCode.OK && !append)
            response.EnsureSuccessStatusCode();

        // 加速节点会拿反爬挑战页冒充下载内容（raw.githubusercontent 上尤其明显，
        // 返回的是 gzip 压缩的 HTML）。下载目标一律是二进制文件，看到网页就换源。
        var mediaType = response.Content.Headers.ContentType?.MediaType ?? "";
        if (mediaType.Equals("text/html", StringComparison.OrdinalIgnoreCase))
            throw new IOException("节点返回了网页，不是下载文件。");

        var total = response.Content.Headers.ContentLength is { } len
            ? (append ? existing + len : len)
            : (long?)null;

        var alreadyReceived = append ? existing : 0;

        await using var source = await response.Content.ReadAsStreamAsync(ct).ConfigureAwait(false);
        await using var target = new FileStream(
            destPath,
            append ? FileMode.Append : FileMode.Create,
            FileAccess.Write,
            FileShare.None,
            81920,
            useAsync: true);

        var buffer = new byte[81920];
        long received = alreadyReceived;
        var sw = System.Diagnostics.Stopwatch.StartNew();
        var lastReport = 0L;

        while (true)
        {
            var read = await source.ReadAsync(buffer, idle.Token).ConfigureAwait(false);
            if (read == 0) break;
            idle.CancelAfter(TimeSpan.FromSeconds(20)); // 有进展就重新计时

            await target.WriteAsync(buffer.AsMemory(0, read), ct).ConfigureAwait(false);
            received += read;

            if (sw.ElapsedMilliseconds >= 250)
            {
                var bps = (received - lastReport) * 1000.0 / sw.ElapsedMilliseconds;
                lastReport = received;
                progress?.Report(new DownloadProgress(received, total, bps));
                sw.Restart();
            }
        }

        progress?.Report(new DownloadProgress(received, total ?? received, 0));

        if (total is > 0 && received < total)
            throw new IOException($"文件不完整：{received}/{total} 字节");
    }

    /// <summary>下载文本内容，失败自动换镜像。</summary>
    public async Task<string> GetStringAsync(string url, CancellationToken ct = default)
    {
        Exception? last = null;
        foreach (var candidate in await BuildCandidatesAsync(url, ct).ConfigureAwait(false))
        {
            try
            {
                return await _http.GetStringAsync(candidate, ct).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested) { throw; }
            catch (Exception ex) { last = ex; }
        }
        throw new IOException($"所有源均失败：{last?.Message}", last);
    }

    private static string Shorten(string url) => url.Length <= 90 ? url : url[..87] + "...";

    public void Dispose() => _http.Dispose();
}
