#!/usr/bin/env python3
"""把用户在「网卡驱动」页选中的方案真正写进 STAY 引擎生成的 EFI。

改动范围严格限定在 EFI/OC/Kexts 与 EFI/OC/config.plist 的
Kernel → Add / Block、NVRAM → Add/Delete、Misc → Security → SecureBootModel。
改动前备份 config.plist.pre-wifi；任一方案失败都不推翻引擎原 EFI。

依赖 kext（AMFIPass / IOSkywalkFamily / IO80211FamilyLegacy / BlueToolFixup /
IntelBluetoothFirmware）按各项目 README 给出的官方地址，经 STAY_net 统一
加速引擎下载。哪些方案需要旧 Wi-Fi 栈、哪些明确不能用它，见 wifi.py
各条目的 install 字段与 INJECTION 配置。
"""
import hashlib
import os
import plistlib
import re
import shutil
import sys
import zipfile

from Scripts.extra_drivers import wifi as wifi_drivers

CACHE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                     "HackintoshTool", "WiFiCache")

# 必须是 Apple 的标准 NVRAM GUID；OpenCore 只认这一个。
BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"

# AirPort_RTW89 README 给出的 Dortania 固定提交，避免上游改动后拿到不匹配的 kext。
# 这些只是各上游项目（DhinakG / acidanthera / Dortania）的 kext 文件，不是系统根补丁。
_PIN = ("https://github.com/dortania/OpenCore-Legacy-Patcher/raw/"
        "d9604c36a432eaf243ea18659ff4d208187452d7/")

DEPENDENCIES = {
    "AMFIPass.kext": {
        "name": "AMFIPass-v1.4.1-RELEASE.zip",
        "url": _PIN + "payloads/Kexts/Acidanthera/AMFIPass-v1.4.1-RELEASE.zip",
        "sha256": None,
    },
    "IOSkywalkFamily.kext": {
        "name": "IOSkywalkFamily-v1.2.0.zip",
        "url": _PIN + "payloads/Kexts/Wifi/IOSkywalkFamily-v1.2.0.zip",
        "sha256": None,
    },
    "IO80211FamilyLegacy.kext": {
        "name": "IO80211FamilyLegacy-v1.0.0.zip",
        "url": _PIN + "payloads/Kexts/Wifi/IO80211FamilyLegacy-v1.0.0.zip",
        "sha256": None,
    },
    "BlueToolFixup.kext": {
        "name": "BlueToolFixup-v2.6.9-RELEASE.zip",
        "url": _PIN + "payloads/Kexts/Acidanthera/BlueToolFixup-v2.6.9-RELEASE.zip",
        "sha256": None,
    },
    "IntelBluetoothFirmware.kext": {
        "name": "IntelBluetooth-v2.4.0.zip",
        "url": ("https://github.com/OpenIntelWireless/IntelBluetoothFirmware/releases/"
                "download/v2.4.0/IntelBluetooth-v2.4.0.zip"),
        "sha256": None,
    },
}

