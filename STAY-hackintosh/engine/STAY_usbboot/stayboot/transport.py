"""工具侧下载加速外挂：TLS 策略 + GitHub 下载通道改写。

引擎只提交原始 URL（github.com / raw.githubusercontent.com），本模块在进程入口把 urllib
与 STAY EFI 引擎的 ResourceFetcher 都挂上钩子：按实测速度依次尝试镜像，最后才直连。
镜像节点按 2026-12-16 raw 请求实测排序；失效节点已删除，不再浪费超时等待。
"""
import ssl
import sys
import urllib.request
from urllib.parse import urlsplit

_CTX = None
_INSTALLED = False
_ORIGINAL_URLopen = urllib.request.urlopen
_working_nodes = set()
_reported_failures = set()
_reported_accel = False

# 默认通道：按 2026-12-16 实测，只保留返回 200 的节点。
# 已删除 7 个失效节点（ednovas / tvv.tw / imciel / akams / ghfast.top /
# gh.llkk.cc / hub.fastgit.xyz）——过去放在末尾"兜底"，实际每次都要先超时一遍。
# 仅作为 net_accel 不可用时的最小兜底；正常路径统一交给 net_accel 按 URL 形态选节点。
MIRRORS = (
    ("gh-proxy", "https://gh-proxy.com/"),
    ("gh-proxy-v4", "https://v4.gh-proxy.org/"),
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
    """urllib.request.urlopen 的替代品：与下载器共用同一套节点状态与回退逻辑。"""
    global _reported_accel
    request = url if isinstance(url, urllib.request.Request) else urllib.request.Request(url)
    original = request.full_url

    # 关键：两层加速不能各排各的节点。旧实现这里按固定顺序盲试，既不知道
    # net_accel 已判定的坏节点，也不会复用刚才实测最快的位置，于是每个驱动
    # 都把超时节点重新过一遍。现在统一委托给 net_accel。
    if _github_host(original):
        try:
            from STAY_net import net_accel  # noqa: PLC0415 - 引擎初始化后才在 sys.path 中
            net_accel.install()             # 确保它拿到的是本模块的原生 urlopen，避免递归
            if not _reported_accel:
                _reported_accel = True
                print("[下载] 已启用多节点加速（自动跳过不可用节点）",
                      file=sys.stderr, flush=True)
            return net_accel._accelerated_urlopen(request, *args, **kwargs)
        except ImportError:
            pass

    if not _github_host(original):
        return _ORIGINAL_URLopen(request, *args, **kwargs)

    for label, prefix in MIRRORS:
        candidate = prefix.rstrip("/") + "/" + original
        try:
            response = _ORIGINAL_URLopen(_rewrite(request, candidate), *args, **kwargs)
            # 同一节点只报一次，避免下载几十个驱动时日志被重复刷屏。
            if label not in _working_nodes:
                _working_nodes.add(label)
                print(f"[下载] 已选定加速节点：{label}", file=sys.stderr, flush=True)
            return response
        except Exception:  # noqa: BLE001 - 换下一个节点，不把中间失败抛给引擎
            if label not in _reported_failures:
                _reported_failures.add(label)
                print(f"[下载] 加速节点 {label} 暂不可用，正在切换…", file=sys.stderr, flush=True)

    print(f"[下载] 加速节点暂不可用，改用直连：{original.rsplit('/', 1)[-1]}",
          file=sys.stderr, flush=True)
    return _ORIGINAL_URLopen(request, *args, **kwargs)


def install():
    """进程入口调用一次：挂住 urllib 和 STAY EFI 引擎的 ResourceFetcher。"""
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
