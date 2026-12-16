"""编辑任意 OpenCore config.plist：读取可编辑项 + 保存用户改动。

借鉴 RapidEFI-Tool 的「加工 EFI」思路（把常用配置项图形化），但不依赖它的
configModel —— 本工具生成的 EFI 来自 STAY EFI 引擎，是原生 config.plist。
这里直接解析 plistlib，把常用项规范化成 JSON 给 WinUI 展示，保存时按原类型写回。

CLI（cwd = engine 目录）::

    python efi_editor.py inspect --efi <EFI 根目录或 OC 目录> --json <输出路径>
    python efi_editor.py save --efi <同上> --patch <JSON 路径> --json <结果路径>

patch JSON 结构（只需要包含要改的键）::

    {
      "boot_args": "-v debug=0x100",
      "booter_quirks": {"SetupVirtualMap": false, "DevirtualiseMmio": true},
      "security": {"SecureBootModel": "Disabled", "DmgLoading": "Signed"},
      "apfs": {"JumpstartHotPlug": true},
      "kexts": {"WhateverGreen.kext": false},
      "acpi": {"SSDT-EC.aml": true},
      "drivers": {"OpenRuntime.efi": true},
      "optional_drivers": {"NootRX": true, "WhateverGreen": false},
      "smbios": {"Model": "MacPro7,1"}
    }

所有改动前自动备份为 config.plist.pre-edit。勾选「可选驱动」时，若 EFI 里
还没有对应 kext，会从官方发布源下载并解压到 EFI/OC/Kexts，再写入 Kernel>Add；
下载失败只提示，不写入不存在的路径（OpenCore 会因此报错）。
"""
import argparse
import base64
import concurrent.futures
import datetime
import json
import os
import plistlib
import shutil
import sys
import tempfile
import threading
import urllib.request
import zipfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"

# 卡 EXITBS 时最常需要切换的 Booter quirk，附官方说明供界面提示。
BOOTER_QUIRKS = {
    "AvoidRuntimeDefrag": "修复内存重定位导致的启动失败，多数机器保持开启",
    "DevirtualiseMmio": "MMIO 空间问题；TRx40 需开、X99 需关，配合 MmioWhitelist",
    "EnableSafeModeSlide": "UEFI 固件通常需要开启",
    "EnableWriteUnprotector": "旧固件（不支持 MATs）开启；2018+ 新固件通常关闭",
    "ProtectMemoryRegions": "Chromebook / Google 主板需要开启",
    "ProtectUefiServices": "部分 400 系及更新 Intel 芯片组需要开启",
    "ProvideCustomSlide": "UEFI 固件通常需要开启",
    "RebuildAppleMemoryMap": "2018+ 支持 MATs 的固件开启，与 EnableWriteUnprotector 相反",
    "SetupVirtualMap": "多数固件需要开启；Ice Lake / Comet Lake / B550 / A520 / TRx40 需关闭",
    "SyncRuntimePermissions": "AMD 平台与部分 Intel 600/700 系需要开启",
    "ForceExitBootServices": "ForceExitBootServices 报错时开启（部分新固件）",
    "SignalAppleOS": "部分 Thunderbolt / Apple 设备需要开启",
}

SECURITY_KEYS = {
    "SecureBootModel": "Default / Disabled；非 Apple 硬件装机阶段用 Disabled",
    "DmgLoading": "Signed / Any / Disabled；配合 SBM Disabled 用 Signed",
    "Vault": "Optional / Secure / Basic",
    "ScanPolicy": "0 = 允许所有设备；改动前确认能进恢复",
    "ApECID": "非 0 时启用个性化安全启动，普通用户保持 0",
}

APFS_KEYS = {
    "EnableJumpstart": "APFS 恢复镜像加载；macOS 25+ STAY 引擎会关闭",
    "JumpstartHotPlug": "官方针对 EB|LD:OFS Err(0xE) 的修复项",
    "GlobalConnect": "较新固件可能需要开启以识别 NVMe",
}

KEXT_HINTS = {
    "WhateverGreen.kext": "Tahoe 26 上 AMD 平台安装期需禁用；Intel 核显不要禁用",
    "AppleMCEReporterDisabler.kext": "AMD 平台必需；Intel 不要加",
    "USBMap.kext": "USB 端口映射，用工具「USB 定制」页生成",
    "Lilu.kext": "多数显卡/声卡驱动依赖，通常不要禁用",
    "VirtualSMC.kext": "传感器/电源管理依赖，通常不要禁用",
}

# 可选驱动：常见第三方 kext，勾选即切换 Kernel>Add 里对应项的 Enabled。
# 只列 STAY 引擎/ 本工具生态实际会用到的，不列没有可靠来源的项目。
# name 是 BundlePath 的前缀（kext 名），note 给界面提示。
OPTIONAL_DRIVERS = (
    ("NootRX", "NootRX.kext", "AMD RDNA2（RX 6000 系）显卡驱动；与 WhateverGreen 二选一"),
    ("WhateverGreen", "WhateverGreen.kext", "通用显卡驱动；Intel 核显 / NVIDIA 老卡依赖，AMD RDNA2 改用 NootRX"),
    ("AppleALC", "AppleALC.kext", "声卡驱动，配合 layout-id 注入；多数机器需要"),
    ("VirtualSMC", "VirtualSMC.kext", "传感器与电源管理，替代 FakeSMC，不要与 FakeSMC 同时启用"),
    ("NVMeFix", "NVMeFix.kext", "第三方 NVMe 功耗/休眠修正，nvme 不掉盘时可关"),
    ("Lilu", "Lilu.kext", "多数驱动插件的基座，一般不要禁用"),
    ("RestrictEvents", "RestrictEvents.kext", "屏蔽不受支持的 CPU/机型告警，AMD 平台常用"),
    ("CPUFriend", "CPUFriend.kext", "CPU 电源管理（需配套 CPUFriendDataProvider）"),
    ("IntelBTPatcher", "IntelBTPatcher.kext", "Intel 蓝牙固件修正，配合 BlueToolFixup"),
    ("BlueToolFixup", "BlueToolFixup.kext", "蓝牙协议修正，Intel / 部分博通蓝牙需要"),
    ("AirportBrcmFixup", "AirportBrcmFixup.kext", "博通 Wi-Fi 修正；用 SimpleBCM 时不需要"),
    ("USBMap", "USBMap.kext", "USB 端口映射，用工具「USB 定制」页生成后再启用"),
)