# ── 每个方案按官方 README 的完整注入配置 ──────────────────────────────────────
# conflicts          : 必须从 Kernel→Add 移除的其它 Wi-Fi/蓝牙 kext
# disable            : 不移除但必须 Enabled=false 的 kext（ForbiddenItlwm 要求）
# ensure             : 依赖 kext，EFI 里没有时按 DEPENDENCIES 补下
# skip_kexts         : 依赖包里解出来但不许加进 Kernel→Add 的 kext
# kernels            : Kernel→Add 固定加载顺序
# boot_args          : 无条件追加的 boot-args
# boot_args_by_darwin: 仅指定 Darwin 主版本追加的 boot-args
# remove_blocks      : 必须从 Kernel→Block 移除的 Identifier
# add_blocks         : 必须加到 Kernel→Block 的规则
# secure_boot        : Misc→Security→SecureBootModel 值
# kext_kernels       : MinKernel/MaxKernel 覆盖（绑定 Darwin 版本的 kext）
# kext_kernels_by_darwin: 按目标系统覆盖 Min/Max（每个 build 一份专属 kext）
# nvram_add          : 追加到 NVRAM→Add[BOOT_GUID] 的键
# nvram_delete       : 追加到 NVRAM→Delete[BOOT_GUID] 的键名
# prune_plugins      : 从 PlugIns 中删掉不适配的插件（如 Broadcom 的 AirPortBrcmNIC）
# promote_plugins    : 从 PlugIns 提到 EFI/OC/Kexts 顶层并单独加入的顺序名
INJECTION = {
    "simplebcm": {
        # README：只留 SimpleBCM.kext，禁用 IOSkywalkFamily / IO80211FamilyLegacy /
        # AirPortBrcmNIC 的独立 Add，并删除 com.apple.iokit.IOSkywalkFamily 的 Block。
        "conflicts": ("AirportItlwm.kext", "itlwm.kext", "SimpleBCM.kext",
                      "IOSkywalkFamily.kext", "IO80211FamilyLegacy.kext",
                      "AirPortBrcmNIC.kext", "AirPortBrcm4360.kext",
                      "AirportBrcmFixup.kext"),
        "kernels": (("Lilu.kext", "SimpleBCM.kext"),),
        # -sbcmawdlcc 只在 Tahoe（Darwin 25）生效，Sonoma/Sequoia 不应用。
        "boot_args_by_darwin": {"25": ("-sbcmawdlcc",)},
        "remove_blocks": ("com.apple.iokit.IOSkywalkFamily",),
    },
    "forbiddenitlwm": {
        "conflicts": ("AirportItlwm.kext", "itlwm.kext", "AirportIntel.kext",
                      "ForbiddenItlwm.kext", "BTLEAdvFixup.kext",
                      "IOSkywalkFamily.kext", "IO80211FamilyLegacy.kext"),
        # README：IntelBTPatcher.kext 必须 Enabled=false（和 BTLEAdvFixup 钩同函数会 panic）。
        "disable": ("IntelBTPatcher.kext",),
        "ensure": ("IntelBluetoothFirmware.kext", "BlueToolFixup.kext"),
        "skip_kexts": ("IntelBTPatcher.kext", "IntelBluetoothInjector.kext"),
        "kernels": (("Lilu.kext", "IntelBluetoothFirmware.kext", "BlueToolFixup.kext",
                     "BTLEAdvFixup.kext", "ForbiddenItlwm.kext"),),
        "boot_args": ("-btleadv",),
        # README：必须用原生 Wi-Fi 栈，撤掉 OCLP Modern Wireless 留下的 Block。
        "remove_blocks": ("com.apple.iokit.IOSkywalkFamily",),
        # OpenCore 只写 NVRAM→Delete 里列出的键，boot-args 必须同时列进去。
        "nvram_delete": ("boot-args",),
        "kext_kernels": {"BlueToolFixup.kext": ("21.0.0", ""),
                         "BTLEAdvFixup.kext": ("21.0.0", "")},
        "kext_kernels_by_darwin": {
            "25": {"ForbiddenItlwm.kext": ("25.0.0", "25.99.99"),
                   "BTLEAdvFixup.kext": ("25.0.0", "25.99.99")},
            "24": {"ForbiddenItlwm.kext": ("24.2.0", "24.99.99"),
                   "BTLEAdvFixup.kext": ("24.2.0", "24.99.99")},
            "23": {"ForbiddenItlwm.kext": ("23.4.0", "23.99.99"),
                   "BTLEAdvFixup.kext": ("23.4.0", "23.99.99")},
        },
    },
    "airportintel": {
        "conflicts": ("AirportItlwm.kext", "itlwm.kext", "ForbiddenItlwm.kext",
                      "AirportIntel.kext", "BTLEAdvFixup.kext",
                      "IOSkywalkFamily.kext", "IO80211FamilyLegacy.kext"),
        "disable": ("IntelBTPatcher.kext",),
        "ensure": ("IntelBluetoothFirmware.kext", "BlueToolFixup.kext"),
        "skip_kexts": ("IntelBTPatcher.kext", "IntelBluetoothInjector.kext"),
        "kernels": (("Lilu.kext", "IntelBluetoothFirmware.kext", "BlueToolFixup.kext",
                     "BTLEAdvFixup.kext", "AirportIntel.kext"),),
        "boot_args": ("-btleadv",),
        "remove_blocks": ("com.apple.iokit.IOSkywalkFamily",),
        "nvram_delete": ("boot-args",),
        "kext_kernels": {"BlueToolFixup.kext": ("21.0.0", ""),
                         "BTLEAdvFixup.kext": ("21.0.0", ""),
                         "AirportIntel.kext": ("23.4.0", "23.99.99")},
    },
    "airportrtw89": {
        # README：必须用 IOSkywalkFamily / IO80211FamilyLegacy / AMFIPass 三个
        # kext（旧 Wi-Fi 栈），项目包本身不含它们。
        "conflicts": ("AirportItlwm.kext", "itlwm.kext", "AirportRTW.kext",
                      "AirPort_RTW89.kext", "AirPortRTW89Front.kext",
                      "BroadTek.kext", "OwlyAirLinkBridge.kext"),
        "ensure": ("IOSkywalkFamily.kext", "IO80211FamilyLegacy.kext", "AMFIPass.kext"),
        # README 手动安装步骤 2：删掉 IO80211FamilyLegacy 里的 Broadcom 插件。
        "prune_plugins": ("AirPortBrcmNIC.kext",),
        "promote_plugins": ("OwlyAirLinkBridge.kext", "AirPortRTW89Front.kext"),
        "kernels": (("Lilu.kext", "OwlyAirLinkBridge.kext", "BroadTek.kext",
                     "IOSkywalkFamily.kext", "IO80211FamilyLegacy.kext",
                     "AMFIPass.kext", "AirPort_RTW89.kext",
                     "AirPortRTW89Front.kext"),),
        "boot_args": ("-broadtekp2poff",),
        "boot_args_by_darwin": {
            "25": ("-amfipassbeta",),   # README：Tahoe 加 -amfipassbeta
            "24": ("-lilubetaall",),    # README：Sequoia 的 OwlyAirLinkBridge 要它
        },
        "add_blocks": ({"Identifier": "com.apple.iokit.IOSkywalkFamily", "Strategy": "Exclude",
                        "Arch": "x86_64", "MinKernel": "23.0.0", "MaxKernel": "", "Enabled": True},),
        "secure_boot": "Disabled",
        "kext_kernels": {"IOSkywalkFamily.kext": ("23.0.0", ""),
                         "IO80211FamilyLegacy.kext": ("23.0.0", ""),
                         "AMFIPass.kext": ("23.0.0", ""),
                         "AirPort_RTW89.kext": ("23.0.0", "")},
    },
    "airportrtw": {
        # README 只要 Lilu → AMFIPass → AirportRTW + SecureBootModel=Disabled；
        # 不用 IOSkywalkFamily / IO80211FamilyLegacy 旧栈，也不要加 Skywalk Block。
        "conflicts": ("AirportItlwm.kext", "itlwm.kext", "ForbiddenItlwm.kext",
                      "AirportIntel.kext", "BTLEAdvFixup.kext", "IntelBTPatcher.kext",
                      "SimpleBCM.kext", "AirPort_RTW89.kext", "AirPortRTW89Front.kext",
                      "BroadTek.kext", "OwlyAirLinkBridge.kext",
                      "IOSkywalkFamily.kext", "IO80211FamilyLegacy.kext",
                      "AirportRTW.kext"),
        "ensure": ("AMFIPass.kext",),
        "kernels": (("Lilu.kext", "AMFIPass.kext", "AirportRTW.kext"),),
        # README 明确只需 Lilu → AMFIPass → AirportRTW，不要求 Block；
        # mock EFI 预先塞了一条 OCLP 遗留 Skywalk Block，必须清掉，否则
        # 原生前端会因系统 IOSkywalkFamily 被排除而加载失败。
        "remove_blocks": ("com.apple.iokit.IOSkywalkFamily",),
        "secure_boot": "Disabled",
    },
    "mtkwireless": {
        # README：一张卡只能有一套 Wi-Fi/蓝牙驱动，全部移除。
        "conflicts": ("AirportItlwm.kext", "itlwm.kext", "AirportIntel.kext",
                      "ForbiddenItlwm.kext", "BTLEAdvFixup.kext", "IntelBTPatcher.kext",
                      "SimpleBCM.kext", "AirPort_RTW89.kext", "AirPortRTW89Front.kext",
                      "BroadTek.kext", "OwlyAirLinkBridge.kext", "AirportRTW.kext",
                      "IOSkywalkFamily.kext", "IO80211FamilyLegacy.kext",
                      "IntelBluetoothFirmware.kext", "BlueToolFixup.kext",
                      "BrcmPatchRAM3.kext", "BrcmBluetoothInjector.kext"),
        # README：蓝牙需要 Lilu + BlueToolFixup；STAY 引擎的 kext 池里有 BlueToolFixup。
        "ensure": ("BlueToolFixup.kext",),
        "kernels": (("Lilu.kext", "BlueToolFixup.kext",
                     "MtkWirelessWifi.kext", "MtkWirelessBT.kext"),),
        "kext_kernels": {"BlueToolFixup.kext": ("21.0.0", ""),
                         "MtkWirelessWifi.kext": ("25.0.0", "25.99.99")},
        # 硬性要求：缺了这两个键 bluetoothd 会按 Broadcom 处理而中止。
        "nvram_add": {"bluetoothInternalControllerInfo": bytes(14),
                      "bluetoothExternalDongleFailed": bytes(1)},
        "nvram_delete": ("bluetoothInternalControllerInfo",
                         "bluetoothExternalDongleFailed"),
    },
}


