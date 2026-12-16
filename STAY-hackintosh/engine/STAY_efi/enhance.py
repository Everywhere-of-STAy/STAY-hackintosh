# -*- coding: utf-8 -*-
"""自研增强层 —— 融入 STAY 引擎生成流程，对 STAY 引擎写出的 config.plist 做增强后处理。

设计原则（用户 2026-12-16 明确）：
  * EFI 由 STAY EFI 引擎生成（基座，真机验证能启动）；
  * 本模块把自研增强「融入」STAY 引擎生成链路，作为 run() 的一个钩子，而非外挂；
  * 增强以「用户验证过能进桌面 + 显卡能驱动」的黄金配置为标准：
      - Skylake 核显 HD530 → 仿冒 Kaby Lake HD620（device-id 5916 + ig-platform 59120003）
      - RX550 Lexa 独显 → 仿冒 Baffin 67FF
      - 声卡 layout-id（codec 表 / 默认 5）
      - AMD CPU 27 条内核补丁
  * 只动 DeviceProperties / Kernel.Patch / boot-args，不碰 kext 列表与 ACPI
    （STAY 引擎已生成且那套干净组合用户验证过能启动）。
"""

import os
import plistlib

BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"

# 黄金配置里的 PCI 路径（用户实机验证）
IGPU_PATH = "PciRoot(0x0)/Pci(0x2,0x0)"          # CPU 核显
DGPU_PATH = "PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)"  # 第一条 PCIe 显卡插槽
AUDIO_PATH = "PciRoot(0x0)/Pci(0x1b,0x0)"        # 100 系 LPC 声卡控制器

# Skylake 核显 ID（HD 5xx / Iris 5xx）
SKYLAKE_IGPU_IDS = ("1912", "1916", "191E", "1926", "1927", "193B", "1932",
                    "1902", "1906", "190E", "1910", "1913", "1915", "1917")
# Kaby Lake HD620 仿冒（黄金配置验证值）
KBL_DEVICE_ID = bytes.fromhex("16590000")       # 0x5916
KBL_IG_PLATFORM = bytes.fromhex("03001259")      # 0x59120003
GFX_YTILE = bytes.fromhex("01000000")

# RX550 / Lexa / Polaris12 → 仿冒 67FF
AMD_LEXA_IDS = ("699F", "6995", "67DF", "6BED")
RX550_DEVICE_ID = bytes.fromhex("ff670000")     # 0x67FF
NO_GFX_SPOOF = bytes.fromhex("01000000")


def _le_bytes(hexstr):
    """4 位十六进制 device-id → plist data（小端）。"""
    try:
        return bytes.fromhex(hexstr)[::-1]
    except Exception:
        return b""


def _device_id(props):
    """从报告设备属性里取 Device ID 的 4 位 device 部分，兼容 1002:699F / 1002-699F。"""
    raw = str(props.get("Device ID") or props.get("device_id") or "")
    if not raw:
        return ""
    part = raw.replace(":", "-").split("-")[-1]
    return part.upper()[:4]


def _manufacturer(props):
    m = str(props.get("Manufacturer") or props.get("vendor") or "").lower()
    if "intel" in m:
        return "intel"
    if "amd" in m or "radeon" in m or "ati" in m:
        return "amd"
    if "nvidia" in m:
        return "nvidia"
    return ""


def detect_spoof(report):
    """根据硬件报告检测需要的仿冒动作。返回 (igpu_action, dgpu_action, audio_layout)。"""
    report = report or {}
    igpu = None
    dgpu = None

    gpus = report.get("GPU") or {}
    if isinstance(gpus, list):
        gpus = {"GPU {}".format(i): g for i, g in enumerate(gpus)}
    for name, props in gpus.items():
        if not isinstance(props, dict):
            continue
        vendor = _manufacturer(props)
        pid = _device_id(props)
        low = (name + " " + str(props.get("Name", ""))).lower()

        # Intel Skylake 核显 → 仿冒 HD620（仅 Sonoma+ 有此需求，这里只准备值；
        # 是否注入由调用方按 macOS 版本决定）
        if vendor == "intel" and (pid in SKYLAKE_IGPU_IDS or
                                  any(k in low for k in ("hd graphics 5", "hd 530", "iris 5", "p530"))):
            igpu = {
                "device-id": KBL_DEVICE_ID,
                "AAPL,ig-platform-id": KBL_IG_PLATFORM,
                "AAPL,GfxYTile": GFX_YTILE,
                "hda-gfx": b"onboard-1\x00",
            }
            continue

        # AMD RX550/Lexa → 仿冒 67FF
        if vendor == "amd" and (pid in AMD_LEXA_IDS or any(k in low for k in ("rx 550", "rx550", "lexa"))):
            dgpu = {
                "device-id": RX550_DEVICE_ID,
                "no-gfx-spoof": NO_GFX_SPOOF,
                "hda-gfx": b"onboard\x00",
                "model": b"Radeon RX 550\x00",
            }

    # 声卡 layout：优先 codec_layouts 表命中，否则默认 5（黄金配置值）
    layout = 5
    codec_id = ""
    audio = report.get("Audio") or report.get("Sound") or {}
    if isinstance(audio, dict):
        for name, props in audio.items():
            if isinstance(props, dict):
                cid = _device_id(props)
                if cid:
                    codec_id = cid
                    break
    if codec_id:
        try:
            import json
            tbl_path = os.path.join(os.path.dirname(__file__), "codec_layouts.json")
            with open(tbl_path, encoding="utf-8-sig") as fh:
                mapped = json.load(fh).get(codec_id, 0)
            if mapped:
                layout = int(mapped)
        except Exception:
            pass

    return igpu, dgpu, layout