# 可选驱动的官方发布源。与 STAY EFI 引擎/datasets/kext_data.py 保持一致：
# acidanthera 系列走 GitHub latest release，NootRX 走其官方 Gitea + GitHub 镜像。
# 不提供可靠发布源的（USBMap 需本机 USB 定制生成）只提示，不凭空下载。
OPTIONAL_DOWNLOADS = {
    "Lilu": {"owner": "acidanthera", "repo": "Lilu"},
    "VirtualSMC": {"owner": "acidanthera", "repo": "VirtualSMC"},
    "WhateverGreen": {"owner": "acidanthera", "repo": "WhateverGreen"},
    "AppleALC": {"owner": "acidanthera", "repo": "AppleALC"},
    "NVMeFix": {"owner": "acidanthera", "repo": "NVMeFix"},
    "RestrictEvents": {"owner": "acidanthera", "repo": "RestrictEvents"},
    "CPUFriend": {"owner": "acidanthera", "repo": "CPUFriend"},
    "AirportBrcmFixup": {"owner": "acidanthera", "repo": "AirportBrcmFixup"},
    "BlueToolFixup": {"owner": "acidanthera", "repo": "BrcmPatchRAM"},
    "IntelBTPatcher": {"owner": "lshbluesky", "repo": "IntelBluetoothFirmware"},
    "NootRX": {
        "urls": (
            "https://git.chefkiss.dev/api/packages/AppleHax/generic/NootRX/nightly/Artifacts.zip",
            "https://github.com/kimichiii/NootRX/releases/download/nightly/NootRX-1.0.0-RELEASE.zip",
        )
    },
    "USBMap": None,
}

# Lilu 插件的基座依赖：用户勾选插件时一并装好，避免出现「kext 加进去了但没依赖」。
OPTIONAL_DEPENDENCIES = {
    "NootRX": ("Lilu",),
    "WhateverGreen": ("Lilu",),
    "AppleALC": ("Lilu",),
    "VirtualSMC": ("Lilu",),
    "NVMeFix": ("Lilu",),
    "RestrictEvents": ("Lilu",),
    "CPUFriend": ("Lilu",),
    "AirportBrcmFixup": ("Lilu",),
    "BlueToolFixup": ("Lilu",),
    "IntelBTPatcher": ("Lilu",),
}

# 常用 boot-args，供界面做成勾选；值为空表示只需存在。
BOOT_ARG_OPTIONS = {
    "-v": "跑码：启动时显示详细日志，出问题时打开",
    "debug=0x100": "输出调试日志到文件",
    "keepsyms=1": "内核崩溃时保留符号，便于定位",
    "-igfxvesa": "强制 VESA 帧缓冲，会丢失核显加速，一般不要开",
    "-wegnoigpu": "禁用 WhateverGreen 的核显驱动（用独显时）",
    "npci=0x2000": "旧平台 PCI 路由问题，配合 0x3000 二选一测试",
    "npci=0x3000": "同上，按机器择一",
    "amfi=0x80": "放宽 AMFI 校验，第三方显卡驱动可能需要",
    "amfipassbeta=1": "AMFIPass 驱动配套参数",
    "lilubetaall=1": "让 Lilu 在 beta 系统上运行",
    "csr-active-config": "SIP 由 NVRAM 的 csr-active-config 控制，不写在这里",
}


def find_config(root):
    for rel in (("EFI", "OC", "config.plist"), ("OC", "config.plist"), ("config.plist",)):
        path = os.path.join(root, *rel)
        if os.path.isfile(path):
            return path
    raise RuntimeError("在 {} 下找不到 EFI/OC/config.plist".format(root))


def load_config(path):
    with open(path, "rb") as fh:
        return plistlib.load(fh)


def save_config(path, cfg):
    with open(path, "wb") as fh:
        plistlib.dump(cfg, fh)


def _boot_args(cfg):
    return str((cfg.get("NVRAM", {}).get("Add", {}).get(BOOT_GUID) or {}).get("boot-args") or "")


def _entries(cfg, section, path_key):
    """返回 [(标识, 当前 Enabled, 路径)]，path 用于精确定位写回。"""
    items = (cfg.get(section) or {}).get(path_key) or []
    out = []
    for index, entry in enumerate(items):
        if not isinstance(entry, dict):
            continue
        ident = str(entry.get("BundlePath") or entry.get("Path") or entry.get("Comment") or "#{}".format(index))
        out.append((ident, entry.get("Enabled") is True, index))
    return out


