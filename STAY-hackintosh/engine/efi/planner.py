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
        # Coffee Lake / Whiskey Lake 是 8 代；Coffee Lake Refresh（9 代）靠下面的型号号区分。
        (r"coffee\s*lake\s*refresh", 9),
        (r"coffee\s*lake|whiskey\s*lake", 8),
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

    # SSE4.x 指令集：OpCore-Simplify 判定 CPU 兼容性的唯一硬门槛。
    # 有 SSE4.2 -> 上限 Tahoe；只有 SSE4.1 -> 上限 Monterey；都没有 -> 不支持。
    # 报告未提供 SIMD 字段时按"有 SSE4.2"处理（宁可多给，不可少给）。
    simd_raw = text(cpu.get("SIMD Features"))
    simd = simd_raw.lower()
    result = {
        "vendor": vendor,
        "name": name or "Unknown CPU",
        "codename": codename,
        "generation": generation,
        "cores": cores,
        "simd": simd_raw,
        "simd_present": bool(simd_raw),
    }
    if simd_raw:
        result["sse42"] = "sse4.2" in simd
        result["sse41"] = "sse4.1" in simd
        result["avx2"] = "avx2" in simd
    return result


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
    # NVIDIA：Kepler/Maxwell/Pascal 在新系统上靠 OCLP 根补丁（版本回退），不是原生；
    # Turing+ 无 Apple 驱动，靠 NullMoth。元组：(原生最低, 原生最高, 驱动key, 完整说明)
    "Kepler":        (17, 20, "kepler", "NVIDIA Kepler：原生到 Big Sur 11；Monterey 起靠 OCLP 根补丁回退 GeForce/NVDA kext + 3802 Metal/MetallibSupportPkg。OCLP 官方源码已带 Tahoe 26 补丁（3802-25），装新系统需进系统打 OCLP 根补丁"),
    "Maxwell":       (17, 19, "webdriver", "NVIDIA Maxwell（GTX 900）：原生止步 High Sierra 10.13，需 WebDrivers；之后只能靠 OCLP non-Metal 补丁（无硬件加速，Panther/Framework 模式），适合当亮机卡"),
    "Pascal":        (17, 19, "webdriver", "NVIDIA Pascal（GTX 1000）：原生止步 High Sierra 10.13，需 WebDrivers；之后靠 OCLP non-Metal 补丁（无硬件加速），Tahoe 26 同此"),
    "Turing":        (25, 25, "nullmoth", "NVIDIA Turing：无原生驱动，靠 NullMoth 在 macOS 15/26 运行"),
    "Ampere":        (25, 25, "nullmoth", "NVIDIA Ampere：无原生驱动，靠 NullMoth 在 macOS 15/26 运行"),
    "Ada":           (25, 25, "nullmoth", "NVIDIA Ada：NullMoth 实验支持，macOS 15/26"),
    "Blackwell":     (25, 25, "nullmoth", "NVIDIA Blackwell：NullMoth 实验支持，务必备份"),
    # AMD：黑苹果靠系统自带 AMD 驱动 + WhateverGreen，主流卡全程原生可用，不需要 OCLP。
    # OCLP 的 AMD 补丁是给真 Mac 老机型（如 2015 iMac 的 R9 M380）恢复被删的驱动，
    # 与黑苹果无关；这里绝不能把 OCLP 说明套到 AMD 卡上。
    "GCN":           (19, 25, "native", "GCN 架构 AMD 卡：macOS 自带驱动 + WhateverGreen 即可用，全程无需 OCLP"),
    "GCN/Polaris":   (20, 25, "native", "Polaris（RX 4xx/5xx）：macOS 原生支持到 Tahoe 26，配合 WhateverGreen 免驱，无需 OCLP 补丁"),
    "RDNA1/Navi":    (20, 25, "nootrx", "Navi（RX 5xxx）原生支持到 Tahoe 26，无需 OCLP；个别 RDNA1 卡可用 NootRX 增强"),
    "RDNA2":         (21, 25, "nootrx", "RDNA2（RX 6600/6700）需 NootRX 驱动"),
    "RDNA3":         (23, 25, "native", "RDNA3 原生支持 Sonoma+"),
    "RDNA3-APU":     (25, 25, "nullarc", "RDNA3 APU（780M/760M/740M）靠 nullarc：内屏 Metal/120Hz 已支持，外接显示器(HDMI/USB-C)与硬解尚未支持；仅少数机型实测"),
    "RDNA4":         (25, 25, "garnet", "RDNA4（RX 9060/9070）需 Garnet/AMDRadeonRDNA4，仅 macOS 26"),
    # Intel 核显：Skylake 需 spoof；Xe 需 NootedGreen/XeGfx
    "HD 5xx (Skylake)": (17, 25, "weg-spoof", "HD 530 等 Skylake 核显：Ventura 起 Apple 移除原生驱动，可靠 WEG spoof 或 OCLP Skylake 补丁（OCLP 已带 Tahoe 26 驱动）运行"),
    "UHD 6xx":       (18, 25, "native", "UHD 6xx（Kaby/Coffee/Comet Lake）原生支持到 Tahoe 26"),
    "UHD 7xx":       (20, 25, "native", "UHD 7xx 支持良好"),
    "Iris Plus":     (19, 25, "native", "Iris Plus 支持良好"),
    "Xe":            (21, 25, "xegfx", "Iris Xe/Arc 需 XeGfx/WhateverXe 等驱动"),
    "Xe2":           (23, 25, "xegfx", "Battlemage 需 XeGfx 驱动"),
    "Intel-Other":   (17, 25, "", "未识别的 Intel 显卡，仅按通用核显估计区间"),
    "AMD-Other":     (17, 25, "", "未识别的 AMD 显卡，仅按通用区间估计"),
    "NVIDIA-Other":  (17, 18, "", "旧 NVIDIA 卡：High Sierra 之后须靠 WebDrivers 或 OCLP 根补丁，具体型号请查项目说明"),
    # 国产卡
    "Lisuan":        (23, 24, "lisuan", "砺算 LX 7G100，仅 macOS 15，需用社区驱动"),
    "MooreThreads":  (0, 0, "", "摩尔线程暂无成熟 macOS 驱动"),
    "Biren":         (0, 0, "", "壁仞暂无 macOS 驱动"),
    "MetaX":         (0, 0, "", "沐曦暂无 macOS 驱动"),
    "Phytium":       (0, 0, "", "飞腾暂无 macOS 驱动"),
    "Unknown":       (0, 0, "", "未识别显卡，无法判定支持范围"),
}


