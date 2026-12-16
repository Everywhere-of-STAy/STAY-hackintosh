"""config.plist 生成、加固与修复（独立实现）。"""

import os
import plistlib
import random
import string
import uuid
import zipfile

from . import data
from .common import major_darwin

BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"


def load_sample(assets_dir):
    archive = os.path.join(assets_dir, "OpenCore-1.0.8-RELEASE.zip")
    if not os.path.isfile(archive):
        raise FileNotFoundError("缺少内置 OpenCorePkg：{}".format(archive))
    with zipfile.ZipFile(archive) as bundle:
        return plistlib.loads(bundle.read("Docs/Sample.plist"))


def _dict(root, *path):
    node = root
    for key in path:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    return node


def _list(root, *path):
    node = _dict(root, *path[:-1])
    child = node.get(path[-1])
    if not isinstance(child, list):
        child = []
        node[path[-1]] = child
    return child


def _serial(length):
    alphabet = string.ascii_uppercase + string.digits
    return "".join(random.choice(alphabet) for _ in range(length))


def _hex_bytes(value):
    try:
        return bytes.fromhex(str(value))
    except Exception:
        return b""


def _record_change(changes, rule, before, after, why):
    changes.append({"rule": rule, "before": before, "after": after, "why": why})


def _set_value(node, key, value, changes, rule, why):
    before = node.get(key)
    if before == value:
        return False
    node[key] = value
    _record_change(changes, rule, before, value, why)
    return True