def log(msg=""):
    sys.stdout.write(str(msg) + "\n")
    sys.stdout.flush()


def darwin_major(macos):
    """引擎传入 Darwin（25.99.99），界面偶尔传营销版本（26.2）；统一成 Darwin 主版本。"""
    parts = str(macos or "").strip().split(".")
    if not parts or not parts[0].isdigit():
        return ""
    value = int(parts[0])
    second = parts[1] if len(parts) > 1 else ""
    # 引擎用 99 占位选大版本（25.99.99）；营销版 26.7.3 也是三段，但次要位不是 99。
    if second == "99" or 17 <= value <= 25:
        return str(value) if value >= 17 else ""
    return {"13": "22", "14": "23", "15": "24", "26": "25", "27": "26"}.get(str(value), "")


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _net():
    """统一网络引擎：所有下载决策与传输只此一份。"""
    try:
        from STAY_net import net_accel
    except ImportError:
        import net_accel  # noqa: PLC0415 - 旧调用方式兜底
    return net_accel


def _download(package):
    """下载驱动包：节点/分片/续传/校验全部由 STAY_net 统一处理。"""
    net = _net()
    os.makedirs(CACHE, exist_ok=True)
    dest = os.path.join(CACHE, package["name"])
    sha = package.get("sha256")
    if os.path.isfile(dest) and (not sha or _sha256(dest) == sha):
        return dest
    if os.path.isfile(dest):
        try:
            os.remove(dest)
        except OSError:
            pass
    log("  下载 {}（统一加速引擎）".format(package["name"]))
    if not net.download_file(package["url"], dest, sha, log=log):
        raise RuntimeError("{} 下载失败：统一网络引擎已尝试所有节点".format(package["name"]))
    return dest


