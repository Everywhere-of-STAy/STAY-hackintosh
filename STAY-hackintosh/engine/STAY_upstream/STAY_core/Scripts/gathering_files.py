from Scripts import github
from Scripts import kext_maestro
from Scripts import integrity_checker
from Scripts import resource_fetcher
from Scripts import utils
from functools import lru_cache
import hashlib
import json
import os
import shutil
import subprocess
import platform
import tempfile

os_name = platform.system()

# OpenCore 只认 acidanthera 官方发布包。此前这里固定的是 lzhoang2801 的分支构建，
# 会让 EFI 里出现非官方文件；改为每次读取官方 latest release，并保留一份已校验过的
# 稳定版作为断网兜底（hash 来自 GitHub 资产 digest）。
OFFICIAL_OC_API_URL = "https://api.github.com/repos/acidanthera/OpenCorePkg/releases/latest"
OFFICIAL_OC_FALLBACK = {
    "product_name": "OpenCorePkg",
    "id": 397825091,
    "url": "https://github.com/acidanthera/OpenCorePkg/releases/download/1.0.8/OpenCore-1.0.8-RELEASE.zip",
    "sha256": "2011e8b7216ecb2645d97ea710df965947edd406846e92050b9bc4190be6d27b",
    "version": "1.0.8",
}
# 随 exe 一起分发的官方包：有它就直接本地安装，生成 EFI 不再等 GitHub 下载。
BUNDLED_RESOURCES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Resources")


def bundled_opencore_path():
    """返回已校验的内置官方 OpenCore 包路径，没有或校验失败则返回 None。"""
    if not os.path.isdir(BUNDLED_RESOURCES):
        return None
    for name in sorted(os.listdir(BUNDLED_RESOURCES), reverse=True):
        if not (name.startswith("OpenCore-") and name.endswith("-RELEASE.zip")):
            continue
        path = os.path.join(BUNDLED_RESOURCES, name)
        try:
            with open(path, "rb") as fh:
                digest = hashlib.file_digest(fh, "sha256").hexdigest()
        except OSError:
            continue
        if digest.lower() == OFFICIAL_OC_FALLBACK["sha256"].lower():
            return path
    return None


def bundled_ocbinarydata_path():
    path = os.path.join(BUNDLED_RESOURCES, "OcBinaryData-master.zip")
    return path if os.path.isfile(path) else None


def bundled_release_fallbacks():
    """随引擎附带的已校验下载地址，只在网络与本机缓存都不可用时兜底。"""
    engine_root = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
    path = os.path.join(engine_root, "STAY_efi", "release_fallbacks.json")
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return {k: v for k, v in data.items()
                if isinstance(v, dict) and v.get("url")}
    except (OSError, ValueError, AttributeError):
        return {}


@lru_cache(maxsize=1)
def official_opencore_info():
    """优先返回内置官方包；没有内置包时才查询 GitHub latest release。"""
    from Scripts import resource_fetcher  # noqa: PLC0415 - 延迟导入，保持模块可单独加载

    bundled = bundled_opencore_path()
    if bundled:
        info = dict(OFFICIAL_OC_FALLBACK)
        info["local_file"] = bundled
        return info

    try:
        release = resource_fetcher.ResourceFetcher().fetch_and_parse_content(
            OFFICIAL_OC_API_URL, "json")
        if not isinstance(release, dict):
            raise ValueError("官方版本清单为空")
        tag = str(release.get("tag_name") or "").strip().lstrip("v")
        if not tag:
            raise ValueError("官方版本清单缺少版本号")

        assets = release.get("assets") or []
        wanted = "OpenCore-{}-RELEASE.zip".format(tag)
        asset = next((a for a in assets if a.get("name") == wanted), None)
        if asset is None:
            asset = next((a for a in assets
                          if str(a.get("name") or "").startswith("OpenCore-")
                          and str(a.get("name") or "").endswith("-RELEASE.zip")), None)
        if asset is None or not asset.get("browser_download_url"):
            raise ValueError("官方版本没有 RELEASE 资产")

        digest = str(asset.get("digest") or "")
        sha256 = digest.split(":", 1)[1] if digest.lower().startswith("sha256:") else ""
        return {
            "product_name": "OpenCorePkg",
            "id": release.get("id"),
            "url": asset["browser_download_url"],
            "sha256": sha256,
            "version": tag,
        }
    except Exception as error:  # noqa: BLE001 - 断网/限流时仍可用已校验的稳定版
        print("[OpenCore] 无法读取官方发布清单（{}），使用内置稳定版 {}。".format(
            error, OFFICIAL_OC_FALLBACK["version"]))
        return dict(OFFICIAL_OC_FALLBACK)