def harden_config(cfg, macos, plan, logger=print, changes=None):
    """卡 EB / EXITBS / root_hash 的启动加固。

    macOS 26 不能再删除 WhateverGreen；新版 WEG 已修复 AMD 冲突。
    这里只动启动与安全配置，不动 kext。
    """
    changes = changes if changes is not None else []
    darwin = major_darwin(macos)
    security = _dict(cfg, "Misc", "Security")
    boot = _dict(cfg, "Misc", "Boot")
    debug = _dict(cfg, "Misc", "Debug")
    kernel_quirks = _dict(cfg, "Kernel", "Quirks")
    booter_quirks = _dict(cfg, "Booter", "Quirks")
    uefi_quirks = _dict(cfg, "UEFI", "Quirks")

    # 对齐 OpCore：非 OCLP 且 Big Sur(20)~Ventura(22) 用 Default，其余 Disabled。
    # needs_oclp 由 plan 传入，避免 OCLP 场景开 Default 导致补丁/镜像校验失败。
    needs_oclp = bool(plan.get("needs_oclp"))
    if not needs_oclp and 20 <= darwin < 23:
        secure_model = "Default"
    else:
        secure_model = "Disabled"
    _set_value(security, "SecureBootModel", secure_model, changes,
               "secure-boot", "对齐 OpCore：Big Sur~Ventura 非 OCLP 用 Default，其余关闭镜像校验")
    _set_value(security, "AllowSetDefault", True, changes,
               "allow-set-default", "对齐 OpCore：允许把当前引导项设为默认")
    _set_value(security, "ScanPolicy", 0, changes,
               "scan-policy", "对齐 OpCore：无限制扫描所有引导设备")
    _set_value(boot, "DmgLoading", "Signed", changes,
               "dmg-loading", "避免 Tahoe 恢复镜像 root_hash Err(0xE)")
    _set_value(boot, "Timeout", 5, changes, "boot-timeout", "保留 5 秒选择窗口")
    _set_value(debug, "Target", 0, changes, "debug-target", "关闭调试日志输出，减少启动等待")
    _set_value(uefi_quirks, "RequestBootVarRouting", True, changes,
               "boot-var-routing", "避免多引导项互相覆盖")

    # OpenCore Sample.plist 默认启用 HfsPlus.efi（第三方闭源驱动），但官方 OpenCorePkg
    # 只带开源的 OpenHfsPlus.efi。若不同步，写盘前的 EFI 文件校验会报
    # "UEFI driver missing on disk: HfsPlus.efi" 并中止制作。这里替换为内置驱动。
    drivers = _list(cfg, "UEFI", "Drivers")
    for entry in drivers:
        if str(entry.get("Path") or "") == "HfsPlus.efi":
            entry["Path"] = "OpenHfsPlus.efi"
            _record_change(changes, "uefi-hfsplus", "HfsPlus.efi", "OpenHfsPlus.efi",
                           "官方 OpenCorePkg 不含 HfsPlus.efi，改用内置的开源 OpenHfsPlus.efi")

    cpu = plan.get("cpu", {}) if isinstance(plan, dict) else {}
    board = plan.get("board", {}) if isinstance(plan, dict) else {}
    gpus = plan.get("gpus", []) if isinstance(plan, dict) else []
    chipset = str(board.get("chipset", "")).lower()
    board_name = str(board.get("name", "")).lower()
    generation = cpu.get("generation", 0) or 0

    # OpenCore 官方手册：Skylake 之后一般不需要 SetupVirtualMap，
    # 但部分 Gigabyte 固件仍需要；Z390/Ice Lake 需要 ProtectUefiServices。
    if "gigabyte" in board_name:
        _set_value(kernel_quirks, "SetupVirtualMap", True, changes,
                   "setup-virtual-map", "Gigabyte 固件常见内核启动依赖")
    if cpu.get("vendor") == "Intel" and generation >= 8:
        _set_value(booter_quirks, "DevirtualiseMmio", True, changes,
                   "devirtualise-mmio", "绕开现代 Intel 固件的 MMIO 保留区")
        _set_value(booter_quirks, "RebuildAppleMemoryMap", True, changes,
                   "rebuild-memory-map", "生成 macOS 可识别的内存映射")
        _set_value(booter_quirks, "SyncRuntimePermissions", True, changes,
                   "sync-runtime-permissions", "对齐 MAT 表，减少早期启动失败")
        _set_value(booter_quirks, "EnableWriteUnprotector", False, changes,
                   "write-unprotector", "与 RebuildAppleMemoryMap 互斥，避免冲突")
        if "z390" in chipset or "ice lake" in chipset or "icelake" in chipset:
            _set_value(booter_quirks, "ProtectUefiServices", True, changes,
                       "protect-uefi-services", "Z390 / Ice Lake 固件需要保护 UEFI 服务")

    # 对齐 OpCore genarate() 的通用 Quirks（最影响启动成功率的部分）。
    _set_value(booter_quirks, "AvoidRuntimeDefrag", True, changes,
               "avoid-runtime-defrag", "对齐 OpCore：避免运行时内存碎片导致启动失败")
    _set_value(booter_quirks, "EnableSafeModeSlide", True, changes,
               "safe-mode-slide", "对齐 OpCore：UEFI 固件安全模式需要 slide")
    _set_value(booter_quirks, "ProvideCustomSlide", True, changes,
               "provide-custom-slide", "对齐 OpCore：UEFI 固件提供自定义 slide")
    _set_value(booter_quirks, "PanicNoKextDump", True, changes, "panic-no-kext-dump", "对齐 OpCore")
    kernel_quirks_local = _dict(cfg, "Kernel", "Quirks")
    _set_value(kernel_quirks_local, "PanicNoKextDump", True, changes, "kernel-panic-dump", "对齐 OpCore")
    _set_value(kernel_quirks_local, "PowerTimeoutKernelPanic", True, changes,
               "power-timeout-panic", "对齐 OpCore：修复部分 Intel 显卡电源超时崩溃")
    _set_value(kernel_quirks_local, "CustomSMBIOSGuid", True, changes,
               "custom-smbios-guid", "对齐 OpCore：自定义 SMBIOS GUID")
    # AMD CPU：对齐 OpCore 的 DisableIoMapper / DummyPowerManagement / ProvideCurrentCpuInfo
    if cpu.get("vendor") == "AMD":
        _set_value(kernel_quirks_local, "DisableIoMapper", True, changes,
                   "disable-io-mapper", "对齐 OpCore：AMD 平台必须关闭 IOMapper")
        _set_value(kernel_quirks_local, "ProvideCurrentCpuInfo", True, changes,
                   "provide-cpu-info", "对齐 OpCore：AMD CPU 需要上报正确频率")
        emulate = _dict(cfg, "Kernel", "Emulate")
        _set_value(emulate, "DummyPowerManagement", True, changes,
                   "dummy-power-management", "对齐 OpCore：AMD 平台关闭原生电源管理")

    nvram_add = _dict(cfg, "NVRAM", "Add", BOOT_GUID)
    args = str(nvram_add.get("boot-args") or "").strip()
    # 对齐 OpCore-Simplify config_prodigy.boot_args() 的基础三项。
    extra = ["-v", "debug=0x100", "keepsyms=1"]
    if darwin >= 25:
        extra.append("-noDC1394")
    needs_oclp = bool(plan.get("needs_oclp"))
    # OpCore：needs_oclp 且 Tahoe(25)+ 需 -amfipassbeta 放行 OCLP 根补丁。
    if needs_oclp and darwin >= 25:
        extra.append("-amfipassbeta")

    if cpu.get("vendor") == "AMD":
        extra.append("revpatch=sbvmm,cpuname")

    # 用引擎给出的架构标签精确判定，而不是靠名字字符串猜。
    # 以下参数严格按各新驱动仓库 README 原文，且互斥处理（避免同时开两个 GPU 驱动）。
    arches = [str(a) for a in (plan.get("gpu_arches") or [])]
    modern_nvidia = any(a in ("Turing", "Ampere", "Ada", "Blackwell") for a in arches) \
        or any(any(word in str(g.get("name", "")) for word in ("RTX", "Turing", "Ampere", "Ada", "Blackwell")) for g in gpus)
    is_intel_xe = any(a in ("Xe", "Xe2") for a in arches)
    # Garnet(RDNA4) 明确不用 WhateverGreen；WhateverXe 也明确不能和 WEG 同开。
    standalone_driver = "RDNA4" in arches or is_intel_xe

    # AMD Navi/RDNA 独显原生驱动：OpCore 需要 agdpmod=pikera。
    # 但 Garnet(RDNA4) 自带显示栈，README 明确禁用 N 卡类参数，故排除。
    if any(a in ("RDNA1/Navi", "RDNA2", "RDNA3") for a in arches) and not standalone_driver:
        extra.append("agdpmod=pikera")

    if modern_nvidia:
        # nullmoth/nvidia-macos-driver README：完整启动参数原文
        for item in ("nvfb=1", "nvaccel=1", "nvfbheads=4", "-nvkmsnosmooth",
                     "amfi_get_out_of_my_way=0x1", "amfi=0x80", "ipc_control_port_options=0"):
            extra.append(item)
        if not standalone_driver:  # WEG 在的时候需要 gfxrst=4
            extra.append("gfxrst=4")
    # nullarc (RDNA3 APU 780M) README: phxdebug=1 amfi=0x80 amfi_get_out_of_my_way=0x1
    if "RDNA3-APU" in arches:
        for item in ("amfi=0x80", "amfi_get_out_of_my_way=0x1", "phxdebug=1"):
            extra.append(item)
    # WhateverXe README: -allow3d -disablegfxfirmware；明确不要 amfi=0x80/ipc_control_port_options=0
    if is_intel_xe:
        for item in ("-allow3d", "-disablegfxfirmware"):
            extra.append(item)
    # AMDRadeonRDNA4 / Garnet README: amfi_get_out_of_my_way=0x1（放宽 AMFI 加载 ad-hoc 用户态 bundle）
    if "RDNA4" in arches:
        extra.append("amfi_get_out_of_my_way=0x1")
    # 砺算 LX 7G100 README: amfi=0x80 amfi_get_out_of_my_way=0x1
    if "Lisuan" in arches:
        for item in ("amfi=0x80", "amfi_get_out_of_my_way=0x1"):
            extra.append(item)
    # 无 AVX2 的 AMD 原生驱动卡 + OCLP 根补丁：OpCore 用 -amd_no_dgpu_accel
    if needs_oclp and any(a in ("RDNA1/Navi", "RDNA2", "GCN/Polaris", "GCN") for a in arches):
        extra.append("-amd_no_dgpu_accel")
    merged = args
    for item in extra:
        if item not in merged:
            merged = (merged + " " + item).strip()
    if merged != args:
        before = args
        nvram_add["boot-args"] = merged
        _record_change(changes, "boot-args", before, merged,
                       "对齐 OpCore 官方参数 + 新驱动（NullMoth/nullarc/Garnet/Xe）启动要求")

    # SIP：严格按各驱动仓库 README 原文，互斥处理。
    # 优先级：Garnet(RDNA4) Full SIP > WhateverXe > NullMoth > nullarc/AMDRadeon4 > 砺算
    wanted_csr = None
    sip_reason = ""
    # 取实际被选中（recommended 且未被替代）的驱动 key，避免按"所有匹配驱动"误判 SIP。
    chosen_keys = {str(s.get("key", "")) for s in (plan.get("system_drivers") or [])
                   if isinstance(s, dict) and s.get("matched") and not s.get("superseded")}
    if "garnet" in chosen_keys:
        wanted_csr = bytes.fromhex("00000000")  # Garnet: Full SIP BootKC
        sip_reason = "Garnet README：BootKC 可在 Full SIP(0x00000000) 下加载"
    elif "rdna4-ekrem" in chosen_keys or "amdradeon4" in chosen_keys:
        wanted_csr = bytes.fromhex("03000000")  # AMDRadeonRDNA4 README: csr 0x3 最小放宽
        sip_reason = "AMDRadeonRDNA4 README：放宽文件系统保护(bit 0x2)加载 ad-hoc bundle"
    elif is_intel_xe:
        wanted_csr = bytes.fromhex("03080000")  # WhateverXe README: 0x803
        sip_reason = "WhateverXe README：csr-active-config=03080000"
    elif modern_nvidia:
        wanted_csr = bytes.fromhex("430A0000")  # nullmoth README: 0x0A43
        sip_reason = "nullmoth README：csr-active-config 含 0x0A43"
    elif "RDNA3-APU" in arches:
        wanted_csr = bytes.fromhex("7F080000")  # nullarc：放宽 AMFI + 文件系统保护
        sip_reason = "nullarc：需放宽 AMFI/签名校验加载 ad-hoc 驱动"
    elif "Lisuan" in arches:
        wanted_csr = bytes.fromhex("7F080000")  # 砺算 README：需关 SIP + AMFI
        sip_reason = "砺算 README：加载未签名 kext 需关闭 SIP 并放宽 AMFI"

    if wanted_csr is not None:
        csr = nvram_add.get("csr-active-config")
        if csr != wanted_csr:
            nvram_add["csr-active-config"] = wanted_csr
            _record_change(changes, "gpu-driver-sip", csr.hex() if isinstance(csr, bytes) else str(csr),
                           wanted_csr.hex(), sip_reason)

    # nullmoth README: Kernel > Block com.apple.iokit.IONDRVSupport (Exclude)
    if modern_nvidia:
        kernel_block = _list(cfg, "Kernel", "Block")
        if not any(str(e.get("Identifier") or "") == "com.apple.iokit.IONDRVSupport" for e in kernel_block):
            kernel_block.append({
                "Comment": "nullmoth：阻止固件帧缓冲抢占 display index 0",
                "Enabled": True,
                "Identifier": "com.apple.iokit.IONDRVSupport",
                "Strategy": "Exclude",
                "MatchKernel": "",
            })
            _record_change(changes, "nullmoth-block-IONDRVSupport", "", "com.apple.iokit.IONDRVSupport",
                           "nullmoth README：避免固件帧缓冲占用显示索引 0")

    # 把新增的 csr-active-config 也写入 NVRAM Delete，保证每次启动重写（nullmoth README 要求）
    if wanted_csr is not None:
        nvram_delete = _list(cfg, "NVRAM", "Delete", BOOT_GUID)
        if "csr-active-config" not in nvram_delete:
            nvram_delete.append("csr-active-config")
            _record_change(changes, "nvram-delete-csr", "", "csr-active-config",
                           "每次启动重写 SIP 配置（nullmoth README）")

    generic = _dict(cfg, "PlatformInfo", "Generic")
    if not generic.get("SystemSerialNumber"):
        generic["SystemSerialNumber"] = _serial(12)
    if not generic.get("MLB"):
        generic["MLB"] = _serial(17)
    if not generic.get("SystemUUID"):
        generic["SystemUUID"] = str(uuid.uuid4()).upper()
    if not generic.get("ROM"):
        generic["ROM"] = bytes(random.randrange(256) for _ in range(6))
    _dict(cfg, "PlatformInfo")["Automatic"] = True
    # 对齐 OpCore：Custom 模式 + Tahoe 关闭 APFS Jumpstart（避免恢复卷挂载问题）
    _set_value(cfg["PlatformInfo"], "UpdateSMBIOSMode", "Custom", changes,
               "smbios-mode", "对齐 OpCore：自定义 SMBIOS 更新模式")
    if darwin >= 25:
        apfs = _dict(cfg, "UEFI", "APFS")
        _set_value(apfs, "EnableJumpstart", False, changes,
                   "apfs-jumpstart", "对齐 OpCore：Tahoe 26 关闭 APFS Jumpstart")
        _set_value(apfs, "MinDate", -1, changes, "apfs-mindate", "对齐 OpCore")
        _set_value(apfs, "MinVersion", -1, changes, "apfs-minversion", "对齐 OpCore")

    if changes:
        for change in changes:
            logger("  [加固] {}：{} → {}（{}）".format(
                change["rule"], change["before"], change["after"], change["why"]))
    return bool(changes)