def _kexts_in(zip_path):
    """返回 {顶层 kext 名: 前缀}，自动识别包里任意层级的 .kext 目录（跳过 dSYM）。"""
    out = {}
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            parts = name.split("/")
            for i, part in enumerate(parts):
                if part.endswith(".kext") and "dSYM" not in part:
                    out.setdefault(part, "/".join(parts[:i + 1]))
                    break
    return out


def _extract(zip_path, target, skip=()):
    """解包并返回新增的顶层 kext 名（去重，跳过明确禁止的 kext）。"""
    added = []
    with zipfile.ZipFile(zip_path) as z:
        kexts = _kexts_in(zip_path)
        for kext, prefix in kexts.items():
            if kext in skip:
                continue
            dest = os.path.join(target, kext)
            if os.path.isdir(dest):
                shutil.rmtree(dest)
            for name in z.namelist():
                if name.startswith(prefix + "/"):
                    rel = name[len(prefix) + 1:]
                    if not rel:
                        continue
                    path = os.path.join(dest, *rel.split("/"))
                    if name.endswith("/"):
                        os.makedirs(path, exist_ok=True)
                    else:
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with z.open(name) as src, open(path, "wb") as fh:
                            shutil.copyfileobj(src, fh)
            if kext not in added:
                added.append(kext)
    return added