def inspect(args):
    path = find_config(os.path.abspath(args.efi))
    cfg = load_config(path)
    boot = cfg.get("Booter", {}).get("Quirks") or {}
    sec = cfg.get("Misc", {}).get("Security") or {}
    apfs = cfg.get("UEFI", {}).get("APFS") or {}
    pi = cfg.get("PlatformInfo", {}).get("Generic") or {}
    nvram = (cfg.get("NVRAM", {}).get("Add", {}).get(BOOT_GUID) or {})

    args_list = _boot_args(cfg).split()
    # 现有 kext 的启用状态，供「可选驱动」分组显示（未安装也显示，方便对照）
    kext_status = {ident: enabled for ident, enabled, _ in _entries(cfg, "Kernel", "Add")}
    optional = []
    for key, kext, note in OPTIONAL_DRIVERS:
        matched = next((ident for ident in kext_status if ident.startswith(kext)), None)
        optional.append({
            "key": key,
            "kext": kext,
            "note": note,
            "installed": bool(matched),
            "enabled": bool(kext_status.get(matched, False)) if matched else False,
        })
    result = {
        "ok": True,
        "config": path,
        "boot_args": _boot_args(cfg),
        "boot_arg_options": [
            {"flag": flag, "enabled": flag in args_list, "note": note}
            for flag, note in BOOT_ARG_OPTIONS.items()
        ],
        "booter_quirks": [
            {"key": key, "enabled": boot.get(key) is True, "note": note}
            for key, note in BOOTER_QUIRKS.items()
            if key in boot
        ],
        "security": {
            key: {"value": _plain(sec.get(key)), "note": note}
            for key, note in SECURITY_KEYS.items()
            if key in sec
        },
        "apfs": {
            key: {"enabled": apfs.get(key) is True, "note": note}
            for key, note in APFS_KEYS.items()
            if key in apfs
        },
        "kexts": [
            {"name": ident, "enabled": enabled, "note": KEXT_HINTS.get(ident, "")}
            for ident, enabled, _ in _entries(cfg, "Kernel", "Add")
        ],
        "acpi": [
            {"name": ident, "enabled": enabled}
            for ident, enabled, _ in _entries(cfg, "ACPI", "Add")
        ],
        "drivers": [
            {"name": ident, "enabled": enabled}
            for ident, enabled, _ in _entries(cfg, "UEFI", "Drivers")
        ],
        "optional_drivers": optional,
        "smbios": {
            "Model": _plain(pi.get("SystemProductName")),
            "BoardID": _plain(pi.get("SystemBoardProduct")),
        },
        "csr_active_config": (nvram.get("csr-active-config") or b"").hex() if isinstance(nvram.get("csr-active-config"), bytes) else str(nvram.get("csr-active-config") or ""),
        "has_usbmap": any(ident.startswith("USBMap.kext") for ident, _, _ in _entries(cfg, "Kernel", "Add")),
    }
    return result


def _plain(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def _as_bool(value):
    """字符串 'false'/'0'/'no' 必须转成 False，否则 bool('false')==True 会写反开关。"""
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(value)


def _bool_patch(cfg, section, subsection, key, value):
    holder = cfg.setdefault(section, {}).setdefault(subsection, {})
    target = _as_bool(value)
    if key not in holder or bool(holder[key]) != target:
        holder[key] = target
        return True
    return False


def _log(message):
    # 走引擎stdout，EngineRunner 会把它作为实时进度显示在界面上。
    print("[EFI 编辑] {}".format(message), flush=True)


def _http_get(url, download=False):
    """经 net_accel 的镜像回退读取 URL；返回 bytes。"""
    from STAY_net import net_accel  # noqa: PLC0415 - 只有真正下载时才加载加速模块

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) STAY-hackintosh/1.0",
        "Accept": "application/octet-stream" if download else "application/json",
    }
    request = urllib.request.Request(url, headers=headers)
    timeout = 60 if download else 12
    with net_accel._accelerated_urlopen(request, timeout=timeout) as response:
        content_type = (response.headers.get("Content-Type") or "") if hasattr(response, "headers") else ""
        if "text/html" in content_type.lower():
            raise RuntimeError("节点返回网页而非文件内容")
        data = response.read()
    if download and not (data[:2] == b"PK" and data[2:4] in (b"\x03\x04", b"\x05\x06", b"\x07\x08")):
        raise RuntimeError("下载内容不是 zip 文件")
    return data


def _resolve_download_urls(key):
    """把可选驱动名解析成一个或多个官方下载地址。"""
    source = OPTIONAL_DOWNLOADS.get(key)
    if not source:
        return []
    if source.get("urls"):
        return list(source["urls"])

    try:
        from STAY_net import net_accel  # noqa: PLC0415
        owner, repo = source["owner"], source["repo"]
        path = "/repos/{}/{}/releases/latest".format(owner, repo)
        release = net_accel._github_api(path)
    except Exception as error:  # noqa: BLE001 - 断网时降级为提示
        _log("读取 {} 发布信息失败：{}".format(key, error))
        return []

    bundle = OPTIONAL_MAP.get(key, "")
    wanted = os.path.splitext(bundle)[0].lower()  # 例如 BlueToolFixup / IntelBTPatcher
    assets = []
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        upper = name.upper()
        url = str(asset.get("browser_download_url") or "")
        if not url or not name.lower().endswith(".zip"):
            continue
        if "DEBUG" in upper or "RESEARCH" in upper or "SOURCE" in upper:
            continue
        score = 0
        # 多 kext 仓库（BrcmPatchRAM / IntelBluetoothFirmware）里 release 含多个
        # 独立 zip，必须优先选名字里真正包含目标 kext 的那个，不能按 repo 名猜。
        if wanted and wanted in name.lower():
            score += 5
        if name.lower().startswith(source["repo"].lower() + "-"):
            score += 1
        if "RELEASE" in upper:
            score += 2
        assets.append((score, url))
    if not assets:
        _log("{} 的最新发布里没有可用的 RELEASE.zip".format(key))
        return []
    assets.sort(key=lambda item: item[0], reverse=True)
    # 返回多个候选：首选资产不含目标 kext 时还能回退，避免安装直接失败。
    return [url for _, url in assets[:4]]