def apply_acpi(cfg, efi_dir, plan, assets_dir, logger=print, changes=None):
    """按硬件选择官方 SSDT 与二进制补丁，并做最终合法性校验。"""
    changes = changes if changes is not None else []
    selected = set(plan.get("acpi_patches") or [])
    acpi_dir = os.path.join(efi_dir, "OC", "ACPI")
    os.makedirs(acpi_dir, exist_ok=True)

    add = _list(cfg, "ACPI", "Add")
    patches = _list(cfg, "ACPI", "Patch")

    archive = os.path.join(assets_dir, "OpenCore-1.0.8-RELEASE.zip")
    with zipfile.ZipFile(archive) as bundle:
        for name in sorted(selected):
            item = data.ACPI_BY_NAME.get(name)
            if not item:
                continue
            if item.get("kind") != "ssdt":
                continue
            asset = item.get("asset", "")
            member = "Docs/AcpiSamples/Binaries/" + asset
            try:
                payload = bundle.read(member)
            except KeyError:
                logger("  [ACPI] 官方包缺少 {}，跳过。".format(asset))
                continue
            with open(os.path.join(acpi_dir, asset), "wb") as handle:
                handle.write(payload)
            if not any(entry.get("Path") == asset for entry in add):
                add.append({
                    "Comment": item["desc"],
                    "Enabled": True,
                    "Path": asset,
                })
                _record_change(changes, "acpi-add", "", asset, item["desc"])

    for name in sorted(selected):
        item = data.ACPI_BY_NAME.get(name)
        if not item or item.get("kind") != "patch":
            continue
        find = _hex_bytes(item.get("find", ""))
        replace = _hex_bytes(item.get("replace", ""))
        if not find or not replace or len(find) != len(replace) or len(find) % 4:
            logger("  [ACPI] {} 的 Find/Replace 不合法，已跳过（避免启动失败）。".format(name))
            continue
        patches.append({
            "Comment": item["desc"],
            "Enabled": True,
            "Find": find,
            "Replace": replace,
            "Mask": b"",
            "ReplaceMask": b"",
            "Count": 0,
            "Limit": 0,
            "Skip": 0,
            "TableLength": 0,
            "TableSignature": b"",
            "OemTableID": b"",
        })
        _record_change(changes, "acpi-patch", "", name, item["desc"])

    finalize_acpi(cfg, efi_dir, logger, changes)
    return bool(changes)


