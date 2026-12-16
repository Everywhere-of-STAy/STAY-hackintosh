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

    _set_value(security, "SecureBootModel", "Disabled", changes,
               "secure-boot", "非 Apple 硬件没有 Secure Boot 芯片，必须关闭镜像校验")
    _set_value(boot, "DmgLoading", "Signed", changes,
               "dmg-loading", "配合 SecureBootModel=Disabled，避免 Tahoe 恢复镜像 root_hash Err(0xE)")
    _set_value(boot, "Timeout", 5, changes, "boot-timeout", "保留 5 秒选择窗口")
    _set_value(debug, "Target", 0, changes, "debug-target", "关闭调试日志输出，减少启动等待")
    _set_value(uefi_quirks, "RequestBootVarRouting", True, changes,
               "boot-var-routing", "避免多引导项互相覆盖")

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

    nvram_add = _dict(cfg, "NVRAM", "Add", BOOT_GUID)
    args = str(nvram_add.get("boot-args") or "").strip()
    extra = []
    if darwin >= 25:
        extra.append("-noDC1394")
    if cpu.get("vendor") == "AMD":
        extra.append("revpatch=sbvmm,cpuname")
    if cpu.get("vendor") == "AMD" and any(g.get("vendor") == "AMD" for g in gpus):
        extra.append("agdpmod=pikera")
    # 用引擎给出的架构标签精确判定，而不是靠名字字符串猜。
    arches = [str(a) for a in (plan.get("gpu_arches") or [])]
    modern_nvidia = any(a in ("Turing", "Ampere", "Ada", "Blackwell") for a in arches) \
        or any(any(word in str(g.get("name", "")) for word in ("RTX", "Turing", "Ampere", "Ada", "Blackwell")) for g in gpus)
    if modern_nvidia:
        for item in ("-v", "amfi=0x80", "amfi_get_out_of_my_way=0x1",
                     "ipc_control_port_options=0", "nvfb=1", "nvaccel=1"):
            extra.append(item)
    # nullarc / RDNA3 APU：需要放宽 AMFI 并允许 ad-hoc 签名驱动
    if "RDNA3-APU" in arches:
        for item in ("amfi=0x80", "amfi_get_out_of_my_way=0x1", "-amfipassbeta", "phxdebug=1"):
            extra.append(item)
    for item in extra:
        if item not in args:
            args = (args + " " + item).strip()
    if args != str(nvram_add.get("boot-args") or "").strip():
        before = nvram_add.get("boot-args")
        nvram_add["boot-args"] = args
        _record_change(changes, "boot-args", before, args, "按公开 EFI 与官方手册补齐启动参数")

    # NullMoth(N卡)：csr 430A0000；nullarc(RDNA3 APU)：官方要求 7F080000
    if modern_nvidia or "RDNA3-APU" in arches:
        csr = nvram_add.get("csr-active-config")
        wanted = bytes.fromhex("7F080000") if "RDNA3-APU" in arches else bytes.fromhex("430A0000")
        if csr != wanted:
            nvram_add["csr-active-config"] = wanted
            _record_change(changes, "gpu-driver-sip", csr.hex() if isinstance(csr, bytes) else str(csr),
                           wanted.hex(), "显卡社区驱动需要放宽 AMFI/签名校验")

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
