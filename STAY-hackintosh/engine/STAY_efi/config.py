"""config.plist 生成、加固与修复（独立实现）。"""

import os
import plistlib
import random
import string
import uuid
import zipfile

from . import amd_patches
from . import data
from . import igpu as igpu_table
from . import spoof as spoof_engine
from .common import major_darwin

BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"


def load_sample(assets_dir):
    archive = os.path.join(assets_dir, "OpenCore-1.0.8-RELEASE.zip")
    if not os.path.isfile(archive):
        raise FileNotFoundError("缺少内置 OpenCorePkg：{}".format(archive))
    with zipfile.ZipFile(archive) as bundle:
        return plistlib.loads(bundle.read("Docs/Sample.plist"))


# Sample.plist 自带一堆「占位垃圾」——全是禁用的模板示例项，但 OpenCore 加载这些
# 条目会拖慢甚至破坏启动。能启动的 STAY 引擎基线把这些全部清空。这里对齐：
#   Kernel.Patch 13 条 AMD 示例补丁 / Block 2 / Force 2 /
#   Booter.MmioWhitelist 2 / Booter.ReservedMemory / Misc.Tools 3 / Misc.Entries 1
# 以及假 SMBIOS（SN=W00000000001 / MLB=M0000000000000001 / UUID 全 0 / ROM=112233445566）。
# 之前引擎用 `if not generic.get(...)` 判空填充，假值非空所以从未被替换 →
# 生成的 EFI 带着假序列号 + 模板垃圾 → 开机 🚫。这里无条件清空并生成真实值。
_SAMPLE_JUNK_SECTIONS = (
    ("Kernel", "Patch"), ("Kernel", "Block"), ("Kernel", "Force"),
    ("Booter", "MmioWhitelist"), ("Booter", "ReservedMemory"),
    ("Misc", "Tools"), ("Misc", "Entries"),
)


def sanitize_sample(cfg, changes=None):
    """清空官方 Sample.plist 的占位垃圾段，并强制生成真实 SMBIOS 身份。

    这是「生成能启动 EFI」的关键一步：Sample.plist 里的假序列号和禁用示例补丁
    不能带进最终产物。repair 场景（用户已有真机 EFI）不该走这里，由调用方控制。
    """
    changes = changes if changes is not None else []
    for section in _SAMPLE_JUNK_SECTIONS:
        node = cfg
        ok = True
        for key in section[:-1]:
            child = node.get(key) if isinstance(node, dict) else None
            if not isinstance(child, dict):
                ok = False
                break
            node = child
        if not ok:
            continue
        last = section[-1]
        old = node.get(last)
        if old:
            node[last] = []
            _record_change(changes, "sanitize-" + "-".join(section),
                           "{} 条模板占位项".format(len(old)) if isinstance(old, list) else old,
                           "清空（对齐 STAY 引擎基线）",
                           "官方 Sample.plist 的禁用示例项，带进成品会拖慢/破坏启动")

    # 无条件生成真实 SMBIOS 身份（覆盖 Sample 的假值）。
    generic = _dict(cfg, "PlatformInfo", "Generic")
    fake_serial = ("W00000000001", "M0000000000000001")
    fake_uuid = "00000000-0000-0000-0000-000000000000"
    fake_rom = bytes([0x11, 0x22, 0x33, 0x44, 0x55, 0x66])

    def _replace(key, value, rule, why):
        if generic.get(key) != value:
            _record_change(changes, rule, generic.get(key), value, why)
            generic[key] = value

    sn = generic.get("SystemSerialNumber")
    if not sn or sn in fake_serial or str(sn).upper().startswith("W0000000"):
        _replace("SystemSerialNumber", _serial(12), "sanitize-serial",
                 "替换 Sample 假序列号，避免 Tahoe 激活/启动校验失败")
    mlb = generic.get("MLB")
    if not mlb or mlb in fake_serial or str(mlb).upper().startswith("M0000000"):
        _replace("MLB", _serial(17), "sanitize-mlb", "替换 Sample 假 MLB")
    if not generic.get("SystemUUID") or generic.get("SystemUUID") == fake_uuid:
        _replace("SystemUUID", str(uuid.uuid4()).upper(), "sanitize-uuid", "替换 Sample 全 0 UUID")
    if not generic.get("ROM") or generic.get("ROM") == fake_rom:
        _replace("ROM", bytes(random.randrange(256) for _ in range(6)), "sanitize-rom",
                 "替换 Sample 假 ROM(112233445566)")
    return cfg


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


def _jsonable(value):
    """bytes（plist data）转成十六进制字符串，保证 changes 能写进结果 JSON。"""
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, bytearray):
        return bytes(value).hex()
    return value


def _record_change(changes, rule, before, after, why):
    # 2.7.1：device-id / AAPL,GfxYTile 等 data 属性是 bytes，直接记录会让 build 结果 JSON 序列化失败。
    changes.append({"rule": rule, "before": _jsonable(before), "after": _jsonable(after), "why": why})


def _set_value(node, key, value, changes, rule, why):
    before = node.get(key)
    if before == value:
        return False
    node[key] = value
    _record_change(changes, rule, before, value, why)
    return True


