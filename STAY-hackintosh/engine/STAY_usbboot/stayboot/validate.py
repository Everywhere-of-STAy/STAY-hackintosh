"""EFI 文件级校验：只做 config 引用的文件存在性与 Lilu 加载顺序检查。"""
import os
import plistlib
import shutil
import zipfile

# engine 根目录（本文件在 engine/STAY_usbboot/stayboot/ 下，上三级即 engine）。
_ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _bundled_drivers():
    """从随程序附带的内置包里读出可用驱动：{小写基名: zip 内路径}。

    HfsPlus.efi / apfs_aligned.efi 等来自 OcBinaryData，OpenRuntime.efi 等来自
    OpenCore 本体。两个内置包都扫一遍，按文件名索引。
    """
    found = {}
    packages = [
        os.path.join(_ENGINE_ROOT, "Resources", "OcBinaryData-master.zip"),
        os.path.join(_ENGINE_ROOT, "Resources", "OpenCore-1.0.9-RELEASE.zip"),
    ]
    # 也认 assets/ 目录（部分打包版本把内置包放在这里）。
    packages += [
        os.path.join(_ENGINE_ROOT, "assets", "OcBinaryData-master.zip"),
        os.path.join(_ENGINE_ROOT, "assets", "OpenCore-1.0.9-RELEASE.zip"),
    ]
    for package in packages:
        if not os.path.isfile(package):
            continue
        try:
            with zipfile.ZipFile(package) as archive:
                for name in archive.namelist():
                    if name.endswith("/"):
                        continue
                    norm = name.replace("\\", "/")
                    # OpenCore 包里 IA32 与 X64 都有同名驱动；生成的是 64 位 EFI，
                    # 只认 X64 的，绝不把 32 位驱动补进去。
                    if "/IA32/" in norm.upper() or norm.upper().startswith("IA32/"):
                        continue
                    base = os.path.basename(norm)
                    if base.lower().endswith(".efi") and base.lower() not in found:
                        found[base.lower()] = (package, name)
        except (OSError, zipfile.BadZipFile):
            continue
    return found


def restore_missing_drivers(efi_dir):
    """写盘前把 config 引用但盘上缺失的 UEFI 驱动从内置包补回去。

    现实中的 EFI 来源多样（本程序生成、第三方、旧缓存生成），config 引用的
    .efi 偶尔不在 Drivers 目录里。程序自带 OcBinaryData / OpenCore 官方包，
    能补的就地补齐，避免用户卡在"未通过文件校验"。补不了的原样留着，由
    invariants() 继续报错。返回补齐的文件名列表。
    """
    oc = os.path.join(efi_dir, "EFI", "OC")
    config = os.path.join(oc, "config.plist")
    drivers_dir = os.path.join(oc, "Drivers")
    if not os.path.isfile(config):
        return []
    try:
        with open(config, "rb") as fh:
            cfg = plistlib.load(fh)
    except (OSError, ValueError):
        return []
    required = []
    for item in cfg.get("UEFI", {}).get("Drivers", []):
        if not item.get("Enabled"):
            continue
        path = str(item.get("Path") or "")
        name = os.path.basename(path.replace("\\", "/"))
        if name and not os.path.isfile(os.path.join(drivers_dir, name)):
            required.append(name)
    if not required:
        return []

    bundled = _bundled_drivers()
    restored = []
    for name in required:
        entry = bundled.get(name.lower())
        if not entry:
            continue
        package, member = entry
        try:
            with zipfile.ZipFile(package) as archive, archive.open(member) as src:
                os.makedirs(drivers_dir, exist_ok=True)
                target = os.path.join(drivers_dir, name)
                with open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
        except (OSError, zipfile.BadZipFile):
            continue
        restored.append(name)
    return restored

# Lilu 插件必须排在 Lilu 之后。
LILU_PLUGINS = {
    "WhateverGreen.kext", "AppleALC.kext", "VirtualSMC.kext", "NVMeFix.kext",
    "RestrictEvents.kext", "CpuTopologyRebuild.kext", "NootRX.kext", "NootedRed.kext",
    "BlueToolFixup.kext", "CPUFriend.kext", "IntelBTPatcher.kext", "ECEnabler.kext",
    "BrightnessKeys.kext", "FeatureUnlock.kext", "HibernationFixup.kext",
    "DebugEnhancer.kext", "RadeonSensor.kext", "SMCRadeonGPU.kext",
    "AMDRyzenCPUPowerManagement.kext",
}


def _listing(folder, limit=24):
    try:
        names = sorted(os.listdir(folder))
    except OSError as e:
        return f"unreadable ({type(e).__name__})"
    if not names:
        return "nothing"
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def invariants(efi_dir):
    """返回问题列表；空列表表示通过。只检查文件，不跑 ocvalidate。"""
    oc = os.path.join(efi_dir, "EFI", "OC")
    fails = []
    with open(os.path.join(oc, "config.plist"), "rb") as fh:
        cfg = plistlib.load(fh)

    order = []
    for item in cfg["Kernel"]["Add"]:
        if not item.get("Enabled"):
            continue
        bundle = os.path.join(oc, "Kexts", item["BundlePath"])
        order.append(item["BundlePath"].split("/")[-1])
        if not os.path.isdir(bundle):
            fails.append("kext missing on disk: " + item["BundlePath"])
            continue
        if item.get("ExecutablePath") and not os.path.isfile(os.path.join(bundle, item["ExecutablePath"])):
            fails.append("kext executable missing: " + item["BundlePath"] + "/" + item["ExecutablePath"])
        if not os.path.isfile(os.path.join(bundle, item.get("PlistPath") or "Contents/Info.plist")):
            fails.append("kext Info.plist missing: " + item["BundlePath"])

    if "Lilu.kext" in order:
        li = order.index("Lilu.kext")
        fails += [f"{name} loads before Lilu" for name in order[:li] if name in LILU_PLUGINS]
    elif any(name in LILU_PLUGINS for name in order):
        fails.append("Lilu plugins enabled without Lilu: " + str([name for name in order if name in LILU_PLUGINS]))

    for item in cfg["ACPI"]["Add"]:
        if item.get("Enabled") and not os.path.isfile(os.path.join(oc, "ACPI", item["Path"])):
            fails.append("SSDT missing on disk: " + item["Path"])

    for item in cfg["UEFI"]["Drivers"]:
        if item.get("Enabled") and not os.path.isfile(os.path.join(oc, "Drivers", item["Path"])):
            fails.append("UEFI driver missing on disk: " + item["Path"]
                         + " (" + _listing(os.path.join(oc, "Drivers")) + ")")

    for item in cfg["Misc"].get("Tools", []):
        if item.get("Enabled") and not os.path.isfile(os.path.join(oc, "Tools", item["Path"])):
            fails.append("tool missing on disk: " + item["Path"])

    generic = cfg["PlatformInfo"].get("Generic", {})
    for key in ("SystemSerialNumber", "MLB", "SystemUUID", "SystemProductName"):
        if not generic.get(key):
            fails.append("PlatformInfo.Generic." + key + " is empty")
    if not os.path.isfile(os.path.join(efi_dir, "EFI", "BOOT", "BOOTx64.efi")):
        fails.append("EFI/BOOT/BOOTx64.efi missing - the firmware has nothing to boot")
    return fails