# 依赖 Apple 原生驱动、因而受 CPU AVX2 影响的 AMD 架构。
# 对齐 OpCore-Simplify compatibility_checker.py: Navi 1/2、Vega、Polaris 在无 AVX2 时
# 原生上限压到 Monterey(21)，Ventura+ 只能靠 OCLP 根补丁（需开发者模式）。
_AVX2_SENSITIVE_ARCHES = ("RDNA1/Navi", "RDNA2", "GCN/Polaris", "GCN")

# 我们额外支持的新驱动架构：靠第三方 kext，不走 Apple 原生驱动，不受 AVX2 限制。
# 这是"比 OpCore 多"的部分，必须保持 Tahoe 支持。
_CUSTOM_DRIVER_ARCHES = ("RDNA3-APU", "RDNA4", "RDNA3", "Ada", "Ampere",
                         "Turing", "Blackwell", "Lisuan")


def gpu_support(blob, vendor, pid, avx2=True):
    """返回 (arch, 最低 darwin, 最高 darwin, 备注)。

    avx2：CPU 是否支持 AVX2。缺失时按支持处理（宁可多给，不可少给）。
    新驱动架构（nullarc/NullMoth/Garnet/砺算等）即使无 AVX2 也保持完整支持。
    """
    arch = gpu_arch(blob, vendor, pid)
    low, high, note = gpu_support_range(arch)
    if arch in _CUSTOM_DRIVER_ARCHES:
        return arch, low, high, note
    if not avx2 and arch in _AVX2_SENSITIVE_ARCHES and high > _DARWIN_MONTEREY:
        note = note + "；CPU 无 AVX2，原生上限降至 Monterey 12，Ventura 及更新系统需 OCLP 根补丁"
        high = _DARWIN_MONTEREY
    return arch, low, high, note