def harden_config(cfg, macos, plan, logger=print, changes=None, sanitize=True):
    """卡 EB / EXITBS / root_hash 的启动加固。

    macOS 26 不能再删除 WhateverGreen；新版 WEG 已修复 AMD 冲突。
    这里只动启动与安全配置，不动 kext。

    sanitize=True（build 默认）：清空官方 Sample.plist 的占位垃圾段并生成真实
    SMBIOS 身份。repair 用户已有 EFI 时应传 False，不覆盖其真实序列号。
    """
    changes = changes if changes is not None else []
    if sanitize:
        sanitize_sample(cfg, changes)
    darwin = major_darwin(macos)
    security = _dict(cfg, "Misc", "Security")
    boot = _dict(cfg, "Misc", "Boot")
    debug = _dict(cfg, "Misc", "Debug")
    kernel_quirks = _dict(cfg, "Kernel", "Quirks")
    booter_quirks = _dict(cfg, "Booter", "Quirks")
    uefi_quirks = _dict(cfg, "UEFI", "Quirks")

    # 非 OCLP 且 Big Sur(20)~Ventura(22) 用 Default，其余 Disabled。
    # needs_oclp 由 plan 传入，避免 OCLP 场景开 Default 导致补丁/镜像校验失败。
    needs_oclp = bool(plan.get("needs_oclp"))
    if not needs_oclp and 20 <= darwin < 23:
        secure_model = "Default"
    else:
        secure_model = "Disabled"
    _set_value(security, "SecureBootModel", secure_model, changes,
               "secure-boot", "Big Sur~Ventura 非 OCLP 用 Default 校验，其余关闭镜像校验以提升兼容性")
    _set_value(security, "AllowSetDefault", True, changes,
               "allow-set-default", "允许把当前引导项设为默认，方便开机直接进入 macOS")
    _set_value(security, "ScanPolicy", 0, changes,
               "scan-policy", "无限制扫描所有引导设备，避免因策略过严看不到安装盘")
    # 2.7.1 修复：DmgLoading 属于 Misc > Security，不属于 Misc > Boot。
    # 旧代码写在 boot 下，OpenCore 校验报 "No schema for DmgLoading at 1 index, context <Boot>!"。
    boot.pop("DmgLoading", None)
    _set_value(security, "DmgLoading", "Signed", changes,
               "dmg-loading", "避免 Tahoe 恢复镜像 root_hash Err(0xE)")
    # Sample.plist 的 Vault=Secure 需要随附 vault.plist/vault.sig；本工具不生成签名，
    # 保留 Secure 会让 OpenCore 报 "Configuration requires vault but no vault provided!" 并拒绝启动。
    # 没有签名文件时必须降到 Optional（有 vault 才校验，没有则放行）。
    vault = str(security.get("Vault", "")).strip()
    if vault.lower() not in ("optional", "basic", ""):
        _set_value(security, "Vault", "Optional", changes,
                   "vault-optional", "未附带 vault 签名文件时必须设为 Optional，否则 OpenCore 拒绝启动")
    _set_value(boot, "Timeout", 5, changes, "boot-timeout", "保留 5 秒选择窗口")
    _set_value(debug, "Target", 0, changes, "debug-target", "关闭调试日志输出，减少启动等待")
    _set_value(uefi_quirks, "RequestBootVarRouting", True, changes,
               "boot-var-routing", "避免多引导项互相覆盖")

    # 对齐 STAY EFI 引擎config_prodigy.load_drivers()：UEFI 驱动只保留真正需要的一组，
    # Sample.plist 自带的 40+ 个网络/Virtio/USB 驱动条目全部剔除，避免“一堆不需要的驱动”。
    # 官方 OpenCorePkg 不含闭源 HfsPlus.efi，用开源 OpenHfsPlus.efi 替代。
    drivers = _list(cfg, "UEFI", "Drivers")
    _keep = ["OpenRuntime.efi", "OpenHfsPlus.efi"]
    if darwin >= 25:
        _keep.append("apfs_aligned.efi")  # STAY 引擎: Tahoe(>=25) 必须用对齐 APFS 驱动
    _keep.append("ResetNvramEntry.efi")
    if (plan.get("board", {}) if isinstance(plan, dict) else {}).get("laptop"):
        # 笔记本保留 OpenCanopy 图形菜单；桌面 UEFI 不需要这些附加驱动。
        _keep.append("OpenCanopy.efi")
        _keep.append("HiiDatabase.efi")
    def _drv_entry(path):
        return {"Arguments": "", "Comment": "", "Enabled": True,
                "HideVerbose": path == "apfs_aligned.efi", "LoadEarly": False, "Path": path}
    new_drivers = [_drv_entry(p) for p in _keep]
    if [str(d.get("Path")) for d in drivers] != _keep:
        _record_change(changes, "uefi-drivers",
                       ", ".join(str(d.get("Path")) for d in drivers if d.get("Enabled")),
                       ", ".join(_keep),
                       "按 STAY 引擎精简 UEFI 驱动；Tahoe 加 apfs_aligned.efi")
    del drivers[:]
    drivers.extend(new_drivers)

    cpu = plan.get("cpu", {}) if isinstance(plan, dict) else {}
    board = plan.get("board", {}) if isinstance(plan, dict) else {}
    gpus = plan.get("gpus", []) if isinstance(plan, dict) else []
    chipset = str(board.get("chipset", "")).lower()
    board_name = str(board.get("name", "")).lower()
    generation = cpu.get("generation", 0) or 0

    # 2.7.1 修复：SetupVirtualMap 属于 Booter > Quirks，不是 Kernel > Quirks。
    # 旧代码写在 kernel 下，OpenCore 校验报 "No schema for SetupVirtualMap at 21 index, context <Quirks>!"
    # （21 正是它在 Kernel.Quirks 里的错位索引）。清除任何历史错写。
    kernel_quirks.pop("SetupVirtualMap", None)
    # OpenCore 官方手册：Skylake 之后一般不需要 SetupVirtualMap，
    # 但部分 Gigabyte 固件仍需要；Z390/Ice Lake 需要 ProtectUefiServices。
    if "gigabyte" in board_name:
        _set_value(booter_quirks, "SetupVirtualMap", True, changes,
                   "setup-virtual-map", "Gigabyte 固件常见启动依赖")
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

    # AMD 平台（对齐 ryzen-hackintosh / R9000P / TongFang 成品 EFI）。
    if cpu.get("vendor") == "AMD":
        for key, val, rule, why in (
            ("RebuildAppleMemoryMap", True, "amd-memory-map", "AMD 平台重建 Apple 内存映射（成品 EFI 共性）"),
            ("SyncRuntimePermissions", True, "amd-runtime-perms", "AMD 平台同步运行时权限"),
            ("SetupVirtualMap", True, "amd-virtual-map", "AMD 平台建立虚拟内存映射"),
            ("EnableWriteUnprotector", False, "amd-write-unprotector", "与 RebuildAppleMemoryMap 互斥，关闭"),
        ):
            _set_value(booter_quirks, key, val, changes, rule, why)

    # 通用 Quirks：按 OpenCore 官方手册与大量成品 EFI 的共性配置。
    _set_value(booter_quirks, "AvoidRuntimeDefrag", True, changes,
               "avoid-runtime-defrag", "官方手册：避免运行时内存碎片导致启动失败")
    _set_value(booter_quirks, "EnableSafeModeSlide", True, changes,
               "safe-mode-slide", "官方手册：UEFI 固件安全模式需要 slide")
    _set_value(booter_quirks, "ProvideCustomSlide", True, changes,
               "provide-custom-slide", "官方手册：UEFI 固件提供自定义 slide")
    kernel_quirks_local = _dict(cfg, "Kernel", "Quirks")
    # PanicNoKextDump 属于 Kernel > Quirks，不是 Booter > Quirks；旧代码写在 Booter 下无效。
    _set_value(kernel_quirks_local, "PanicNoKextDump", True, changes, "kernel-panic-dump",
               "官方手册：内核崩溃时不转储 kext 信息，减少卡 EB 时的冗长输出")
    _set_value(kernel_quirks_local, "PowerTimeoutKernelPanic", True, changes,
               "power-timeout-panic", "官方手册：修复部分 Intel 显卡电源超时崩溃")
    # CFG Lock（MSR 0xE2）解锁：对齐 STAY 引擎config_prodigy.cpu_quirks 的规则。
    # STAY 引擎用 IntelCPUGenerations[62:]（Ivy Bridge 及更早）判 AppleCpuPmCfgLock，
    # 其余 Intel（含 Skylake/Kaby/Comet…）判 AppleXcpmCfgLock；AMD 两者都不开。
    # 漏掉 AppleXcpmCfgLock 会让锁了 CFG Lock 的 Intel 平台在内核早期 panic → 开机 🚫。
    _vendor = str(cpu.get("vendor", ""))
    if _vendor == "AMD":
        _set_value(kernel_quirks_local, "AppleCpuPmCfgLock", False, changes,
                   "cfg-lock-amd", "AMD 平台无 Intel CFG Lock，关闭")
        _set_value(kernel_quirks_local, "AppleXcpmCfgLock", False, changes,
                   "cfg-lock-amd", "AMD 平台无 Intel CFG Lock，关闭")
    elif _vendor == "Intel":
        # generation ≤ 3 ≈ Ivy/Sandy Bridge 及更早 → AppleCpuPmCfgLock，否则 AppleXcpmCfgLock。
        _old_gen = isinstance(generation, (int, float)) and generation <= 3
        _set_value(kernel_quirks_local, "AppleCpuPmCfgLock", True if _old_gen else False, changes,
                   "cfg-lock-cpu-pm", "Intel Ivy Bridge 及更早平台需解锁 AppleCpuPmCfgLock")
        _set_value(kernel_quirks_local, "AppleXcpmCfgLock", False if _old_gen else True, changes,
                   "cfg-lock-xcpm", "Intel Skylake 及以后平台需解锁 AppleXcpmCfgLock（漏开会开机 🚫）")
    _set_value(kernel_quirks_local, "CustomSMBIOSGuid", True, changes,
               "custom-smbios-guid", "官方手册：使用一个自定义 SMBIOS GUID")
    # 成品 EFI 共性：消费级平台 VT-d 无法直通，开启 IOMapper 会卡在 PCI 配置。
    # 无论 Intel/AMD 都关闭；同时 macOS 11.3+ XhciPortLimit 已失效，必须关闭，靠 USBMap/SSDT 映射端口。
    _set_value(kernel_quirks_local, "DisableIoMapper", True, changes,
               "disable-io-mapper", "成品 EFI 共性：关闭 IOMapper 规避消费级平台 VT-d 卡 PCI")
    _set_value(kernel_quirks_local, "XhciPortLimit", False, changes,
               "xhci-port-limit", "成品 EFI 共性：macOS 11.3+ 该 Quirk 失效，关闭并用 USBMap/SSDT 映射")
    # AMD CPU 专有：上报正确频率 + 关闭原生电源管理。
    if cpu.get("vendor") == "AMD":
        _set_value(kernel_quirks_local, "ProvideCurrentCpuInfo", True, changes,
                   "provide-cpu-info", "AMD CPU 需要上报正确频率，避免性能/睡眠异常")
        emulate = _dict(cfg, "Kernel", "Emulate")
        _set_value(emulate, "DummyPowerManagement", True, changes,
                   "dummy-power-management", "AMD 平台无 Apple 原生电源管理，用虚拟电源管理")
        _set_value(kernel_quirks_local, "DisableLinkeditJettison", True, changes,
                   "amd-linkedit", "AMD 成品 EFI 共性：避免链接编辑段被回收导致驱动加载失败")
        _set_value(kernel_quirks_local, "SetApfsTrimTimeout", -1, changes,
                   "amd-apfs-trim", "AMD 平台取消 APFS TRIM 超时限制，提升 NVMe 兼容")
        # RestrictEvents：显示真实 AMD CPU 名称 + 伪装更新（R9000P/TongFang/Firebat 均写入）。
        rev = _dict(cfg, "NVRAM", "Add", "4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102")
        _set_value(rev, "revcpu", b"\x01", changes, "amd-revcpu", "让 RestrictEvents 接管 CPU 名称/更新")
        _set_value(rev, "revpatch", "sbvmm,cpuname", changes, "amd-revpatch", "RestrictEvents：sbvmm + cpuname")
        if cpu.get("name"):
            _set_value(rev, "revcpuname", str(cpu.get("name")), changes, "amd-revcpuname",
                       "关于本机显示真实 AMD 处理器名称")

    # Intel 11 代及以上：无同代真机，注入受支持的 Comet Lake CPUID（X-STATION V2 / QuickEFI）。
    # 12 代起另需 ProvideCurrentCpuInfo（QuickEFI kernelQuirks_desktop_12th）。
    if cpu.get("vendor") == "Intel" and generation >= 11:
        emulate = _dict(cfg, "Kernel", "Emulate")
        if generation == 11:
            cpuid, mask = "e5060700000000000000000000000000", "ffffffff000000000000000000000000"
            why = "Tiger Lake 无同代真机：伪装 Comet Lake CPUID（X-STATION V2 实测）"
        else:
            cpuid, mask = "55060a00000000000000000000000000", "ffffffff000000000000000000000000"
            why = "12 代及以上 Intel 伪装受支持的 CPUID（对齐 QuickEFI）"
        _set_value(emulate, "Cpuid1Data", bytes.fromhex(cpuid), changes, "intel-cpuid-spoof", why)
        _set_value(emulate, "Cpuid1Mask", bytes.fromhex(mask), changes, "intel-cpuid-mask",
                   "仅覆盖 CPUID 型号字段，其余特性位保持原值")
        if generation >= 12:
            _set_value(kernel_quirks_local, "ProvideCurrentCpuInfo", True, changes,
                       "intel-provide-cpu-info", "12 代及以上 Intel 上报当前 CPU 信息，避免内核异常")

    nvram_add = _dict(cfg, "NVRAM", "Add", BOOT_GUID)
    if board.get("laptop"):
        # 原生蓝牙固件加载的 NVRAM 变量（R9000P / TongFang / X-STATION 成品 EFI 共性）。
        if "bluetoothExternalDongleFailed" not in nvram_add:
            nvram_add["bluetoothExternalDongleFailed"] = b"\x00"
            _record_change(changes, "bt-nvram", "", "bluetoothExternalDongleFailed=00",
                           "笔记本原生蓝牙固件加载所需 NVRAM 变量")
        if "bluetoothInternalControllerInfo" not in nvram_add:
            nvram_add["bluetoothInternalControllerInfo"] = bytes(14)
            _record_change(changes, "bt-nvram", "", "bluetoothInternalControllerInfo=0",
                           "笔记本原生蓝牙控制器信息占位（由驱动写入）")
    args = str(nvram_add.get("boot-args") or "").strip()
    # 对齐 STAY EFI 引擎config_prodigy.boot_args() 的基础三项。
    # STAY 引擎boot_args() 基础三项，顺序也对齐：-v debug=0x100 keepsyms=1。
    # 不再注入 -noDC1394 / -no_compat_check：STAY 引擎不含这两项，实测 Tahoe 也不需要。
    extra = ["-v", "debug=0x100", "keepsyms=1"]
    needs_oclp = bool(plan.get("needs_oclp"))
    # STAY 引擎：needs_oclp 且 Tahoe(25)+ 需 -amfipassbeta 放行 OCLP 根补丁。
    if needs_oclp and darwin >= 25:
        extra.append("-amfipassbeta")

    if cpu.get("vendor") == "AMD":
        extra.append("revpatch=sbvmm,cpuname")
        # AMD 笔记本 I2C 触控板（R9000P 实测）：GPIO 中断未通时强制轮询。
        if board.get("laptop") and "VoodooI2C" in (plan.get("kexts") or []):
            extra.append("-vi2c-force-polling")

    # 用引擎给出的架构标签精确判定，而不是靠名字字符串猜。
    # 以下参数严格按各新驱动仓库 README 原文，且互斥处理（避免同时开两个 GPU 驱动）。
    arches = [str(a) for a in (plan.get("gpu_arches") or [])]
    modern_nvidia = any(a in ("Turing", "Ampere", "Ada", "Blackwell") for a in arches) \
        or any(any(word in str(g.get("name", "")) for word in ("RTX", "Turing", "Ampere", "Ada", "Blackwell")) for g in gpus)
    is_intel_xe = any(a in ("Xe", "Xe2") for a in arches)
    arc_discrete = any(str(g.get("pid", "")).strip().upper().replace("0X", "") in _ARC_DISCRETE_PIDS
                       for g in gpus)
    # Garnet(RDNA4) 明确不用 WhateverGreen；WhateverXe 也明确不能和 WEG 同开。
    standalone_driver = "RDNA4" in arches or (is_intel_xe and not arc_discrete)

    # AMD Navi/RDNA 独显原生驱动：STAY 引擎需要 agdpmod=pikera。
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
    if is_intel_xe and not arc_discrete:
        for item in ("-allow3d", "-disablegfxfirmware"):
            extra.append(item)
    # Intel Arc 独显（Battlemage）：intel-gpu-macos-driver 0.1.8 stage2 要求：
    # boot-args amfi_get_out_of_my_way=0x1 + intelxe_surfvram=2；ResizeAppleGpuBars=10；
    # ReconnectGraphicsOnConnect=false；SIP csr 03080000（下方 is_intel_xe 分支已覆盖）。
    if arc_discrete:
        for item in ("amfi_get_out_of_my_way=0x1", "intelxe_surfvram=2"):
            extra.append(item)
        _set_value(booter_quirks, "ResizeAppleGpuBars", 10, changes, "arc-bars",
                   "Intel Arc 独显：macOS 每卡最多映射 1GB BAR，ResizeAppleGpuBars=10")
        _set_value(_dict(cfg, "UEFI", "Output"), "ReconnectGraphicsOnConnect", False, changes,
                   "arc-output", "Arc 驱动接管前避免 OpenCore 控制台抢占输出连接")
    # AMDRadeonRDNA4 / Garnet README: amfi_get_out_of_my_way=0x1（放宽 AMFI 加载 ad-hoc 用户态 bundle）
    if "RDNA4" in arches:
        extra.append("amfi_get_out_of_my_way=0x1")
    # 砺算 LX 7G100 README: amfi=0x80 amfi_get_out_of_my_way=0x1
    if "Lisuan" in arches:
        for item in ("amfi=0x80", "amfi_get_out_of_my_way=0x1"):
            extra.append(item)
    # 无 AVX2 的 AMD 原生驱动卡 + OCLP 根补丁：STAY 引擎用 -amd_no_dgpu_accel
    if needs_oclp and any(a in ("RDNA1/Navi", "RDNA2", "GCN/Polaris", "GCN") for a in arches):
        extra.append("-amd_no_dgpu_accel")
    # 仿冒引擎要求的启动参数（例如 AMD Lexa 仿冒 67FF 后的 -radcodec）
    for item in spoof_engine.boot_args(spoof_engine.detect(plan, darwin)):
        if item not in extra:
            extra.append(item)
    # STAY 引擎boot_args()：选中 AppleALC 且声卡命中 codec 表时加 alcid=<layout>。
    if "AppleALC" in (plan.get("kexts") or []):
        _codec = str(plan.get("audio_codec_id") or "").upper()
        _layout = 0
        if _codec:
            try:
                import json as _json
                _tbl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "codec_layouts.json")
                with open(_tbl_path, encoding="utf-8-sig") as _fh:
                    _layout = int(_json.load(_fh).get(_codec, 0))
            except Exception:
                _layout = 0
        if _layout:
            extra.append("alcid={}".format(_layout))
    merged = args
    for item in extra:
        if item not in merged:
            merged = (merged + " " + item).strip()
    if merged != args:
        before = args
        nvram_add["boot-args"] = merged
        _record_change(changes, "boot-args", before, merged,
                       "基础启动参数 + 新驱动（NullMoth/nullarc/Garnet/Xe）按各自要求追加")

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
    elif "Rembrandt-APU" in arches:
        wanted_csr = bytes.fromhex("03080000")  # Radeonized：允许未签名 kext / AuxKC
        sip_reason = "Radeonized README：放宽 SIP 以加载未签名 kext（RBAMDFramebuffer 进 AuxKC）"
    elif "RDNA3-APU" in arches:
        wanted_csr = bytes.fromhex("7F080000")  # nullarc：放宽 AMFI + 文件系统保护
        sip_reason = "nullarc：需放宽 AMFI/签名校验加载 ad-hoc 驱动"
    elif "Lisuan" in arches:
        wanted_csr = bytes.fromhex("7F080000")  # 砺算 README：需关 SIP + AMFI
        sip_reason = "砺算 README：加载未签名 kext 需关闭 SIP 并放宽 AMFI"
    else:
        # STAY 引擎csr_active_config()：无特殊第三方 GPU 驱动命中时的默认值。
        if darwin >= 20:
            wanted_csr = bytes.fromhex("030A0000")
        elif darwin >= 18:
            wanted_csr = bytes.fromhex("FF070000")
        else:
            wanted_csr = bytes.fromhex("FF030000")
        sip_reason = "STAY 引擎默认 SIP 配置（Darwin {}）".format(darwin)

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
                # OpenCore 1.0.8 Kernel.Block schema 只有 MaxKernel/MinKernel，没有 MatchKernel。
                # 旧代码写 MatchKernel 会报 "No schema for MatchKernel ... context <Block>!"。
                "MaxKernel": "",
                "MinKernel": "",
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
    # 2.7.1 关键修复：把 planner 算出的机型写进 config。
    # 旧代码从未设置 SystemProductName，生成的 EFI 一直沿用 Sample.plist 的 iMac19,1，
    # 导致 choose_smbios 的全部机型逻辑（含上一轮修的 Apple Silicon 误用）对最终产物完全无效。
    # 用户硬件 Skylake i5-6400 台式应为 iMac17,1，却生成 iMac19,1（Coffee Lake），
    # 造成 CPU 型号识别错误、电源管理异常。repair 场景 plan 里没有 smbios，保留用户原值。
    smbios = str(plan.get("smbios") or "").strip() if isinstance(plan, dict) else ""
    if smbios and generic.get("SystemProductName") != smbios:
        _set_value(generic, "SystemProductName", smbios, changes,
                   "smbios-model", "写入按硬件选定的机型（官方 Sample 默认 iMac19,1 与实际硬件不符）")
    if not generic.get("SystemSerialNumber"):
        generic["SystemSerialNumber"] = _serial(12)
    if not generic.get("MLB"):
        generic["MLB"] = _serial(17)
    if not generic.get("SystemUUID"):
        generic["SystemUUID"] = str(uuid.uuid4()).upper()
    if not generic.get("ROM"):
        generic["ROM"] = bytes(random.randrange(256) for _ in range(6))
    _dict(cfg, "PlatformInfo")["Automatic"] = True
    # Custom 模式 + Tahoe 关闭 APFS Jumpstart（避免恢复卷挂载问题）
    _set_value(cfg["PlatformInfo"], "UpdateSMBIOSMode", "Custom", changes,
               "smbios-mode", "使用自定义 SMBIOS 更新模式，避免覆盖生成的机型信息")
    if darwin >= 25:
        apfs = _dict(cfg, "UEFI", "APFS")
        _set_value(apfs, "EnableJumpstart", False, changes,
                   "apfs-jumpstart", "Tahoe 26 关闭 APFS Jumpstart，避免恢复卷挂载问题")
        _set_value(apfs, "MinDate", -1, changes, "apfs-mindate", "不限制 APFS 驱动日期，兼容 Tahoe 恢复环境")
        _set_value(apfs, "MinVersion", -1, changes, "apfs-minversion", "不限制 APFS 驱动版本，兼容 Tahoe 恢复环境")

    if changes:
        for change in changes:
            logger("  [加固] {}：{} → {}（{}）".format(
                change["rule"], change["before"], change["after"], change["why"]))
    return bool(changes)


