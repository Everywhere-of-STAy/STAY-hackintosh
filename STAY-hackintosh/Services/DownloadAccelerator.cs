namespace StayHackintosh.Services;

/// <summary>
/// 工具侧下载加速外挂：只负责把引擎/界面给出的原始 GitHub URL 变成候选地址。
/// gh-proxy.com 为首选主代理（实测 raw 文件约 1s 返回），其余节点兜底，直连最后。
/// </summary>
public static class DownloadAccelerator
{
    // 排序依据：2026-12-12 国内网络对 raw / 源码包 / Release 附件 / git clone 四项实测。
    // 前 6 个四项全过，gh-proxy.com 首选；后面是历史节点，失效的留末尾兜底，
    // 靠下载时的实测探测（_bad_nodes / HTTP 失败）在运行时剔除。
    // 与 engine/net/net_accel.py、engine/boot/stayboot/transport.py 保持同一组节点。
    public static readonly string[] Mirrors =
    {
        "https://gh-proxy.com",           // 首选：实测四项全过
        "https://v4.gh-proxy.org",        // gh-proxy 官方 Cloudflare v4 优选
        "https://xsadwsd.kdns.fr",        // 12-12 四项全过，Release 较快
        "https://github.ednovas.xyz",     // 12-12 四项全过（延迟偏高）
        "https://tvv.tw",                 // 12-12 四项全过
        "https://ghproxy.imciel.com",     // 12-12 四项全过
        "https://fastgit.cc",             // 12-12 四项全过
        "https://ghproxy.net",            // 时好时坏，兜底
        "https://github.akams.cn",        // 聚合页，部分资源可用
        "https://ghfast.top",             // 2026-11 起 403/失败，降级兜底
        "https://gh.llkk.cc",             // 2026-11 起 522/超时，降级兜底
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
