using System.Collections.Concurrent;
using System.Net;
using StayHackintosh.Models;

namespace StayHackintosh.Services;

/// <summary>
/// 主题商店的缩略图缓存。
///
/// 三件事决定了它必须单独写，不能直接用 HttpDownloader：
///   1. 部分镜像节点对 raw.githubusercontent.com 返回的是 gzip 压缩的反爬网页，
///      不是图片。必须按图片文件头校验，否则会把网页存成 .png。
///   2. 122 张缩略图要并发下，串行一次要几分钟；这里限流并发并写磁盘缓存，
///      第二次打开直接读本地文件。
///   3. jsDelivr 对 GitHub 仓库的静态图片又快又稳，放在第一位，
///      加速节点只作为最后兜底。
/// </summary>
public static class ThemePreviewCache
{
    private const int MaxParallel = 8;

    private static readonly HttpClient Http = CreateClient();

    /// <summary>
    /// 同一张图只下载一次；这里按预览地址去重。
    ///
    /// 关键点：下载本身 **不受调用方取消令牌影响**。
    /// 界面切筛选时会重新排一批任务，如果这里跟着取消，
    /// 表里留下的就是一批已取消的任务，第二次拿到的永远是 null。
    /// 所以下载一旦开始就让它跑完（结果本来就要落盘缓存），
    /// 只有失败的条目会被摘掉，下次还能重试。
    /// </summary>
    private static readonly ConcurrentDictionary<string, Lazy<Task<string?>>> Inflight =
        new(StringComparer.OrdinalIgnoreCase);

    private static readonly SemaphoreSlim Gate = new(MaxParallel);

