"""硬件判定与 EFI 方案编排（独立实现）。

核心改动：
- 全程按硬件名称 / 设备 ID / 特征匹配，不再用数组切片猜代际。
- 报告缺字段时补空段，不因为单个设备段缺失而中断。
- ACPI 补丁库完整，但按硬件规则启用；手工补丁只出现在候选清单。
"""

import os
import re

from . import data
from . import pci_ids
from . import spoof
from .common import (
    as_dict,
    contains_any,
    device_id,
    flatten_devices,
    log,
    lower,
    major_darwin,
    normalize_darwin,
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
        (r"arrow\s*lake|lunar\s*lake|meteor\s*lake|raptor\s*lake\s*refresh", 14),
        (r"raptor\s*lake", 13),
        (r"alder\s*lake", 12),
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
                (r"core\s*ultra", 14),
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

    # SSE4.x / AVX2 指令集：决定老 GPU 是否需要 OCLP 根补丁的硬门槛。
    # 报告明确给出 SIMD 字段时以它为准；缺失时（旧报告 / 采集器未导出）按 CPU 代际推断，
    # 而不是一律当"有 AVX2"——后者会把无 AVX2 的老平台 GPU 误判成原生支持 Tahoe。
    #
    # 2.7.2（用户 12-16 纠正）：i5-6400(Skylake, 6代) 明明有 AVX2，旧报告没 SIMD 字段时
    # 却因 detect_cpu 不产出 avx2、下游 `not None` 被当作"无 AVX2"，误加了
    # -amd_no_dgpu_accel / -amfipassbeta。改为按代际推断，规则：
    #   Intel: Haswell(4代,2013)+ 的 i3/i5/i7/i9 有 AVX2；Pentium/Celeron/Atom 即使新代也没有。
    #   AMD:   Zen/Ryzen(2017)+ 有 AVX2；Bulldozer 及更老没有。
    #   SSE4.2: Intel Nehalem(1代)+ 有；AMD K10+ 有。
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
    else:
        # 无 SIMD 字段：按代际 + 型号推断。
        low_end = any(w in hay for w in ("celeron", "pentium", "atom"))
        if vendor == "Intel":
            result["sse42"] = generation >= 1 or not low_end
            result["sse41"] = result["sse42"]
            # Haswell=4 代起有 AVX2（含 4 代及以后）；低端 U 排除。
            result["avx2"] = (not low_end) and generation >= 4
        elif vendor == "AMD":
            # Zen/Ryzen(2017+) 有 AVX2。Zen 的代号或 Ryzen/EPYC 型号名即判据。
            is_zen = "zen" in codename.lower() or bool(re.search(r"ryzen|epyc|threadripper", hay))
            result["sse42"] = is_zen or "k10" in codename.lower()
            result["sse41"] = result["sse42"]
            result["avx2"] = is_zen
        else:
            result["sse42"] = True
            result["sse41"] = True
            result["avx2"] = False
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


def _pid_map(groups):
    """把「(架构, 空格分隔的 device id)」组展开成 {pid: 架构}。"""
    out = {}
    for arch, ids in groups:
        for pid in ids.split():
            out[pid.lower()] = arch
    return out


# Device ID（短 PID）→ 微架构。硬件事实，优先级高于名称模糊匹配。
# 旧实现只靠名称关键字（"hd 530"/"rx 55"），遇到 "HD Graphics 530"/
# "RX550 Series" 这类真实写法就漏判，主流 Intel/AMD 卡全掉进 *-Other
# 并显示「未识别显卡」。这里用 device id 精确兜底，覆盖 2015-2026 主流型号。
_INTEL_PID_ARCH = _pid_map((
    # Sandy / Ivy Bridge（HD 2000-4000，老平台）
    ("HD 5xx (Skylake)", "0102 0106 0112 0116 011A 011E 0122 0126 012A 012E 0162 0166 016A 016E "
                          "0152 0156 015A 015E 0402 0406 040A 040E 0412 0416 041A 041E 0422 0426 042A 042E "
                          "0A02 0A06 0A0A 0A0E 0A12 0A16 0A1A 0A1E 0A22 0A26 0A2A 0A2E"),
    # Skylake（HD 5xx：515/520/530/550/570/580）
    ("HD 5xx (Skylake)", "1902 1906 190B 1911 1912 1913 1916 1917 191A 191B 191D 191E 1926 1927 "
                          "1932 193B 193D 190C 1910 1915 1919 191C 1920 1921 1923 1933 193A"),
    # Kaby / Coffee / Comet Lake（HD/UHD 6xx）
    ("UHD 6xx", "5902 5906 5908 5909 590A 590B 590E 5911 5912 5913 5915 5916 5917 591A 591B 591D 591E "
                "5921 5922 5923 5926 5927 5932 593B 593D 590C 5910 5914 5918 591C 5920 5925 5930 5938 "
                "3E90 3E91 3E92 3E93 3E96 3E98 3E99 3E9A 3E9B 3E9C 3E9D 3EA0 3EA1 3EA2 3EA3 3EA4 "
                "3EA5 3EA6 3EA7 3EA8 3E92 3EA9 3EB0 3EB1 3EB2 3EB3 9BC4 9BC5 9BC6 9BC8 9BCA "
                "9B21 9B30 9B35 9B40 9B41 9B42 9B43 9B44 9B45 9B46 9B47 9B4D 9B51 9B54 9B55"),
    # Amber / Whiskey Lake（UHD 6xx）
    ("UHD 6xx", "5912 591B 5917 3EA5 3EA6 3EA7 3EA8 9B21 9B41"),
    # Ice Lake（Iris Plus G4/G7）
    ("Iris Plus", "8A51 8A52 8A5A 8A5B 8A5C 8A5D 8A5E 8A50 8A53 8A54 8A55 8A56 8A57 8A58 8A59 8A5F "
                  "8A70 8A71 8A72 8A73 8A74 8A75 8A76 8A77 8A78 8A79 8A7A 8A7B 8A7C 8A7D 8A7E 8A7F"),
    # Tiger Lake（Iris Xe G4/G7）
    ("Xe", "9A40 9A49 9A59 9A60 9A68 9A70 9A78 9AC0 9AC9 9AD9 9AE1 9AF8 "
           "9A41 9A42 9A43 9A44 9A45 9A46 9A47 9A48 9A4A 9A4B 9A4C 9A4D 9A4E 9A4F "
           "9A50 9A51 9A52 9A53 9A54 9A55 9A56 9A57 9A58 9A5A 9A5B 9A5C 9A5D 9A5E 9A5F "
           "9A61 9A62 9A63 9A64 9A65 9A66 9A67 9A69 9A6A 9A6B 9A6C 9A6D 9A6E 9A6F"),
    # Rocket Lake（UHD 7xx）
    ("UHD 7xx", "A3AF A3A6 A3A5 A3A4 A3A3 A3A2 A3A1 A3A0"),
    # Alder / Raptor Lake（UHD 7xx / UHD 730/770；补全 Alder Lake-S GT1 与 Alder Lake-N）
    ("UHD 7xx", "4680 4682 4684 4687 4688 46A0 46A1 46A2 46A3 46A6 46A8 46B0 46B1 46B2 46B3 "
                "46C0 46C1 46C2 46C3 4681 4683 4685 4686 4689 468A 468B 468C 468D 468E 468F "
                "A780 A781 A788 A78B A7A0 A7A1 A7AF A782 A783 A784 A785 A786 A787 A789 A78A A78C A78D "
                "4690 4692 4693 46AA 46B6 46B8 46BA 4650 4653 46D0 46D1 46D2 46D3 46D4"),
    # Arc Alchemist（DG2 独显 A300/A500/A700 系列）
    ("Xe", "56A0 56A1 56A2 5690 5691 5692 5694 56B0 56B1 56B2 56BA 56BF 56C0 56C1 56C2 56C3"),
    # Meteor Lake / Arrow Lake（Xe-LPG 核显）
    ("Xe2", "7D40 7D41 7D45 7D46 7D51 7D60 7D67 7D9A 7DB0 7DB1 7DB2 7DB3 7D42 7D43 7D44 7D47 7D48 7D49 7D4A "
            "7D55 7DD1 7DD5 7D51 6420 64B0"),
    # Lunar Lake（Xe2 核显；6420/64B0 为 pci.ids 权威 Lunar Lake ID）
    ("Xe2", "32A0 32A1 32A2 32A3 32A4 32A5 32A6 32A7 32A8 32A9 32AA 32AB"),
    # Arc Battlemage G21/G31（BMG 独显 B500/B600 系列，pci.ids 权威）
    ("Xe2", "E202 E20B E20C E20D E210 E211 E212 E215 E216 E220 E221 E222 E223"),
    # Panther Lake（Xe3 核显/独显 Arc B390/B370；暂走 XeGfx 同路线，区间 23-25）
    ("Xe2", "B080 B081 B082 B083 B084 B085 B086 B087 B08F B090 B0A0 B0B0 B0FF B640"),
    # Wildcat Lake（最新低功耗核显，走 XeGfx 路线）
    ("Xe2", "FD80 FD81"),
))

_AMD_PID_ARCH = _pid_map((
    # GCN 1-4 / Polaris（HD 7xxx / R9 / RX 4xx/5xx）
    ("GCN/Polaris", "699F 67FF 67DF 67B0 67B1 665F 687F 6863 683F 6798 6938 6930 6810 6811 6819 6820 6821 "
                     "6830 6831 683D 683F 6840 6841 6850 6851 6860 6861 6867 686E 6870 6871 687F "
                     "6630 6631 663F 6640 6641 6649 6650 6651 6658 6659 665C 665D 665F "
                     "67E0 67E1 67E3 67E7 67E8 67E9 67EB 67EF"),
    # Vega（10/20：RX Vega 56/64、Radeon VII）
    ("GCN/Polaris", "687F 6863 66A0 66A1 66A2 66A3 66AF 66A4 66A7 66A8 66A9 66AA 66AB 66AC 66AD 66AE"),
    # Navi 10/12/14（RDNA1：RX 5xxx）
    ("RDNA1/Navi", "731F 7310 7312 7314 7315 7316 7317 7318 7319 731A 731B 731C 731D 731E "
                    "7360 7340 7330 7332 7335 7338 7339 733F 7362 7364 7366"),
    # Navi 21/22/23/24（RDNA2：RX 6xxx）
    ("RDNA2", "73E1 73EF 73BF 73AF 73A0 73B3 73D0 73DF 73DE 73DD 73DB 73DA 73D9 73D8 "
              "73C0 73C1 73C2 73C3 73C4 73C5 73C6 73C7 73C8 73C9 73CA 73CB 73CC 73CD 73CE "
              "73B0 73B1 73B2 73B4 73B5 73B6 73B7 73B8 73B9 73BA 73BB 73BC 73BD 73BE"),
    # Navi 31/32/33（RDNA3：RX 7xxx）
    ("RDNA3", "748E 7480 7448 744C 748C 745E 745F 7440 7441 7442 7443 7444 7445 7446 7447 7449 744A 744B 744D "
              "7480 7481 7482 7483 7484 7485 7486 7487 7488 7489 748A 748B 748D 748E 748F "
              "7580 7581 7582 7583 7584 7585 7586 7587 7588 7589 758A 758C 758D 758E 758F"),
    # Navi 4（RDNA4：RX 9060/9070）
    ("RDNA4", "7550 7590 7551 7552 7553 7554 7555 7556 7557 7558 7559 755A 755B 755C 755D 755E 755F "
              "7591 7592 7593 7594 7595 7596 7597 7598 7599 759A 759B 759C 759D 759E 759F"),
    # APU 核显（Phoenix/Hawk Point：780M/760M/740M 走 nullarc）
    ("RDNA3-APU", "84E0 84E1 84E5 84E2 84E3 84E4 84E6 84E7 84E8 84E9 84EA 84EB 84EC 84ED 84EE 84EF "
                   "15E7 15E8 15E9 15EA 15EB 15EC 15ED 15EE 15EF "
                   "1130 1131 1132 1133 1134 1135 1136 1137 1138 1139 113A 113B 113C 113D 113E 113F "
                   # Strix / Strix Halo（Radeon 880M/890M、8050S/8060S，pci.ids 权威）
                   "150E 1586 15E7 13C0"),
))

# AMD APU 核显细分（按 Device ID；名称兜底在 gpu_arch）：
#   Vega APU（Raven/Renoir/Cezanne/Picasso）→ NootedRed；
#   RDNA2 APU（Rembrandt 680M/660M、Raphael/Mendocino 610M）→ macOS 无驱动；
#   RDNA3 APU（Phoenix/Hawk Point/Strix 780M/760M/740M）→ nullarc。
_AMD_PID_ARCH.update(_pid_map((
    ("Vega-APU", "15D8 15DD 1636 1638 15D9 15DE 1637 1639 1640 163F 1680"),
    ("Rembrandt-APU", "1681 1682 163E 164D"),
    ("RDNA2-APU", "1506 164E"),
    ("RDNA3-APU", "15BF 1900 15C8 150E 1586 1130"),
)))


# NVIDIA 各代 device ID（前缀匹配，第 3-4 位是架构族）。
# 名称判定在 gpu_arch 里作补充，这里让 name 缺失/误导时也能按 ID 定位架构。
_NVIDIA_PID_PREFIX = (
    # Blackwell / RTX 50（pci.ids 权威：GB20x=2C/2D/2E/2F，GB300=31）
    ("Blackwell", ("2B8", "2BB", "2C0", "2C1", "2C2", "2C3", "2C5", "2C7",
                   "2D0", "2D1", "2D3", "2D5", "2D7", "2D8", "2D9", "2DB", "2DD",
                   "2E0", "2E1", "2E2", "2E3", "2E6", "2F0", "2F1", "2F2", "2F3", "2F5",
                   "318", "31A", "31C")),
    ("Ada", ("268", "269", "26B", "26F", "270", "271", "273", "274", "275", "276", "277", "278",
             "27A", "27B", "27E", "27F", "280", "282", "283", "286", "288", "28A", "28B",
             "28E", "28F", "264", "265")),  # AD10x / RTX 40
    ("Ampere", ("220", "221", "248", "24B", "250", "251", "254", "25A")),  # GA10x / RTX 30
    ("Turing", ("1E0", "1E1", "1E2", "1E3", "1E4", "1E8", "1F0", "1F1", "1F2", "216", "217", "218", "219")),
    ("Pascal", ("1B0", "1B1", "1B2", "1B3", "1B4", "1B5", "1B6", "1B7", "1B8", "1B9", "1BA", "1C0", "1C1", "1C2", "1C3", "1D0", "1D1", "1D2", "1D3")),
    ("Maxwell", ("138", "139", "13A", "13B", "13C", "13D", "140", "141", "142", "143", "13F")),
    ("Kepler", ("0F0", "0F1", "0FC", "0FD", "0FE", "118", "119", "11A", "11B", "11C", "11D", "100", "101", "102", "104", "108", "10A")),
)


def gpu_arch(blob, vendor, pid):
    """返回 GPU 微架构标签，用于精确判定 macOS 支持区间。

    优先级：Device ID 精确映射 > 名称型号数字 > 名称关键字。
    device id 是硬件事实，不受 "HD Graphics 530"/"RX550 Series" 等名称
    写法差异影响，避免主流卡被误判成 *-Other 并显示「未识别显卡」。
    """
    pid_l = (pid or "").lower()
    if vendor == "Intel" and pid_l in _INTEL_PID_ARCH:
        return _INTEL_PID_ARCH[pid_l]
    if vendor == "AMD" and pid_l in _AMD_PID_ARCH:
        return _AMD_PID_ARCH[pid_l]

    # 名称型号数字：兼容 "HD Graphics 530" / "UHD 630" / "RX550" 等真实写法
    m_intel = re.search(r"(?:u?hd|iris)\s*(?:graphics\s*)?(\d{3,4})\b", blob)
    m_amd = re.search(r"\brx\s?(\d{3,4})\b", blob)

    if vendor == "NVIDIA":
        # 新机型（RTX 40 Ada / RTX 50 Blackwell）以 pci.ids 全量 ID 表精确判定，
        # 避免型号名缺失或前缀表漏项时被误判成 NVIDIA-Other。
        if pid_l in pci_ids.NVIDIA_RTX50_IDS:
            return "Blackwell"
        if pid_l in pci_ids.NVIDIA_RTX40_IDS:
            return "Ada"
        if pid_l:
            for arch, prefixes in _NVIDIA_PID_PREFIX:
                # 前缀表用大写书写，pid_l 是小写：统一小写再比对，否则全部失配。
                if pid_l.startswith(tuple(p.lower() for p in prefixes)):
                    return arch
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
        # APU 核显细分（先于独显判断）：
        # RDNA2 APU（680M/660M/610M）macOS 无驱动；Vega APU 走 NootedRed；RDNA3 APU 走 nullarc。
        if pid_l in ("1681", "1682", "163e", "164d") or contains_any(blob, "680m", "660m"):
            return "Rembrandt-APU"
        if pid_l in ("1506", "164e") or contains_any(blob, "610m"):
            return "RDNA2-APU"
        if pid_l in ("15d8", "15dd", "1636", "1638", "15d9", "15de", "1637", "1639", "1640", "1680") \
                or contains_any(blob, "vega 8", "vega 7", "vega 6", "vega 3", "vega series"):
            return "Vega-APU"
        if contains_any(blob, "780m", "760m", "740m", "phoenix", "hawk point", "strix", "15bf", "1900"):
            return "RDNA3-APU"
        if m_amd:
            model = int(m_amd.group(1))
            if model >= 9000:
                return "RDNA4"
            if model >= 7000:
                return "RDNA3"
            if model >= 6000:
                return "RDNA2"
            if model >= 5000:
                return "RDNA1/Navi"
            if 400 <= model <= 699:
                return "GCN/Polaris"  # RX 4xx/5xx 三位型号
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
        if m_intel:
            model = int(m_intel.group(1))
            if 500 <= model <= 599:
                return "HD 5xx (Skylake)"
            if 600 <= model <= 699:
                return "UHD 6xx"
            if 700 <= model <= 799:
                return "UHD 7xx"
            if 4000 <= model <= 6999:
                return "HD 5xx (Skylake)"  # Haswell/Broadwell 老核显，同需 spoof/WEG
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
        # 完整 device id 形如 "8086:1912"：第一段是厂商(VID)，第二段是设备(PID)。
        # 厂商一律优先按 VID 判定；名称只是缺 ID 时的兜底。
        full = text(device_id(info)).upper().replace(":", "-")
        parts = [p for p in re.split(r"[-_/]", full) if p]
        vid = parts[0] if len(parts) >= 2 else ""
        pid = parts[-1] if parts else ""
        blob = "{} {} {}".format(name, pid, report_blob(info)).lower()
        vendor = "Unknown"
        if vid == "1002":
            vendor = "AMD"
        elif vid in ("8086", "8087"):
            vendor = "Intel"
        elif vid == "10DE":
            vendor = "NVIDIA"
        elif "amd" in blob or "radeon" in blob:
            vendor = "AMD"
        elif "intel" in blob or "iris" in blob or "uhd" in blob:
            vendor = "Intel"
        elif "nvidia" in blob or "geforce" in blob or "quadro" in blob:
            vendor = "NVIDIA"
        else:
            for label, names, ids in _DOMESTIC_GPU:
                low_ids = tuple(str(i).lower() for i in ids)
                if (contains_any(blob, *names)
                        or (pid and pid.lower() in low_ids)
                        or (vid and vid.lower() in low_ids)):
                    vendor = label
                    break
        pid_l = pid.lower()
        model = ""
        laptop_gpu = False
        if vendor == "NVIDIA" and pid_l in pci_ids.GPU_ID_NAMES:
            model = pci_ids.GPU_ID_NAMES[pid_l]
            laptop_gpu = pid_l in pci_ids.NVIDIA_LAPTOP_GPU_IDS
            # 采集器没给型号名（或只给厂商）时用 pci.ids 权威型号补全，便于界面/说明。
            if not name or not any(w in name.lower() for w in ("geforce", "rtx", "gtx", "quadro", "titan")):
                name = model
                blob = "{} {} {}".format(name, pid, report_blob(info)).lower()
        elif vendor == "NVIDIA":
            model = name
        result.append({"name": name, "model": model or name, "pid": pid, "vendor": vendor,
                       "arch": gpu_arch(blob, vendor, pid), "blob": blob, "laptop": laptop_gpu})
    return result


# GPU 架构 → 原生支持的 macOS 主版本区间（2026 现状）
# Turing 及更新的 N 卡无 Apple 原生驱动，靠 NullMoth 等第三方才能在 15/26 跑。
_GPU_SUPPORT = {
    # NVIDIA：Kepler/Maxwell/Pascal 在新系统上靠 OCLP 根补丁（版本回退），不是原生；
    # Turing+ 无 Apple 驱动，靠 NullMoth。元组：(原生最低, 原生最高, 驱动key, 完整说明)
    "Kepler":        (17, 20, "kepler", "NVIDIA Kepler：原生到 Big Sur 11；Monterey 起靠 OCLP 根补丁回退 GeForce/NVDA kext + 3802 Metal/MetallibSupportPkg。OCLP 官方源码已带 Tahoe 26 补丁（3802-25），装新系统需进系统打 OCLP 根补丁"),
    "Maxwell":       (17, 19, "webdriver", "NVIDIA Maxwell（GTX 900）：原生止步 High Sierra 10.13，需 WebDrivers；之后只能靠 OCLP non-Metal 补丁（无硬件加速，Panther/Framework 模式），适合当亮机卡"),
    "Pascal":        (17, 19, "webdriver", "NVIDIA Pascal（GTX 1000）：原生止步 High Sierra 10.13，需 WebDrivers；之后靠 OCLP non-Metal 补丁（无硬件加速），Tahoe 26 同此"),
    "Turing":        (24, 25, "nullmoth", "NVIDIA Turing（GTX 16/RTX 20）：无原生驱动，靠 NullMoth（macOS 15.5 Sequoia ~ 26 Tahoe，需 amfi=0x80 等启动参数 + csr 0x0A43）；进系统后装驱动包"),
    "Ampere":        (24, 25, "nullmoth", "NVIDIA Ampere（RTX 30）：无原生驱动，靠 NullMoth（macOS 15.5 Sequoia ~ 26 Tahoe）；进系统后装驱动包"),
    "Ada":           (24, 25, "nullmoth", "NVIDIA Ada（RTX 40 全系，含 4060/4070/4080/4090 及移动版）：靠 NullMoth（macOS 15.5 Sequoia ~ 26 Tahoe）实验支持，务必先备份 EFI"),
    "Blackwell":     (24, 25, "nullmoth", "NVIDIA Blackwell（RTX 50 全系，含 5060/5070/5080/5090 及移动版）：靠 NullMoth（macOS 15.5 Sequoia ~ 26 Tahoe；RTX 5060 为其开发实测卡）；笔记本 Optimus 独显优先用核显/MUX 直连"),
    # AMD：黑苹果靠系统自带 AMD 驱动 + WhateverGreen，主流卡全程原生可用，不需要 OCLP。
    # OCLP 的 AMD 补丁是给真 Mac 老机型（如 2015 iMac 的 R9 M380）恢复被删的驱动，
    # 与黑苹果无关；这里绝不能把 OCLP 说明套到 AMD 卡上。
    "GCN":           (19, 25, "native", "GCN 架构 AMD 卡：macOS 自带驱动 + WhateverGreen 即可用，全程无需 OCLP"),
    "GCN/Polaris":   (20, 25, "native", "Polaris（RX 4xx/5xx）：macOS 原生支持到 Tahoe 26，配合 WhateverGreen 免驱，无需 OCLP 补丁"),
    "RDNA1/Navi":    (20, 25, "nootrx", "Navi（RX 5xxx）原生支持到 Tahoe 26，无需 OCLP；个别 RDNA1 卡可用 NootRX 增强"),
    "RDNA2":         (21, 25, "nootrx", "RDNA2（RX 6600/6700）需 NootRX 驱动"),
    "RDNA3":         (23, 25, "native", "RDNA3 原生支持 Sonoma+"),
    "RDNA3-APU":     (25, 25, "nullarc", "RDNA3 APU（780M/760M/740M）靠 nullarc：内屏 Metal/120Hz 已支持，外接显示器(HDMI/USB-C)与硬解尚未支持；仅少数机型实测"),
    "Rembrandt-APU": (24, 25, "radeonized", "AMD Rembrandt 核显（Radeon 680M/660M，1002:1681 等）：Radeonized 驱动（MIT）在 Sequoia/Tahoe 内屏已验证 Metal 3/亮度/刷新率；需 Lilu + BIOS 切 iGPU-only(Eco)，放宽 SIP 后进系统用 Radeonize 安装器装 kext；USB-C DP 外接暂不支持"),
    "RDNA2-APU":     (0, 0, "", "AMD RDNA2 核显（Radeon 610M 等 1002:164E/1002:1506）：macOS 暂无成熟驱动，笔记本需带独显直连/MUX 或换卡，台式请装独立显卡"),
    "Vega-APU":      (19, 25, "nootedred", "AMD Vega 核显（Ryzen 2000~5000 APU 的 Vega 8/7/6）：用 NootedRed（EFI 注入，与 WhateverGreen 互斥），支持 Catalina 10.15 ~ Tahoe 26；部分笔记本内屏/外接按机型实测"),
    "RDNA4":         (25, 25, "garnet", "RDNA4（RX 9060/9070）需 Garnet/AMDRadeonRDNA4，仅 macOS 26"),
    # Intel 核显：Skylake 需 spoof；Xe 需 NootedGreen/XeGfx
    "HD 5xx (Skylake)": (17, 25, "weg-spoof", "HD 530 等 Skylake 核显：Ventura 起 Apple 移除原生驱动，可靠 WEG spoof 或 OCLP Skylake 补丁（OCLP 已带 Tahoe 26 驱动）运行"),
    "UHD 6xx":       (18, 25, "native", "UHD 6xx（Kaby/Coffee/Comet Lake）原生支持到 Tahoe 26"),
    "UHD 7xx":       (0, 0, "", "Intel Rocket Lake / Alder Lake / Raptor Lake 的 UHD 730/770 核显（11~14 代台式）无 macOS 原生驱动；台式机请搭配原生 AMD 独显（免驱）或 NVIDIA 独显 + NullMoth，纯核显无法安装"),
    "Iris Plus":     (19, 25, "native", "Iris Plus 支持良好"),
    "Xe":            (21, 25, "xegfx", "Intel Iris Xe（Tiger Lake 移动核显）/Arc Alchemist 需第三方驱动（WhateverXe + AMFIAnchor 或 XeGfx），实验性，优先 macOS 15/26"),
    "Xe2":           (24, 25, "xegfx", "Intel Core Ultra（Meteor/Arrow/Lunar Lake）核显走 XeGfx/WTLIntelGfx；Arc 独显 Battlemage（B580 8086:E20B/B570 E20C/Pro B60 E211/B50 E212）走 intel-gpu-macos-driver（B580 实测），需 Above 4G + Resizable BAR、单台 DP 显示器、放宽 SIP/AMFI，进系统安装"),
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
# 对齐 STAY EFI 引擎compatibility_checker.py: Navi 1/2、Vega、Polaris 在无 AVX2 时
# 原生上限压到 Monterey(21)，Ventura+ 只能靠 OCLP 根补丁（需开发者模式）。
_AVX2_SENSITIVE_ARCHES = ("RDNA1/Navi", "RDNA2", "GCN/Polaris", "GCN")

# 我们额外支持的新驱动架构：靠第三方 kext，不走 Apple 原生驱动，不受 AVX2 限制。
# 这是"比 STAY 引擎多"的部分，必须保持 Tahoe 支持。
_CUSTOM_DRIVER_ARCHES = ("RDNA3-APU", "Rembrandt-APU", "RDNA4", "RDNA3", "Ada", "Ampere",
                         "Turing", "Blackwell", "Vega-APU", "Lisuan")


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
    # 硬件报告音频段因采集器/系统语言不同可能是 Audio / MEDIA / Sound / AudioEndpoint。
    # 之前漏掉 "Sound"，导致 ALC887 等 Realtek 声卡漏选 AppleALC。
    for key in ("Audio", "MEDIA", "Sound", "AudioEndpoint"):
        if as_dict(report.get(key)):
            return True
    return contains_any(report_blob(report.get("MEDIA")) + " " + report_blob(report.get("Sound")),
                        "realtek", "audio", "conexant", "idt")


def _codec_layout_table():
    """加载 STAY 引擎codec_layouts 推荐 layout 表（codec Device ID -> layout id）。"""
    import json as _json
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "codec_layouts.json")
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return _json.load(fh)
    except Exception:
        return {}


def detect_audio_codec_id(report):
    """返回第一个匹配 codec layout 表的声卡 Device ID（如 10EC-0887）。

    STAY 引擎select_audio_codec_layout() 按 Sound/Audio/MEDIA 段里的 codec ID 查表；
    这里取同样的 ID，交给 config 注入 layout-id + alcid。
    """
    table = _codec_layout_table()
    if not table:
        return ""
    for key in ("Audio", "MEDIA", "Sound", "AudioEndpoint"):
        section = as_dict(report.get(key))
        for name, info in section.items():
            did = device_id(info) if isinstance(info, dict) else _norm_pci_id(str(info))
            if did and did.upper() in table:
                return did.upper()
    return ""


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

    判定基准对齐 STAY EFI 引擎最新版（Scripts/compatibility_checker.py）：
    CPU 侧唯一硬门槛是 SSE4.x 指令集，与代际无关：
      - 有 SSE4.2  -> 上限 Tahoe(25)
      - 仅 SSE4.1  -> 上限 Monterey(21)，最低 High Sierra(18)
      - 无 SSE4.x  -> 不受支持（给最低档）
    注意：STAY 引擎并没有"3 代止步 Monterey""AVX2 硬限制"这类规则；
    真正按代际/device-id 收紧上限的是 GPU。为避免"比 STAY 引擎少"，
    这里不再用 CPU 代际压低上限，只按 SSE4.x 判定；核显能否上 Tahoe
    交给 GPU 段与 WhateverGreen/WhateverXe 处理。
    报告字段缺失 SIMD 时按"有 SSE4.2"处理（宁可多给，不可少给）。
    """
    vendor = cpu.get("vendor", "")
    has_simd = cpu.get("simd_present", False)

    if not has_simd or cpu.get("sse42"):
        # 有 SSE4.2，或采集器未提供 SIMD 字段（老报告/合成报告）-> 上限 Tahoe。
        # 宁可多给不能少给：这也是"比 STAY 引擎支持更多"的要求。
        return _DARWIN_TAHOE, _DARWIN_BIGSUR, _DARWIN_TAHOE
    if cpu.get("sse41"):
        return _DARWIN_MONTEREY, 18, _DARWIN_MONTEREY
    return 17, 17, 17  # 无 SSE4.x：STAY 引擎视为不支持，仅给最低档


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
    """本机 Apple 原生支持上限（darwin 主版本），对齐 STAY 引擎的取交集模型。

    STAY 引擎的做法（compatibility_checker.py）：CPU 上限与每张 GPU 上限取交集，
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

    对齐 STAY 引擎：CPU 上限与 GPU 上限取交集得到原生上限；OCLP 区间是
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


def _norm_pci_id(value):
    """把 '8086:a352' / '8086-A352' / '0x8086 0xa352' 归一化为 'VVVV-DDDD'。"""
    raw = text(value).upper().replace("0X", "")
    parts = [p for p in re.split(r"[:\-_\s/]+", raw) if p]
    if len(parts) >= 2:
        return "{}-{}".format(parts[0].zfill(4), parts[1].zfill(4))
    return raw


def storage_device_flags(info, name=""):
    """按 Device ID / Subsystem ID 判定单个存储控制器（STAY 引擎+ QuickEFI 规则）。

    返回 dict：id / subsystem / sata / nvme / vmd / unsupported_sata / unsupported_nvme。
    name 是报告里该控制器的键名（如 "Intel SATA Controller"），一并纳入特征判断。
    """
    if not isinstance(info, dict):
        return {}
    did = _norm_pci_id(info.get("Device ID"))
    sub = text(info.get("Subsystem ID")).upper().replace("0X", "")
    sub = re.sub(r"[^0-9A-F]", "", sub)
    blob = (report_blob(info) + " " + str(name or "")).lower()
    nvme_map = pci_ids.UNSUPPORTED_NVME_SSD_IDS
    nvme_bad = did in nvme_map and (not sub or sub in nvme_map.get(did, ()))
    return {
        "id": did,
        "subsystem": sub,
        "sata": "sata" in blob or "ahci" in blob,
        "nvme": any(w in blob for w in ("nvme", "nvm express", "non-volatile")),
        "vmd": did in pci_ids.INTEL_VMD_IDS,
        "unsupported_sata": did in pci_ids.UNSUPPORTED_SATA_IDS,
        "unsupported_nvme": nvme_bad,
        "known_id": "-" in did,
    }


def _net_is_wireless(name, info):
    text = "{} {}".format(name, report_blob(info) if isinstance(info, dict) else info).lower()
    return any(w in text for w in ("wireless", "wi-fi", "wifi", "wlan", "802.11", "airport",
                                   "wireless network", "bluetooth"))


def _net_kexts_wired(name, info, macos_major=0):
    """按 PCI Device ID + 名称精确选有线网卡 kext（不再靠全局字符串猜）。"""
    text_v = "{} {}".format(name, report_blob(info) if isinstance(info, dict) else info).lower()
    did = _device_pid(info.get("Device ID")).lower() if isinstance(info, dict) else ""
    if any(w in text_v for w in ("intel", "i219", "i218", "i217", "i220", "i210", "i211",
                                 "i225", "i226", "i350", "825", "ethernet connection")):
        # I210/I211/I225/I226/I350 与 825 系服务器网卡走 AppleIGB；板载 I217~I220 走 IntelMausi。
        if did in ("15f2", "15f3", "125b", "125c", "125d", "0d9f", "1533", "1539", "157b",
                   "1535", "1521", "1522", "1004", "1008", "1009", "100d", "100e", "1010",
                   "1012", "1013", "1015", "1016", "1017", "100f") \
                or any(w in text_v for w in ("i210", "i211", "i225", "i226", "i350", "825")):
            return ["AppleIGB"]
        return ["IntelMausi"]
    if "realtek" in text_v or did.startswith("816") or did in ("8125", "8126", "3000"):
        if did in ("8125", "8126", "3000") or any(w in text_v for w in ("8125", "8126", "2.5g", "2.5gbe")):
            # R9000P / Tahoe 实测改用 Mieze 新版 RTL812xLucy；老系统沿用 LucyRTL8125Ethernet。
            return ["RTL812xLucy" if macos_major >= 25 else "LucyRTL8125Ethernet"]
        if did in ("8139", "8100", "8101", "8136") or any(w in text_v for w in (
                "rtl810", "8100", "8101", "8102", "8139", "810x", "8103", "8104", "8105")):
            return ["RealtekRTL8100"]
        return ["RealtekRTL8111"]
    if "atheros" in text_v or "killer" in text_v or "e2200" in text_v or "e2400" in text_v \
            or did in ("1969", "e0b1"):
        return ["AtherosE2200Ethernet"]
    return []


def _select_wifi_kexts(report):
    """无线网卡 EFI kext：Broadcom 走 AirportBrcmFixup；Intel 走系统内 wifi_options。"""
    out = []
    net_raw = report.get("Network")
    if not net_raw:
        return out
    for name, info in flatten_devices(net_raw):
        if not _net_is_wireless(name, info):
            continue
        text = "{} {}".format(name, report_blob(info)).lower()
        if "bluetooth" in text and not any(w in text for w in ("wi-fi", "wifi", "wireless", "802.11")):
            continue
        if "broadcom" in text or "bcm43" in text or "brcm" in text:
            if "AirportBrcmFixup" not in out:
                out.append("AirportBrcmFixup")
    return out


def _select_bluetooth_kexts(report, macos_major):
    """蓝牙按厂商 + macOS 版本选 kext（Intel / Broadcom）。"""
    blob = (report_blob(report.get("Bluetooth")) + " " + report_blob(report.get("Network"))).lower()
    full = report_blob(report).lower()
    if "bluetooth" not in blob and "bluetooth" not in full:
        return []
    out = []
    if "intel" in blob:
        out.append("IntelBluetoothFirmware")
        if macos_major >= 21:
            out.extend(["IntelBTPatcher", "BlueToolFixup"])
        else:
            out.append("IntelBluetoothInjector")
        return out
    if "broadcom" in blob or "bcm" in blob or "brcm" in blob:
        if macos_major >= 21:
            out.append("BlueToolFixup")
        else:
            out.extend(["BrcmBluetoothInjector", "BrcmFirmwareData", "BrcmPatchRAM3"])
    return out


def type_select_devices(report):
    """返回 (有线网络设备列表, 无线网络设备列表)：每个元素 (name, info)。"""
    wired, wireless = [], []
    for name, info in flatten_devices(report.get("Network")):
        if _net_is_wireless(name, info):
            wireless.append((name, info))
        else:
            wired.append((name, info))
    return wired, wireless


def select_kexts(report, board, cpu, gpus, macos_major):
    """按设备段精确匹配 kext（借鉴 STAY 引擎/ QuickEFI 的分设备判定，而非全局 blob）。

    2.8：网络按有线/无线 + Device ID 区分（Intel/Realtek 2.5G/Atheros/Intel Wi-Fi/Broadcom），
    补齐蓝牙（Intel/Broadcom，按 macOS 版本）、笔记本专项（ECEnabler/BrightnessKeys/
    VoodooPS2/HibernationFixup/RTCMemoryFixup）、AMD 平台（SMCAMDProcessor/
    AMDRyzenCPUPowerManagement）与 Vega APU（NootedRed，替代 WhateverGreen）。
    """
    selected = ["Lilu", "VirtualSMC"]
    audio_blob = report_blob(report.get("Audio")) or report_blob(report.get("MEDIA"))

    # 声卡：只看 Audio/MEDIA 段，不能因网卡写着 Realtek 就误加 AppleALC。
    if detect_audio(report) or any(w in audio_blob for w in ("alc", "conexant", "idt", "realtek")):
        selected.append("AppleALC")

    # GPU：AMD Vega APU 走 NootedRed（与 WhateverGreen 互斥），其余 Intel/AMD 显卡用 WEG。
    amd_arches = {str(g.get("arch", "")) for g in gpus if g.get("vendor") == "AMD"}
    # Intel Arc 独显（Battlemage/BMG，Xe2）不是核显，不能算 has_intel_gpu，
    # 否则会把 WhateverGreen 误塞进 Arc 独立安装流程。
    _intel_arc_dgpu = {"E202", "E20B", "E20C", "E20D", "E210", "E211", "E212",
                       "E215", "E216", "E220", "E221", "E222", "E223"}
    has_intel_gpu = any(g.get("vendor") == "Intel"
                        and str(g.get("pid", "")).strip().upper().replace("0X", "")
                        not in _intel_arc_dgpu
                        for g in gpus)
    amd_dgpu = any(g.get("vendor") == "AMD"
                   and str(g.get("arch", "")) not in ("Vega-APU", "Rembrandt-APU", "RDNA3-APU", "RDNA2-APU")
                   for g in gpus)
    if "Vega-APU" in amd_arches and not has_intel_gpu:
        selected.append("NootedRed")
    elif (amd_arches & {"Vega-APU", "Rembrandt-APU", "RDNA3-APU", "RDNA2-APU"}) and not has_intel_gpu and not amd_dgpu:
        # Rembrandt (Radeonized) / RDNA3 APU (nullarc) / RDNA2 (无驱动) / Vega (NootedRed)
        # 均不走原生 AMD 驱动栈，参考 R9000P / Firebat / TongFang EFI 均不注入 WhateverGreen。
        pass
    elif has_intel_gpu or amd_dgpu:
        # 仅核显 Intel / AMD 独显才需要 WhateverGreen；
        # 纯 Intel Arc 独显（Battlemage）走独立安装流程，不注入 WEG。
        selected.append("WhateverGreen")

    # 网络：按设备段区分有线/无线；有线按 Device ID 选 kext，无线按厂商选 EFI kext。
    net_raw = report.get("Network")
    if net_raw:
        wired, _wireless = type_select_devices(report)
        for name, info in wired:
            for kext in _net_kexts_wired(name, info, macos_major):
                if kext not in selected:
                    selected.append(kext)
        for kext in _select_wifi_kexts(report):
            if kext not in selected:
                selected.append(kext)
    else:
        net_blob = report_blob(net_raw)
        net = detect_network(report)
        if net == "intel":
            if any(word in net_blob for word in ("i210", "i211", "i225", "i226", "i350", "825")):
                selected.append("AppleIGB")
            else:
                selected.append("IntelMausi")
        elif net == "realtek":
            if any(word in net_blob for word in ("rtl8111", "rtl8168", "8168", "8111")):
                selected.append("RealtekRTL8111")
            else:
                selected.append("RealtekRTL8100")
        if "broadcom" in net_blob and any(w in net_blob for w in ("wi-fi", "wifi", "802.11", "bcm43", "airport")):
            if "AirportBrcmFixup" not in selected:
                selected.append("AirportBrcmFixup")

    # 蓝牙：按厂商 + macOS 版本。
    for kext in _select_bluetooth_kexts(report, macos_major):
        if kext not in selected:
            selected.append(kext)

    # ---- 以下按 STAY 引擎select_required_kexts / QuickEFI 逐条对齐 ----

    # Intel CPU 的传感器读数：SMCProcessor（温度/频率）+ SMCSuperIO（风扇/SuperIO）。
    if cpu["vendor"] == "Intel":
        for sensor in ("SMCProcessor", "SMCSuperIO"):
            if sensor not in selected:
                selected.append(sensor)

    # 笔记本专属：电池/光感/DELL 传感器 + 通用驱动（电池字段、亮度键、PS2 输入、休眠、RTC）。
    if board["laptop"]:
        for kext in ("SMCBatteryManager", "SMCLightSensor", "ECEnabler", "BrightnessKeys",
                     "VoodooPS2Controller", "HibernationFixup", "RTCMemoryFixup"):
            if kext not in selected:
                selected.append(kext)
        if "DELL" in board.get("name", "").upper():
            selected.append("SMCDellSensors")
        # I2C-HID 触控板（ELAN/FocalTech/PixArt/精密触控板）→ VoodooI2C + VoodooI2CHID。
        # 参考 R9000P (FTCS0038) / Firebat / TongFang (HTIX5288) / X-STATION 实测。
        all_blob = report_blob(report).lower()
        if any(k in all_blob for k in ("i2c hid", "i2c-hid", "hid-over-i2c", "i2c touchpad",
                                       "precision touchpad", "ftcs", "pixart", "elan",
                                       "voodooi2c")):
            for kext in ("VoodooI2C", "VoodooI2CHID"):
                if kext not in selected:
                    selected.append(kext)
        elif "synaptics" in all_blob and any(k in all_blob for k in ("smbus", "rmi")):
            if "VoodooSMBus" not in selected:
                selected.append("VoodooSMBus")

    # AMD 平台：Ryzen 电源管理 + 温度传感器。
    if cpu["vendor"] == "AMD":
        for kext in ("AMDRyzenCPUPowerManagement", "SMCAMDProcessor"):
            if kext not in selected:
                selected.append(kext)
        # Ryzen 笔记本多核 TSC 同步（R9000P 8945HX / Firebat 7840HS 实测用 ForgedInvariant）。
        if board["laptop"] and "ForgedInvariant" not in selected:
            selected.append("ForgedInvariant")

    # RestrictEvents：非「Core i + 最新28代」 或 darwin>=23 / AMD 平台必加。
    if cpu["vendor"] == "AMD" or macos_major >= 23:
        selected.append("RestrictEvents")

    # SimpleHDA：有 AppleALC 且 darwin>=25（Tahoe）。
    if macos_major >= 25 and "AppleALC" in selected:
        selected.append("SimpleHDA")
    if any("rtx" in g["blob"] or "turing" in g["blob"] or "ampere" in g["blob"]
           or str(g.get("arch", "")) in ("Ada", "Blackwell") for g in gpus):
        selected.append("AMFIPass")
    if cpu["vendor"] == "Intel" and any(s in board["chipset"].upper() for s in ("B360", "H310", "Z390", "H370", "B365", "Q370")):
        selected.append("XHCI-unsupported")

    # ---- 存储控制器：按 Device ID 判定（STAY 引擎表 + QuickEFI 规则）----
    storage_raw = report.get("Storage Controllers")
    storage_devices = []
    if isinstance(storage_raw, dict):
        for sname, sinfo in storage_raw.items():
            flags = storage_device_flags(sinfo, sname)
            if not flags:
                continue
            flags["name"] = sname
            flags["raw"] = sinfo
            storage_devices.append(flags)
    storage_blob = report_blob(storage_raw)

    # Intel VMD：macOS 完全不认，必须在 BIOS 关闭；仅告警不注入无用 kext。
    vmd_hits = [d["name"] for d in storage_devices if d.get("vmd")]
    if vmd_hits:
        log("  [存储] 检测到 Intel VMD 控制器（{}），macOS 无法驱动其下 NVMe，请在 BIOS 关闭 VMD。".format("、".join(vmd_hits)))

    # CtlnaAHCIPort：对齐 STAY 引擎kext_maestro 的规则 —— ID 命中 UnsupportedSATAControllerIDs
    # 且控制器名称不含 "AHCI"（标准 Intel AHCI 即使 ID 在表里也不注入）时才需要。
    # 本机「标准 SATA AHCI 控制器 8086-A102」macOS 原生支持，之前误加，已修正。
    sata_hits = [d for d in storage_devices if d.get("unsupported_sata")
                 and "AHCI" not in str(d.get("name", "")).upper()
                 and cpu["vendor"] != "AMD"]
    has_known_ids = any(d.get("known_id") for d in storage_devices)
    if sata_hits:
        if macos_major >= 20:
            selected.append("CtlnaAHCIPort")
        else:
            selected.append("SATA-unsupported")
    elif not has_known_ids and "sata" in storage_blob and cpu["vendor"] == "Intel" and cpu["generation"] <= 7:
        selected.append("CtlnaAHCIPort")

    # NVMeFix：存在可用 NVMe 控制器时加；命中 UnsupportedNVMeSSDIDs 只告警。
    nvme_devices = [d for d in storage_devices if d.get("nvme")]
    nvme_bad = [d["name"] for d in nvme_devices if d.get("unsupported_nvme")]
    if nvme_bad:
        log("  [存储] NVMe 设备命中不受支持列表（{}），建议更换 SSD。".format("、".join(nvme_bad)))
    if has_known_ids:
        nvme_present = any(d.get("nvme") and not d.get("unsupported_nvme") for d in storage_devices)
        nvme_vendors = tuple({i.split("-")[0] for i in pci_ids.UNSUPPORTED_NVME_SSD_IDS})
        nvme_present = nvme_present or any(
            d.get("known_id") and d["id"].split("-")[0] in nvme_vendors
            and not d.get("unsupported_nvme") and not d.get("sata")
            for d in storage_devices)
    else:
        nvme_present = any(w in storage_blob for w in ("nvme", "nvm express", "non-volatile"))
    if nvme_present and macos_major >= 18:
        selected.append("NVMeFix")

    # 读卡器：报告里含 SD/Card Reader 特征时按厂商加（Realtek RTS522x 等）。
    full_blob = (report_blob(report.get("Storage Controllers")) + " " + report_blob(report.get("Others")) + " "
                 + report_blob(report.get("System"))).lower()
    if "card reader" in full_blob or "rts52" in full_blob or "sd card" in full_blob or "sdhc" in full_blob:
        if "realtek" in full_blob or "rts52" in full_blob:
            selected.extend(["RealtekCardReader", "RealtekCardReaderFriend"])
        else:
            selected.append("EmeraldSDHC")

    # CryptexFixup：darwin>=22 且无 AVX2 的老 CPU。
    if macos_major >= 22 and not cpu.get("avx2"):
        selected.append("CryptexFixup")

    # AppleMCEReporterDisabler：AMD 或 多核 / 多路。
    if (cpu["vendor"] == "AMD" and macos_major >= 21) or cpu.get("cores", 1) > 16:
        selected.append("AppleMCEReporterDisabler")

    # 按 catalog 的 MinKernel/MaxKernel 做版本兼容裁剪（STAY 引擎is_kext_compatible 语义）。
    compatible = []
    for name in dict.fromkeys(selected):
        meta = data.KEXT_BY_NAME.get(name)
        if not meta:
            continue
        lo = meta.get("min_kernel")
        hi = meta.get("max_kernel")
        if lo and macos_major < int(str(lo).split(".")[0]):
            continue
        if hi and macos_major > int(str(hi).split(".")[0]):
            continue
        compatible.append(name)
    return compatible


def select_acpi(board, cpu, gpus):
    """按 STAY 引擎acpi_guru.select_acpi_patches 的判定逐条对齐。

    STAY 引擎的 datasets 表是「从新到旧」排列，判定用切片索引表达「某代及更新/更老」。
    这里用显式型号/代际等价实现，避免再出现「按核数猜 UNC」这类误判。
    """
    selected = []
    chipset = board["chipset"].upper()
    vendor = cpu["vendor"]
    gen = cpu["generation"]

    # STAY 引擎：chipset in IntelChipsets[100:112] → PMC（300 系原生 NVRAM）。
    # 100:112 = Cannon Point-LP/C246/B360/C242/QM370/HM370/CM246/H310/H370/Z390/Q370/Z370
    pmc_chipsets = ("B360", "C242", "C246", "QM370", "HM370", "CM246",
                    "H310", "H370", "Z390", "Q370", "Z370", "CANNON POINT")
    is_pmc = vendor == "Intel" and (gen >= 8 or any(s in chipset for s in pmc_chipsets))

    # STAY 引擎：chipset in [27:28] + [62:64] → UNC，即 X79 / X99 / Wellsburg 平台。
    # 旧实现按「核数>=6」判定是错的：i5-6400 4 核不会命中，但 6 核 Ryzen/老 U 会被误加。
    is_unc = vendor == "Intel" and any(
        s in chipset for s in ("X79", "X99", "C600", "C610", "WELLSBURG")
    )

    # STAY 引擎：AMD 或 codename in IntelCPUGenerations[:40] → RTCAWAC。
    # [:40] 是最新 40 代（Arrow Lake … Kaby Lake）。Skylake(48) 及更老不在其中，
    # 但 300 系及更新的桌面平台才需要禁用 AWAC，故按「芯片组 >= 300 系」判定更贴合真机。
    is_rtc_awac = vendor == "AMD" or (
        vendor == "Intel" and (gen >= 8 or any(s in chipset for s in ("300", "400", "500", "Z390", "B360", "H310")))
    )

    for item in data.ACPI_CATALOG:
        rule = item.get("rule", "manual")
        enabled = False
        if rule == "always":
            enabled = True
        elif rule == "intel" and vendor == "Intel":
            # 12 代起通用 PLUG 失效，改用 PLUG-ALT（QuickEFI 12~15 代规则）。
            enabled = not (item.get("name") == "PLUG" and gen >= 12)
        elif rule == "manual" and item.get("name") == "PLUG-ALT":
            # AMD 笔记本（R9000P/TongFang）与 Intel 12 代+ 使用 SSDT-PLUG-ALT。
            enabled = (vendor == "Intel" and gen >= 12) or (vendor == "AMD" and bool(board.get("laptop")))
        elif rule == "laptop_intel" and board["laptop"] and vendor == "Intel":
            enabled = True
        elif rule == "intel_300" and is_pmc:
            enabled = True
        elif rule == "modern_intel" and is_rtc_awac:
            enabled = True
        elif rule == "many_cores" and is_unc:
            enabled = True
        elif rule == "ec-modern" and (gen >= 6 or vendor == "AMD"):
            # Skylake 及更新（及 AMD 平台）：SSDT-EC-USBX 合体版（EC 修复 + USB 供电），独占 EC 修复
            enabled = True
        elif rule == "ec-legacy" and gen < 6:
            # Broadwell 及更老：只有单独的 SSDT-EC，不与 USBX 合体版共存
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


def pick_best_wifi(specs, wifi_blob, macos_major):
    """同类 Wi-Fi 驱动去重：每组只保留最优方案，其余标记为被替代。

    与显卡驱动同理：Broadcom / Intel / Realtek / MediaTek 各组内可能同时存在
    多个都能匹配当前网卡的驱动（如 rtw89 同时命中 AirPort_RTW89 与 RTLAirLink，
    AX200 同时命中 ForbiddenItlwm 与 Eric BE200）。全部列出会导致用户同时装多个
    冲突 kext。这里按「macOS 版本偏好 + 组内默认优先级」每组只选一个，其余
    仍保留在清单里但标记 superseded，注明被谁替代。
    """
    def matched(s):
        return (any(v in wifi_blob for v in s.get("vendors", ()))
                or contains_any(wifi_blob, *s.get("names", ())))

    def supports_version(s):
        # min_version/max_version 是 Darwin 主版本。声明了范围的驱动只在其支持的
        # 系统里参与优选，否则会出现「选了 eric-be200 但它在 Sonoma 没有安装包」。
        lo = int(s.get("min_version") or 0)
        hi = int(s.get("max_version") or 0)
        if lo and macos_major < lo:
            return False
        if hi and macos_major > hi:
            return False
        return True

    all_matched = [s for s in specs if matched(s)]
    candidates = [s for s in all_matched if supports_version(s)]
    # 若某组所有候选都不支持当前版本（如 Sonoma 上只有 Tahoe 驱动），
    # 退而求其次用全组候选，保证至少给出可用建议而不是空白。
    groups_in = {s.get("group") or ("unique:" + s["key"]) for s in candidates}
    for s in all_matched:
        group = s.get("group") or ("unique:" + s["key"])
        if group not in groups_in:
            candidates.append(s)

    winners = {}
    for s in candidates:
        group = s.get("group") or ("unique:" + s["key"])
        rank = int(s.get("priority", 5))
        preferred = {int(k): int(v) for k, v in (s.get("preferred_versions") or {}).items()}
        if macos_major in preferred:
            rank = min(rank, preferred[macos_major])
        if group not in winners or rank < winners[group][0]:
            winners[group] = (rank, s)

    best_keys = {s["key"] for _r, s in winners.values()}
    info = {}
    for _r, s in winners.values():
        group = s.get("group") or ("unique:" + s["key"])
        rivals = [x["title"] for x in candidates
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

    requested = normalize_darwin(getattr(args, "macos", ""))
    recommended, _native_min, _native_top = macos_window(cpu, gpus)
    suggested = "{}.99.99".format(recommended)
    darwin = requested or suggested
    if "." not in darwin:
        darwin = "{}.99.99".format(major_darwin(darwin))
    macos_major = major_darwin(darwin)
    # 复用上面 range_for() 的按代际细化规则；它返回的是真正的字符串列表，
    # 与 C# EnginePlan.NativeRange / OclpRange (List<string>) 的契约一致。
    native_range, oclp_range = range_for(cpu, darwin, gpus)
    # 本机原生支持上限：CPU 与 GPU 取交集（对齐 STAY 引擎）。
    # 版本下拉里"需 OCLP"与总开关都按它判定，只有超出上限的版本才需要 OCLP。
    apple_ceiling = native_ceiling(cpu, gpus)

    # 是否用核显参与输出：独显台式机用工作站机型，核显（含 AMD APU）用同代 iMac/MacBook。
    def _is_integrated(g):
        blob = str(g.get("name", "")).lower()
        return (g.get("vendor") == "Intel" or
                any(k in blob for k in ("780m", "760m", "740m", "680m", "660m", "610m",
                                        "radeon graphics", "vega 8", "vega 7")))
    has_igpu = any(_is_integrated(g) for g in gpus)
    # 台式机 + 独显 + 较新平台（10 代起）：按「独显工作站」选 MacPro7,1，
    # 与核显只做 headless 编解码的 framebuffer 逻辑一致。
    # 但老平台（Skylake/Kaby/Coffee，<=9 代）即便装了独显，STAY 引擎仍按 CPU
    # 对应同代 iMac（如 i5-6400 + RX550 -> iMac17,1），不能套工作站机型。
    _gen = int(cpu.get("generation", 0) or 0)
    if (not board["laptop"] and _gen >= 10
            and any(g.get("vendor") in ("AMD", "NVIDIA") for g in gpus)):
        has_igpu = False
    smbios = data.choose_smbios(cpu["vendor"], cpu["generation"], board["laptop"], macos_major,
                                codename=cpu.get("codename", ""), has_igpu=has_igpu,
                                cores=cpu.get("cores", 0))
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
    # 仿冒引擎判定的设备同样属于受支持设备（只是走 DeviceProperties 仿冒）。
    spoof_pids = set()
    for act in spoof.detect({"gpus": gpus}, darwin):
        dev = str(act.get("device", "") or "")
        if ":" in dev:
            spoof_pids.add(dev.split(":")[-1].strip().upper())
    devices = []
    for section in ("GPU", "Network", "Audio", "Storage Controllers", "USB Controllers", "Bluetooth"):
        for name, info in flatten_devices(report.get(section)):
            compat = list(native_range)
            oclp = list(oclp_range)
            verdict = text(info.get("Compatibility") or "")
            supported = True
            support_kind = "native"
            spoofed = False
            if section == "GPU":
                g = gpu_by_name.get(name)
                if g:
                    arch, lo, hi, note = gpu_support(g["blob"], g["vendor"], g["pid"], cpu.get("avx2", True))
                    driver_key = str((_GPU_SUPPORT.get(arch) or (0, 0, "", ""))[2])
                    pid_u = str(g.get("pid", "")).strip().upper().replace("0X", "")
                    spoofed = pid_u in spoof_pids or driver_key == "weg-spoof"
                    if lo and hi:
                        compat = ["{}.99.99".format(hi), "{}.99.99".format(lo)]
                        # 无 AVX2 的 AMD 原生驱动卡：OCLP 下限 Ventura(22)，对齐 STAY 引擎。
                        oclp_floor = _DARWIN_VENTURA if (not cpu.get("avx2", True) and arch in _AVX2_SENSITIVE_ARCHES) else hi + 1
                        oclp = ["{}.99.99".format(_DARWIN_TAHOE), "{}.99.99".format(oclp_floor)] if hi < _DARWIN_TAHOE else []
                        if spoofed:
                            support_kind = "spoof"
                        elif oclp and macos_major > hi:
                            support_kind = "oclp"
                        elif driver_key in ("", "native") and lo <= macos_major <= hi:
                            support_kind = "native"
                        else:
                            support_kind = "driver"
                    else:
                        # 真正无任何 macOS 驱动路径（RDNA2 APU / UHD 7xx 等）：不虚报兼容区间。
                        compat = []
                        oclp = []
                        supported = False
                        support_kind = "unsupported"
                    verdict = note or verdict
            elif section == "Storage Controllers":
                sflags = storage_device_flags(info, name)
                if sflags.get("vmd"):
                    compat = []
                    oclp = []
                    supported = False
                    support_kind = "unsupported"
                    verdict = "Intel VMD 控制器：macOS 不支持，请在 BIOS 关闭 VMD 后重新采集"
                elif sflags.get("unsupported_nvme"):
                    compat = []
                    oclp = []
                    supported = False
                    support_kind = "unsupported"
                    verdict = "不支持的 NVMe SSD（Device/Subsystem ID 命中 STAY 引擎不支持列表），建议更换"
                elif sflags.get("unsupported_sata"):
                    support_kind = "driver"
                    verdict = "SATA 控制器 ID 不支持原生驱动，自动注入 CtlnaAHCIPort（Darwin 20+）/ SATA-unsupported"
                elif sflags.get("nvme"):
                    verdict = verdict or "NVMe 控制器，自动配合 NVMeFix"
            # 非 GPU 设备沿用 CPU 原生区间：目标系统落在 OCLP 可修补段时属于 OCLP 路径，
            # 与「OCLP 可修补的设备不算不受支持」保持一致。
            if support_kind == "native" and oclp and macos_major >= major_darwin(oclp[1]):
                support_kind = "oclp"
            devices.append({
                "group": section,
                "name": name,
                "device_type": text(info.get("Device Type") or section),
                "device_id": device_id(info),
                "compat": compat,
                "oclp": oclp,
                "supported": supported,
                "support_kind": support_kind,
                "spoof": bool(spoofed),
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
        elif is_best and matched:
            # 单独成组（没有同类竞品）的命中驱动同样是最优方案，必须标为推荐。
            entry["recommended"] = True
        gpu_drivers.append(entry)
    # 网卡驱动：Broadcom / Intel / Realtek Wi-Fi 等必须进系统安装的包。
    # 同类驱动（如 rtw89 的两个项目、Intel AX 的两个项目）按 macOS 版本 + 优先级
    # 只选最优的一个，其余标记 superseded，避免用户重复安装冲突 kext。
    wifi_blob = report_blob(report.get("Network"))
    wifi_best, wifi_notes = pick_best_wifi(data.WIFI_DRIVERS, wifi_blob, macos_major)
    wifi_options = []
    for spec in data.WIFI_DRIVERS:
        matched = any(v in wifi_blob for v in spec.get("vendors", ())) or contains_any(wifi_blob, *spec.get("names", ()))
        is_best = spec["key"] in wifi_best
        entry = _driver_info(spec, matched and is_best)
        if matched and not is_best:
            entry["why"] = "已由更优的同类 Wi-Fi 驱动替代，无需重复安装。" + spec.get("note", "")
            entry["superseded"] = True
        if spec["key"] in wifi_notes:
            entry["why"] = wifi_notes[spec["key"]] + " " + spec.get("note", "")
            entry["recommended"] = True
        elif is_best and matched:
            entry["recommended"] = True
        wifi_options.append(entry)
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
        "audio_codec_id": detect_audio_codec_id(report),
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
            # cpu 是"推荐用途"提示：AMD 台式常用 iMacPro1,1、AMD 笔记本借用 MacBookPro16,3。
            # 不能用 startswith("MacBookPro16") 判断，否则会把 Intel 的 16,1 也错标成 AMD。
            # MacBookPro18,x / iMac21,x 是 Apple Silicon(M1)，x86 黑苹果不可用，不列入候选。
            {"name": model, "cpu": "AMD" if model in ("iMacPro1,1", "MacBookPro16,3") else "Intel",
             "generation": "", "discrete_gpu": "", "supported": True, "laptop": laptop}
            for model, laptop in (
                ("MacPro7,1", False), ("iMacPro1,1", False), ("iMac20,1", False),
                ("iMac19,1", False), ("iMac18,3", False), ("iMac17,1", False),
                ("MacBookPro16,1", True), ("MacBookAir9,1", True),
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
        "gpus": [{"name": g["name"], "model": g.get("model", g["name"]), "vendor": g["vendor"],
                  "pid": g["pid"], "arch": g.get("arch", ""), "laptop": bool(g.get("laptop"))}
                 for g in gpus],
        # build 阶段 config.py 用这些做精确 boot-args / kext / SIP 判定
        "gpu_arches": [g.get("arch", "") for g in gpus],
        "platform_notes": _platform_notes(cpu, board, gpus),
    }
    return plan


def _platform_notes(cpu, board, gpus):
    """面向新机型/笔记本的兼容性结论（准确提示，不夸大支持）。"""
    notes = []
    for g in gpus or []:
        arch = g.get("arch", "")
        _lo, hi, note = gpu_support_range(arch)
        if note and (hi == 0 or g.get("vendor") == "NVIDIA" or arch in ("UHD 7xx", "Xe", "Xe2", "Vega-APU", "Rembrandt-APU", "RDNA2-APU", "RDNA3-APU")):
            label = g.get("model") or g.get("name") or arch
            notes.append("{}：{}".format(label, note))
        if g.get("vendor") == "NVIDIA" and g.get("laptop") and hi > 0:
            notes.append("{}：笔记本 Optimus 独显（无 MUX 时内屏走核显），macOS 下优先用核显输出；独显直连/MUX 机型才可作主显示。".format(
                g.get("model") or g.get("name")))
    gen = cpu.get("generation") or 0
    if cpu.get("vendor") == "Intel" and gen >= 11:
        notes.append("Intel 11 代及以上：已自动注入 Comet Lake CPUID 伪装（Cpuid1Data）；12 代起另加 "
                     "ProvideCurrentCpuInfo 与 SSDT-PLUG-ALT；台式核显 UHD 730/770 无驱动，需独显"
                     "（AMD 免驱 / RTX 40/50 用 NullMoth）；Iris Xe 走 WhateverXe。")
    if cpu.get("vendor") == "AMD":
        notes.append("AMD Ryzen 平台：已自动写入 27 条 AMD_Vanilla 内核补丁（按 Darwin 版本分段）、"
                     "ProvideCurrentCpuInfo + DummyPowerManagement + SetupVirtualMap/RebuildAppleMemoryMap/"
                     "SyncRuntimePermissions、SSDT-EC-USBX，RestrictEvents revpatch/revcpuname 显示真实 CPU 名称。"
                     "B550/A520/X470/X570 等老 BIOS 若卡在内存映射可先升级 BIOS。")
        if board.get("laptop"):
            notes.append("AMD 笔记本：I2C 触控板自动选 VoodooI2C + VoodooI2CHID 并加 -vi2c-force-polling；"
                         "TSC 同步用 ForgedInvariant（不要用 Intel 版 CpuTscSync）；"
                         "RDNA3 核显 780M/760M/740M 仅 macOS 26 走 nullarc，Vega APU 走 NootedRed，"
                         "Rembrandt 680M/660M 走 Radeonized（需 BIOS iGPU-only + 放宽 SIP），"
                         "610M（164E）暂无成熟驱动（需独显直连/MUX）。")
    if any(str(g.get("arch", "")) == "Xe2" for g in (gpus or [])):
        notes.append("Intel Arc 独显（Battlemage B580/B570/Pro B60/B50）与 Core Ultra 核显：驱动不进 EFI，进系统用 IntelXe Manager 安装 "
                     "IntelXe.kext + SSDT-ARCOFF.aml；要求 BIOS 开 Above 4G Decoding 与 Resizable BAR、单台 DP 显示器，并放宽 SIP/AMFI"
                     "（engine 已自动设置 ResizeAppleGpuBars=10、ReconnectGraphicsOnConnect=false、amfi_get_out_of_my_way=0x1、"
                     "intelxe_surfvram=2、csr=03080000）。")
    return notes
