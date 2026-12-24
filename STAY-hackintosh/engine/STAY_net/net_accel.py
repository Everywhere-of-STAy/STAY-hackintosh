"""STAY 统一网络加速引擎：先并发测速选最快节点，之后所有驱动固定走它。

首次（或缓存过期）并发探测各节点响应耗时，按实测速度排序并落盘缓存；
此后每个驱动只发一次请求，不再逐个试节点。最快节点偶发超时只顺延到
次快节点、不永久拉黑；只有 403/429/5xx/反爬网页才熔断。全部失败才报错。
全程匿名，不使用本机 GitHub token，也不调用受限的 GitHub API。
"""
import concurrent.futures
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request

_ORIGINAL_URLOPEN = urllib.request.urlopen

# 按 URL 形态分组：同一镜像对 raw / Release 附件的支持并不一致。
_PRIMARY_MIRRORS = (
    "https://gh-proxy.com",
    "https://v4.gh-proxy.org",
)
_DOWNLOAD_MIRRORS = _PRIMARY_MIRRORS + (
    "https://xsadwsd.kdns.fr",
    "https://ghproxy.net",
)
_RAW_MIRRORS = _DOWNLOAD_MIRRORS + ("https://fastgit.cc",)
_RANK_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".stay-hackintosh"),
    "STAY-hackintosh", "net_rank.json")
_RANK_TTL = 6 * 3600
_rank_cache = None
_dead = set()
_lock = threading.Lock()
_installed = False


class HtmlResponse(IOError):
    """代理节点用反爬网页冒充下载内容。"""


def _is_github(url):
    value = (url or "").lower()
    return ("github.com" in value or "githubusercontent.com" in value
            or "githubassets.com" in value)


def _apply_channel(url, channel):
    if not channel or not _is_github(url):
        return url
    return channel.rstrip("/") + "/" + url


def _content_type(response):
    headers = getattr(response, "headers", None)
    return (headers.get("Content-Type", "") or "") if headers is not None else ""


def _group_of(url):
    low = (url or "").lower()
    if low.startswith("https://raw.githubusercontent.com/"):
        return "raw"
    if "/releases/download/" in low or "objects.githubusercontent.com" in low:
        return "download"
    if _is_github(url):
        return "primary"
    return "none"


def _pool_for(group):
    if group == "raw":
        return _RAW_MIRRORS
    if group == "download":
        return _DOWNLOAD_MIRRORS
    if group == "primary":
        return _PRIMARY_MIRRORS
    return ()


def _load_ranks():
    global _rank_cache
    if _rank_cache is not None:
        return _rank_cache
    try:
        with open(_RANK_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            _rank_cache = data
            return data
    except Exception:
        pass
    _rank_cache = {}
    return _rank_cache


def _save_ranks():
    try:
        path = _RANK_PATH
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # 界面与引擎会同时跑两个 Python 进程读写同一份排名；直接 "w" 截断
        # 会让另一个进程读到半截 JSON。先写同目录临时文件再原子替换。
        tmp = "{}.{}.tmp".format(path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_rank_cache, fh)
        os.replace(tmp, path)
    except Exception:
        pass


def _probe_channel(url, channel):
    """用 1 字节 Range 请求测该节点连通性与耗时；返回 (秒数, 通道) 或 None。"""
    target = _apply_channel(url, channel)
    started = time.monotonic()
    try:
        request = urllib.request.Request(target, headers={
            "User-Agent": "STAY-hackintosh", "Accept-Encoding": "identity",
            "Range": "bytes=0-0"})
        response = _ORIGINAL_URLOPEN(request, timeout=5)
        try:
            if response.getcode() not in (200, 206):
                return None
            if "text/html" in _content_type(response).lower():
                return None
            response.read(1)
        finally:
            response.close()
        return (time.monotonic() - started, channel)
    except Exception:
        return None


def _rank_group(url, group):
    """并发探测该组全部节点，按实测速度排序并落盘缓存。"""
    pool = list(_pool_for(group)) + [None]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(pool)) as executor:
        results = list(executor.map(lambda ch: _probe_channel(url, ch), pool))
    ok = sorted((r for r in results if r is not None), key=lambda item: item[0])
    order = [ch for _, ch in ok]
    if None not in order:
        order.append(None)
    data = _load_ranks()
    with _lock:
        if ok:
            data[group] = {"ts": time.time(), "order": order}
            _save_ranks()
        else:
            # 全部探测失败（URL 失效、临时断网或节点全挂）不能把 [None] 当成
            # 「实测最快」缓存 6 小时：否则代理恢复后所有驱动仍被锁死直连。
            # 沿用上一次有效排名（若有）且不刷新 ts，让下一次请求重新测速。
            cached = data.get(group)
            order = list(cached.get("order") or []) if isinstance(cached, dict) else []
            if None not in order:
                order.append(None)
    return order