    private static HttpClient CreateClient()
    {
        var handler = new HttpClientHandler
        {
            AutomaticDecompression = DecompressionMethods.All,
            AllowAutoRedirect = true,
            MaxAutomaticRedirections = 10
        };
        var client = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(20) };
        client.DefaultRequestHeaders.UserAgent.ParseAdd("STAY-hackintosh/1.0");
        client.DefaultRequestHeaders.Accept.ParseAdd("image/*,*/*");
        return client;
    }

    /// <summary>缓存目录：%LOCALAPPDATA%\STAY-hackintosh\ThemePreviews。</summary>
    public static string CacheDir => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "STAY-hackintosh", "ThemePreviews");

    public static string CachePath(ThemeRepoItem item)
    {
        var name = ThemeRepositoryService.SafeFileName(item.Name);
        var ext = Path.GetExtension(new Uri(item.Preview).LocalPath);
        if (string.IsNullOrWhiteSpace(ext) || ext.Length > 5) ext = ".png";
        return Path.Combine(CacheDir, name + ext);
    }

    /// <summary>
    /// 取本地缩略图路径：命中缓存立刻返回，否则并发下载。
    /// 同一个地址并发调用只会真正下载一次。
    /// </summary>
    public static Task<string?> EnsureAsync(ThemeRepoItem item)
    {
        if (string.IsNullOrWhiteSpace(item.Preview)) return Task.FromResult<string?>(null);

        var cached = CachePath(item);
        if (CachedImageUsable(cached)) return Task.FromResult<string?>(cached);
        // 旧版本可能把 gitwarp 返回的网页存成了 .png；删掉重下，否则缩略图一直是空白。
        try { if (File.Exists(cached)) File.Delete(cached); } catch { }

        var url = item.Preview;
        // Inflight 必须按缓存路径去重：同一个 Preview 给两个不同 Name 的主题时，
        // 按 URL 去重只会把结果写到第一个主题的缓存文件，第二个永远命中不了。
        var lazy = Inflight.GetOrAdd(cached, _ => new Lazy<Task<string?>>(
            () => Task.Run(() => DownloadCoreAsync(url, cached)),
            LazyThreadSafetyMode.ExecutionAndPublication));

        var task = lazy.Value;
        _ = task.ContinueWith(t =>
        {
            // 失败的任务不留在表里，下次还能重试；成功的下次直接走本地缓存。
            if (t.Status != TaskStatus.RanToCompletion || t.Result == null)
                Inflight.TryRemove(new KeyValuePair<string, Lazy<Task<string?>>>(cached, lazy));
        }, TaskScheduler.Default);

        return task;
    }

    /// <summary>
    /// 后台批量补齐缩略图。每张图一下载完就通过回调通知界面，
    /// 谁先下完谁先出图（不等列表顺序）。
    /// </summary>
    public static async Task PrefetchAsync(
        IEnumerable<ThemeRepoItem> items,
        Action<ThemeRepoItem, string?> onReady)
    {
        var list = items.ToList();
        if (list.Count == 0) return;

        var pending = new List<(ThemeRepoItem Item, Task<string?> Task)>(list.Count);
        foreach (var item in list)
            pending.Add((item, EnsureAsync(item)));

        while (pending.Count > 0)
        {
            var finished = await Task.WhenAny(pending.Select(p => p.Task)).ConfigureAwait(true);
            var index = pending.FindIndex(p => ReferenceEquals(p.Task, finished));
            var entry = pending[index];
            pending.RemoveAt(index);

            string? path = null;
            try { path = await finished.ConfigureAwait(true); }
            catch { /* 单张失败不影响其它 */ }
            if (path != null) onReady(entry.Item, path);
        }
    }

    /// <summary>下载主体：限流 → 逐个候选源尝试 → 落盘。</summary>
    private static async Task<string?> DownloadCoreAsync(string url, string dest)
    {
        try
        {
            await Gate.WaitAsync().ConfigureAwait(false);
            try { return await DownloadAsync(url, dest).ConfigureAwait(false); }
            finally { Gate.Release(); }
        }
        catch (Exception ex)
        {
            Diagnostics.Write(LocalizationService.Lf("预览下载异常 {0}：{1} {2}", url, ex.GetType().Name, ex.Message));
            return null;
        }
    }

    /// <summary>候选源：jsDelivr → 按实测速度排序的加速节点 → 直连兜底。</summary>
    public static List<string> BuildCandidates(string url)
    {
        var list = new List<string>();

        var jsdelivr = ToJsDelivr(url);
        if (jsdelivr != null) list.Add(jsdelivr);

        foreach (var prefix in HttpDownloader.DefaultMirrors)
        {
            var candidate = prefix.TrimEnd('/') + "/" + url;
            if (!list.Contains(candidate, StringComparer.OrdinalIgnoreCase)) list.Add(candidate);
        }

        if (!list.Contains(url, StringComparer.OrdinalIgnoreCase)) list.Add(url);
        return list;
    }

    /// <summary>raw.githubusercontent.com 的地址换算成 jsDelivr 的等价地址。</summary>
    private static string? ToJsDelivr(string url)
    {
        const string raw = "https://raw.githubusercontent.com/";
        if (!url.StartsWith(raw, StringComparison.OrdinalIgnoreCase)) return null;
        var parts = url[raw.Length..].Split('/', 3);
        if (parts.Length < 3) return null;
        var (owner, repo, path) = (parts[0], parts[1], parts[2]);
        var slash = path.IndexOf('/');
        if (slash <= 0) return null;
        var reference = path[..slash];
        var file = path[(slash + 1)..];
        return $"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{reference}/{file}";
    }

    private static async Task<string?> DownloadAsync(string url, string dest)
    {
        Directory.CreateDirectory(CacheDir);
        Exception? last = null;
        foreach (var candidate in BuildCandidates(url))
        {
            try
            {
                using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(12));

                using var response = await Http
                    .GetAsync(candidate, HttpCompletionOption.ResponseHeadersRead, timeout.Token)
                    .ConfigureAwait(false);
                if (!response.IsSuccessStatusCode)
                {
                    last = new IOException("HTTP " + (int)response.StatusCode);
                    continue;
                }

                // 反爬网页冒充图片：先看类型，再看文件头。
                var media = response.Content.Headers.ContentType?.MediaType ?? "";
                if (media.Contains("text/html", StringComparison.OrdinalIgnoreCase))
                {
                    last = new IOException("返回网页");
                    continue;
                }

                var bytes = await response.Content.ReadAsByteArrayAsync(timeout.Token).ConfigureAwait(false);
                if (!LooksLikeImage(bytes))
                {
                    last = new IOException("不是图片 (" + bytes.Length + " 字节)");
                    continue;
                }

                await File.WriteAllBytesAsync(dest, bytes).ConfigureAwait(false);
                return dest;
            }
            catch (OperationCanceledException)
            {
                last = new IOException("超时");
                // 超时换下一个源
            }
            catch (Exception ex) { last = ex; /* 换下一个源 */ }
        }
        Diagnostics.Write($"预览下载失败 {url}：{last?.Message}");
        return null;
    }

    /// <summary>缩略图失败日志，写到 %LOCALAPPDATA%\STAY-hackintosh\preview-errors.log。</summary>
    internal static class Diagnostics
    {
        public static void Write(string message)
        {
            try
            {
                var dir = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "STAY-hackintosh");
                Directory.CreateDirectory(dir);
                File.AppendAllText(Path.Combine(dir, "preview-errors.log"),
                    DateTime.Now.ToString("HH:mm:ss") + " " + message + Environment.NewLine);
            }
            catch { }
        }
    }

    /// <summary>本地缓存是否仍是有效图片：只看前 12 字节，不为每张图读整个文件。</summary>
    private static bool CachedImageUsable(string path)
    {
        try
        {
            if (!File.Exists(path) || new FileInfo(path).Length <= 512) return false;
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            var header = new byte[12];
            var read = fs.Read(header, 0, header.Length);
            return read == header.Length && LooksLikeImage(header);
        }
        catch { return false; }
    }

    /// <summary>按文件头判断是不是真图片（PNG / JPEG / GIF / BMP / WEBP）。</summary>
    public static bool LooksLikeImage(byte[] data)
    {
        if (data.Length < 12) return false;
        return data[0] == 0x89 && data[1] == 0x50 && data[2] == 0x4E && data[3] == 0x47   // PNG
            || data[0] == 0xFF && data[1] == 0xD8                                          // JPEG
            || data[0] == 0x47 && data[1] == 0x49 && data[2] == 0x46                           // GIF
            || data[0] == 0x42 && data[1] == 0x4D                                           // BMP
            || data[0] == 0x52 && data[1] == 0x49 && data[2] == 0x46 && data[3] == 0x46;     // RIFF/WEBP
    }
}
