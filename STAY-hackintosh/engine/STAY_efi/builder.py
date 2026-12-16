"""EFI 组装与已有 EFI 修复（独立实现）。"""

import os
import plistlib
import shutil
import tempfile
import zipfile

from . import config
from . import downloader
from .common import log, write_json

OC_VERSION = "1.0.8"
ASSETS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "assets"))


def _plain(value):
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def extract_official_efi(work_dir, logger=log):
    archive = os.path.join(ASSETS_DIR, "OpenCore-1.0.8-RELEASE.zip")
    with zipfile.ZipFile(archive) as bundle:
        prefix = None
        for name in bundle.namelist():
            if name.startswith("X64/EFI/") and name.lower().endswith("opencore.efi"):
                prefix = "X64/EFI/"
                break
        if prefix is None:
            for name in bundle.namelist():
                if name.startswith("EFI/") and name.lower().endswith("opencore.efi"):
                    prefix = "EFI/"
                    break
        if prefix is None:
            raise RuntimeError("内置 OpenCorePkg 里找不到 X64 EFI 目录")

        target = os.path.join(work_dir, "EFI")
        for name in bundle.namelist():
            if not name.startswith(prefix) or name == prefix:
                continue
            relative = name[len(prefix):]
            parts = [part for part in relative.replace("\\", "/").split("/") if part not in ("", ".", "..")]
            if not parts:
                continue
            out = os.path.join(target, *parts)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            if name.endswith("/"):
                os.makedirs(out, exist_ok=True)
                continue
            with bundle.open(name) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
    logger("  [OpenCore] 已解包官方 X64 EFI {}".format(OC_VERSION))
    return target


def _kernel_add_entries(cfg, kexts, efi_dir, logger=log):
    entries = []
    kext_dir = os.path.join(efi_dir, "OC", "Kexts")
    from . import data

    for name in kexts:
        meta = data.KEXT_BY_NAME.get(name)
        bundle = "{}.kext".format(name if meta is None else meta["name"])
        path = os.path.join(kext_dir, bundle)
        if not os.path.isdir(path):
            logger("  [跳过] {}：解包后没有找到 kext".format(bundle))
            continue
        executable = bundle[:-5]
        meta = meta or {}
        entries.append({
            "Arch": "Any",
            "BundlePath": bundle,
            "Comment": meta.get("desc", ""),
            "Enabled": True,
            "ExecutablePath": "Contents/MacOS/" + executable,
            "MaxKernel": meta.get("max_kernel", ""),
            "MinKernel": meta.get("min_kernel", ""),
            "PlistPath": "Contents/Info.plist",
        })

    kernel = cfg.get("Kernel")
    if not isinstance(kernel, dict):
        kernel = {}
        cfg["Kernel"] = kernel
    kernel["Add"] = entries
    return entries


