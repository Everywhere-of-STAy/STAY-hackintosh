"""给 OpCore-Simplify 的上游网络请求套一层 gh-proxy.com 加速。

上游代码一行不改：只在运行时把 Scripts.resource_fetcher.urlopen 换成带加速回退的版本。
GitHub URL 优先走 gh-proxy.com 公共代理，失败再依次尝试内置镜像节点与 jsDelivr，
最后才直连。非 GitHub 地址原样放行。
"""
import json
import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request

_ORIGINAL_URLOPEN = urllib.request.urlopen

# 主加速代理：gh-proxy.com（实测 raw 文件 1s 内返回，直连需 10s+）。
_PRIMARY = "https://gh-proxy.com/"

# 与界面 DownloadAccelerator.Mirrors 保持同一组节点。
# 排序依据：2026-12-12 国内网络对 raw/源码包/Release 附件/git clone 四项逐项实测。
# 前 6 个为四项全过的节点，gh-proxy.com 首选；后面是历史节点，失效的留末尾兜底
# （不同运营商/时段结论会打架，保留但不信任，靠 _bad_nodes 运行时剔除）。
_MIRRORS = (
    "https://gh-proxy.com",          # 首选：实测四项全过
    "https://v4.gh-proxy.org",       # gh-proxy 官方推荐的 Cloudflare v4 优选，非纯 IPv6 网段更快
    "https://xsadwsd.kdns.fr",       # 12-12 实测四项全过，Release 下载较快
    "https://github.ednovas.xyz",    # 12-12 实测四项全过（延迟偏高）
    "https://tvv.tw",                # 12-12 实测四项全过
    "https://ghproxy.imciel.com",    # 12-12 实测四项全过
    "https://fastgit.cc",            # 12-12 实测四项全过（注意与 hub.fastgit.xyz 是不同站）
    "https://ghproxy.net",           # 时好时坏：12-12 源码包 500 / clone 超时，留作兜底
    "https://github.akams.cn",       # 聚合页，部分资源可用
    "https://ghfast.top",            # 2026-11-24 起 403/失败，降级兜底
    "https://gh.llkk.cc",            # 2026-11 起 CF 522/超时，降级兜底
    # 用户指定的 fastgit 镜像站。该站常超时/401，放末尾：能用就用，不通时快速跳过。
    "https://hub.fastgit.xyz",
    "https://raw.fastgit.xyz",
)

# 元数据（JSON/plist）单独排序：jsDelivr 已在 _candidates 里置顶，这里只排镜像节点。
# 顺序与 _MIRRORS 一致（实测四项全过的在前），不再把失效节点提到元数据首选。
_METADATA_MIRRORS = _MIRRORS

_cache = {}
_bad_nodes = set()
# 进程内跨文件记住实测最快的镜像节点：生成一次 EFI 要下几十个 kext，
# 若每个文件都从固定顺序的第一个节点试起，慢节点会被反复踩。首个文件
# 成功后把该节点提到这里，后续所有文件直接优先用它。
_fast_nodes = []
_lock = threading.Lock()
_installed = False


def _is_github(url):
    value = (url or "").lower()
    return ("github.com" in value or "githubusercontent.com" in value
            or "githubassets.com" in value)


def _node_prefix(candidate):
    for prefix in _MIRRORS:
        if candidate.startswith(prefix.rstrip("/") + "/"):
            return prefix
    return candidate


