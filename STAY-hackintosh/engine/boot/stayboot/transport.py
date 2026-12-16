"""工具侧下载加速外挂：TLS 策略 + GitHub 下载通道改写。

引擎只提交原始 URL（github.com / raw.githubusercontent.com），本模块在进程入口把 urllib
与 OpCore-Simplify 的 ResourceFetcher 都挂上钩子：按实测速度依次尝试镜像，最后才直连。
镜像节点按 2026-12-05 在本机用 2 MB Range 请求实测排序；失效节点留在后面兜底。
"""
import ssl
import sys
import urllib.request
from urllib.parse import urlsplit

_CTX = None
_INSTALLED = False
_ORIGINAL_URLopen = urllib.request.urlopen

# 默认通道：按 2026-12-12 国内网络四项实测排序。
# 前 6 个四项全过（gh-proxy.com 首选，v4 为其官方 Cloudflare 优选），失效节点降末尾兜底。
MIRRORS = (
    ("gh-proxy", "https://gh-proxy.com/"),
    ("gh-proxy-v4", "https://v4.gh-proxy.org/"),
    ("kdns", "https://xsadwsd.kdns.fr/"),
    ("ednovas", "https://github.ednovas.xyz/"),
    ("tvv", "https://tvv.tw/"),
    ("imciel", "https://ghproxy.imciel.com/"),
    ("fastgit.cc", "https://fastgit.cc/"),
    ("ghproxy.net", "https://ghproxy.net/"),
    ("akams", "https://github.akams.cn/"),
    ("ghfast", "https://ghfast.top/"),
    ("llkk", "https://gh.llkk.cc/"),
    ("fastgit", "https://hub.fastgit.xyz/"),
    ("raw-fastgit", "https://raw.fastgit.xyz/"),
)


def context():
    """同时信任 Windows 证书库与 certifi，避免杀软 HTTPS 检查导致下载失败。"""
    global _CTX
    if _CTX is None:
        ctx = ssl.create_default_context()          # no cafile: loads the OS store (Windows: ROOT and CA)
        try:
            import certifi  # noqa: PLC0415 - bundled; adds Mozilla's list for PCs whose store is thin
            ctx.load_verify_locations(cafile=certifi.where())
        except Exception:  # noqa: BLE001 - the OS store alone still verifies; the reason is that certifi is absent
            pass
        _CTX = ctx
    return _CTX


def _github_host(url):
    try:
        host = (urlsplit(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""
    return host if host in {"github.com", "www.github.com", "raw.githubusercontent.com",
                            "objects.githubusercontent.com", "githubusercontent.com"} else ""


def _rewrite(request, url):
    """复制 Request 的 headers / data / method，只替换 URL，避免丢失上游设的 UA。"""
    return urllib.request.Request(
        url,
        data=request.data,
        headers=dict(request.header_items()),
        method=request.get_method(),
    )


def accelerated_urlopen(url, *args, **kwargs):
    """urllib.request.urlopen 的替代品：GitHub 请求走镜像回退，其它 URL 原样直连。"""
    request = url if isinstance(url, urllib.request.Request) else urllib.request.Request(url)
    original = request.full_url
    if not _github_host(original):
        return _ORIGINAL_URLopen(request, *args, **kwargs)

    for label, prefix in MIRRORS:
        candidate = prefix.rstrip("/") + "/" + original
        try:
            response = _ORIGINAL_URLopen(_rewrite(request, candidate), *args, **kwargs)
            print(f"[加速] {label} · {original.rsplit('/', 1)[-1]}", file=sys.stderr, flush=True)
            return response
        except Exception as exc:  # noqa: BLE001 - 换下一个节点，不把中间失败抛给引擎
            print(f"[加速] {label} 不可用：{type(exc).__name__}", file=sys.stderr, flush=True)

    print(f"[加速] 镜像全部失败，直连 {original}", file=sys.stderr, flush=True)
    return _ORIGINAL_URLopen(request, *args, **kwargs)


def install():
    """进程入口调用一次：挂住 urllib 和 OpCore-Simplify 的 ResourceFetcher。"""
    global _INSTALLED
    if not _INSTALLED:
        # install_opener 必须和 urlopen 一起只在首次调用，否则多模块 import 时
        # 会反复重装全局 opener，覆盖别人设置的 TLS 策略。
        urllib.request.install_opener(urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context())))
        urllib.request.urlopen = accelerated_urlopen
        _INSTALLED = True

    try:
        from Scripts import resource_fetcher as rf  # noqa: PLC0415 - upstream, importable once its path is set
        rf.urlopen = accelerated_urlopen
        rf.ResourceFetcher.ssl_context = property(lambda self: context())
        rf.get_ssl_context = context
        # 外挂已经逐节点回退了；上游再重试 3 次会把所有节点重跑 3 遍，拖慢失败场景。
        rf.MAX_ATTEMPTS = 1
    except ImportError:
        pass