def _write_driver_readme(target_dir, plan, downloaded, logger):
    """为下载好的系统内驱动写安装说明，标注最优方案与安装方式。"""
    from . import data

    by_key = {}
    for spec in (plan.get("system_drivers") or []):
        if isinstance(spec, dict):
            by_key[spec.get("key")] = spec
    lines = [
        "系统内驱动（进入 macOS 后安装）",
        "=" * 40,
        "",
        "本目录由 STAY-hackintosh 按你的硬件自动挑选，只保留每个类别的最优方案。",
        "这些驱动不能只靠 EFI 注入，需要在装好 macOS 后按对应项目说明安装。",
        "安装前请先备份现有 EFI（可用工具里的「修复 EFI」功能回滚）。",
        "",
    ]
    for item in downloaded:
        spec = by_key.get(item["key"], {})
        lines.append("- {}".format(item["name"]))
        lines.append("  项目：{}".format(spec.get("project", "")))
        lines.append("  适用：{}".format(spec.get("title", item["key"])))
        if spec.get("why"):
            lines.append("  说明：{}".format(spec.get("why")))
        lines.append("")
    readme = os.path.join(target_dir, "安装说明.txt")
    try:
        with open(readme, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
        logger("  [系统驱动] 已写入安装说明：{}".format(readme))
    except OSError as exc:
        logger("  [系统驱动] 写说明失败：{}".format(exc))
    return readme


def build(args, plan, logger=log):
    from . import data

    output = os.path.abspath(args.out)
    os.makedirs(output, exist_ok=True)
    work = os.path.join(output, ".stay-work")
    if os.path.isdir(work):
        shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)

    efi_dir = extract_official_efi(work, logger)
    # STAY 引擎精简：删除官方包里随附、但本引擎不启用的 UEFI 驱动文件，
    # 让输出目录里只剩真正需要的 .efi（避免“一堆不需要的驱动”）。
    _drivers_keep = {"OpenRuntime.efi", "OpenHfsPlus.efi", "ResetNvramEntry.efi",
                     "apfs_aligned.efi"}
    if (plan.get("board", {}) if isinstance(plan, dict) else {}).get("laptop"):
        _drivers_keep |= {"OpenCanopy.efi", "HiiDatabase.efi"}
    _drv_dir = os.path.join(efi_dir, "OC", "Drivers")
    for _fn in os.listdir(_drv_dir):
        if _fn.lower().endswith(".efi") and _fn not in _drivers_keep:
            try:
                os.remove(os.path.join(_drv_dir, _fn))
            except OSError:
                pass
    # Tahoe(>=25) 需要 OcBinaryData 里的 apfs_aligned.efi，官方 OpenCorePkg 不含。
    from .common import major_darwin as _md
    if _md(plan.get("macos_version", "")) >= 25:
        _ocb = os.path.join(ASSETS_DIR, "OcBinaryData-master.zip")
        if os.path.isfile(_ocb):
            with zipfile.ZipFile(_ocb) as _z:
                for _n in _z.namelist():
                    if _n.lower().endswith("drivers/apfs_aligned.efi"):
                        with _z.open(_n) as _src, open(os.path.join(_drv_dir, "apfs_aligned.efi"), "wb") as _dst:
                            shutil.copyfileobj(_src, _dst)
                        logger("  [UEFI] 已加入 apfs_aligned.efi（Tahoe 必需）")
                        break
    cfg = config.load_sample(ASSETS_DIR)

    changes = []
    macos = plan["macos_version"]
    config.harden_config(cfg, macos, plan, logger, changes)
    config.apply_amd_patches(cfg, plan, logger, changes)
    config.apply_device_properties(cfg, macos, plan, logger, changes)
    config.apply_acpi(cfg, efi_dir, plan, ASSETS_DIR, logger, changes)

    cache = os.path.abspath(args.cache) if getattr(args, "cache", "") else os.path.join(
        os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "STAY-hackintosh", "OCK_Files")
    bundles, failed = downloader.download_bundles(plan, cache, logger)
    selected = downloader.apply_kexts(plan, bundles, efi_dir, logger)
    _kernel_add_entries(cfg, selected, efi_dir, logger)

    # 最后一道防线：以内置 OpenCore 1.0.8 Sample.plist 校验固定 schema 段落，
    # 自动清除写在错误段落的键（如 Misc.Boot.DmgLoading、Kernel.Quirks.SetupVirtualMap），
    # 否则 OpenCore 启动时会报 "No schema for ... context <...>!" 并拒绝引导。
    config.audit_schema(cfg, ASSETS_DIR, logger, changes, drop=True)

    config_path = os.path.join(efi_dir, "OC", "config.plist")
    config.write_config(config_path, cfg)

    # 特定硬件的「系统内驱动」：把最优匹配的安装包下载到输出目录，随 EFI 一起交付。
    # 这些是进 macOS 后安装的包（dmg/zip/tar.gz），不放进 EFI/OC/Kexts。
    sysdrv_dir = os.path.join(output, "系统内驱动")
    downloaded = downloader.download_system_drivers(plan, sysdrv_dir, logger)
    if downloaded:
        _write_driver_readme(sysdrv_dir, plan, downloaded, logger)

    nvram = cfg.get("NVRAM", {}).get("Add", {}).get(config.BOOT_GUID, {})
    plan.update({
        "stage": "built",
        "opencore_version": OC_VERSION,
        "opencore_build": "RELEASE",
        "result_dir": output,
        "efi_dir": efi_dir,
        "changes": changes,
        "system_drivers_dir": sysdrv_dir,
        "system_drivers_downloaded": downloaded,
        "boot_args": str(nvram.get("boot-args") or "").split(),
        "unavailable_kexts": plan.get("unavailable_kexts", []) + failed,
        "config_model": "",
    })

    model = {
        "format": "STAY-hackintosh/configModel/2",
        "generator": "STAY EFI 引擎（独立实现）",
        "version": OC_VERSION,
        "macos": macos,
        "macos_name": data.macos_name(macos),
        "smbios": plan["smbios"],
        "needs_oclp": plan["needs_oclp"],
        "cpu": plan.get("cpu", {}),
        "board": plan.get("board", {}),
        "gpus": plan.get("gpus", []),
        "platform_notes": plan.get("platform_notes", []),
        "changes": _plain(changes),
        "config": _plain(cfg),
    }
    model_path = os.path.join(output, "configModel.json")
    write_json(model_path, model)
    plan["config_model"] = model_path

    logger("")
    logger("EFI 已生成：{}".format(efi_dir))
    return plan


def _find_config(path):
    candidates = (
        os.path.join(path, "OC", "config.plist"),
        os.path.join(path, "EFI", "OC", "config.plist"),
        os.path.join(os.path.dirname(path), "OC", "config.plist"),
    )
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return ""


def repair(args, logger=log):
    efi = os.path.abspath(args.efi)
    config_path = _find_config(efi)
    if not config_path:
        raise FileNotFoundError("在 {} 下找不到 OC/config.plist".format(efi))

    with open(config_path, "rb") as handle:
        cfg = plistlib.load(handle)
    backup = config_path + ".pre-ebfix"
    if not os.path.exists(backup):
        shutil.copyfile(config_path, backup)

    changes = config.repair_config(cfg, os.path.dirname(os.path.dirname(config_path)), args.macos or "", logger)
    config.write_config(config_path, cfg)
    logger("修复完成，共改动 {} 项；原文件备份：{}".format(len(changes), backup))

    result = {"ok": True, "stage": "repaired", "STAY_efi": efi, "config": config_path,
              "backup": backup, "changes": changes, "error": ""}
    if getattr(args, "json_out", ""):
        write_json(args.json_out, result)
    return result
