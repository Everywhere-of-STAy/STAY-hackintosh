"""并发 kext 下载与解包。

所有 kext  Bundled 先并发抓到缓存，再一次性解包进 EFI。
网络层复用本项目自己的 net_accel（镜像、API asset、本机代理），
不导入 STAY EFI 引擎，也不调用它的 ResourceFetcher。
"""

import fnmatch
import os
import shutil
import sys
import tempfile
import threading
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE_ROOT = os.path.dirname(_HERE)
_NET_DIR = os.path.join(_ENGINE_ROOT, "STAY_net")
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)
if _NET_DIR not in sys.path:
    sys.path.insert(0, _NET_DIR)

from STAY_net import net_accel  # noqa: E402

MAX_WORKERS = 6
_lock = threading.Lock()


def _asset_url(source, logger):
    if source.get("type") == "url":
        return source["url"]

    owner = source.get("owner", "")
    repo = source.get("repo", "")
    patterns = source.get("patterns") or ()
    if not owner or not repo:
        raise RuntimeError("kext 源缺少仓库信息")
    path = "/repos/{}/{}/releases/latest".format(owner, repo)
    try:
        release = net_accel._github_api(path)
    except Exception as exc:
        raise RuntimeError("查询 {} 最新发行版失败：{}".format(repo, exc))
    assets = release.get("assets") or []
    for pattern in patterns:
        for asset in assets:
            name = str(asset.get("name") or "")
            if fnmatch.fnmatch(name.lower(), pattern.lower()):
                url = asset.get("browser_download_url")
                if url:
                    return url
    raise RuntimeError("{} 最新发行版里没有匹配 {} 的附件".format(repo, ",".join(patterns)))


def _open_download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "STAY-hackintosh/2.0"})
    last_error = None
    for candidate in net_accel._candidates(url, True):
        try:
            candidate_request = request
            if candidate != url:
                candidate_request = urllib.request.Request(candidate, headers={"User-Agent": "STAY-hackintosh/2.0"})
            if "/releases/assets/" in candidate and "api.github.com" in candidate:
                candidate_request.add_header("Accept", "application/octet-stream")
            response = urllib.request.urlopen(candidate_request, timeout=60)
            content_type = ""
            if getattr(response, "headers", None):
                content_type = response.headers.get("Content-Type", "") or ""
            if "text/html" in content_type.lower():
                with _lock:
                    net_accel._bad_nodes.add(net_accel._node_prefix(candidate))
                try:
                    response.close()
                except Exception:
                    pass
                raise RuntimeError("节点返回网页，不是文件")
            net_accel._mark_working(url, candidate)
            return response
        except Exception as exc:
            last_error = exc
    proxy = net_accel._open_via_local_proxy(url, request, {"timeout": 60})
    if proxy is not None:
        content_type = ""
        if getattr(proxy, "headers", None):
            content_type = proxy.headers.get("Content-Type", "") or ""
        if "text/html" not in content_type.lower():
            return proxy
    raise last_error if last_error else RuntimeError("所有下载通道均失败")


def _download_one(url, destination, logger):
    if os.path.isfile(destination) and zipfile.is_zipfile(destination):
        return destination
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    fd, part = tempfile.mkstemp(prefix="stay-kext-", suffix=".part", dir=os.path.dirname(destination))
    os.close(fd)
    try:
        logger("  [下载] {}".format(os.path.basename(destination)))
        with _open_download(url) as response, open(part, "wb") as handle:
            shutil.copyfileobj(response, handle, 1024 * 1024)
        if not zipfile.is_zipfile(part):
            raise RuntimeError("下载内容不是有效 ZIP")
        os.replace(part, destination)
        return destination
    finally:
        try:
            if os.path.exists(part):
                os.unlink(part)
        except OSError:
            pass