# 一次 save 里多个可选驱动并发预下载：先把结果按 key 存进这个缓存，
# 安装阶段再串行落地（保持依赖顺序与 config 一致性），命中缓存就不重复下载。
_download_cache = {}
_download_cache_lock = threading.Lock()


def _download_kext_zip(key, urls):
    with _download_cache_lock:
        cached = _download_cache.get(key)
    if cached is not None:
        _log("使用已下载缓存：{}".format(key))
        return cached
    last_error = None
    for url in urls:
        try:
            _log("下载 {}：{}".format(key, url))
            result = (_http_get(url, download=True), url)
            with _download_cache_lock:
                _download_cache[key] = result
            return result
        except Exception as error:  # noqa: BLE001 - 逐节点回退
            last_error = error
            _log("  {} 下载失败：{}".format(key, error))
    raise RuntimeError("无法下载 {}：{}".format(key, last_error or "没有可用地址"))


def _prefetch_optional_drivers(keys):
    """并发预下载所有待装可选驱动的 zip；慢的网络操作并行做，失败的留给安装阶段报错。
    key 列表来自 optional_patch，这里只解析地址并下载，不碰 config/plist。"""
    jobs = []
    for key in keys:
        if key in _download_cache:
            continue
        try:
            urls = _resolve_download_urls(key)
        except Exception:  # noqa: BLE001 - 解析失败交给安装阶段报告
            urls = []
        if urls:
            jobs.append((key, urls))
    if not jobs:
        return
    _log("并发预下载 {} 个可选驱动…".format(len(jobs)))

    def fetch(item):
        key, urls = item
        try:
            return key, _download_kext_zip(key, urls)
        except Exception as error:  # noqa: BLE001 - 让安装阶段重试并给出完整报错
            _log("  {} 预下载失败：{}".format(key, error))
            return key, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
        for key, result in pool.map(fetch, jobs):
            if result is not None:
                with _download_cache_lock:
                    _download_cache[key] = result


def _extract_kext_from_zip_path(zip_path, bundle_name, dest_root):
    """从 zip 中找出 bundle_name.kext 并复制到 dest_root，返回 Kernel>Add 项。"""
    with zipfile.ZipFile(zip_path) as archive:
        names = [name.replace("\\", "/") for name in archive.namelist()]
        roots = []
        for name in names:
            lowered = name.lower()
            marker = ".kext"
            index = lowered.find(marker)
            if index < 0:
                continue
            root = name[:index + len(marker)]
            if os.path.basename(root).lower() != bundle_name.lower():
                continue
            upper = root.upper()
            if "DEBUG" in upper or "RESEARCH" in upper:
                continue
            if root not in roots:
                roots.append(root)
        if not roots:
            return None

        root = sorted(roots, key=len)[0]
        dest = os.path.join(dest_root, bundle_name)
        os.makedirs(dest, exist_ok=True)
        prefix = root.rstrip("/") + "/"
        copied = 0
        for name in names:
            if not name.startswith(prefix):
                continue
            rel = name[len(prefix):]
            if not rel:
                continue
            parts = [part for part in rel.split("/") if part and part != "."]
            # 下载经第三方镜像中转：必须防 Zip-Slip，不能让 zip 里的 ../ 写到
            # EFI/OC/Kexts 外面去。
            if ".." in parts:
                raise RuntimeError("压缩包包含非法路径：{}".format(name))
            target = os.path.join(dest, *parts)
            if os.path.commonpath([os.path.abspath(dest), os.path.abspath(target)]) != os.path.abspath(dest):
                raise RuntimeError("压缩包路径越界：{}".format(name))
            if name.endswith("/"):
                os.makedirs(target, exist_ok=True)
                continue
            parent = os.path.dirname(target)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with archive.open(name) as source, open(target, "wb") as handle:
                shutil.copyfileobj(source, handle)
            copied += 1
        if copied == 0:
            return None

    plist_path = os.path.join(dest, "Contents", "Info.plist")
    executable = ""
    if os.path.isfile(plist_path):
        try:
            with open(plist_path, "rb") as handle:
                info = plistlib.load(handle)
            executable = str(info.get("CFBundleExecutable") or "")
        except Exception:  # noqa: BLE001 - 信息缺失不阻断安装
            executable = ""
    executable_path = ""
    if executable and os.path.isfile(os.path.join(dest, "Contents", "MacOS", executable)):
        executable_path = "Contents/MacOS/{}".format(executable)
    return {
        "Arch": "Any",
        "BundlePath": bundle_name,
        "Comment": "",
        "Enabled": True,
        "ExecutablePath": executable_path,
        "MaxKernel": "",
        "MinKernel": "",
        "PlistPath": "Contents/Info.plist" if os.path.isfile(plist_path) else "",
    }


