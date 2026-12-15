namespace StayHackintosh.Services;

/// <summary>
/// 工具侧下载加速外挂：只负责把引擎/界面给出的原始 GitHub URL 变成候选地址。
/// gh-proxy.com 为首选主代理（实测 raw 文件约 1s 返回），其余节点兜底，直连最后。
/// </summary>
public static class DownloadAccelerator
{
    public static readonly string[] Mirrors =
    {
        "https://gh-proxy.com",           // 主代理：实测 raw 文件约 1s 返回
        "https://ghfast.top",             // 兜底，可用但单连接慢
        "https://ghproxy.net",            // 时好时坏
        "https://github.akams.cn",        // 部分资源可用
        "https://gh.llkk.cc",             // 当前常超时，保底
        "https://hub.fastgit.xyz",        // 已多次停服，保底
        "https://raw.fastgit.xyz"
    };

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

        foreach (var prefix in mirrors ?? Mirrors)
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
