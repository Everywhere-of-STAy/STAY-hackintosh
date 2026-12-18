"""进程入口的 TLS / 下载钩子。

节点、回退、续传、分片、反爬识别全部由 STAY_net/net_accel.py 一个引擎负责；
本模块只负责两件事：
  1. 让 Python 信任系统证书库 + certifi（杀软 HTTPS 检查场景）；
  2. 把 urllib.request.urlopen 和上游 ResourceFetcher 接到统一引擎。
"""
import ssl
import urllib.request

_ORIGINAL_URLopen = urllib.request.urlopen
_INSTALLED = False
_CTX = None


def context():
    """同时信任 Windows 证书库与 certifi，避免杀软 HTTPS 检查导致下载失败。"""
    global _CTX
    if _CTX is None:
        ctx = ssl.create_default_context()  # 无 cafile：加载系统证书库
        try:
            import certifi  # noqa: PLC0415 - 内置运行时自带
            ctx.load_verify_locations(cafile=certifi.where())
        except Exception:  # noqa: BLE001 - 系统证书库仍可用
            pass
        _CTX = ctx
    return _CTX


def accelerated_urlopen(url, *args, **kwargs):
    """所有 URL 一律交给统一网络引擎，这里不再维护第二套镜像表。"""
    request = url if isinstance(url, urllib.request.Request) else urllib.request.Request(url)
    try:
        from STAY_net import net_accel  # noqa: PLC0415 - 引擎初始化后才在 sys.path 中
        net_accel.install()             # 拿到本模块的原生 urlopen，避免递归
        return net_accel._accelerated_urlopen(request, *args, **kwargs)
    except ImportError:
        # 极端情况下独立运行 stayboot 且找不到 STAY_net：至少保留 TLS 修复后的直连。
        return _ORIGINAL_URLopen(request, *args, **kwargs)


def install():
    """进程入口调用一次：挂住 urllib 和 STAY EFI 引擎的 ResourceFetcher。"""
    global _INSTALLED
    if not _INSTALLED:
        # install_opener 必须和 urlopen 一起只在首次调用，避免反复重装全局 opener。
        urllib.request.install_opener(urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context())))
        urllib.request.urlopen = accelerated_urlopen
        _INSTALLED = True

    try:
        from Scripts import resource_fetcher as rf  # noqa: PLC0415 - 上游，importable once its path is set
        rf.urlopen = accelerated_urlopen
        rf.ResourceFetcher.ssl_context = property(lambda self: context())
        rf.get_ssl_context = context
        # 外挂已经逐节点回退了；上游再重试 3 次会把所有节点重跑 3 遍。
        rf.MAX_ATTEMPTS = 1
    except Exception:  # noqa: BLE001 - 没有上游时只保留 urllib 钩子
        pass
