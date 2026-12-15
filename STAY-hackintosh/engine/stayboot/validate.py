"""EFI 文件级校验：只做 config 引用的文件存在性与 Lilu 加载顺序检查。"""
import os
import plistlib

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