def apply_device_properties(cfg, report, macos, logger=print, changes=None):
    """把仿冒值注入 STAY 引擎生成的 config。返回是否有改动。"""
    changes = changes if changes is not None else []
    darwin = 0
    try:
        darwin = int(str(macos).split(".")[0])
    except (ValueError, TypeError):
        pass

    igpu, dgpu, layout = detect_spoof(report)
    add = cfg.setdefault("DeviceProperties", {}).setdefault("Add", {})
    changed = False

    def set_prop(path, key, value, rule):
        nonlocal changed
        node = add.setdefault(path, {})
        if node.get(key) != value:
            before = node.get(key)
            node[key] = value
            changed = True
            changes.append({"rule": rule, "before": _plain(before), "after": _plain(value),
                            "why": "融入自研增强：以用户验证过能驱动的黄金配置为标准"})
            logger("  [增强] {} {} → {}".format(rule, key, _plain(value)))

    # Skylake 仿冒仅 Sonoma(23)+ 需要（Tahoe 26 必然需要）
    if igpu and darwin >= 23:
        # STAY 引擎检测到独显时会给核显写 disable-gpu=True；但我们要把核显仿冒成
        # HD620 做 headless 编解码（黄金配置就是这么干的），disable-gpu 会抵消仿冒，
        # 所以注入仿冒前先移除它。
        node = add.get(IGPU_PATH)
        if node and node.get("disable-gpu"):
            del node["disable-gpu"]
            changed = True
            changes.append({"rule": "enhance-enable-igpu", "before": "True", "after": "removed",
                            "why": "核显需仿冒 HD620 做 headless 编解码，移除 STAY 引擎的 disable-gpu"})
            logger("  [增强] 移除核显 disable-gpu（保留 headless 仿冒）")
        for key, value in igpu.items():
            set_prop(IGPU_PATH, key, value, "enhance-skylake-spoof")
    if dgpu:
        for key, value in dgpu.items():
            set_prop(DGPU_PATH, key, value, "enhance-rx550-spoof")
    # 声卡 layout-id：STAY 引擎通常已写，这里只在缺省/不符时补
    set_prop(AUDIO_PATH, "layout-id", layout.to_bytes(4, "little"), "enhance-audio-layout")

    # boot-args 补 -radcodec（RX550 硬解必需）
    if dgpu:
        nvram = cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(BOOT_GUID, {})
        ba = str(nvram.get("boot-args") or "")
        args = ba.split()
        if "-radcodec" not in args:
            args.append("-radcodec")
            nvram["boot-args"] = " ".join(args)
            changed = True
            changes.append({"rule": "enhance-radcodec", "before": ba, "after": nvram["boot-args"],
                            "why": "RX550 仿冒需要 -radcodec 启用硬解"})
            logger("  [增强] boot-args 追加 -radcodec")
    return changed


def _plain(value):
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def apply_amd_patches(cfg, report, macos, logger=print, changes=None):
    """AMD CPU 时融入 27 条内核补丁（复用自研 amd_patches.PATCHES 数据）。"""
    changes = changes if changes is not None else []
    cpu = report.get("CPU") or {}
    if "amd" not in str(cpu.get("Manufacturer") or "").lower():
        return False
    try:
        raw_cores = cpu.get("Core Count") or cpu.get("核心数") or 4
        cores = max(1, min(32, int(str(raw_cores).strip() or 4)))
    except (ValueError, TypeError):
        cores = 4
    try:
        from STAY_efi import amd_patches
    except Exception as exc:
        logger("  [增强] AMD 补丁模块缺失，跳过：{}".format(exc))
        return False

    entries = []
    for item in amd_patches.PATCHES:
        replace = bytearray(bytes.fromhex(item["Replace"]))
        if item.get("cores") and len(replace) > 1:
            replace[1] = cores & 0xFF
        entries.append({
            "Arch": "Any", "Base": item.get("Base", ""),
            "Comment": item["Comment"], "Count": int(item.get("Count", 1)),
            "Enabled": bool(item.get("Enabled", True)),
            "Find": bytes.fromhex(item.get("Find", "")),
            "Identifier": item.get("Identifier", "kernel"),
            "Limit": int(item.get("Limit", 0)),
            "Mask": bytes.fromhex(item.get("Mask", "")),
            "MaxKernel": item.get("MaxKernel", ""), "MinKernel": item.get("MinKernel", ""),
            "Replace": bytes(replace), "Skip": int(item.get("Skip", 0)),
            "ReplaceMask": bytes.fromhex(item.get("ReplaceMask", "")),
        })
    kernel = cfg.setdefault("Kernel", {})
    before = len(kernel.get("Patch") or [])
    kernel["Patch"] = entries
    changes.append({"rule": "enhance-amd-patches", "before": str(before), "after": str(len(entries)),
                    "why": "融入自研增强：AMD 27 条内核补丁（按 {} 核改写 cpuid）".format(cores)})
    logger("  [增强] AMD 内核补丁 {} 条（物理核心数 {}）".format(len(entries), cores))
    return True


def enhance_config(config_path, report, macos, logger=print):
    """对 STAY 引擎生成的 config.plist 应用全部自研增强。返回 changes 列表。"""
    changes = []
    if not os.path.isfile(config_path):
        raise FileNotFoundError("增强目标 config 不存在：{}".format(config_path))
    with open(config_path, "rb") as fh:
        cfg = plistlib.load(fh)
    a = apply_device_properties(cfg, report, macos, logger, changes)
    b = apply_amd_patches(cfg, report, macos, logger, changes)
    if a or b:
        with open(config_path, "wb") as fh:
            plistlib.dump(cfg, fh)
    return changes