def _install_kext_from_bytes(zip_bytes, bundle_name, dest_root, depth=0):
    if depth > 3:
        raise RuntimeError("压缩包嵌套层级过深")
    handle = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    temp_path = handle.name
    try:
        with handle:  # 先显式关闭，Windows 上才能再次打开同一个文件解压
            handle.write(zip_bytes)
        entry = _extract_kext_from_zip_path(temp_path, bundle_name, dest_root)
        if entry:
            return entry
        # 有些发布包是「外层 zip 套内层 zip」，再往里找一层。
        with zipfile.ZipFile(temp_path) as archive:
            for name in archive.namelist():
                if not name.lower().endswith(".zip"):
                    continue
                entry = _install_kext_from_bytes(archive.read(name), bundle_name, dest_root, depth + 1)
                if entry:
                    return entry
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
    raise RuntimeError("压缩包里找不到 {}".format(bundle_name))


def _install_optional_kext(key, enabled, cfg, kexts_dir, changes,
                           installed, failed, missing, explicit, visiting):
    """把单个可选驱动落地。返回 True 表示就绪，False 表示安装失败。"""
    if key in visiting:
        return True  # 只防依赖环，不去重：用户显式值必须能被后续项重新处理
    visiting.add(key)
    try:
        kext = OPTIONAL_MAP.get(key)
        if not kext:
            return True

        entries = cfg.setdefault("Kernel", {}).setdefault("Add", [])

        def same_bundle(path):
            # BundlePath 允许写成 Kexts/Lilu.kext，必须按 basename 匹配，
            # 否则会重复 append 同一条 kext，OpenCore 可能重复加载。
            return os.path.basename(str(path or "").replace("\\", "/")).lower() == kext.lower()

        target = next((entry for entry in entries
                       if isinstance(entry, dict) and same_bundle(entry.get("BundlePath"))), None)

        if not enabled:
            if target is not None and target.get("Enabled") is not False:
                target["Enabled"] = False
                changes.append("可选驱动 {} ({}) = False".format(key, kext))
            return True

        if target is not None:
            if target.get("Enabled") is not True:
                target["Enabled"] = True
                changes.append("可选驱动 {} ({}) = True".format(key, kext))
            return True

        # 依赖先装：Lilu 插件没有 Lilu 不会工作。用户显式禁用的依赖不能被覆盖，
        # 此时宁可不装插件，也不要写出一个必然加载失败的 EFI。
        for dependency in OPTIONAL_DEPENDENCIES.get(key, ()):
            if dependency == key:
                continue
            if explicit.get(dependency) is False:
                failed.append("{} ({})：依赖 {} 被显式禁用，未安装".format(key, kext, dependency))
                return False
            if not _install_optional_kext(dependency, True, cfg, kexts_dir, changes,
                                          installed, failed, missing, explicit, visiting):
                failed.append("{} ({})：依赖 {} 安装失败，未安装".format(key, kext, dependency))
                return False

        urls = _resolve_download_urls(key)
        if not urls:
            missing.append("{} ({})：没有可用的官方发布源；请手动放入 EFI/OC/Kexts".format(key, kext))
            return False
        try:
            zip_bytes, _ = _download_kext_zip(key, urls)
            os.makedirs(kexts_dir, exist_ok=True)
            entry = _install_kext_from_bytes(zip_bytes, kext, kexts_dir)
            entries.append(entry)
            changes.append("已安装并启用 {} ({})".format(key, kext))
            installed.append("{} ({})".format(key, kext))
            return True
        except Exception as error:  # noqa: BLE001 - 失败只提示，不写坏 config
            failed.append("{} ({})：{}".format(key, kext, error))
            return False
    finally:
        visiting.discard(key)


OPTIONAL_MAP = {key: kext for key, kext, _ in OPTIONAL_DRIVERS}