def gpu_support_range(arch):
    """返回 (最低 darwin, 最高 darwin, 完整说明)。

    _GPU_SUPPORT 的元组是 (最低, 最高, 驱动key, 说明)，说明在第 4 位。
    早期误取第 3 位（驱动 key），导致界面 GPU 说明显示成 kepler/nullarc 等内部代号。
    """
    entry = _GPU_SUPPORT.get(arch, (0, 0, "", "未识别显卡，无法判定支持范围"))
    low = entry[0] if len(entry) > 0 else 0
    high = entry[1] if len(entry) > 1 else 0
    note = entry[3] if len(entry) > 3 else ""
    return low, high, note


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
    """返回 (推荐, 最低, 最高) darwin 主版本。

    判定基准对齐 OpCore-Simplify 最新版（Scripts/compatibility_checker.py）：
    CPU 侧唯一硬门槛是 SSE4.x 指令集，与代际无关：
      - 有 SSE4.2  -> 上限 Tahoe(25)
      - 仅 SSE4.1  -> 上限 Monterey(21)，最低 High Sierra(18)
      - 无 SSE4.x  -> 不受支持（给最低档）
    注意：OpCore 并没有"3 代止步 Monterey""AVX2 硬限制"这类规则；
    真正按代际/device-id 收紧上限的是 GPU。为避免"比 OpCore 少"，
    这里不再用 CPU 代际压低上限，只按 SSE4.x 判定；核显能否上 Tahoe
    交给 GPU 段与 WhateverGreen/WhateverXe 处理。
    报告字段缺失 SIMD 时按"有 SSE4.2"处理（宁可多给，不可少给）。
    """
    vendor = cpu.get("vendor", "")
    has_simd = cpu.get("simd_present", False)

    if not has_simd or cpu.get("sse42"):
        # 有 SSE4.2，或采集器未提供 SIMD 字段（老报告/合成报告）-> 上限 Tahoe。
        # 宁可多给不能少给：这也是"比 OpCore 支持更多"的要求。
        return _DARWIN_TAHOE, _DARWIN_BIGSUR, _DARWIN_TAHOE
    if cpu.get("sse41"):
        return _DARWIN_MONTEREY, 18, _DARWIN_MONTEREY
    return 17, 17, 17  # 无 SSE4.x：OpCore 视为不支持，仅给最低档


def _apple_native_ceiling(cpu, gpus):
    """Apple 官方对应该代际 SMBIOS 的原生支持上限（用于 OCLP 区间）。

    黑苹果"能装 Tahoe"靠的是 spoof + kext，不等于 Apple 官方支持。
    OCLP 区间应当表示「超出官方原生支持、需要 OCLP/额外补丁」的部分。
    """
    gen = cpu.get("generation", 0)
    if cpu.get("vendor") == "AMD":
        return _DARWIN_MONTEREY      # Apple 从未出 AMD CPU Mac，无官方上限
    if gen >= 10:
        # 10代 Comet Lake 对应 iMac20,1/20,2、MacBookPro16,x —— Apple 官方支持到 Tahoe 26。
        # 这是 Tahoe 仍原生支持的最后一代 Intel，装 26 不需要 OCLP。
        return _DARWIN_TAHOE
    if gen in (8, 9):
        return _DARWIN_VENTURA      # Coffee Lake/Refresh → iMac19,x 官方到 Ventura 13
    if gen == 7:
        return _DARWIN_MONTEREY     # Kaby Lake → iMac18,x 官方到 Monterey 12
    if gen == 6:
        return _DARWIN_BIGSUR       # Skylake → iMac17,1 官方到 Big Sur 11
    if gen == 5:
        return _DARWIN_CATALINA     # Broadwell → iMac16,x 官方到 Catalina 10.15
    if gen == 4:
        return 18                   # Haswell → iMac15,x 官方到 Mojave 10.14
    return 17                       # 更老机型 → High Sierra 10.13 及以下


def choose_macos(cpu, requested, gpus=None):
    recommended, _native_min, _native_top = macos_window(cpu, gpus)
    macos = text(requested)
    if macos:
        major = major_darwin(macos)
        if major:
            return "{}.99.99".format(major)
    return "{}.99.99".format(recommended)


def native_ceiling(cpu, gpus=None):
    """本机 Apple 原生支持上限（darwin 主版本），对齐 OpCore 的取交集模型。

    OpCore 的做法（compatibility_checker.py）：CPU 上限与每张 GPU 上限取交集，
    即"最弱的那个决定原生上限"。GPU 上限按 device-id 精确判定，核显
    Skylake/Kaby/Coffee 直接到 Tahoe；Kepler 到 Big Sur、Ivy 到 Big Sur、
    Haswell/Broadwell 到 Monterey。AMD 主流卡到 Tahoe，因此不会被误标需 OCLP。
    """
    _rec, _lo, cpu_top = macos_window(cpu, gpus)
    ceiling = cpu_top
    avx2 = cpu.get("avx2", True)
    for g in gpus or []:
        arch, lo, hi, _note = gpu_support(g.get("blob", ""), g.get("vendor", ""), g.get("pid", ""), avx2)
        if hi and hi < ceiling:
            ceiling = hi
    return ceiling