def _channel_order(url):
    """返回按实测速度排序的节点顺序；正常情况下第一个就是最快的可用节点。"""
    group = _group_of(url)
    if group == "none":
        return [None]
    data = _load_ranks()
    entry = data.get(group)
    if not isinstance(entry, dict) or time.time() - float(entry.get("ts") or 0) > _RANK_TTL:
        order = _rank_group(url, group)
    else:
        order = list(entry.get("order") or [])
        if None not in order:
            order.append(None)
    with _lock:
        alive = [c for c in order if c not in _dead]
    if not alive:
        raise RuntimeError("下载通道已全部失效，请检查网络后重试")
    return alive


def _set_active(channel, group=None):
    """把实际成功的节点提到该组排名首位，后续所有驱动固定走它。"""
    if group is None:
        return
    data = _load_ranks()
    # 6 路并发下载都会把成功节点提到首位：读-改-写与落盘必须整体持锁，
    # 否则两个线程同时写 net_rank.json 会写出半截 JSON，缓存直接报废。
    with _lock:
        entry = data.get(group)
        if isinstance(entry, dict) and isinstance(entry.get("order"), list):
            order = [c for c in entry["order"] if c != channel]
            order.insert(0, channel)
            if order != entry["order"]:
                entry["order"] = order
                entry["ts"] = time.time()
                _save_ranks()


def _mark_dead(channel, error=None):
    """只有确认节点本身失效才永久熔断；超时/断连只换源，不拉黑。"""
    if channel is None:
        return
    if isinstance(error, HtmlResponse):
        fatal = True
    elif isinstance(error, urllib.error.HTTPError):
        fatal = error.code in (401, 403, 429) or error.code >= 500
    else:
        fatal = False
    if fatal:
        with _lock:
            _dead.add(channel)


def _rebuild(request, target):
    if isinstance(request, urllib.request.Request):
        return urllib.request.Request(
            target, data=request.data,
            headers={k: v for k, v in request.header_items()},
            method=request.get_method())
    return urllib.request.Request(target)


def _accelerated_urlopen(request, *args, **kwargs):
    url = getattr(request, "full_url", None)
    if not isinstance(url, str):
        url = request if isinstance(request, str) else None
    if not isinstance(url, str) or not _is_github(url):
        return _ORIGINAL_URLOPEN(request, *args, **kwargs)
    call_kwargs = dict(kwargs)
    call_kwargs.setdefault("timeout", 30 if "/releases/download/" in url.lower() else 12)
    group = _group_of(url)
    last_error = None
    for channel in _channel_order(url):
        candidate = _apply_channel(url, channel)
        try:
            response = _ORIGINAL_URLOPEN(_rebuild(request, candidate), *args, **call_kwargs)
            if "text/html" in _content_type(response).lower():
                try:
                    response.close()
                except Exception:
                    pass
                raise HtmlResponse("节点返回了网页，不是目标内容")
            _set_active(channel, group)
            return response
        except Exception as error:
            last_error = error
            _mark_dead(channel, error)
    raise last_error if last_error is not None else RuntimeError("所有下载通道均失败")


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _disk_free_mb(path):
    try:
        return shutil.disk_usage(path or ".").free // (1024 * 1024)
    except Exception:
        return None


def fetch_bytes(url, timeout=12, headers=None):
    request_headers = {"User-Agent": "STAY-hackintosh/1.0", "Accept-Encoding": "identity"}
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)
    with _accelerated_urlopen(request, timeout=timeout) as response:
        if "text/html" in _content_type(response).lower():
            raise HtmlResponse("节点返回了网页，不是目标内容")
        return response.read()


def fetch_text(url, timeout=12, headers=None):
    return fetch_bytes(url, timeout=timeout, headers=headers).decode("utf-8", "replace")