def save(args):
    path = find_config(os.path.abspath(args.efi))
    with open(args.patch, encoding="utf-8-sig") as fh:
        patch = json.load(fh)
    cfg = load_config(path)

    backup = path + ".pre-edit"
    # 只在首次修改时备份，重复保存不能把「最初版本」覆盖掉。
    if not os.path.exists(backup):
        shutil.copy2(path, backup)
    changes = []

    # boot-args：整串替换（界面已把勾选结果拼好）
    if "boot_args" in patch:
        nvram_add = cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(BOOT_GUID, {})
        before = str(nvram_add.get("boot-args") or "")
        after = str(patch["boot_args"] or "")
        if before != after:
            nvram_add["boot-args"] = after
            changes.append("boot-args: {} → {}".format(before or "(空)", after or "(空)"))

    for key, value in (patch.get("booter_quirks") or {}).items():
        if _bool_patch(cfg, "Booter", "Quirks", key, value):
            changes.append("Booter/{} = {}".format(key, bool(value)))

    for key, value in (patch.get("security") or {}).items():
        holder = cfg.setdefault("Misc", {}).setdefault("Security", {})
        # 2.7.1：按现有值的类型写回，避免 UI 传字符串 "true"/"0" 写坏 plist 让 OpenCore 拒绝启动。
        # 布尔键（AllowSetDefault 等）走 _bool_patch；其余按现有值类型强制转换。
        bool_keys = {"AllowSetDefault", "EnablePassword", "AuthRestart", "ExposeSensitiveData",
                     "BlacklistAppleUpdate"}
        if key in bool_keys:
            if _bool_patch(cfg, "Misc", "Security", key, value):
                changes.append("Security/{} = {}".format(key, bool(value)))
            continue
        coerced = value
        if key in holder:
            old = holder[key]
            if isinstance(old, bool):
                coerced = str(value).lower() in ("true", "1", "yes")
            elif isinstance(old, int):
                try:
                    coerced = int(value)
                except (TypeError, ValueError):
                    coerced = old
            elif isinstance(old, str):
                coerced = str(value)
        if key not in holder or holder[key] != coerced:
            before = _plain(holder.get(key))
            holder[key] = coerced
            changes.append("Security/{}: {} → {}".format(key, before, coerced))

    for key, value in (patch.get("apfs") or {}).items():
        if _bool_patch(cfg, "UEFI", "APFS", key, value):
            changes.append("APFS/{} = {}".format(key, bool(value)))

    for ident, enabled in (patch.get("kexts") or {}).items():
        for entry in cfg.setdefault("Kernel", {}).get("Add") or []:
            if str(entry.get("BundlePath") or "") == ident:
                if bool(entry.get("Enabled")) != bool(enabled):
                    entry["Enabled"] = bool(enabled)
                    changes.append("Kext {} = {}".format(ident, bool(enabled)))
                break

    for ident, enabled in (patch.get("acpi") or {}).items():
        for entry in cfg.setdefault("ACPI", {}).get("Add") or []:
            if str(entry.get("Path") or "") == ident:
                if bool(entry.get("Enabled")) != bool(enabled):
                    entry["Enabled"] = bool(enabled)
                    changes.append("ACPI {} = {}".format(ident, bool(enabled)))
                break

    for ident, enabled in (patch.get("drivers") or {}).items():
        for entry in cfg.setdefault("UEFI", {}).get("Drivers") or []:
            if str(entry.get("Path") or "") == ident:
                if bool(entry.get("Enabled")) != bool(enabled):
                    entry["Enabled"] = bool(enabled)
                    changes.append("Driver {} = {}".format(ident, bool(enabled)))
                break

    # 可选驱动：已存在就切换 Enabled；未安装就从官方源下载并写入 Kernel>Add。
    # 下载失败只提示，不写入不存在的路径（OpenCore 会因此报错）。
    kexts_dir = os.path.join(os.path.dirname(path), "Kexts")
    installed_optional = []
    failed_optional = []
    missing_optional = []
    optional_patch = {str(key): bool(value) for key, value in (patch.get("optional_drivers") or {}).items()}
    # NootRX 与 WhateverGreen 冲突，同时勾选时保留 NootRX。
    if optional_patch.get("NootRX") and optional_patch.get("WhateverGreen"):
        optional_patch["WhateverGreen"] = False
        changes.append("GPU 冲突：已禁用 WhateverGreen（保留 NootRX）")
    # 先把要下载的驱动并发拉回来（慢的网络并行），下面再串行安装保持依赖顺序。
    _prefetch_optional_drivers([k for k, v in optional_patch.items() if v])
    visiting = set()
    for key, enabled in optional_patch.items():
        _install_optional_kext(key, enabled, cfg, kexts_dir, changes,
                               installed_optional, failed_optional, missing_optional,
                               optional_patch, visiting)

    if "smbios" in patch:
        generic = cfg.setdefault("PlatformInfo", {}).setdefault("Generic", {})
        for src, dst in (("Model", "SystemProductName"), ("BoardID", "SystemBoardProduct")):
            if src in patch["smbios"] and generic.get(dst) != patch["smbios"][src]:
                before = _plain(generic.get(dst))
                generic[dst] = patch["smbios"][src]
                changes.append("SMBIOS/{}: {} → {}".format(src, before, patch["smbios"][src]))

    if changes:
        save_config(path, cfg)

    return {
        "ok": True,
        "config": path,
        "backup": backup,
        "changed": bool(changes),
        "changes": changes,
        "installed_optional_drivers": installed_optional,
        "failed_optional_drivers": failed_optional,
        "missing_optional_drivers": missing_optional,
    }


# ---------------------------------------------------------------------------
# 完整 plist 树编辑（OC 编辑器）：把任意 config.plist 编解码成带类型标记的 JSON 树，
# UI 可展示并编辑所有键（含 dict/array/string/bool/int/real/data/date），保存时
# 按原类型写回。路径用「/」分隔的键名 + [i] 数组下标表示，例如
# Kernel/Add[0]/Enabled、NVRAM/Add/7C436…/boot-args。
# ---------------------------------------------------------------------------

def _node_key(key):
    return str(key)


def _esc_path_seg(s):
    """转义单个路径段里的 / 和 \\，避免与路径分隔符 '/' 混淆。
    OpenCore 的 DeviceProperties 键本身含 '/'，例如 PciRoot(0x0)/Pci(0x2,0x0)，
    不转义的话 _split_path 会把它拆成多个键，导致定位失败。"""
    return str(s).replace("\\", "\\\\").replace("/", "\\/").replace("[", "\\[")


def _unesc_path_seg(s):
    out, i = [], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            out.append(s[i + 1]); i += 2
        else:
            out.append(s[i]); i += 1
    return "".join(out)


