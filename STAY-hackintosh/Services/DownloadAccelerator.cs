namespace StayHackintosh.Services;

/// <summary>
/// 工具侧下载加速外挂：只负责把引擎/界面给出的原始 GitHub URL 变成候选地址。
/// gh-proxy.com 为首选主代理（实测 raw 文件约 1s 返回），其余节点兜底，直连最后。
/// </summary>
public static class DownloadAccelerator
{
    // 2026-12-16 实测：同一镜像对 raw 文件和 GitHub 页面的支持并不相同。
    // 节点按 URL 形态分组，与 engine/STAY_net/net_accel.py 保持一致。
    private static readonly string[] PrimaryMirrors =
    {
        "https://gh-proxy.com",
        "https://v4.gh-proxy.org"
    };

    private static readonly string[] DownloadMirrors =
    {
        "https://gh-proxy.com",
        "https://v4.gh-proxy.org",
        "https://xsadwsd.kdns.fr",
        "https://ghproxy.net"
    };

    private static readonly string[] RawMirrors =
    {
        "https://gh-proxy.com",
        "https://v4.gh-proxy.org",
        "https://xsadwsd.kdns.fr",
        "https://ghproxy.net",
        "https://fastgit.cc"
    };

    public static readonly string[] Mirrors = RawMirrors;

    /// <summary>按 URL 形态选节点，避免用 raw 专用镜像去请求 Release 页面。</summary>
    public static string[] MirrorsFor(string url)
    {
        if (url.StartsWith("https://raw.githubusercontent.com/", StringComparison.OrdinalIgnoreCase))
            return RawMirrors;
        if (Uri.TryCreate(url, UriKind.Absolute, out var uri))
        {
            var lower = url.ToLowerInvariant();
            if (uri.Host.Equals("objects.githubusercontent.com", StringComparison.OrdinalIgnoreCase)
                || lower.Contains("/releases/download/"))
                return DownloadMirrors;
        }
        return PrimaryMirrors;
    }

    /// <summary>只对 GitHub / GitHubusercontent 原始地址加速，避免把已经是镜像的地址再拼一层。</summary>
    public static bool IsGitHub(string url)
    {
        if (!Uri.TryCreate(url, UriKind.Absolute, out var uri)) return false;
        var host = uri.Host.ToLowerInvariant();
        return host is "github.com" or "www.github.com" or "raw.githubusercontent.com"
            or "objects.githubusercontent.com" or "githubusercontent.com" or "githubassets.com";
    }

    /// <summary>按速度顺序返回镜像候选，原始地址始终放最后兜底。</summary>
    public static List<string> BuildCandidates(string url, IEnumerable<string>? mirrors = null)
    {
        var result = new List<string>();
        if (!IsGitHub(url))
        {
            result.Add(url);
            return result;
        }

        foreach (var prefix in mirrors ?? MirrorsFor(url))
        {
            var candidate = prefix.TrimEnd('/') + "/" + url;
            if (!result.Contains(candidate, StringComparer.OrdinalIgnoreCase))
                result.Add(candidate);
        }
        if (!result.Contains(url, StringComparer.OrdinalIgnoreCase))
            result.Add(url);
        return result;
    }
}