def _jsdelivr_candidates(url):
    """raw.githubusercontent.com 的等价 jsDelivr 地址。

    Dortania 的 builds/latest.json 走 raw 域名经常被 RST（WinError 10054），
    gh-proxy 偶尔也会限流。jsDelivr 对这种小 JSON 最稳，放最前面。
    """
    raw = "https://raw.githubusercontent.com/"
    if not url.lower().startswith(raw):
        return []
    parts = url[len(raw):].split("/", 2)
    if len(parts) < 3:
        return []
    owner, repo, path = parts
    first, sep, rest = path.partition("/")
    if not sep:
        return []
    # raw.githubusercontent.com 的第三段就是 ref（分支 / 标签 / commit），
    # 例如 dortania/build-repo/builds/latest.json 里的 "builds" 是分支名。
    if first == "refs" and rest.startswith("heads/"):
        ref, _, file_path = rest[len("heads/"):].partition("/")
    else:
        ref, file_path = first, rest
    if not ref or not file_path:
        return []
    return [f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{ref}/{file_path}"]


def _api_asset_candidates(url, is_download):
    """Release 附件直下的最后保底：绕开 github.com/*/releases/download/*。

    2026-11-08 出现过全站 /releases/download/* 返回 504 的事故，而同一时刻
    api.github.com 的 asset 接口（Accept: application/octet-stream）完全正常。
    这里先用 API 查到 asset 的 id，再生成 API 直下候选URL。仅对 Release 下载
    链接生效，且只在 is_download=True 时调用，避免给每个小 JSON 都加一次 API 请求。
    """
    if not is_download:
        return []
    m = re.match(
        r"^https?://github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/(.+)$",
        url, re.IGNORECASE)
    if not m:
        return []
    owner, repo, tag, filename = m.group(1), m.group(2), m.group(3), m.group(4)
    try:
        data = _github_api("/repos/{}/{}/releases/tags/{}".format(
            urllib.parse.quote(owner, safe=""), urllib.parse.quote(repo, safe=""),
            urllib.parse.quote(tag, safe="")))
        for asset in data.get("assets") or []:
            if str(asset.get("name") or "") == urllib.parse.unquote(filename):
                aid = asset.get("id")
                if aid:
                    # Accept 头由 _accelerated_urlopen 统一按 URL 特征补上。
                    return ["https://api.github.com/repos/{}/{}/releases/assets/{}".format(
                        owner, repo, aid)]
    except Exception:  # noqa: BLE001 - API 不可用就当没有这个候选，不影响其它节点
        pass
    return []


def _candidates(url, is_download=False):
    if not _is_github(url):
        return [url]

    with _lock:
        cached = _cache.get(url)
    if cached:
        return list(cached)

    result = []
    # 已验证最快的节点优先：生成一次 EFI 要下几十个不同 URL，_cache 按 URL 命中不到，
    # 用 _fast_nodes 在跨文件的层面复用"实测可用且快"的节点，避免每个文件都从慢节点试起。
    with _lock:
        fast = list(_fast_nodes)
    for prefix in fast:
        candidate = prefix.rstrip("/") + "/" + url
        if candidate not in result and _node_prefix(candidate) not in _bad_nodes:
            result.append(candidate)
    # jsDelivr 放在最前：小 JSON/plist 走 CDN 最稳。
    for candidate in _jsdelivr_candidates(url):
        if candidate not in result and _node_prefix(candidate) not in _bad_nodes:
            result.append(candidate)
    # gh-proxy.com 主代理 + 其余镜像节点兜底。
    for prefix in (_MIRRORS if is_download else _METADATA_MIRRORS):
        candidate = prefix.rstrip("/") + "/" + url
        if candidate not in result and _node_prefix(candidate) not in _bad_nodes:
            result.append(candidate)
    # 最后保底：Release 附件走 GitHub API 直下（绕开可能 504 的 /releases/download/*）。
    for candidate in _api_asset_candidates(url, is_download):
        if candidate not in result:
            result.append(candidate)
    if url not in result:
        result.append(url)

    with _lock:
        _cache[url] = result
    return list(result)


def _mark_working(url, candidate):
    """把实际成功的节点提到缓存首位，并在跨文件层面记住这个快节点。"""
    prefix = _node_prefix(candidate)
    with _lock:
        items = _cache.get(url)
        if items and candidate in items:
            _cache[url] = [candidate] + [x for x in items if x != candidate]
        # 只有镜像前缀才跨文件复用；直连原始 URL 不是通用节点，跳过。
        if prefix in _MIRRORS and prefix not in _bad_nodes:
            if prefix in _fast_nodes:
                _fast_nodes.remove(prefix)
            _fast_nodes.insert(0, prefix)
            del _fast_nodes[4:]  # 只记前 4 个，避免列表无限增长


def _accelerated_urlopen(request, *args, **kwargs):
    url = getattr(request, "full_url", None)
    if not isinstance(url, str):
        url = request if isinstance(request, str) else None
    if not isinstance(url, str):
        return _ORIGINAL_URLOPEN(request, *args, **kwargs)

    is_download = "/releases/download/" in url.lower()
    last_error = None
    for candidate in _candidates(url, is_download):
        try:
            if isinstance(request, urllib.request.Request):
                headers = {key: value for key, value in request.header_items()}
                new_request = urllib.request.Request(
                    candidate,
                    data=request.data,
                    headers=headers,
                    method=request.get_method(),
                )
            else:
                new_request = urllib.request.Request(candidate)
            # GitHub API asset 端点必须显式 Accept: application/octet-stream，
            # 否则 API 会返回 JSON 元数据而不是文件字节。
            if "/releases/assets/" in candidate and "api.github.com" in candidate:
                new_request.add_header("Accept", "application/octet-stream")
            call_kwargs = dict(kwargs)
            # 关键：无论上游有没有传 timeout，这里都必须设上限。
            # Python 的 urlopen 默认 timeout=None（无限等待）；下载大文件时某个
            # 节点连上后迟迟不返回数据，就会永久挂起，界面只停在最后一行输出。
            # 元数据 6 秒跳过坏节点；文件下载给足 30 秒但仍可恢复。
            if is_download:
                call_kwargs["timeout"] = 30
            elif "timeout" in call_kwargs:
                call_kwargs["timeout"] = min(call_kwargs["timeout"], 6)
            else:
                call_kwargs["timeout"] = 6
            response = _ORIGINAL_URLOPEN(new_request, *args, **call_kwargs)
            # 节点常用 gzip 压缩的反爬 HTML 冒充 JSON/下载，Content-Type 一律校验。
            content_type = ""
            if hasattr(response, "headers") and response.headers is not None:
                content_type = response.headers.get("Content-Type", "") or ""
            if "text/html" in content_type.lower():
                with _lock:
                    _bad_nodes.add(_node_prefix(candidate))
                try:
                    response.close()
                except Exception:
                    pass
                raise RuntimeError("节点返回了网页，不是目标内容")
            _mark_working(url, candidate)
            return response
        except Exception as error:
            last_error = error

    # 所有公共镜像 + 直连 + API 保底都失败：最后试本机代理（Clash/v2ray/xray）。
    # 很多人浏览器能开 GitHub 就是因为本机有代理，而程序默认没走它。
    proxy_response = _open_via_local_proxy(url, request, kwargs)
    if proxy_response is not None:
        ct = ""
        if hasattr(proxy_response, "headers") and proxy_response.headers is not None:
            ct = proxy_response.headers.get("Content-Type", "") or ""
        if "text/html" not in ct.lower():
            return proxy_response
        try:
            proxy_response.close()
        except Exception:
            pass
    raise last_error if last_error is not None else RuntimeError("所有下载通道均失败")


# 本机代理探测：公共镜像全部失效时的最后一条路。
# 很多人浏览器能开 GitHub 是因为本机跑了 Clash / v2ray / xray，但 curl 和
# 程序默认不读 IE 代理设置、也不读环境变量，于是"浏览器能开、下载卡死"。
# 这里主动探测常见本地代理端口 + 读 IE 代理，找到就构造 opener 直连原始 URL。
_LOCAL_PROXY_PORTS = (7890, 10809, 10808, 1080, 7897, 7891, 8888, 2080, 1087, 2087)
_local_proxy_cache = None          # None=未探测；False=确认没有；str=代理地址
_local_proxy_lock = threading.Lock()


def _port_open(host, port, timeout=0.25):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def _detect_local_proxy():
    """返回本机可用代理 URL（如 http://127.0.0.1:7890），没有则返回 None。结果缓存。"""
    global _local_proxy_cache
    with _local_proxy_lock:
        if _local_proxy_cache is not None:
            return _local_proxy_cache if _local_proxy_cache is not False else None

        found = ""

        # 1) 环境变量：Clash / v2ray 若设了系统代理，这里最直接。
        for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            val = (os.environ.get(key) or "").strip()
            if val and not val.startswith("socks"):  # urllib 原生只稳支持 http(s) 代理
                found = val
                break

        # 2) Windows IE 代理设置（系统代理开关 + 地址）。浏览器走的就是它。
        if not found:
            try:
                import winreg  # noqa: PLC0415 - Windows 专有，非 Windows 时忽略
                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
                winreg.CloseKey(key)
                if enabled and server:
                    # server 形如 "127.0.0.1:7890" 或 "http=127.0.0.1:7890;https=..."
                    if "=" in server:
                        for part in server.split(";"):
                            if part.lower().startswith("https="):
                                found = part.split("=", 1)[1].strip()
                                break
                            if part.lower().startswith("http=") and not found:
                                found = part.split("=", 1)[1].strip()
                    else:
                        found = server.strip()
                    if found and "://" not in found:
                        found = "http://" + found
                    if found.lower().startswith("socks"):
                        found = ""
            except Exception:  # noqa: BLE001 - 非 Windows / 读不到就跳过
                pass

        # 3) 常见本地端口兜底：上面都没给，就扫本机端口。
        if not found:
            for port in _LOCAL_PROXY_PORTS:
                if _port_open("127.0.0.1", port):
                    found = "http://127.0.0.1:{}".format(port)
                    break

        _local_proxy_cache = found if found else False
        return found or None


def _open_via_local_proxy(url, request, call_kwargs):
    """用本机代理打开原始 URL；成功返回 response，失败返回 None。"""
    proxy = _detect_local_proxy()
    if not proxy:
        return None
    try:
        # 用原始 URL（非镜像）重建请求，走独立的带代理 opener。
        if isinstance(request, urllib.request.Request):
            req = urllib.request.Request(
                url, data=request.data,
                headers={k: v for k, v in request.header_items()},
                method=request.get_method())
        else:
            req = urllib.request.Request(url)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        kwargs = dict(call_kwargs)
        kwargs.setdefault("timeout", 30 if "/releases/download/" in url.lower() else 12)
        return opener.open(req, **kwargs)
    except Exception:  # noqa: BLE001 - 代理不通就当没这条保底
        return None


def _github_api(path):
    """GitHub API 直接读元数据：比抓 GitHub HTML 快，也不会被镜像挑战页拦住。"""
    request = urllib.request.Request(
        "https://api.github.com" + path,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "HackintoshTool/1.0",
        },
    )
    with _ORIGINAL_URLOPEN(request, timeout=12) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def _api_latest_release(self, owner, repo):
    """替换上游的 HTML 抓取版 get_latest_release，返回值格式与原版完全一致。"""
    try:
        path = "/repos/{}/{}/releases/latest".format(
            urllib.parse.quote(owner, safe=""), urllib.parse.quote(repo, safe=""))
        data = _github_api(path)
    except Exception:
        return {}

    assets = []
    for asset in data.get("assets") or []:
        name = asset.get("name") or ""
        upper = name.upper()
        # 与上游 _extract_assets 的过滤规则保持一致
        if "tlwm" not in name.lower() and ("RESEARCH" in upper or "DEBUG" in upper):
            continue
        assets.append({
            "product_name": self.extract_asset_name(name),
            "id": asset.get("id"),
            "url": asset.get("browser_download_url") or "",
            "sha256": (asset.get("digest") or "").removeprefix("sha256:") or None,
        })
    return {"body": data.get("body") or "", "assets": assets}