def range_for(cpu, darwin, gpus=None):
    """返回 (可用区间 [最高,最低], OCLP/补丁区间 [最高,最低])。

    对齐 OpCore：CPU 上限与 GPU 上限取交集得到原生上限；OCLP 区间是
    "原生上限 +1 ~ Tahoe"，代表需要打补丁才能用的新系统段。
    老卡（Kepler/Ivy/Haswell）有 OCLP 区间，AMD 主流卡原生即到 Tahoe 则为空。
    这样既保留 OCLP 判定，又不会误伤原生支持 Tahoe 的卡。
    """
    _recommended, native_min, native_top = macos_window(cpu, gpus)
    native = ["{}.99.99".format(native_top), "{}.99.99".format(native_min)]
    ceiling = native_ceiling(cpu, gpus)
    oclp_bottom = ceiling + 1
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


def _driver_rank(spec, gpus):
    """驱动对当前硬件的适配分值，越小越优。

    综合考虑：preferred_ids（按 device id 细分的真机验证优先级）和 priority（组内默认优先级）。
    """
    preferred = {str(k).upper(): int(v) for k, v in (spec.get("preferred_ids") or {}).items()}
    best = int(spec.get("priority", 5))
    for g in gpus:
        pid = str(g.get("pid", "")).upper()
        if pid in preferred:
            best = min(best, preferred[pid])
    return best


def pick_best_drivers(specs, gpus):
    """竞争组去重：同类显卡驱动只保留最优方案，其余降为不推荐。

    RDNA4 的 garnet / amdradeon4 / rdna4-ekrem、Intel Xe 的 xegfx / whateverxe / intelxe
    都是"装其中一个即可"，全部列出会让用户误装多个冲突 kext。这里按硬件型号 +
    仓库 README 的真机验证情况，每组只选最优的一个，其它驱动仍保留在清单中但标记
    matched=False 并注明被谁替代，方便用户手动切换。
    """
    matched = [s for s in specs if driver_matches(s, [g.get("blob", "") for g in gpus])
               or (s.get("key") == "nullmoth" and any(g.get("vendor") == "NVIDIA" for g in gpus))]
    winners = {}
    for s in matched:
        group = s.get("group") or ("unique:" + s["key"])
        rank = _driver_rank(s, gpus)
        if group not in winners or rank < winners[group][0]:
            winners[group] = (rank, s)
    best_keys = {s["key"] for _r, s in winners.values()}
    info = {}
    for _r, s in winners.values():
        group = s.get("group") or ("unique:" + s["key"])
        rivals = [x["title"] for x in matched
                  if (x.get("group") or ("unique:" + x["key"])) == group and x["key"] != s["key"]]
        if rivals:
            info[s["key"]] = "已选为最优方案（同类的 {} 无需重复安装）".format("、".join(rivals))
    return best_keys, info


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
    # 本机原生支持上限：CPU 与 GPU 取交集（对齐 OpCore）。
    # 版本下拉里"需 OCLP"与总开关都按它判定，只有超出上限的版本才需要 OCLP。
    apple_ceiling = native_ceiling(cpu, gpus)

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
                    arch, lo, hi, note = gpu_support(g["blob"], g["vendor"], g["pid"], cpu.get("avx2", True))
                    if lo and hi:
                        compat = ["{}.99.99".format(hi), "{}.99.99".format(lo)]
                        # 无 AVX2 的 AMD 原生驱动卡：OCLP 下限 Ventura(22)，对齐 OpCore。
                        oclp_floor = _DARWIN_VENTURA if (not cpu.get("avx2", True) and arch in _AVX2_SENSITIVE_ARCHES) else hi + 1
                        oclp = ["{}.99.99".format(_DARWIN_TAHOE), "{}.99.99".format(oclp_floor)] if hi < _DARWIN_TAHOE else []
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
    # 同类显卡驱动去重：每组只保留最优方案，其余降为不推荐（避免用户重复安装冲突 kext）。
    best_keys, best_notes = pick_best_drivers(data.GPU_DRIVERS, gpus)
    gpu_drivers = []
    for spec in data.GPU_DRIVERS:
        is_best = spec["key"] in best_keys
        matched = driver_matches(spec, gpu_blobs) or (spec["key"] == "nullmoth" and bool(nvidia_cards))
        entry = _driver_info(spec, matched and is_best)
        if matched and not is_best:
            entry["why"] = "已由更优的同类驱动替代，无需重复安装。" + spec.get("note", "")
            entry["superseded"] = True
        if spec["key"] in best_notes:
            entry["why"] = best_notes[spec["key"]] + " " + spec.get("note", "")
            entry["recommended"] = True
        gpu_drivers.append(entry)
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
        "versions": data.version_options(apple_ceiling),
        "smbios": smbios,
        # 当前选定版本超出 Apple 官方原生上限才需要 OCLP。
        # 旧逻辑拿 oclp_range 的非空 + 跟最高可用版本比，方向错且基本恒为 False。
        "needs_oclp": macos_major > apple_ceiling,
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