def download_file(url, destination, sha256=None, log=None, progress=None,
                  timeout=45, parallel=True):
    """记住可用通道的流式下载 + SHA-256 校验；全部通道失败才报错。"""
    emit = log or (lambda _m: None)
    part = destination + ".part"
    os.makedirs(os.path.dirname(os.path.abspath(destination)), exist_ok=True)
    free = _disk_free_mb(os.path.dirname(os.path.abspath(destination)))
    if free is not None and free < 64:
        emit("[下载失败] 磁盘空间不足，仅剩 {} MB".format(free))
        return False

    headers = {"User-Agent": "STAY-hackintosh", "Accept-Encoding": "identity"}
    if "/releases/download/" in url.lower() or "/releases/assets/" in url.lower():
        headers["Accept"] = "application/octet-stream"
    try:
        channels = _channel_order(url)
    except Exception as error:
        emit("  [下载失败] {}：{}".format(os.path.basename(destination), error))
        return False
    last_error = None
    for channel in channels:
        candidate = _apply_channel(url, channel)
        try:
            request = urllib.request.Request(candidate, headers=headers)
            response = _ORIGINAL_URLOPEN(request, timeout=timeout)
            try:
                if getattr(response, "getcode", lambda: 200)() != 200:
                    raise IOError("节点返回 HTTP {}".format(response.getcode()))
                if "text/html" in _content_type(response).lower():
                    raise HtmlResponse("节点返回了网页，不是目标内容")
                headers_map = getattr(response, "headers", None)
                total = None
                if headers_map is not None:
                    raw_len = headers_map.get("Content-Length") or ""
                    if str(raw_len).isdigit():
                        total = int(raw_len)
                written = 0
                with open(part, "wb") as handle:
                    while True:
                        chunk = response.read(1 << 16)
                        if not chunk:
                            break
                        handle.write(chunk)
                        written += len(chunk)
                        if progress:
                            progress(written, total)
                if total is not None and written != total:
                    raise IOError("文件不完整，只收到 {} / {} 字节".format(written, total))
            finally:
                try:
                    response.close()
                except Exception:
                    pass
            if sha256 and _sha256_file(part).lower() != str(sha256).lower():
                raise IOError("SHA-256 校验不符")
            _set_active(channel, _group_of(url))
            os.replace(part, destination)
            emit("  [下载完成] {}（{} 字节）".format(
                os.path.basename(destination), os.path.getsize(destination)))
            return True
        except Exception as error:
            last_error = error
            _mark_dead(channel, error)
            try:
                os.remove(part)
            except OSError:
                pass
            emit("  [下载中断] {}：{}".format(os.path.basename(destination), error))
    emit("  [下载失败] {}：{}".format(os.path.basename(destination), last_error))
    return False


def install():
    """运行时初始化；取传输层保存的原生 urlopen，避免两层加速互相包裹。"""
    global _installed, _ORIGINAL_URLOPEN
    try:
        from STAY_usbboot.stayboot import transport as stay_transport  # noqa: PLC0415
        real_urlopen = getattr(stay_transport, "_ORIGINAL_URLopen", None)
        if callable(real_urlopen):
            _ORIGINAL_URLOPEN = real_urlopen
    except Exception:
        pass
    _installed = True


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="STAY unified network engine")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("candidates")
    p.add_argument("url")
    p.add_argument("--download", action="store_true")
    p = sub.add_parser("text")
    p.add_argument("url")
    p.add_argument("--out", default="")
    p.add_argument("--timeout", type=int, default=15)
    p = sub.add_parser("download")
    p.add_argument("url")
    p.add_argument("destination")
    p.add_argument("--sha256", default="")
    p.add_argument("--timeout", type=int, default=45)
    args = parser.parse_args(argv)
    try:
        if args.command == "candidates":
            try:
                current = _channel_order(args.url)[0]
            except Exception:
                current = None
            sys.stdout.write(json.dumps([_apply_channel(args.url, current)], ensure_ascii=False))
            return 0
        if args.command == "text":
            data = fetch_bytes(args.url, timeout=args.timeout)
            if args.out:
                with open(args.out, "wb") as handle:
                    handle.write(data)
                print("RESULT|ok", flush=True)
            else:
                sys.stdout.buffer.write(data)
            return 0
        emit = lambda message: print(message, file=sys.stderr, flush=True)  # noqa: E731
        received = [0]

        def progress(done, total):
            received[0] = done
            print("PROGRESS|{}|{}".format(done, total or 0), flush=True)

        ok = download_file(args.url, args.destination, args.sha256 or None,
                           log=emit, progress=progress, timeout=args.timeout)
        print("RESULT|ok" if ok else "RESULT|fail", flush=True)
        return 0 if ok else 1
    except Exception as exc:
        print("RESULT|fail|{}: {}".format(type(exc).__name__, exc), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
