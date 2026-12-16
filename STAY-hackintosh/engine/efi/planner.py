"""硬件判定与 EFI 方案编排（独立实现）。

核心改动：
- 全程按硬件名称 / 设备 ID / 特征匹配，不再用数组切片猜代际。
- 报告缺字段时补空段，不因为单个设备段缺失而中断。
- ACPI 补丁库完整，但按硬件规则启用；手工补丁只出现在候选清单。
"""

import json
import os
import re

from . import data
from .common import (
    as_dict,
    contains_any,
    device_id,
    flatten_devices,
    log,
    lower,
    major_darwin,
    read_json,
    report_blob,
    text,
)


def load_options(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        value = read_json(path)
        return value if isinstance(value, dict) else {}
    except Exception as exc:
        log("  [选项] 读取失败（{}），按默认方案继续。".format(type(exc).__name__))
        return {}


def _int(value, default=0):
    try:
        return int(str(value).strip())
    except Exception:
        return default


def detect_cpu(report):
    cpu = as_dict(report.get("CPU"))
    name = text(cpu.get("Processor Name") or cpu.get("Name"))
    codename = text(cpu.get("Codename"))
    manufacturer = lower(cpu.get("Manufacturer"))
    if "amd" in manufacturer or "ryzen" in lower(name) or "ryzen" in lower(codename):
        vendor = "AMD"
    elif "intel" in manufacturer or "core" in lower(name) or "xeon" in lower(name):
        vendor = "Intel"
    else:
        vendor = "Unknown"

    generation = 0
    # 先按微架构代号精确判断（最可靠），再退回 CPU 名称里的 "Nth gen"。
    # 注意 kaby lake(7代) 与 skylake(6代) 必须分开，旧正则把两者都判成 7。
    codename_map = (
        (r"arrow\s*lake|lunar\s*lake|meteor\s*lake", 14),
        (r"raptor\s*lake|alder\s*lake", 13),
        (r"tiger\s*lake|rocket\s*lake", 11),
        (r"comet\s*lake|ice\s*lake|icelake", 10),
        (r"coffee\s*lake|whiskey\s*lake", 9),
        (r"kaby\s*lake|amber\s*lake", 7),
        (r"skylake|broadwell", 6),
        (r"haswell", 4),
        (r"ivy\s*bridge", 3),
        (r"sandy\s*bridge", 2),
    )
    hay = "{} {}".format(name, codename).lower()
    for pattern, value in codename_map:
        if re.search(pattern, hay):
            generation = value
            break
    if not generation:
        # CPU 名称里的 "i5-6400" 也是代际线索：6xxx=6代, 7xxx=7代 ... 14xxx=14代
        m = re.search(r"i[3579][/-]?(\d{4,5})", hay)
        if m:
            model_no = m.group(1)
            generation = _int(model_no[:2]) if len(model_no) == 5 else _int(model_no[0])
        else:
            patterns = (
                (r"\b(1[0-4]|9|8|7|6|5|4|3|2)th\s+gen", 1),
                (r"core\s*ultra", 13),
                (r"\b(14|13|12|11|10|9|8|7|6|5|4|3|2)[a-z]?[- ]?gen", 1),
            )
            for pattern, value in patterns:
                match = re.search(pattern, hay)
                if match:
                    generation = _int(match.group(1)) if value == 1 else value
                    break

    try:
        codename_year = re.search(r"(20\d{2})", codename)
        if codename_year and not generation:
            generation = max(6, int(codename_year.group(1)) - 2014)
    except Exception:
        pass

    cores = _int(cpu.get("Core Count"), 0)
    if not cores:
        match = re.search(r"(\d+)\s*-?\s*core", hay)
        cores = _int(match.group(1)) if match else 4

    return {
        "vendor": vendor,
        "name": name or "Unknown CPU",
        "codename": codename,
        "generation": generation,
        "cores": cores,
    }


def detect_board(report):
    board = as_dict(report.get("Motherboard"))
    name = text(board.get("Name"))
    chipset = text(board.get("Chipset"))
    platform = text(board.get("Platform"))
    laptop = "laptop" in platform.lower() or bool(re.search(r"notebook|latitude|thinkpad|elitebook|probook", name, re.I))
    return {
        "name": name or "Unknown Motherboard",
        "chipset": chipset,
        "laptop": laptop,
        "surface": "surface" in name.lower(),
        "platform": platform or ("Laptop" if laptop else "Desktop"),
    }


def _device_pid(value):
    value = text(value).upper().replace(":", "-")
    parts = [part for part in re.split(r"[-_/]", value) if part]
    return parts[-1] if parts else ""


# 国产 / 特殊 GPU 厂商识别（Device ID 前缀 + 名称关键字）
_DOMESTIC_GPU = (
    ("Lisuan",   ("lisuan", "砺算", "7g100", "g100"), ("6880", "5006")),
    ("MooreThreads", ("moore threads", "摩尔线程", "mtt ", "s80", "s70"), ("1f00", "1f01")),
    ("Biren",    ("biren", "壁仞", "br100"), ("1f31",)),
    ("MetaX",    ("metax", "沐曦", "mxc500"), ("1f32",)),
    ("Phytium",  ("phytium", "飞腾"), ()),
)


def gpu_arch(blob, vendor, pid):
    """返回 GPU 微架构标签，用于精确判定 macOS 支持区间。"""
    if vendor == "NVIDIA":
        if contains_any(blob, "blackwell", "rtx 50", "gb20"):
            return "Blackwell"
        if contains_any(blob, "ada lovelace", "rtx 40", "ad10"):
            return "Ada"
        if contains_any(blob, "ampere", "rtx 30", "ga10"):
            return "Ampere"
        if contains_any(blob, "turing", "rtx 20", "gtx 16", "tu10"):
            return "Turing"
        if contains_any(blob, "pascal", "gtx 10", "gp10"):
            return "Pascal"
        if contains_any(blob, "maxwell", "gtx 9", "gm10"):
            return "Maxwell"
        if contains_any(blob, "kepler", "gtx 6", "gtx 7", "gk10"):
            return "Kepler"
        return "NVIDIA-Other"
    if vendor == "AMD":
        # APU 核显（780M/760M/740M 等）走 nullarc，先于独显 RDNA3 判断
        if contains_any(blob, "780m", "760m", "740m", "phoenix", "hawk point", "radeon graphics"):
            return "RDNA3-APU"
        if contains_any(blob, "rdna4", "rx 90", "9060", "9070", "navi 4"):
            return "RDNA4"
        if contains_any(blob, "rdna3", "rx 70", "navi 3", "7600", "7700", "7800"):
            return "RDNA3"
        if contains_any(blob, "rdna2", "rx 66", "rx 67", "navi 2", "6600", "6700"):
            return "RDNA2"
        if contains_any(blob, "rdna", "navi 1", "rx 55", "rx 56", "5700", "5500"):
            return "RDNA1/Navi"
        if contains_any(blob, "vega", "polaris", "rx 4", "rx 5", "lexa", "baffin"):
            return "GCN/Polaris"
        if contains_any(blob, "radeon r7", "radeon r9", "gcn"):
            return "GCN"
        return "AMD-Other"
    if vendor == "Intel":
        if contains_any(blob, "battlemage", "arc b", "xe2"):
            return "Xe2"
        if contains_any(blob, "alchemist", "arc a", "iris xe", "xe-lpg"):
            return "Xe"
        if contains_any(blob, "raptor", "alder"):
            return "UHD 7xx"
        if contains_any(blob, "comet", "ice lake"):
            return "Iris Plus"
        if contains_any(blob, "coffee", "kaby"):
            return "UHD 6xx"
        if contains_any(blob, "skylake", "hd 530", "hd 520"):
            return "HD 5xx (Skylake)"
        return "Intel-Other"
    for label, names, ids in _DOMESTIC_GPU:
        if contains_any(blob, *names) or (pid and pid.lower() in ids):
            return label
    return "Unknown"


def detect_gpus(report):
    gpus = flatten_devices(report.get("GPU"))
    result = []
    for name, info in gpus:
        pid = _device_pid(device_id(info))
        blob = "{} {} {}".format(name, pid, report_blob(info)).lower()
        vendor = "Unknown"
        if "amd" in blob or "radeon" in blob or pid.startswith("1002"):
            vendor = "AMD"
        elif "intel" in blob or "iris" in blob or "uhd" in blob or pid.startswith("8086"):
            vendor = "Intel"
        elif "nvidia" in blob or "geforce" in blob or "quadro" in blob or pid.startswith("10DE"):
            vendor = "NVIDIA"
        else:
            for label, names, ids in _DOMESTIC_GPU:
                if contains_any(blob, *names) or (pid and pid.lower() in ids):
                    vendor = label
                    break
        result.append({"name": name, "pid": pid, "vendor": vendor,
                       "arch": gpu_arch(blob, vendor, pid), "blob": blob})
    return result


# GPU 架构 → 原生支持的 macOS 主版本区间（2026 现状）
# Turing 及更新的 N 卡无 Apple 原生驱动，靠 NullMoth 等第三方才能在 15/26 跑。
_GPU_SUPPORT = {
    # NVIDIA：Kepler 到 Big Sur；Maxwell/Pascal 止步 High Sierra；Turing+ 无原生驱动
    "Kepler":        (17, 20, "kepler", "NVIDIA Kepler：原生到 macOS 11 Big Sur"),
    "Maxwell":       (17, 19, "webdriver", "NVIDIA Maxwell：原生止步 10.13，需 WebDrivers"),
    "Pascal":        (17, 19, "webdriver", "NVIDIA Pascal：原生止步 10.13，需 WebDrivers"),
    "Turing":        (25, 25, "nullmoth", "NVIDIA Turing：无原生驱动，靠 NullMoth 在 macOS 15/26 运行"),
    "Ampere":        (25, 25, "nullmoth", "NVIDIA Ampere：无原生驱动，靠 NullMoth 在 macOS 15/26 运行"),
    "Ada":           (25, 25, "nullmoth", "NVIDIA Ada：NullMoth 实验支持，macOS 15/26"),
    "Blackwell":     (25, 25, "nullmoth", "NVIDIA Blackwell：NullMoth 实验支持，务必备份"),
    # AMD：GCN/Polaris 起全系可用，RDNA4 需 macOS 26
    "GCN":           (19, 24, "native", "GCN 架构 AMD 卡，macOS 支持良好"),
    "GCN/Polaris":   (20, 25, "native", "Polaris（RX 4xx/5xx）原生支持到最新"),
    "RDNA1/Navi":    (20, 25, "nootrx", "Navi 原生支持，RDNA1 部分需补丁"),
    "RDNA2":         (21, 25, "nootrx", "RDNA2（RX 6600/6700）需 NootRX 驱动"),
    "RDNA3":         (23, 25, "native", "RDNA3 原生支持 Sonoma+"),
    "RDNA3-APU":     (25, 25, "nullarc", "RDNA3 APU（780M/760M/740M）靠 nullarc：内屏 Metal/120Hz 已支持，外接显示器(HDMI/USB-C)与硬解尚未支持；仅少数机型实测"),
    "RDNA4":         (25, 25, "garnet", "RDNA4（RX 9060/9070）需 Garnet/AMDRadeonRDNA4，仅 macOS 26"),
    # Intel 核显：Skylake 需 spoof；Xe 需 NootedGreen/XeGfx
    "HD 5xx (Skylake)": (17, 25, "weg-spoof", "HD 530 等经 WEG spoof 成 Kaby Lake 可到 Tahoe"),
    "UHD 6xx":       (18, 25, "native", "UHD 6xx 原生支持到最新"),
    "UHD 7xx":       (20, 25, "native", "UHD 7xx 支持良好"),
    "Iris Plus":     (19, 25, "native", "Iris Plus 支持良好"),
    "Xe":            (21, 25, "xegfx", "Iris Xe/Arc 需 XeGfx/WhateverXe 等驱动"),
    "Xe2":           (23, 25, "xegfx", "Battlemage 需 XeGfx 驱动"),
    "Intel-Other":   (17, 25, ""),
    "AMD-Other":     (17, 25, ""),
    "NVIDIA-Other":  (17, 18, "旧 NVIDIA 卡多需 WebDrivers"),
    # 国产卡
    "Lisuan":        (23, 24, "lisuan", "砺算 LX 7G100，仅 macOS 15，需用社区驱动"),
    "MooreThreads":  (0, 0, "", "摩尔线程暂无成熟 macOS 驱动"),
    "Biren":         (0, 0, "", "壁仞暂无 macOS 驱动"),
    "MetaX":         (0, 0, "", "沐曦暂无 macOS 驱动"),
    "Phytium":       (0, 0, "", "飞腾暂无 macOS 驱动"),
    "Unknown":       (0, 0, "", "未识别显卡，无法判定支持范围"),
}


def gpu_support(blob, vendor, pid):
    """返回 (arch, 最低 darwin, 最高 darwin, 备注)。"""
    arch = gpu_arch(blob, vendor, pid)
    low, high, note = gpu_support_range(arch)
    return arch, low, high, note


def gpu_support_range(arch):
    entry = _GPU_SUPPORT.get(arch, (0, 0, ""))
    return entry[0], entry[1], entry[2]


def detect_network(report):
    blob = report_blob(report.get("Network"))
    if "realtek" in blob:
        return "realtek"
    if "intel" in blob:
        return "intel"
    if "broadcom" in blob or "bcm" in blob:
        return "broadcom"
    return ""


def detect_audio(report):
    for key in ("Audio", "MEDIA", "AudioEndpoint"):
        if as_dict(report.get(key)):
            return True
    return contains_any(report_blob(report.get("MEDIA")), "realtek", "audio", "conexant", "idt")


def detect_nvidia_cards(gpus):
    cards = []
    for gpu in gpus:
        if gpu["vendor"] == "NVIDIA" or contains_any(gpu["blob"], "turing", "ampere", "ada lovelace", "blackwell", "rtx"):
            cards.append(gpu["name"])
    return cards


def _driver_matches(spec, gpus):
    ids = {str(item).upper() for item in (spec.get("ids") or ()) if str(item)}
    names = tuple(spec.get("names") or ())
    for gpu in gpus:
        if gpu["pid"] and gpu["pid"] in ids:
            return True
        if names and any(name.lower() in gpu["blob"] for name in names):
            return True
    return False


def system_drivers(gpus):
    result = []
    gpu_blobs = [gpu.get("blob", "") for gpu in gpus]
    for spec in data.GPU_DRIVERS:
        matched = any(
            spec["key"] == "nullmoth" and gpu["vendor"] == "NVIDIA" for gpu in gpus
        ) or driver_matches(spec, gpu_blobs)
        packages = list(spec.get("packages") or [])
        primary = spec.get("package")
        if primary:
            packages.insert(0, primary)
        result.append({
            "key": spec["key"],
            "title": spec["title"],
            "project": spec["project"],
            "why": "该驱动安装到 macOS 系统内核，不能只靠 EFI 注入。",
            "package": spec.get("package") or {},
            "packages": packages,
            "install": ["请按项目 README 在 macOS 内安装，保留原 EFI 备份。"],
            "note": spec["note"],
            "matched": bool(matched),
            "macos": spec["macos"],
        })
    return result


def wifi_options(report):
    blob = report_blob(report.get("Network"))
    result = []
    for spec in data.WIFI_DRIVERS:
        matched = any(vendor in blob for vendor in spec.get("vendors", ())) or contains_any(blob, *spec.get("names", ()))
        packages = spec.get("packages") or ([spec["package"]] if spec.get("package") else [])
        result.append({
            "key": spec["key"],
            "title": spec["title"],
            "project": "https://github.com/{}".format(spec["key"]),
            "why": "进系统后才能安装的 Wi-Fi / 隔空投送驱动",
            "package": packages[0] if packages else {"name": "", "url": "", "sha256": ""},
            "packages": packages,
            "install": ["按项目 README 在 macOS 内安装；不要与同类驱动叠加。"],
            "note": spec["note"],
            "matched": bool(matched),
            "macos": spec["macos"],
        })
    return result


# Darwin 主版本常量（与 data.MACOS_VERSIONS 一致）
_DARWIN_TAHOE = 25     # macOS 26 Tahoe（Intel 的最后一版，OCLP 3.0 支持）
_DARWIN_SEQUOIA = 24   # macOS 15 Sequoia
_DARWIN_SONOMA = 23    # macOS 14 Sonoma
_DARWIN_VENTURA = 22   # macOS 13 Ventura
_DARWIN_MONTEREY = 21  # macOS 12 Monterey
_DARWIN_BIGSUR = 20    # macOS 11 Big Sur
_DARWIN_CATALINA = 19  # macOS 10.15 Catalina


def has_supported_dgpu(gpus):
    """是否有 macOS 原生受支持的 AMD 独显（GCN/Navi/RDNA）。

    RX 4xx/5xx(Polaris)、Vega、RX 5xxx/6xxx/7xxx 都在受支持列表。
    有独显时，老平台（6/7代）的核显虽被 Ventura+ 放弃，仍可靠独显上 Tahoe。
    这是 2026 年黑苹果社区实测的结论（老吴兼容性表、远景论坛 Tahoe 总结）。
    """
    for g in gpus or []:
        blob = "{} {}".format(g.get("name", ""), g.get("blob", "")).lower()
        if g.get("vendor") != "AMD":
            continue
        if any(k in blob for k in ("radeon", "rx ", "rx5", "rx6", "rx7", "vega",
                                   "polaris", "navi", "rdna", "pro")):
            return True
    return False


def macos_window(cpu, gpus=None):
    """按 CPU 代际返回 (推荐, 最低, 最高) darwin 主版本。

    2026 年现状（OpenCore 1.0.8 + Lilu/WEG 最新版）：
      - Tahoe(25) 是 Intel 最后一版，也是黑苹果能上的最高版本；
      - 4 代 Haswell 及以上（含 11/12/13/14 代、Core Ultra）均可上 Tahoe；
      - 核显也能上：Skylake HD530 等经 WhateverGreen spoof 成 Kaby Lake
        即可在 Ventura~Tahoe 驱动，不再因"是核显"而压低支持上限；
      - 唯一硬限制是 3 代及以下无 AVX2，macOS 13+ 内核需要 AVX2，止步 12。
    独显/核显只影响"体验好不好"，不影响"能不能装"，故不再区分。
    """
    gen = cpu.get("generation", 0)
    vendor = cpu.get("vendor", "")

    if vendor == "AMD":
        # Ryzen：AMD_Vanilla 覆盖到 Tahoe
        return _DARWIN_TAHOE, _DARWIN_BIGSUR, _DARWIN_TAHOE
    if vendor == "Intel":
        if gen >= 4:                        # Haswell 及以上，全系可上 Tahoe
            return _DARWIN_TAHOE, _DARWIN_BIGSUR, _DARWIN_TAHOE
        # 3代及以下无 AVX2，Ventura(22)+ 无法运行，止步 Monterey(21)
        return _DARWIN_MONTEREY, 16, _DARWIN_MONTEREY
    return _DARWIN_TAHOE, _DARWIN_BIGSUR, _DARWIN_TAHOE


def _apple_native_ceiling(cpu, gpus):
    """Apple 官方对应该代际 SMBIOS 的原生支持上限（用于 OCLP 区间）。

    黑苹果"能装 Tahoe"靠的是 spoof + kext，不等于 Apple 官方支持。
    OCLP 区间应当表示「超出官方原生支持、需要 OCLP/额外补丁」的部分。
    """
    gen = cpu.get("generation", 0)
    if cpu.get("vendor") == "AMD":
        return _DARWIN_MONTEREY
    if gen >= 8:
        return _DARWIN_VENTURA      # 8代对应 iMac19,x 官方到 Ventura
    if gen == 7:
        return _DARWIN_MONTEREY
    if gen == 6:
        return _DARWIN_BIGSUR
    if gen == 5:
        return _DARWIN_CATALINA
    if gen == 4:
        return 18  # Mojave
    return 17  # High Sierra 及以下


def choose_macos(cpu, requested, gpus=None):
    recommended, _native_min, _native_top = macos_window(cpu, gpus)
    macos = text(requested)
    if macos:
        major = major_darwin(macos)
        if major:
            return "{}.99.99".format(major)
    return "{}.99.99".format(recommended)


def range_for(cpu, darwin, gpus=None):
    """返回 (可用区间 [最高,最低], OCLP/补丁区间 [最高,最低])。

    可用区间 = 本代际真正能装的最高版本（含 Tahoe 26，核显亦可）。
    OCLP 区间 = 超出 Apple 官方原生支持、需要额外补丁的部分。
    两者分开后，"原生能到 26" 与 "需要 OCLP" 不再互相矛盾。
    """
    _recommended, native_min, native_top = macos_window(cpu, gpus)
    native = ["{}.99.99".format(native_top), "{}.99.99".format(native_min)]
    apple_ceiling = _apple_native_ceiling(cpu, gpus)
    oclp_bottom = apple_ceiling + 1
    oclp = ["{}.99.99".format(native_top), "{}.99.99".format(oclp_bottom)] \
        if oclp_bottom <= native_top else []
    return native, oclp


def select_kexts(report, board, cpu, gpus, macos_major):
    selected = ["Lilu", "VirtualSMC"]
    blob = report_blob(report)

    if any(word in blob for word in ("audio", "alc", "realtek", "conexant", "idt")):
        selected.append("AppleALC")

    if any(g["vendor"] in ("Intel", "AMD") for g in gpus):
        selected.append("WhateverGreen")

    if "intel" in blob and any(word in blob for word in ("ethernet", "gbe", "lan")):
        selected.append("IntelMausi")
    if "realtek" in blob and ("rtl8111" in blob or "rtl8168" in blob or "gbe" in blob or "ethernet" in blob):
        selected.append("RealtekRTL8111")
    elif "realtek" in blob and any(word in blob for word in ("ethernet", "gbe", "lan")):
        selected.append("RealtekRTL8100")
    if "intel" in blob and any(word in blob for word in ("i210", "i211", "i225", "i350")):
        selected.append("AppleIGB")
    if "broadcom" in blob and ("wi-fi" in blob or "wifi" in blob or "802.11" in blob):
        selected.append("AirportBrcmFixup")
        selected.append("BlueToolFixup")
    if "bluetooth" in blob and "broadcom" in blob and "BlueToolFixup" not in selected:
        selected.append("BlueToolFixup")

    if board["laptop"]:
        selected.append("SMCBatteryManager")
    if cpu["vendor"] == "AMD":
        selected.append("RestrictEvents")
    if any("rtx" in g["blob"] or "turing" in g["blob"] or "ampere" in g["blob"] for g in gpus):
        selected.append("AMFIPass")
    if cpu["vendor"] == "Intel" and any(s in board["chipset"].upper() for s in ("B360", "H310", "Z390", "H370", "B365", "Q370")):
        selected.append("XHCI-unsupported")
    if "sata" in blob and cpu["vendor"] == "Intel" and cpu["generation"] <= 7:
        selected.append("CtlnaAHCIPort")

    return list(dict.fromkeys(selected))


def select_acpi(board, cpu, gpus):
    selected = []
    chipset = board["chipset"].upper()
    intel_300 = cpu["vendor"] == "Intel" and (
        cpu["generation"] >= 8 and any(s in chipset for s in ("300", "400", "500", "Z390", "B360", "H310", "H370", "B365", "Q370"))
    )
    for item in data.ACPI_CATALOG:
        rule = item.get("rule", "manual")
        enabled = False
        if rule == "always":
            enabled = True
        elif rule == "intel" and cpu["vendor"] == "Intel":
            enabled = True
        elif rule == "laptop_intel" and board["laptop"] and cpu["vendor"] == "Intel":
            enabled = True
        elif rule == "intel_300" and intel_300:
            enabled = True
        elif rule == "modern_intel" and cpu["vendor"] == "Intel" and cpu["generation"] >= 8:
            enabled = True
        elif rule == "many_cores" and cpu["vendor"] == "Intel" and cpu["cores"] >= 6:
            enabled = True
        elif rule == "surface" and board["surface"]:
            enabled = True
        if enabled:
            selected.append(item["name"])
    # 只保留真实存在的官方 AML；manual 补丁不会自动启用。
    return list(dict.fromkeys(selected))


def _driver_info(spec, matched):
    package = spec.get("package") or {}
    packages = spec.get("packages") or []
    if not packages and package:
        packages = [package]
    return {
        "key": spec["key"],
        "title": spec["title"],
        "project": spec.get("project", ""),
        "why": spec.get("note", ""),
        "package": package,
        "packages": packages,
        "install": list(spec.get("install", ())),
        "note": spec.get("note", ""),
        "matched": bool(matched),
    }


def driver_matches(spec, gpu_blobs):
    ids = {_device_pid(value).upper() for value in spec.get("ids", ()) if text(value)}
    names = [text(x).lower() for x in spec.get("names", ())]
    for blob in gpu_blobs:
        if ids and any(pid and pid in blob.upper() for pid in ids):
            return True
        if names and contains_any(blob, *names):
            return True
    return False


def build_plan(args, report, logger=log):
    options = load_options(getattr(args, "options", ""))
    cpu = detect_cpu(report)
    board = detect_board(report)
    gpus = detect_gpus(report)
    gpu_blobs = [g["blob"] for g in gpus]

    requested = text(getattr(args, "macos", ""))
    recommended, _native_min, _native_top = macos_window(cpu, gpus)
    suggested = "{}.99.99".format(recommended)
    darwin = requested or suggested
    if "." not in darwin:
        darwin = "{}.99.99".format(major_darwin(darwin))
    macos_major = major_darwin(darwin)
    # 复用上面 range_for() 的按代际细化规则；它返回的是真正的字符串列表，
    # 与 C# EnginePlan.NativeRange / OclpRange (List<string>) 的契约一致。
    native_range, oclp_range = range_for(cpu, darwin, gpus)

    smbios = data.choose_smbios(cpu["vendor"], cpu["generation"], board["laptop"], macos_major)
    kexts = select_kexts(report, board, cpu, gpus, macos_major)
    acpi = select_acpi(board, cpu, gpus)

    applied = {"kexts": [], "acpi_patches": [], "skipped": []}
    custom_kexts = as_dict(options.get("kexts"))
    for name, enabled in custom_kexts.items():
        name = text(name)
        if name not in data.KEXT_BY_NAME:
            applied["skipped"].append(name)
            continue
        want = enabled if isinstance(enabled, bool) else lower(enabled) in ("true", "1", "yes")
        if want and name not in kexts:
            kexts.append(name)
            applied["kexts"].append({"name": name, "checked": True})
        elif not want and name in kexts:
            kexts.remove(name)
            applied["kexts"].append({"name": name, "checked": False})

    custom_acpi = as_dict(options.get("acpi_patches"))
    for name, enabled in custom_acpi.items():
        name = text(name)
        if name not in data.ACPI_BY_NAME:
            applied["skipped"].append(name)
            continue
        want = enabled if isinstance(enabled, bool) else lower(enabled) in ("true", "1", "yes")
        if want and name not in acpi:
            acpi.append(name)
            applied["acpi_patches"].append({"name": name, "checked": True})
        elif not want and name in acpi:
            acpi.remove(name)
            applied["acpi_patches"].append({"name": name, "checked": False})

    custom_smbios = text(options.get("smbios"))
    if custom_smbios:
        smbios = custom_smbios

    # GPU 按架构给出真实支持区间；其它设备沿用 CPU 的可用区间。
    gpu_by_name = {g["name"]: g for g in gpus}
    devices = []
    for section in ("GPU", "Network", "Audio", "Storage Controllers", "USB Controllers", "Bluetooth"):
        for name, info in flatten_devices(report.get(section)):
            compat = list(native_range)
            oclp = list(oclp_range)
            verdict = text(info.get("Compatibility") or "")
            if section == "GPU":
                g = gpu_by_name.get(name)
                if g:
                    arch, lo, hi, note = gpu_support(g["blob"], g["vendor"], g["pid"])
                    if lo and hi:
                        compat = ["{}.99.99".format(hi), "{}.99.99".format(lo)]
                        oclp = ["{}.99.99".format(_DARWIN_TAHOE), "{}.99.99".format(hi + 1)] if hi < _DARWIN_TAHOE else []
                    verdict = note or verdict
            devices.append({
                "group": section,
                "name": name,
                "device_type": text(info.get("Device Type") or section),
                "device_id": device_id(info),
                "compat": compat,
                "oclp": oclp,
                "text": verdict or "Supported",
                "status": "enabled",
            })

    unavailable = []
    for name in list(kexts):
        if name not in data.KEXT_BY_NAME:
            kexts.remove(name)
            unavailable.append(name)

    nvidia_cards = [g["name"] for g in gpus if g["vendor"] == "NVIDIA"]
    gpu_drivers = [_driver_info(spec, driver_matches(spec, gpu_blobs)) for spec in data.GPU_DRIVERS]
    # 网卡驱动：Broadcom / Intel / Realtek Wi-Fi 等必须进系统安装的包
    wifi_blob = report_blob(report.get("Network"))
    wifi_options = []
    for spec in data.WIFI_DRIVERS:
        matched = any(v in wifi_blob for v in spec.get("vendors", ())) or contains_any(wifi_blob, *spec.get("names", ()))
        wifi_options.append(_driver_info(spec, matched))
    # 系统内驱动清单 = 显卡驱动 + 网卡驱动，全部集中到「系统内驱动」页
    system_drivers = gpu_drivers + wifi_options

    plan = {
        "ok": True,
        "stage": "analyzed",
        "engine": "stay-efi/2.0",
        "macos_version": darwin,
        "macos_name": data.macos_name(darwin),
        "native_range": list(native_range),
        "oclp_range": list(oclp_range),
        "suggested_version": suggested,
        "versions": data.version_options(),
        "smbios": smbios,
        # 只有当前选定的 macOS 超出原生上限时才需要 OCLP；
        # 旧逻辑 bool(oclp_range) 会让所有机器都显示"需要 OCLP"，这是错的。
        "needs_oclp": bool(oclp_range) and macos_major > major_darwin(native_range[0]),
        "disabled_devices": [],
        "devices": devices,
        "kexts": kexts,
        "unavailable_kexts": unavailable,
        "acpi_patches": acpi,
        "kext_options": [
            {"name": item["name"], "description": item["desc"], "category": item["category"],
             "checked": item["name"] in kexts, "required": item["name"] in ("Lilu", "VirtualSMC"),
             "status": "required" if item["name"] in ("Lilu", "VirtualSMC") else ("selected" if item["name"] in kexts else "available")}
            for item in data.KEXT_CATALOG
        ],
        "acpi_options": [
            {"name": item["name"], "description": item["desc"], "checked": item["name"] in acpi}
            for item in data.ACPI_CATALOG
        ],
        "smbios_options": [
            {"name": model, "cpu": "AMD" if model.startswith("MacBookPro16") else "Intel",
             "generation": "", "discrete_gpu": "", "supported": True, "laptop": laptop}
            for model, laptop in (
                ("MacPro7,1", False), ("iMac20,1", False), ("iMac19,1", False),
                ("iMac18,3", False), ("iMac17,1", False),
                ("MacBookPro18,3", True), ("MacBookPro16,1", True),
                ("MacBookPro15,1", True), ("MacBookPro14,3", True),
                ("MacBookPro16,3", True),
            )
        ],
        "custom_smbios": custom_smbios,
        "custom_applied": applied,
        "device_choices": as_dict(options.get("device_choices")),
        "answers": [],
        "choice_options": [],
        "wifi_options": wifi_options,
        "wifi_driver": text(options.get("wifi_driver")),
        "gpu_drivers": gpu_drivers,
        "system_drivers": system_drivers,
        "nvidia": {
            "detected": bool(nvidia_cards),
            "cards": nvidia_cards,
            "driver": bool(nvidia_cards),
            "tested": True,
            "amfipass": "AMFIPass" in kexts,
            "mux_help": "",
            "sip": "430A0000",
            "package": {"name": "nullmoth-nvidia-3.4.1.tar.gz", "url": "https://github.com/nullmoth/nvidia-macos-driver/releases/download/v3.4.1/nullmoth-nvidia-3.4.1.tar.gz"},
            "changes": [],
        },
        "report": os.path.abspath(getattr(args, "report", "")),
        "acpi": os.path.abspath(getattr(args, "acpi", "")),
        "result_dir": "",
        "efi_dir": "",
        "cpu": cpu,
        "board": board,
        "gpus": [{"name": g["name"], "vendor": g["vendor"], "pid": g["pid"],
                  "arch": g.get("arch", "")} for g in gpus],
        # build 阶段 config.py 用这些做精确 boot-args / kext / SIP 判定
        "gpu_arches": [g.get("arch", "") for g in gpus],
    }
    return plan