# igpu.lookup 允许写入 DeviceProperties 的键（过滤纯装饰性字段，保留 framebuffer/仿冒相关）。
# Intel Arc 独显（Battlemage/BMG）设备 ID：走 intel-gpu-macos-driver 独立安装路径。
_ARC_DISCRETE_PIDS = ("E202", "E20B", "E20C", "E20D", "E210", "E211", "E212",
                      "E215", "E216", "E220", "E221", "E222", "E223")


_IGPU_LOOKUP_KEYS = (
    "AAPL,ig-platform-id", "device-id", "framebuffer-patch-enable", "framebuffer-stolenmem",
    "framebuffer-fbmem", "framebuffer-cursormem", "framebuffer-unifiedmem", "framebuffer-flags",
    "framebuffer-pipecount", "framebuffer-portcount", "framebuffer-memorycount",
    "enable-hdmi20", "force-online", "model",
)


def apply_amd_patches(cfg, plan, logger=print, changes=None):
    """AMD Ryzen 平台：写入 27 条 AMD_Vanilla/PAT/Visual 内核补丁并填物理核心数。

    参考 R9000P ADR10（8945HX 16 核）/ Firebat U6C（H 255 8 核）/ TongFang 7840HS 的实测配置。
    """
    changes = changes if changes is not None else []
    cpu = plan.get("cpu", {}) if isinstance(plan, dict) else {}
    if str(cpu.get("vendor", "")) != "AMD":
        return False
    try:
        cores = int(cpu.get("cores") or 4)
    except (TypeError, ValueError):
        cores = 4
    cores = max(1, min(32, cores))
    entries = []
    for item in amd_patches.PATCHES:
        replace = bytearray(bytes.fromhex(item["Replace"]))
        if item.get("cores") and len(replace) > 1:
            replace[1] = cores & 0xFF
        entries.append({
            "Arch": "Any",
            "Base": item.get("Base", ""),
            "Comment": item["Comment"],
            "Count": int(item.get("Count", 1)),
            "Enabled": bool(item.get("Enabled", True)),
            "Find": bytes.fromhex(item.get("Find", "")),
            "Identifier": item.get("Identifier", "kernel"),
            "Limit": int(item.get("Limit", 0)),
            "Mask": bytes.fromhex(item.get("Mask", "")),
            "MaxKernel": item.get("MaxKernel", ""),
            "MinKernel": item.get("MinKernel", ""),
            "Replace": bytes(replace),
            "ReplaceMask": bytes.fromhex(item.get("ReplaceMask", "")),
            "Skip": int(item.get("Skip", 0)),
        })
    kernel = _dict(cfg, "Kernel")
    before = len(kernel.get("Patch") or [])
    kernel["Patch"] = entries
    _record_change(changes, "amd-kernel-patches", before, len(entries),
                   "AMD 平台必需：AMD_Vanilla + PAT + 非单调时间补丁（按 Darwin 版本分段）")
    logger("  [AMD 补丁] 已写入 {} 条内核补丁（物理核心数 {}，cpuid 核心数补丁已按核心数改写）".format(
        len(entries), cores))
    return True