def _encode_tree(key, value, path):
    """plist 值 → 带类型标记的 JSON 节点，path 为定位用的路径串。"""
    node = {"key": _node_key(key), "path": path}
    if isinstance(value, bool):
        node.update(type="bool", value=value)
    elif isinstance(value, int):
        node.update(type="int", value=value)
    elif isinstance(value, float):
        node.update(type="real", value=value)
    elif isinstance(value, str):
        node.update(type="string", value=value)
    elif isinstance(value, bytes):
        node.update(type="data", value=base64.b64encode(value).decode("ascii"))
    elif isinstance(value, datetime.datetime):
        node.update(type="date", value=value.isoformat())
    elif isinstance(value, dict):
        node["type"] = "dict"
        node["children"] = [
            _encode_tree(k, v, (path + "/" + _esc_path_seg(k)) if path else _esc_path_seg(k))
            for k, v in value.items()
        ]
    elif isinstance(value, list):
        node["type"] = "array"
        node["children"] = [
            _encode_tree("[{}]".format(i), v, "{}[{}]".format(path, i))
            for i, v in enumerate(value)
        ]
    else:
        # 兜底：转成字符串，保证 UI 至少能看见，不崩。
        node.update(type="string", value=str(value))
    return node


def _split_path(path):
    """把 Kernel/Add[0]/Enabled 拆成 ['Kernel','Add',0,'Enabled']。

    路径段里的字面 '/' 与 '[' 已由 _esc_path_seg 转义成 '\\/' 与 '\\['，
    这里先按「未转义的 /」切段，再把每段里的数组下标 '[i]' 拆成整数，
    最后对每段做反转义 —— 这样 DeviceProperties 的
    'PciRoot(0x0)/Pci(0x2,0x0)' 这类含斜杠的键才能正确定位。"""
    if not path:
        return []
    # 1) 按未转义的 '/' 切成原始段
    raw_segs, buf, escaped = [], "", False
    for ch in path:
        if escaped:
            buf += ch
            escaped = False
        elif ch == "\\":
            buf += ch
            escaped = True
        elif ch == "/":
            raw_segs.append(buf)
            buf = ""
        else:
            buf += ch
    raw_segs.append(buf)

    parts = []
    for seg in raw_segs:
        # 2) 段内拆 '[' 下标：Add[0][1] → 'Add',0,1；注意区分转义的 '\\['
        cur, i = "", 0
        while i < len(seg):
            ch = seg[i]
            if ch == "\\" and i + 1 < len(seg):
                cur += "\\" + seg[i + 1]
                i += 2
                continue
            if ch == "[":
                if cur:
                    parts.append(_unesc_path_seg(cur))
                    cur = ""
                j = seg.find("]", i + 1)
                if j < 0:
                    cur += seg[i:]
                    break
                try:
                    parts.append(int(seg[i + 1:j]))
                except ValueError:
                    parts.append(_unesc_path_seg(seg[i + 1:j]))
                i = j + 1
            else:
                cur += ch
                i += 1
        if cur:
            parts.append(_unesc_path_seg(cur))
    return parts