def _api_commits(self, owner, repo, branch="main"):
    """updater 用的分支头信息，同样改走 API。"""
    try:
        path = "/repos/{}/{}/commits/{}".format(
            urllib.parse.quote(owner, safe=""), urllib.parse.quote(repo, safe=""),
            urllib.parse.quote(branch, safe=""))
        data = _github_api(path)
    except Exception:
        return {}
    sha = data.get("sha") or ""
    if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        return {}
    return {"sha": sha.lower(),
            "url": "https://github.com/{}/{}/commits/{}".format(owner, repo, branch)}


def install():
    """运行时替换上游的 urlopen 与 GitHub 元数据抓取；重复调用无副作用。"""
    global _installed, _ORIGINAL_URLOPEN
    if _installed:
        return

    # 若启动盘模块的镜像钩子先装好了，取它缓存的原生 urlopen，只留一层加速。
    try:
        from stayboot import transport as stay_transport  # noqa: PLC0415
        real_urlopen = getattr(stay_transport, "_ORIGINAL_URLopen", None)
        if callable(real_urlopen):
            _ORIGINAL_URLOPEN = real_urlopen
    except Exception:  # noqa: BLE001 - 没有 stayboot 时保持模块导入时的值
        pass

    # 新 EFI 引擎直接调用 _accelerated_urlopen / _github_api，
    # 不再给任何第三方脚本打运行时补丁。
    _installed = True