def apply_device_properties(cfg, macos, plan, logger=print, changes=None):
    """注入 Intel 核显 framebuffer 与必要的 device-id 仿冒（WhateverGreen）。

    每项 framebuffer = (台式默认, 台式 headless, 笔记本)，为 plist data 十六进制字节。

    Skylake (HD 5xx) 在 Sonoma 14+ 被 Apple 移除原生驱动，Dortania 与社区实测的
    可靠方案是把 HD 530 仿冒成 Kaby Lake HD 620：device-id=16590000 (0x5916)，
    ig-platform-id 用 Kaby Lake 值，并加 AAPL,GfxYTile 修复仿冒后的闪烁/伪影。
    Ventura 及更老系统仍用 Skylake 原生 framebuffer（无需仿冒）。
    独显机器把核显设为 headless（只做编解码加速、不抢视频输出）；纯核显用默认。
    """
    changes = changes if changes is not None else []
    cpu = plan.get("cpu", {}) if isinstance(plan, dict) else {}
    gpus = plan.get("gpus", []) if isinstance(plan, dict) else []
    board = plan.get("board", {}) if isinstance(plan, dict) else {}
    darwin = major_darwin(macos)
    actions = spoof_engine.detect(plan, macos)
    add = _dict(cfg, "DeviceProperties", "Add")
    changed = False

    # 独显仿冒（AMD Lexa 等）：不依赖 CPU 厂商，任何平台都注入。
    for action in actions:
        if action.get("role") != "dgpu":
            continue
        dnode = _dict(add, action["path"])
        for key, val in (action.get("props") or {}).items():
            wanted = val if key in ("model", "hda-gfx") else _hex_bytes(val)
            if dnode.get(key) != wanted:
                _set_value(dnode, key, wanted, changes, action["rule"], action["why"])
                changed = True
                logger("  [独显仿冒] {} {}={}（{}）".format(
                    action.get("device", ""), key, val, action.get("why", "")))

    if str(cpu.get("vendor", "")) != "Intel":
        return changed

    try:
        gen = int(cpu.get("generation") or 0)
    except (TypeError, ValueError):
        gen = 0

    # 原生 framebuffer 表（Ventura 及更老 / 非 Skylake 使用）。
    table = {
        6: ("00001219", "01001219", "00001619"),   # Skylake HD 530
        7: ("00001659", "03001259", "00001B59"),   # Kaby Lake HD 630 / 620
        8: ("07009B3E", "0300923E", "0900A53E"),   # Coffee Lake UHD 630
        9: ("07009B3E", "0300923E", "0900A53E"),   # Coffee Lake Refresh
        10: ("0000C89B", "0300C89B", "0900A53E"),  # Comet Lake UHD 630
    }
    # Sonoma 14+ 下 Skylake 必须仿冒 Kaby Lake 才有加速（framebuffer 用 KBL 值）。
    kbl_table = ("00001259", "03001259", "00001B59")  # 台式默认, headless, 笔记本
    SKL_SPOOF_DEVICE_ID = "16590000"                  # 0x5916 HD 620, WEG SKL→KBL
    if gen not in table:
        return changed

    # 用 detect_gpus 已按 device-id 精确算出的 arch 识别核显，名称关键字只作兜底。
    # 采集器缺 Name 时 flatten_devices 用 Device ID 当名称（如 "8086:1912"），
    # 只匹配名称关键字会漏掉核显，导致 HD530/UHD630 不注入 framebuffer（黑屏）。
    igpu_arches = ("HD 5xx (Skylake)", "UHD 6xx", "UHD 7xx", "Iris Plus")
    igpu = [g for g in gpus if str(g.get("vendor", "")) == "Intel" and
            (str(g.get("arch", "")) in igpu_arches
             or any(k in str(g.get("name", "")).lower() for k in ("hd graphics", "uhd", "iris")))]
    if not igpu:
        return changed

    # 仿冒引擎按 Device ID 判定核显是否要仿冒（Skylake 在 Darwin 23+ 仿冒 KBL）。
    igpu_spoof = next((a for a in actions if a.get("role") == "igpu" and a.get("rule") == "skylake-spoof-device-id"), None)
    spoof = bool(igpu_spoof)
    desktop, headless, laptop_fb = kbl_table if spoof else table[gen]
    # 非核显即独显（含 Intel Arc）；用数量差判断，避免把 Arc 独显误算成核显。
    has_dgpu = len(igpu) < len(gpus)
    node = _dict(add, "PciRoot(0x0)/Pci(0x2,0x0)")

    # 2.8b：按 CPU 型号查 QuickEFI iigpufb 精确 framebuffer（同代桌面/移动、UHD620/630 各不相同）。
    # 仿冒方案（Skylake→KBL）优先走下方仿冒逻辑；查不到型号时回退按代际表。
    entry = None if spoof else igpu_table.lookup(cpu.get("name", ""))
    model_props = {}
    if entry:
        model_props = {k: v for k, v in (entry.get("props") or {}).items() if k in _IGPU_LOOKUP_KEYS}

    if model_props and "AAPL,ig-platform-id" in model_props:
        value = model_props.pop("AAPL,ig-platform-id")
        for key, val in model_props.items():
            if node.get(key) != val:
                _set_value(node, key, val, changes, "igpu-model",
                           "按 CPU 型号 {} 精确匹配核显属性（QuickEFI iigpufb）".format(entry.get("key", "")))
                changed = True
        if not board.get("laptop") and has_dgpu:
            # 独显台式机：核显只做编解码 → platform-id 用 headless，其它属性沿用型号表。
            value, why = headless, "独显台式机核显 headless（保留型号表 device-id/framebuffer 属性）"
        elif board.get("laptop"):
            why = "笔记本核显按 CPU 型号精确匹配 framebuffer（QuickEFI iigpufb）"
        else:
            why = "纯核显台式机按 CPU 型号精确匹配 framebuffer（QuickEFI iigpufb）"
    elif board.get("laptop"):
        value, why = laptop_fb, "笔记本核显使用对应代际的笔记本 framebuffer"
    elif has_dgpu:
        value, why = headless, "独显机器将核显设为 headless，只做编解码加速不抢视频输出"
    else:
        value, why = desktop, "纯核显机器使用对应代际的桌面默认 framebuffer"

    # STAY 引擎deviceproperties()：声卡命中 codec 表时用推荐 layout 覆盖 Sample 默认 layout-id=1。
    _codec = str(plan.get("audio_codec_id") or "").upper()
    if _codec and "AppleALC" in (plan.get("kexts") or []):
        try:
            import json as _json
            _tbl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "codec_layouts.json")
            with open(_tbl_path, encoding="utf-8-sig") as _fh:
                _layout = int(_json.load(_fh).get(_codec, 0))
        except Exception:
            _layout = 0
        if _layout:
            # Sample.plist 默认在 Pci(0x1b,0)（100 系 LPC 声卡控制器）写 layout-id。
            _audio_node = _dict(add, "PciRoot(0x0)/Pci(0x1b,0x0)")
            _want_lay = bytes((_layout & 0xFF, 0, 0, 0))
            if _audio_node.get("layout-id") != _want_lay:
                _audio_node["layout-id"] = _want_lay
                _record_change(changes, "audio-layout-id", "1", str(_layout),
                               "STAY 引擎codec_layouts：{} 推荐 layout {}".format(_codec, _layout))
                changed = True

    wanted = bytes(value) if isinstance(value, (bytes, bytearray)) else _hex_bytes(value)
    before = node.get("AAPL,ig-platform-id")
    if before != wanted:
        node["AAPL,ig-platform-id"] = wanted
        shown = value if isinstance(value, str) else wanted.hex()
        _record_change(changes, "ig-platform-id", before.hex() if isinstance(before, bytes) else str(before or ""),
                       shown, why)
        changed = True
        logger("  [核显] AAPL,ig-platform-id={}（{}）".format(shown, why))

    if spoof and igpu_spoof:
        # 由仿冒引擎给出具体键值（Skylake→Kaby Lake HD 620）
        for key, val in (igpu_spoof.get("props") or {}).items():
            wanted_prop = _hex_bytes(val) if key in ("device-id", "AAPL,GfxYTile") else val
            if node.get(key) != wanted_prop:
                _set_value(node, key, wanted_prop, changes, igpu_spoof["rule"], igpu_spoof["why"])
                changed = True
                logger("  [核显仿冒] {}={}（{}）".format(key, val, igpu_spoof["why"]))
    return changed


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
            # OpenCore schema 拼写是 OemTableId（小写 d），旧代码 OemTableID 会触发 schema 报错。
            "OemTableId": b"",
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
    # repair 场景：用户已有真机 EFI，保留其真实序列号与已有补丁，不跑 sanitize。
    harden_config(cfg, macos, {}, logger, changes, sanitize=False)
    finalize_acpi(cfg, efi_dir, logger, changes)
    return changes