def finalize_acpi(cfg, efi_dir, logger=print, changes=None):
    """剔除官方手册明确会导致启动失败的配置。"""
    changes = changes if changes is not None else []
    acpi_dir = os.path.join(efi_dir, "OC", "ACPI")

    for entry in _list(cfg, "ACPI", "Patch"):
        find = entry.get("Find") or b""
        replace = entry.get("Replace") or b""
        signature = entry.get("TableSignature") or b""
        bad = (
            not isinstance(find, bytes) or not isinstance(replace, bytes)
            or not find or len(find) != len(replace)
            or (signature and len(signature) != 4)
        )
        if bad:
            if entry.get("Enabled"):
                entry["Enabled"] = False
                _record_change(changes, "acpi-bad-patch", find.hex() if isinstance(find, bytes) else str(find), "disabled",
                               "Find/Replace 长度不等或表签名非法，保留但禁用避免启动失败")
            continue

    for entry in _list(cfg, "ACPI", "Add"):
        path = str(entry.get("Path") or "")
        if not path.lower().endswith(".aml") or not os.path.isfile(os.path.join(acpi_dir, os.path.basename(path))):
            if entry.get("Enabled"):
                entry["Enabled"] = False
                _record_change(changes, "acpi-missing-ssdt", path, "disabled", "SSDT 文件不存在或不是 AML")
        elif not entry.get("Enabled"):
            entry["Enabled"] = True
            _record_change(changes, "acpi-enable-ssdt", False, True, "已放入 SSDT 但未启用，必须启用才生效")

    return bool(changes)


def repair_config(cfg, efi_dir, macos, logger=print):
    changes = []
    harden_config(cfg, macos, {}, logger, changes)
    finalize_acpi(cfg, efi_dir, logger, changes)
    return changes


def write_config(path, cfg):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        plistlib.dump(cfg, handle)