def _to_bool(value):
    """把 true/false（布尔或字符串）正确转成 bool。
    注意不能直接用 bool(value)：bool("false") 在 Python 里是 True，
    会把字符串 'false' 错误地写成 true。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    s = str(value).strip().lower()
    if s in ("true", "1", "yes", "on"):
        return True
    if s in ("false", "0", "no", "off", ""):
        return False
    raise ValueError("无法解析为布尔值：{}".format(value))


def _decode_value(typ, value):
    """JSON 值 → plist 原生类型；类型不匹配时给出明确错误。"""
    if typ == "bool":
        return _to_bool(value)
    if typ == "int":
        return int(value)
    if typ == "real":
        return float(value)
    if typ == "string":
        return str(value)
    if typ == "data":
        return base64.b64decode(str(value))
    if typ == "date":
        return datetime.datetime.fromisoformat(str(value))
    raise ValueError("不支持编辑的类型：{}".format(typ))


def oc_tree(args):
    path = find_config(os.path.abspath(args.efi))
    cfg = load_config(path)
    root = _encode_tree("config.plist", cfg, "")
    return {
        "ok": True,
        "config": path,
        "root": root,
        "node_count": _count_nodes(root),
    }


def _count_nodes(node):
    return 1 + sum(_count_nodes(c) for c in node.get("children", []))


def oc_set(args):
    """按 edits JSON 里的 path 逐项写回，保持 plist 原类型，改前备份。"""
    path = find_config(os.path.abspath(args.efi))
    with open(args.edits, encoding="utf-8-sig") as fh:
        payload = json.load(fh)
    edits = payload.get("edits") if isinstance(payload, dict) else payload
    if not isinstance(edits, list) or not edits:
        return {"ok": True, "config": path, "changes": [], "changed": False}

    cfg = load_config(path)
    backup = path + ".pre-edit"
    if not os.path.exists(backup):
        shutil.copy2(path, backup)

    changes = []
    for edit in edits:
        parts = _split_path(str(edit.get("path", "")))
        if not parts:
            raise ValueError("编辑项缺少 path：{}".format(edit))
        typ = str(edit.get("type", ""))
        # 定位父节点
        holder = cfg
        try:
            for p in parts[:-1]:
                holder = holder[p]
            old = holder[parts[-1]]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("定位失败 {}：{}".format(edit.get("path"), exc))
        # 容器类型不允许整体替换（会破坏结构），只允许改叶子。
        if isinstance(old, (dict, list)):
            raise ValueError("该键是容器，不能整体替换：{}".format(edit.get("path")))
        new = _decode_value(typ, edit.get("value"))
        if old != new:
            holder[parts[-1]] = new
            changes.append("{}: {} → {}".format(
                edit.get("path"), _preview(old), _preview(new)))

    if changes:
        save_config(path, cfg)
    return {
        "ok": True,
        "config": path,
        "backup": backup,
        "changed": bool(changes),
        "changes": changes,
    }


def _preview(value):
    if isinstance(value, bytes):
        return "<data {}B>".format(len(value))
    text = str(value)
    return text if len(text) <= 60 else text[:57] + "..."


def oc_edit(args):
    """结构操作：add / delete / rename。与 oc-set 共用路径规则与备份策略。
    payload: {"ops":[
      {"op":"add","parent":"DeviceProperties/Add","key":"PciRoot(...)","type":"dict","value":{...}},
      {"op":"add","parent":"Kernel/Add","type":"dict","value":{...}},       # 数组追加
      {"op":"delete","path":"DeviceProperties/Add/PciRoot(...)/device-id"},
      {"op":"rename","path":".../旧键","new_key":"新键"},
    ]}
    """
    path = find_config(os.path.abspath(args.efi))
    with open(args.ops, encoding="utf-8-sig") as fh:
        payload = json.load(fh)
    ops = payload.get("ops") if isinstance(payload, dict) else payload
    if not isinstance(ops, list) or not ops:
        return {"ok": True, "config": path, "changes": [], "changed": False}

    cfg = load_config(path)
    backup = path + ".pre-edit"
    if not os.path.exists(backup):
        shutil.copy2(path, backup)
    changes = []

    def locate(parts):
        node = cfg
        for p in parts[:-1]:
            node = node[p]
        return node, parts[-1]

    for item in ops:
        op = str(item.get("op", ""))
        if op == "add":
            parent = str(item.get("parent", ""))
            node = cfg
            if parent:
                for p in _split_path(parent):
                    node = node[p]
            key = item.get("key")
            typ = str(item.get("type", "string"))

            def add_value():
                # 容器类型直接透传（UI 先插入空 {} / []，再往里加叶子）；
                # 叶子类型按 plist 类型解码。
                if typ == "dict":
                    v = item.get("value")
                    if not isinstance(v, dict):
                        raise ValueError("dict 的 value 必须是对象")
                    return dict(v)
                if typ == "array":
                    v = item.get("value")
                    if not isinstance(v, list):
                        raise ValueError("array 的 value 必须是数组")
                    return list(v)
                return _decode_value(typ, item.get("value"))

            if isinstance(node, list):
                node.append(add_value())
                changes.append("追加到 {0}[{1}] ({2})".format(parent, len(node) - 1, typ))
            elif isinstance(node, dict):
                name = str(key if key is not None else item.get("name", ""))
                if not name:
                    raise ValueError("add 到字典需要 key：{}".format(item))
                if name in node:
                    raise ValueError("键已存在：{0}/{1}".format(parent, name))
                node[name] = add_value()
                changes.append("新增 {0}/{1} ({2})".format(parent, name, typ))
            else:
                raise ValueError("add 的父节点不是容器：{}".format(parent))

        elif op == "delete":
            parts = _split_path(str(item.get("path", "")))
            if not parts:
                raise ValueError("delete 缺少 path")
            node, last = locate(parts)
            before = _preview(node[last] if not isinstance(node, list) else node[int(last)])
            del node[last]
            changes.append("删除 {0} (原 {1})".format(item.get("path"), before))

        elif op == "rename":
            parts = _split_path(str(item.get("path", "")))
            new_key = str(item.get("new_key", ""))
            if not parts or not new_key:
                raise ValueError("rename 需要 path 和 new_key")
            node, last = locate(parts)
            if isinstance(node, dict):
                if new_key in node:
                    raise ValueError("目标键已存在：{}".format(new_key))
                node[new_key] = node.pop(last)
                changes.append("重命名 {0} → {1}".format(last, new_key))
            else:
                raise ValueError("rename 只适用于字典键：{}".format(item.get("path")))

        elif op == "set":
            # 叶子值编辑：与 oc-set 同样的路径规则与类型校验，和结构操作一起
            # 在同一次调用里落地，避免两次保存之间的中间状态。
            parts = _split_path(str(item.get("path", "")))
            if not parts:
                raise ValueError("set 缺少 path")
            node, last = locate(parts)
            typ = str(item.get("type", "string"))
            new = _decode_value(typ, item.get("value"))
            idx = int(last) if isinstance(node, list) else last
            old = node[idx]
            if isinstance(old, (dict, list)):
                raise ValueError("容器不能整体替换：{}".format(item.get("path")))
            if old != new:
                node[idx] = new
                changes.append("{0}: {1} → {2}".format(item.get("path"), _preview(old), _preview(new)))
        else:
            raise ValueError("未知操作：{}".format(op))

    if changes:
        save_config(path, cfg)
    return {
        "ok": True, "config": path, "backup": backup,
        "changed": bool(changes), "changes": changes,
    }


def main():
    parser = argparse.ArgumentParser(description="Edit any OpenCore config.plist")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "save", "oc-tree", "oc-set", "oc-edit"):
        p = sub.add_parser(name)
        p.add_argument("--efi", required=True)
        p.add_argument("--json", dest="json_out", default="")
        if name == "save":
            p.add_argument("--patch", required=True)
        if name == "oc-set":
            p.add_argument("--edits", required=True)
        if name == "oc-edit":
            p.add_argument("--ops", required=True)
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            result = inspect(args)
        elif args.command == "save":
            result = save(args)
        elif args.command == "oc-tree":
            result = oc_tree(args)
        elif args.command == "oc-set":
            result = oc_set(args)
        else:
            result = oc_edit(args)
        code = 0
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
        code = 1
    if args.json_out:
        # 结果已写文件；不要再打印到 stdout，否则整段 JSON 会混进界面日志。
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
    else:
        # 纯 CLI 调用（无 --json）才打印，方便命令行查看。
        print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