class DownloadInfoError(ValueError):
    """某个产品的下载地址拿不到；引擎可据此跳过该驱动而不中断整个 EFI。"""

    def __init__(self, product_name, message=None):
        self.product_name = product_name
        super().__init__(message or "找不到 {} 的下载地址。".format(product_name))


class gatheringFiles:
    def __init__(self):
        self.utils = utils.Utils()
        self.github = github.Github()
        self.kext = kext_maestro.KextMaestro()
        self.fetcher = resource_fetcher.ResourceFetcher()
        self.integrity_checker = integrity_checker.IntegrityChecker()
        self.dortania_builds_url = "https://raw.githubusercontent.com/dortania/build-repo/builds/latest.json"
        self.ocbinarydata_url = "https://github.com/acidanthera/OcBinaryData/archive/refs/heads/master.zip"
        self.amd_vanilla_patches_url = "https://raw.githubusercontent.com/laobamac/AMD_Vanilla/refs/heads/master/patches.plist"
        self.aquantia_macos_patches_url = "https://raw.githubusercontent.com/CaseySJ/Aquantia-macOS-Patches/refs/heads/main/CaseySJ-Aquantia-Patch-Sets-1-and-2.plist"
        self.hyper_threading_patches_url = "https://github.com/b00t0x/CpuTopologyRebuild/raw/refs/heads/master/patches_ht.plist"
        self.ock_files_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "OCK_Files")
        self.download_history_file = os.path.join(self.ock_files_dir, "history.json")

    def _load_download_history(self):
        history_data = self.utils.read_file(self.download_history_file)
        return {item["product_name"]: item for item in history_data if item.get("product_name")} if isinstance(history_data, list) else {}
    
    def _save_download_history(self, local_download_history, product_name, product_id, product_url, sha256_hash):
        history_item = {
            "product_name": product_name, 
            "id": product_id,
            "url": product_url,
            "sha256": sha256_hash
        }
        
        self.utils.create_folder(os.path.dirname(self.download_history_file))
        updated_history = {**local_download_history, product_name: history_item}
        sorted_history = sorted(updated_history.values(), key=lambda x: x.get("product_name", ""))
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(self.download_history_file), suffix=".json", delete=False) as history_file:
            temporary_history_path = history_file.name
        try:
            self.utils.write_file(temporary_history_path, sorted_history)
            os.replace(temporary_history_path, self.download_history_file)
        except OSError as error:
            raise OSError("无法保存 {} 的下载记录到 {}：{}".format(product_name, self.download_history_file, error)) from error
        finally:
            if os.path.exists(temporary_history_path):
                os.remove(temporary_history_path)
        local_download_history[product_name] = history_item

    def product_name_for(self, product, kexts=None, macos_version="", known=None):
        """算出下载清单里使用的产品名；下载与元数据必须共用同一套派生规则。"""
        if isinstance(product, dict):
            return product.get("Name")
        name = product.name
        if name == "AirportItlwm":
            version = (macos_version or "")[:2]
            try:
                if all((self.utils.parse_darwin_version("24.0.0") <= self.utils.parse_darwin_version(macos_version),
                        kexts[kext_maestro.kext_data.kext_index_by_name.get("IOSkywalkFamily")].checked,
                        kexts[kext_maestro.kext_data.kext_index_by_name.get("IO80211FamilyLegacy")].checked)):
                    version = "22"
                elif self.utils.parse_darwin_version("23.4.0") <= self.utils.parse_darwin_version(macos_version):
                    version = "23.4"
                elif self.utils.parse_darwin_version("23.0.0") <= self.utils.parse_darwin_version(macos_version):
                    version = "23.0"
            except (TypeError, IndexError, KeyError, ValueError):
                pass
            name += version
        elif name in {"ForbiddenItlwm", "BTLEAdvFixup"}:
            name += (macos_version or "")[:2]
        elif name == "UTBDefault":
            name = "USBToolBox"
        elif not product.download_info and product.github_repo:
            repo = product.github_repo.get("repo")
            if repo and (known is None or name not in known):
                name = repo
        return name

    def _release_info(self, owner, repo):
        """优先用 GitHub 接口读 release（不受页面改版影响），失败再抓页面。"""
        try:
            from STAY_net import net_accel  # noqa: PLC0415 - 引擎初始化后才在 sys.path 中
            data = net_accel._api_latest_release(self.github, owner, repo)
            if data and data.get("assets"):
                return data
        except Exception as exc:  # noqa: BLE001 - 接口不通就走页面
            print("[元数据] {} 接口查询失败：{}".format(repo, exc))
        try:
            return self.github.get_latest_release(owner, repo)
        except Exception as exc:  # noqa: BLE001 - 单个仓库失败不影响其它驱动
            print("[元数据] {} 版本信息暂不可用：{}".format(repo, exc))
            return {}

    def fetch_latest_products_info(self, kexts, download_history=None, macos_version=""):
        print("[元数据] 正在整理驱动版本信息…")
        latest_products = {}
        # 先塞入本机已验证过的缓存与随包附带的地址：断网 / 镜像全挂时仍能拿到驱动。
        local_releases = bundled_release_fallbacks()
        for name, item in (download_history or {}).items():
            local_releases.setdefault(name, item)
        for name, item in local_releases.items():
            if not name or name == "OpenCorePkg" or not item.get("url"):
                continue
            latest_products[name] = {
                "product_name": name,
                "id": item.get("id"),
                "url": item["url"],
                "sha256": item.get("sha256"),
            }

        dortania_builds_data = {}
        try:
            dortania_builds_data = self.fetcher.fetch_and_parse_content(self.dortania_builds_url, "json") or {}
        except Exception as exc:  # noqa: BLE001 - 清单不可用时依赖缓存与接口兜底
            print("[元数据] 在线版本清单暂不可用（{}），改用本机缓存。".format(exc))
        if not isinstance(dortania_builds_data, dict):
            print("[元数据] 在线版本清单格式异常，改用本机缓存。")
            dortania_builds_data = {}

        seen_repos = set()

        def add_product_info(products):
            if isinstance(products, dict):
                products = [products]

            for product in products or []:
                if not product:
                    continue
                name = product.get("product_name")
                if not name:
                    continue
                latest_products[name] = product.copy()

        # 需要查 GitHub releases 的仓库先收集，再并发请求（每个仓库原本要串行发 2 个请求）。
        # 有 download_info 或 Dortania 已有数据的 kext 不触网，直接本地处理。
        github_tasks = {}   # repository -> (owner, repo, name)
        for kext in kexts:
            if not kext.checked:
                continue
            if kext.download_info:
                add_product_info({"product_name": kext.name, **kext.download_info})
                if kext.name == "AMFIPass":
                    latest_products["AMFIPass-b00t0x"] = kext_maestro.kext_data.AMFIPassModDownloadInfo.copy()
            elif kext.github_repo:
                repository = (kext.github_repo["owner"], kext.github_repo["repo"])
                if repository in seen_repos:
                    continue
                name = kext.github_repo.get("repo")
                seen_repos.add(repository)
                if name != "IntelBluetoothFirmware" and name in dortania_builds_data:
                    add_product_info({
                        "product_name": name,
                        "id": dortania_builds_data[name]["versions"][0]["release"]["id"],
                        "url": dortania_builds_data[name]["versions"][0]["links"]["release"],
                        "sha256": dortania_builds_data[name]["versions"][0]["hashes"]["release"]["sha256"]
                    })
                else:
                    github_tasks[repository] = (kext.github_repo.get("owner"),
                                                kext.github_repo.get("repo"), name)

        # 并发查各仓库 latest release；结果在主线程串行 add，避免字典竞态。
        if github_tasks:
            from concurrent.futures import ThreadPoolExecutor, as_completed
            release_results = {}
            with ThreadPoolExecutor(max_workers=min(6, len(github_tasks))) as pool:
                futures = {pool.submit(self._release_info, owner, repo): key
                           for key, (owner, repo, _name) in github_tasks.items()}
                for future in as_completed(futures):
                    key = futures[future]
                    try:
                        release_results[key] = future.result() or {}
                    except Exception as exc:
                        print("[元数据] {} 查询失败：{}".format(key, exc))
                        release_results[key] = {}
            for key, (owner, repo, name) in github_tasks.items():
                add_product_info(release_results.get(key, {}).get("assets"))

        # 官方 acidanthera 稳定版：不使用第三方 fork 或 Dortania 的开发中构建。
        add_product_info(official_opencore_info())

        # 同一个产品可能以 kext 名、仓库名和派生名（UTBDefault → USBToolBox）三种
        # 键出现。下载阶段只查其中一种，缺哪个就补哪个别名，否则会误报"找不到下载信息"。
        for kext in kexts or []:
            if not getattr(kext, "checked", False):
                continue
            keys = []
            for key in (getattr(kext, "name", None),
                        (getattr(kext, "github_repo", None) or {}).get("repo"),
                        self.product_name_for(kext, kexts, macos_version, latest_products)):
                if key and key not in keys:
                    keys.append(key)
            info = next((latest_products[k] for k in keys if k in latest_products), None)
            if not info:
                continue
            for key in keys:
                if key not in latest_products:
                    latest_products[key] = info

        return latest_products


    def move_bootloader_kexts_to_product_directory(self, product_name, working_dir):
        temp_product_dir = os.path.join(working_dir, "extracted")
        if not os.path.isdir(temp_product_dir):
            raise FileNotFoundError("Extracted files for {} are missing: {}".format(product_name, temp_product_dir))

        product_dir = os.path.join(working_dir, "ready")
        backup_dir = os.path.join(working_dir, "previous")
        asset_dir = os.path.join(self.ock_files_dir, product_name)
        try:
            self.utils.create_folder(product_dir)
            if "OpenCore" not in product_name:
                kext_paths = self.utils.find_matching_paths(temp_product_dir, extension_filter=".kext", type_filter="dir")
                for kext_path, _ in kext_paths:
                    if "research" in kext_path.lower() or "debug" in kext_path.lower() or "Contents" in kext_path or not self.kext.process_kext(temp_product_dir, kext_path):
                        continue

                    source_kext_path = os.path.join(temp_product_dir, kext_path)
                    destination_kext_path = os.path.join(product_dir, os.path.basename(kext_path))
                    os.rename(source_kext_path, destination_kext_path)
                if not os.listdir(product_dir):
                    raise ValueError("{} 的包里没有可用的驱动。".format(product_name))
            else:
                source_bootloader_path = os.path.join(temp_product_dir, "X64", "EFI")
                source_config_path = os.path.join(temp_product_dir, "Docs", "Sample.plist")
                if not os.path.isdir(source_bootloader_path) or not os.path.isfile(source_config_path):
                    raise ValueError("{} 的包里缺少 EFI 或示例配置。".format(product_name))
                destination_efi_path = os.path.join(product_dir, "EFI")
                os.rename(source_bootloader_path, destination_efi_path)
                os.replace(source_config_path, os.path.join(destination_efi_path, "OC", "config.plist"))

                ocbinarydata_dir = os.path.join(working_dir, "OcBinaryData", "OcBinaryData-master")
                if os.path.exists(ocbinarydata_dir):
                    background_picker_path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "datasets", "background_picker.icns")
                    for dir_name in os.listdir(ocbinarydata_dir):
                        source_dir = os.path.join(ocbinarydata_dir, dir_name)
                        destination_dir = os.path.join(destination_efi_path, "OC", dir_name)
                        if os.path.isdir(destination_dir):
                            shutil.copytree(source_dir, destination_dir, dirs_exist_ok=True)

                    resources_image_dir = os.path.join(destination_efi_path, "OC", "Resources", "Image")
                    picker_variants = self.utils.find_matching_paths(resources_image_dir, type_filter="dir")
                    for picker_variant, _ in picker_variants:
                        if ".icns" in ", ".join(os.listdir(os.path.join(resources_image_dir, picker_variant))):
                            shutil.copy(background_picker_path, os.path.join(resources_image_dir, picker_variant, "Background.icns"))

                macserial_paths = self.utils.find_matching_paths(temp_product_dir, name_filter="macserial", type_filter="file")
                for macserial_path, _ in macserial_paths:
                    source_macserial_path = os.path.join(temp_product_dir, macserial_path)
                    destination_macserial_path = os.path.join(os.path.dirname(os.path.realpath(__file__)), os.path.basename(macserial_path))
                    shutil.move(source_macserial_path, destination_macserial_path)
                    if os.name != "nt":
                        subprocess.run(["chmod", "+x", destination_macserial_path], check=True)

            self.integrity_checker.generate_folder_manifest(product_dir)
            if os.path.exists(asset_dir):
                os.replace(asset_dir, backup_dir)
            try:
                os.replace(product_dir, asset_dir)
            except OSError:
                if os.path.exists(backup_dir):
                    os.replace(backup_dir, asset_dir)
                raise
        except (OSError, shutil.Error) as error:
            raise OSError("无法把 {} 写入 {}（暂存：{}）：{}".format(product_name, asset_dir, working_dir, error)) from error

        return True
    
    def gather_bootloader_kexts(self, kexts, macos_version):
        print("[准备] 正在整理引导程序与驱动（并行下载）…")
        local_download_history = self._load_download_history()
        latest_products = self.fetch_latest_products_info(
            kexts, local_download_history, macos_version)
        self.utils.create_folder(self.ock_files_dir)

        import threading
        from concurrent.futures import ThreadPoolExecutor, as_completed
        history_lock = threading.Lock()
        seen_products = set()   # 并发下由调度器统一维护，worker 只读判断

        products = [p for p in (kexts + [{'Name': 'OpenCorePkg'}])
                    if isinstance(p, dict) or p.checked]
        # 6 并发与 net_accel MAX_WORKERS 一致；再高会触发镜像限流。
        max_workers = min(6, max(1, len(products)))
        errors = []
        skipped = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(self._gather_one_product, p, kexts, macos_version,
                            latest_products, local_download_history, history_lock,
                            seen_products): p
                for p in products
            }
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception as exc:
                    p = futures[future]
                    name = p.name if not isinstance(p, dict) else p.get('Name')
                    # 引导程序是必需项，失败就中止；单个驱动源失效只跳过它，
                    # 其余驱动照常生成 EFI，不让一个已下线的仓库毁掉整次构建。
                    if isinstance(p, dict):
                        errors.append('{}: {}'.format(name, exc))
                        continue
                    p.checked = False
                    if name not in skipped:
                        skipped.append(name)
                    print("  [跳过] {}：暂不可用（{}）。".format(name, exc))
        if errors:
            raise RuntimeError('引导程序下载失败：' + '; '.join(errors))
        if skipped:
            print("  [提示] {} 个驱动未写入 EFI，可稍后手动放入 EFI/OC/Kexts。".format(len(skipped)))
        return skipped

    def _gather_one_product(self, product, kexts, macos_version, latest_products,
                            local_download_history, history_lock, seen_products):
        """单个产品的下载 worker：派生名 → 缓存校验 → 下载 → 解压 → 落盘。
        每个 worker 用独立 working_dir，除 download_history 外无共享状态。
        """
        if not isinstance(product, dict) and not product.checked:
            return True

        product_name = self.product_name_for(
            product, kexts, macos_version, latest_products)
        bundle_name = product.name if not isinstance(product, dict) else product.get("Name")

        if bundle_name == "AirportRTW89":
            bundle_name = "AirPort_RTW89"
        elif bundle_name == "AMFIPass" and any(
                kext.checked and kext.name == "WhateverXe" for kext in kexts):
            product_name = "AMFIPass-b00t0x"
        elif bundle_name == "Feixiao":
            bundle_name = "rtw88"
        elif isinstance(bundle_name, str) and bundle_name.startswith("Ath3kBT"):
            product_name = "Ath3kBT"

        product_info = latest_products.get(product_name)

        if product_info is None:
            raise DownloadInfoError(product_name)

        if not isinstance(product, dict):
            product.source_path = os.path.join(self.ock_files_dir, product_name, bundle_name + ".kext")

        product_id = product_info.get("id")
        product_download_url = product_info.get("url")
        sha256_hash = product_info.get("sha256")

        if not product_download_url:
            raise DownloadInfoError(product_name, "{} 的下载地址为空。".format(product_name))

        with history_lock:
            if product_name in seen_products:
                return True
            seen_products.add(product_name)

        history_item = local_download_history.get(product_name)
        asset_dir = os.path.join(self.ock_files_dir, product_name)
        manifest_path = os.path.join(asset_dir, "manifest.json")

        if history_item is not None and all(product_info.get(key) == history_item.get(key) for key in ("id", "url", "sha256")):
            folder_is_valid, _ = self.integrity_checker.verify_folder_integrity(asset_dir, manifest_path)

            if folder_is_valid and self.utils.read_file(manifest_path):
                print("  [缓存] {} 已是最新版本。".format(product_name))
                return True

        local_file = product_info.get("local_file")
        if local_file and os.path.isfile(local_file):
            print("  [内置] {} 使用随程序附带的官方包。".format(product_name))
        else:
            action = "更新" if history_item is not None else "下载"
            print("  [{}] {} …".format(action, product_name))
        print("")

        working_dir = tempfile.mkdtemp(prefix=".stay_engine-", dir=self.ock_files_dir)
        saved = False
        try:
            zip_path = os.path.join(working_dir, "download.zip")
            if local_file and os.path.isfile(local_file):
                shutil.copyfile(local_file, zip_path)
                with open(zip_path, "rb") as fh:
                    digest = hashlib.file_digest(fh, "sha256").hexdigest()
                if sha256_hash and digest.lower() != str(sha256_hash).lower():
                    raise RuntimeError("内置包 {} 未通过完整性校验。".format(product_name))
            elif not self.fetcher.download_and_save_file(product_download_url, zip_path, sha256_hash):
                raise RuntimeError("{} 下载失败，原有缓存已保留。".format(product_name))

            extracted_dir = os.path.join(working_dir, "extracted")
            self.utils.extract_zip_file(zip_path, extracted_dir)

            dirs_to_scan = [extracted_dir]
            while dirs_to_scan:
                current_dir = dirs_to_scan.pop()
                if not os.path.isdir(current_dir):
                    continue

                for item in os.listdir(current_dir):
                    item_path = os.path.join(current_dir, item)
                    if os.path.isdir(item_path):
                        dirs_to_scan.append(item_path)
                    elif item.lower().endswith(".zip"):
                        self.utils.extract_zip_file(item_path)
                        os.remove(item_path)
                        dirs_to_scan.append(os.path.splitext(item_path)[0])

            if "OpenCore" in product_name:
                oc_binary_data_zip_path = os.path.join(working_dir, "OcBinaryData.zip")
                bundled_ocbd = bundled_ocbinarydata_path()
                if bundled_ocbd:
                    print("  [内置] 图形资源包已在本地。")
                    shutil.copyfile(bundled_ocbd, oc_binary_data_zip_path)
                else:
                    print("  [下载] 图形资源包 …")
                    if not self.fetcher.download_and_save_file(self.ocbinarydata_url, oc_binary_data_zip_path):
                        raise RuntimeError("图形资源包下载失败。")
                print("")

                self.utils.extract_zip_file(oc_binary_data_zip_path)

            saved = self.move_bootloader_kexts_to_product_directory(product_name, working_dir)
            with history_lock:
                self._save_download_history(local_download_history, product_name, product_id, product_download_url, sha256_hash)
        finally:
            if saved or not os.path.exists(os.path.join(working_dir, "previous")):
                shutil.rmtree(working_dir, ignore_errors=True)

        return True

    def get_kernel_patches(self, patches_name, patches_url):
        try:
            response = self.fetcher.fetch_and_parse_content(patches_url, "plist")

            return response["Kernel"]["Patch"]
        except:
            print("  [提示] {} 暂时无法下载，请稍后重试或手动应用。".format(patches_name))
            self.utils.request_input()
            return []
        
    def gather_hardware_sniffer(self):
        if os_name != "Windows":
            return

        print("[准备] 正在检查硬件采集组件…")

        PRODUCT_NAME = "Hardware-Sniffer-CLI.exe"
        REPO_OWNER = "lzhoang2801"
        REPO_NAME = "Hardware-Sniffer"

        destination_path = os.path.join(os.path.dirname(os.path.realpath(__file__)), PRODUCT_NAME)
        
        latest_release = self._release_info(REPO_OWNER, REPO_NAME) or {}
        
        product_id = None
        product_download_url = None
        sha256_hash = None

        asset_name = PRODUCT_NAME.split('.')[0]
        for asset in latest_release.get("assets", []):
            if asset.get("product_name") == asset_name:
                product_id = asset.get("id")
                product_download_url = asset.get("url")
                sha256_hash = asset.get("sha256")
                break

        if not all([product_id, product_download_url, sha256_hash]):
            print("  [提示] {} 的发布信息暂不可用，请稍后重试。".format(PRODUCT_NAME))
            self.utils.request_input()
            raise RuntimeError("{} 的发布信息暂不可用。".format(PRODUCT_NAME))
        local_download_history = self._load_download_history()

        history_item = local_download_history.get(PRODUCT_NAME)
        
        if history_item is not None:
            is_latest_id = (product_id == history_item.get("id"))
            
            file_is_valid = False
            if os.path.exists(destination_path):
                local_hash = self.integrity_checker.get_sha256(destination_path)
                file_is_valid = (sha256_hash == local_hash)

            if is_latest_id and file_is_valid:
                print("  [缓存] {} 已是最新版本。".format(PRODUCT_NAME))
                return destination_path

        print("  [{}] {} …".format("更新" if history_item is not None else "下载", PRODUCT_NAME))
        if not self.fetcher.download_and_save_file(product_download_url, destination_path, sha256_hash):
            print("  [提示] 可前往 https://github.com/{}/{} 手动下载 {}。".format(
                REPO_OWNER, REPO_NAME, PRODUCT_NAME))
            self.utils.request_input()
            raise RuntimeError("{} 下载失败。".format(PRODUCT_NAME))

        self._save_download_history(local_download_history, PRODUCT_NAME, product_id, product_download_url, sha256_hash)
        
        return destination_path
