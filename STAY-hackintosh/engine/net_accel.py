"""给 OpCore-Simplify 的上游网络请求套一层 gh-proxy.com 加速。

上游代码一行不改：只在运行时把 Scripts.resource_fetcher.urlopen 换成带加速回退的版本。
GitHub URL 优先走 gh-proxy.com 公共代理，失败再依次尝试内置镜像节点与 jsDelivr，
最后才直连。非 GitHub 地址原样放行。
"""
import json
import re
import threading
import time
import urllib.parse
import urllib.request

_ORIGINAL_URLOPEN = urllib.request.urlopen

# 主加速代理：gh-proxy.com（实测 raw 文件 1s 内返回，直连需 10s+）。
_PRIMARY = "https://gh-proxy.com/"

# 与界面 HttpDownloader.DefaultMirrors 保持同一组节点；gh-proxy 置顶，其余兜底。
_MIRRORS = (
    "https://gh-proxy.com",
    "https://ghfast.top",
    "https://ghproxy.net",
    "https://github.akams.cn",
    "https://gh.llkk.cc",
    # 用户指定的 fastgit 镜像站。该站常超时/401，放末尾：能用就用，不通时快速跳过。
    "https://hub.fastgit.xyz",
    "https://raw.fastgit.xyz",
)

# 元数据（JSON/plist）单独排序：fastgit 常超时/401，不能因为下载列表把它放末尾
# 就反转成元数据首选。jsDelivr 已在 _candidates 里置顶，这里只排镜像节点。
_METADATA_MIRRORS = (
    "https://gh-proxy.com",
    "https://ghfast.top",
    "https://ghproxy.net",
    "https://github.akams.cn",
    "https://gh.llkk.cc",
    "https://hub.fastgit.xyz",
    "https://raw.fastgit.xyz",
)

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
    raise last_error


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

    # ocs.py 导入时会先装 stayboot.transport 的镜像钩子；若这里捕获到的是那个
    # 包装器，net_accel 的每个候选 URL 又会被 stay 的节点重放一遍，
    # 最坏 10×N 次超时且日志爆炸。取它缓存的原生 urlopen，只留一层加速。
    try:
        from stayboot import transport as stay_transport  # noqa: PLC0415
        real_urlopen = getattr(stay_transport, "_ORIGINAL_URLopen", None)
        if callable(real_urlopen):
            _ORIGINAL_URLOPEN = real_urlopen
    except Exception:  # noqa: BLE001 - 没有 stay 模块时保持模块导入时的值
        pass

    from Scripts import resource_fetcher  # OCS_DIR 已在 ocs.py 里加入 sys.path
    from Scripts import github as ocs_github
    resource_fetcher.urlopen = _accelerated_urlopen
    ocs_github.Github.get_latest_release = _api_latest_release
    ocs_github.Github.get_commits = _api_commits
    _installed = True