def extract_kexts(archive, target_dir, wanted=None):
    """从 ZIP 中提取 .kext，忽略无关文件和路径穿越。

    借鉴 STAY 引擎：一个 bundle 的 release zip 往往打包了整个产品家族
    （VirtualSMC-RELEASE.zip 含 SMCBatteryManager/SMCLightSensor/SMCSuperIO…
    AppleALC-RELEASE.zip 含 AppleALCU），但只有 checked 的 kext 才应进入
    EFI/OC/Kexts。wanted 是允许落地的最外层 bundle 名集合（不含 .kext），
    为 None 时保持旧的“全部提取”行为。
    """
    extracted = []
    target_dir = os.path.abspath(target_dir)
    os.makedirs(target_dir, exist_ok=True)
    wanted = {str(name).lower() for name in wanted} if wanted is not None else None
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            parts = [part for part in member.filename.replace("\\", "/").split("/") if part not in ("", ".", "..")]
            # 2.7.1 修复：跳过 macOS 压缩包里的 AppleDouble 元数据（._ 前缀）。
            # 从 macOS 打的包常带 `._RealtekRTL8111.kext`、`__MACOSX/` 这类 AppleDouble 垃圾，
            # 旧代码把 "._RealtekRTL8111.kext" 当成真 kext 提取进 EFI/OC/Kexts，
            # 产生无法加载的垃圾文件。过滤 ._ 前缀、__MACOSX/、.DS_Store。
            if any(part.startswith("._") or part == "__MACOSX" or part == ".DS_Store" for part in parts):
                continue
            kext_index = None
            for index, part in enumerate(parts):
                if part.endswith(".kext"):
                    kext_index = index
                    break
            if kext_index is None:
                continue
            kext_name = parts[kext_index]
            # 2.7.3：只提取选中的 bundle。Embedded PlugIns 是父 kext 的一部分，
            # 跟随最外层 bundle 一起提取；最外层名不在 wanted 就整棵跳过。
            root = kext_name[:-5].lower()
            if wanted is not None and root not in wanted:
                continue
            relative = "/".join(parts[kext_index:])
            out = os.path.join(target_dir, *relative.split("/"))
            out = os.path.abspath(out)
            if not out.startswith(target_dir + os.sep):
                continue
            if member.is_dir():
                os.makedirs(out, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with bundle.open(member) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if kext_name not in extracted:
                extracted.append(kext_name)
    return extracted


def download_bundles(plan, cache_dir, logger=print):
    """并发下载所有选中 kext 的压缩包；返回 (bundle 路径表, 失败表)。"""
    from . import data  # noqa: PLC0415 - 避免循环导入

    os.makedirs(cache_dir, exist_ok=True)
    bundle_names = []
    for name in plan.get("kexts", []):
        meta = data.KEXT_BY_NAME.get(name)
        if meta and meta["bundle"] not in bundle_names:
            bundle_names.append(meta["bundle"])

    results = {}
    failures = []

    def worker(bundle):
        names = [name for name in plan.get("kexts", []) if data.KEXT_BY_NAME[name]["bundle"] == bundle]
        source = data.KEXT_BY_NAME[names[0]]["source"]
        url = _asset_url(source, logger)
        path = os.path.join(cache_dir, bundle + ".zip")
        return bundle, _download_one(url, path, logger)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(worker, bundle): bundle for bundle in bundle_names}
        for future in as_completed(futures):
            bundle = futures[future]
            try:
                _, path = future.result()
                results[bundle] = path
            except Exception as exc:
                failures.append(bundle)
                logger("  [跳过] {}：{}".format(bundle, exc))

    return results, failures