def _template(entries):
    for e in entries:
        if isinstance(e, dict) and e.get("BundlePath"):
            return dict(e)
    return {"BundlePath": "", "Enabled": True, "ExecutablePath": "",
            "PlistPath": "Contents/Info.plist", "MinKernel": "", "MaxKernel": ""}


def _entry(template, kext, kext_dir, kernels=None):
    e = dict(template)
    e["BundlePath"] = kext
    e["Enabled"] = True
    parts = kext.split("/")
    info = os.path.join(kext_dir, *parts, "Contents", "Info.plist")
    exe = ""
    if os.path.isfile(info):
        try:
            with open(info, "rb") as fh:
                exe = plistlib.load(fh).get("CFBundleExecutable", "")
        except Exception:
            pass
    if not exe:
        macos_dir = os.path.join(kext_dir, *parts, "Contents", "MacOS")
        if os.path.isdir(macos_dir):
            names = os.listdir(macos_dir)
            exe = names[0] if names else ""
    e["ExecutablePath"] = "Contents/MacOS/" + exe if exe else ""
    e["PlistPath"] = "Contents/Info.plist"
    # 绑定 Darwin 版本的 kext 必须写 Min/Max，否则会在不支持的系统上加载并内核崩溃。
    lo, hi = "", ""
    for key in (kext, parts[-1]):
        if (kernels or {}).get(key):
            lo, hi = kernels[key]
            break
    e["MinKernel"] = lo
    e["MaxKernel"] = hi
    e["Arch"] = "x86_64"
    return e


def _plugins(kext_dir, added):
    """列出新增 kext 内的 PlugIns：[(顶层 kext, 插件名, 插件绝对路径)]。"""
    found = []
    for kext in added:
        plug_dir = os.path.join(kext_dir, *kext.split("/"), "Contents", "PlugIns")
        if not os.path.isdir(plug_dir):
            continue
        for name in sorted(os.listdir(plug_dir)):
            full = os.path.join(plug_dir, name)
            if name.endswith(".kext") and os.path.isdir(full):
                found.append((kext, name, full))
    return found


def _ordered(added, conf):
    """按 README 的 Kernel→Add 顺序排列，插件紧跟其宿主。"""
    order = conf.get("kernels") or ()
    names = order[0] if order and isinstance(order[0], (tuple, list)) else order
    rank = {name: i for i, name in enumerate(names)}
    tops = [k for k in added if "/" not in k]
    tops.sort(key=lambda k: (rank.get(k, len(rank)), k))
    nested = {}
    for k in added:
        if "/" in k:
            nested.setdefault(k.split("/")[0], []).append(k)
    result = []
    for k in tops:
        result.append(k)
        result.extend(nested.get(k, []))
    return result


def _boot_args_value(existing):
    if isinstance(existing, bytes):
        return existing.rstrip(b"\x00").decode("utf-8", "replace")
    if isinstance(existing, dict):
        value = existing.get("Value", "")
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value or "")
    return str(existing or "")