# 需要严格校验的固定 schema 字典（键名固定，不含动态设备路径/kext 名）。
# 这些段落正是 OpenCore 校验最严、放错键就报 "No schema for ... context <...>!" 的地方。
_SCHEMA_DICTS = (
    ("Booter", "Quirks"), ("Kernel", "Quirks"), ("UEFI", "Quirks"),
    ("Misc", "Boot"), ("Misc", "Security"), ("Misc", "Debug"),
    ("Boot", "Security", "Apple"), ("NVRAM", "Security"),
)
# 数组元素模板：元素本身是字典但键名固定（不是设备路径/文件名动态键）。
# 2.7.1 发现 MatchKernel（应为 MaxKernel/MinKernel）、OemTableID（应为 OemTableId）都写错过。
_SCHEMA_LIST_TEMPLATES = (
    ("Kernel", "Block"), ("Kernel", "Add"), ("Kernel", "Delete"),
    ("ACPI", "Add"), ("ACPI", "Patch"), ("UEFI", "Drivers"),
    ("Misc", "Entries"), ("Misc", "Tools"),
)


def audit_schema(cfg, assets_dir, logger=print, changes=None, drop=False):
    """以内置 OpenCore 官方 Sample.plist 为真值，校验固定 schema 段落的键是否合法。

    返回非法键列表 [(点分路径, 键名)]。OpenCore 启动时会逐键校验，任何写在错误段落的键都会让
    它报 "No schema for <key> at N index, context <section>!" 并拒绝继续。2.7.1 用户实机就因
    DmgLoading 误入 Misc.Boot、SetupVirtualMap 误入 Kernel.Quirks 而启动失败。此函数作为生成后
    的最后一道防线：drop=True 时把非法键直接移除，杜绝同类回归。

    动态段落（DeviceProperties.Add、Kernel.Add、UEFI.Drivers 等）的键是设备路径/文件名，不校验。
    """
    sample = load_sample(assets_dir)
    problems = []

    def node_at(root, path):
        node = root
        for key in path:
            if not isinstance(node, dict):
                return {}
            node = node.get(key)
            if not isinstance(node, dict):
                return {}
        return node

    def drop_key(label, key, container):
        problems.append((label, key))
        if drop and isinstance(container, dict):
            container.pop(key, None)
            if changes is not None:
                _record_change(changes, "schema-drop-key", label + "." + key, "removed",
                               "OpenCore 1.0.8 schema 中不存在此键，写在错误段落会导致启动被拒")

    for path in _SCHEMA_DICTS:
        allowed = node_at(sample, path)
        actual = node_at(cfg, path)
        if not allowed or not actual:
            continue
        for key in list(actual.keys()):
            if key not in allowed:
                drop_key(".".join(path), key, actual)

    for path in _SCHEMA_LIST_TEMPLATES:
        tpl_list = node_at(sample, path[:-1]).get(path[-1])
        act_list = node_at(cfg, path[:-1]).get(path[-1])
        if not isinstance(tpl_list, list) or not isinstance(act_list, list):
            continue
        if not tpl_list:
            continue
        allowed_keys = set(tpl_list[0].keys()) if isinstance(tpl_list[0], dict) else set()
        if not allowed_keys:
            continue
        label = ".".join(path)
        for idx, entry in enumerate(act_list):
            if not isinstance(entry, dict):
                continue
            for key in list(entry.keys()):
                if key not in allowed_keys:
                    drop_key("{}[{}]".format(label, idx), key, entry)

    if problems:
        logger("警告：config 中有 {} 个不符合 OpenCore schema 的键：{}".format(
            len(problems), ", ".join(p + "." + k for p, k in problems)))
    return problems


def write_config(path, cfg):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        plistlib.dump(cfg, handle)