def apply_kexts(plan, bundles, efi_dir, logger=print):
    """把缓存里的 kext 解包到 EFI/OC/Kexts，并剔除依赖失败的驱动。"""
    from . import data  # noqa: PLC0415

    kext_dir = os.path.join(efi_dir, "OC", "Kexts")
    os.makedirs(kext_dir, exist_ok=True)
    available = set()

    # 先把选中 kext 的依赖闭包算出来，再据此只提取对应 bundle。
    # 借鉴 STAY 引擎：未 checked 的产品（VirtualSMC 家族其他成员、AppleALCU 等）
    # 绝不进入 EFI/OC/Kexts，避免“台式机却塞一排笔记本传感器”的四不像。
    selected = []
    for name in plan.get("kexts", []):
        meta = data.KEXT_BY_NAME.get(name)
        if not meta:
            continue
        if meta["bundle"] not in bundles:
            continue
        if not all(dep in selected for dep in meta.get("deps", ())):
            logger("  [跳过] {}：依赖缺失".format(name))
            continue
        selected.append(name)

    # meta["name"] 就是 release zip 里 .kext 的目录名，也是 Kernel/Add 的 BundlePath。
    # 不能用 meta["bundle"]（那是下载包分组名，如 BlueToolFixup→BrcmPatchRAM），
    # 否则会把 BrcmPatchRAM 全家桶误放进来。
    wanted = set()
    for name in selected:
        meta = data.KEXT_BY_NAME.get(name)
        if meta:
            wanted.add(meta["name"])

    for bundle, archive in bundles.items():
        try:
            found = extract_kexts(archive, kext_dir, wanted=wanted)
            for name in found:
                available.add(name[:-5].lower() if name.endswith(".kext") else name.lower())
        except Exception as exc:
            logger("  [解包] {} 失败：{}".format(bundle, exc))

    # 只保留真正落地到磁盘的 kext
    verified = []
    for name in selected:
        meta = data.KEXT_BY_NAME.get(name, {})
        if meta.get("name", "").lower() in available:
            verified.append(name)
        else:
            logger("  [跳过] {}：zip 内没有对应的 kext bundle".format(name))
    plan["kexts"] = verified
    return verified


def _safe_filename(name):
    """去掉路径分隔符，避免下载名写坏目录。"""
    return str(name).replace("\\", "_").replace("/", "_").strip() or "driver.bin"


def _download_any(package, destination, logger):
    """下载任意格式（zip/dmg/tar.gz）的系统内驱动，不校验 ZIP。"""
    url = str(package.get("url") or "")
    if not url:
        return None
    if os.path.isfile(destination) and os.path.getsize(destination) > 1024:
        return destination
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    fd, part = tempfile.mkstemp(prefix="stay-drv-", suffix=".part", dir=os.path.dirname(destination))
    os.close(fd)
    try:
        logger("  [系统驱动] 下载 {}".format(os.path.basename(destination)))
        with _open_download(url) as response, open(part, "wb") as handle:
            shutil.copyfileobj(response, handle, 1024 * 1024)
        if os.path.getsize(part) < 1024:
            raise RuntimeError("下载内容过小")
        os.replace(part, destination)
        return destination
    except Exception as exc:
        logger("  [系统驱动] {} 下载失败：{}".format(package.get("name", url), exc))
        return None
    finally:
        try:
            if os.path.exists(part):
                os.unlink(part)
        except OSError:
            pass


def download_system_drivers(plan, target_dir, logger=print):
    """把最优匹配的「系统内驱动」包下载到 target_dir，随 EFI 一起交付。

    只下载 recommended/matched 的驱动（最优方案），跳过的同类驱动不重复下载。
    返回 [(driver_key, 本地路径), ...]。
    """
    drivers = []
    for spec in (plan.get("system_drivers") or []):
        if not isinstance(spec, dict) or not spec.get("matched"):
            continue
        if spec.get("superseded"):
            continue
        packages = list(spec.get("packages") or [])
        primary = spec.get("package") or {}
        if primary and primary not in packages:
            packages.insert(0, primary)
        for package in packages:
            if isinstance(package, dict) and package.get("url"):
                drivers.append((spec.get("key", "driver"), package))

    if not drivers:
        return []

    os.makedirs(target_dir, exist_ok=True)
    results = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {}
        for key, package in drivers:
            filename = _safe_filename(package.get("name") or (str(package.get("url", "")).rsplit("/", 1)[-1]))
            destination = os.path.join(target_dir, filename)
            futures[pool.submit(_download_any, package, destination, logger)] = (key, destination)
        for future in as_completed(futures):
            key, destination = futures[future]
            try:
                path = future.result()
                if path:
                    results.append({"key": key, "path": path, "name": os.path.basename(path)})
            except Exception as exc:
                logger("  [系统驱动] {} 异常：{}".format(key, exc))
    return results