def apply(efi_root, driver_key, macos, log_fn=None):
    global log
    if log_fn:
        log = log_fn
    spec = wifi_drivers.DRIVERS.get(driver_key)
    if not spec:
        raise RuntimeError("未知的网卡驱动方案：" + str(driver_key))

    ocfg = os.path.join(efi_root, "OC", "config.plist")
    kext_dir = os.path.join(efi_root, "OC", "Kexts")
    if not os.path.isfile(ocfg):
        raise RuntimeError("EFI 里没有 OC/config.plist")
    os.makedirs(kext_dir, exist_ok=True)

    conf = INJECTION.get(driver_key, {})
    darwin = darwin_major(macos)
    wanted = wifi_drivers.recommend_packages({driver_key: ["用户选择"]}, macos).get(driver_key, [])
    packages = [p for p in spec["packages"] if p["name"] in wanted] or [
        p for p in spec["packages"] if p.get("primary")]
    if not packages:
        raise RuntimeError("该方案没有适用于 {} 的驱动包".format(macos))

    log("[网卡驱动] 应用 {} · {}".format(spec["title"], macos))
    skip = set(conf.get("skip_kexts", ()))
    added = []
    for package in packages:
        added += _extract(_download(package), kext_dir, skip)
    log("  已放入 kext：{}".format(", ".join(added) or "无"))

    # 依赖 kext：README 要求但项目包里不含的，只在 EFI 里缺失时才补下。
    for kext in conf.get("ensure", ()):
        if os.path.isdir(os.path.join(kext_dir, kext)):
            # 文件已在 EFI 里，但它的 Add 项可能被 conflicts 移除；必须重新登记，
            # 否则 BlueToolFixup 这类依赖会“有文件、没加载”。
            if kext not in added:
                added.append(kext)
            continue
        dep = DEPENDENCIES.get(kext)
        if not dep:
            log("  ! 缺少依赖定义：{}".format(kext))
            continue
        added += _extract(_download(dep), kext_dir, skip)

    # 插件：按要求删掉不适配的、把必须单独加载的提到顶层。
    promoted = []
    for parent, name, src in _plugins(kext_dir, added):
        if name in conf.get("prune_plugins", ()):
            shutil.rmtree(src, ignore_errors=True)
            log("  已移除不适配插件：{}".format(name))
            continue
        if name in conf.get("promote_plugins", ()):
            dst = os.path.join(kext_dir, name)
            if os.path.normcase(os.path.abspath(src)) != os.path.normcase(os.path.abspath(dst)):
                if os.path.isdir(dst):
                    shutil.rmtree(dst)
                shutil.copytree(src, dst)
            if name not in added:
                added.append(name)
                promoted.append(name)
        elif parent + "/Contents/PlugIns/" + name not in added:
            added.append(parent + "/Contents/PlugIns/" + name)

    added = list(dict.fromkeys(k for k in added if k not in skip))
    added = _ordered(added, conf)
    log("  Kernel→Add 顺序：{}".format(" → ".join(added)))

    with open(ocfg, "rb") as fh:
        cfg = plistlib.load(fh)
    backup = ocfg + ".pre-wifi"
    if not os.path.exists(backup):
        shutil.copyfile(ocfg, backup)

    kernel = cfg.setdefault("Kernel", {})
    entries = kernel.setdefault("Add", [])
    template = _template(entries)
    conflicts = set(conf.get("conflicts", ()))
    disable = set(conf.get("disable", ()))
    removed = [e.get("BundlePath") for e in entries
               if isinstance(e, dict) and e.get("BundlePath") in conflicts]
    new_names = set(added)
    entries = [e for e in entries if isinstance(e, dict)
               and e.get("BundlePath") not in conflicts
               and e.get("BundlePath") not in new_names]
    for e in entries:
        if isinstance(e, dict) and e.get("BundlePath") in disable:
            e["Enabled"] = False

    kernels = dict(conf.get("kext_kernels", {}))
    kernels.update((conf.get("kext_kernels_by_darwin") or {}).get(darwin, {}))
    new_entries = [_entry(template, k, kext_dir, kernels) for k in added]
    # Lilu 插件必须排在 Lilu 之后；找不到 Lilu 时插到最前。
    pos = next((i + 1 for i, e in enumerate(entries)
                if isinstance(e, dict) and e.get("BundlePath") == "Lilu.kext"), 0)
    entries[pos:pos] = new_entries
    kernel["Add"] = entries

    # Kernel → Block：先删本方案要求移除的，再加要求新增的（按 Identifier 去重）。
    blocks = kernel.setdefault("Block", [])
    remove_blocks = conf.get("remove_blocks", ())
    removed_blocks = [b.get("Identifier") for b in blocks
                      if b.get("Identifier") in remove_blocks]
    blocks[:] = [b for b in blocks if b.get("Identifier") not in remove_blocks]
    for rule in conf.get("add_blocks", ()):
        if not any(b.get("Identifier") == rule["Identifier"] for b in blocks):
            blocks.append(dict(rule))

    # NVRAM：版本相关 boot-args + 方案专属键（蓝牙固件等）。
    nvram = cfg.setdefault("NVRAM", {})
    apple = nvram.setdefault("Add", {}).setdefault(BOOT_GUID, {})
    args = list(conf.get("boot_args", ()))
    for a in (conf.get("boot_args_by_darwin") or {}).get(darwin, ()):
        if a not in args:
            args.append(a)
    if args:
        have = _boot_args_value(apple.get("boot-args", "")).split()
        for a in args:
            if a not in have:
                have.append(a)
        apple["boot-args"] = " ".join(have).strip()
    for key, value in conf.get("nvram_add", {}).items():
        apple[key] = value
    if conf.get("nvram_delete"):
        deletions = nvram.setdefault("Delete", {}).setdefault(BOOT_GUID, [])
        for key in conf["nvram_delete"]:
            if key not in deletions:
                deletions.append(key)

    # SecureBootModel：需要旧 Wi-Fi 栈的方案必须 Disabled。
    if conf.get("secure_boot"):
        cfg.setdefault("Misc", {}).setdefault("Security", {})["SecureBootModel"] = conf["secure_boot"]

    with open(ocfg, "wb") as fh:
        plistlib.dump(cfg, fh)

    report = os.path.join(os.path.dirname(efi_root), "网卡驱动已应用.txt")
    with open(report, "w", encoding="utf-8") as fh:
        fh.write("网卡驱动：{}\n目标系统：{}（Darwin {}）\n\n".format(
            spec["title"], macos, darwin or "未知"))
        fh.write("新增/替换 kext：{}\n".format(", ".join(added) or "无"))
        fh.write("从顶层提到 Kexts 的插件：{}\n".format(", ".join(promoted) or "无"))
        fh.write("移除 STAY 引擎 kext：{}\n".format(", ".join(removed) or "无"))
        fh.write("禁用 kext：{}\n".format(", ".join(sorted(disable)) or "无"))
        fh.write("移除 Kernel→Block：{}\n".format(", ".join(removed_blocks) or "无"))
        fh.write("新增 Kernel→Block：{}\n".format(
            ", ".join(b["Identifier"] for b in conf.get("add_blocks", ())) or "无"))
        fh.write("boot-args：{}\n".format(" ".join(args) or "无"))
        fh.write("SecureBootModel：{}\n\n".format(conf.get("secure_boot") or "保持原样"))
        fh.write("原 config.plist 已备份为 config.plist.pre-wifi\n\n")
        fh.write("风险提示：\n")
        for line in spec["install"]:
            fh.write("- " + line + "\n")
        fh.write("\n" + spec["note"] + "\n")
    log("  已写入 config.plist（备份 config.plist.pre-wifi）")
    log("  说明：{}".format(report))
    return {"applied": driver_key, "kexts": added, "removed": removed,
            "disabled": sorted(disable), "boot_args": args, "report": report}
