# -*- coding: utf-8 -*-
"""STAY 自研兼容性判定层。

设计背景（用户 2026-12-16 明确要求）：
  * 「兼容性判定应该是自研的」——不再把 STAY 引擎CompatibilityChecker 的原始措辞
    直接喂给界面。STAY 引擎对查不到原生支持表的设备一律打 "Unsupported"，
    但它不理解 OCLP 补丁、第三方 kext 驱动、DeviceProperties 仿冒这三条路径，
    导致大量设备（尤其声卡）被误报为「不受支持」。
  * 「OCLP 和仿冒不算不受支持的设备」——有可用路径就算支持。

本模块在 STAY 引擎写出的 Compatibility/OCLP Compatibility 字段之上做二次判定：
  1. 过滤：Windows 音频端点（扬声器/数字输出/Streaming/显示器音频等软件渲染端点）
     根本不是 PCI 硬件，不应进入设备列表——这是「声卡全不支持」的根因之一。
  2. 分类：给每个真实设备打 support_kind —— native / driver / oclp / spoof / unsupported。
  3. 界面据此显示徽标并决定是否计入「不受支持设备」。

优先级：spoof > oclp > driver > native > unsupported
"""


# 已知可仿冒的 PCI 设备（复用 spoof 引擎的规则）
_SPOOF_GPU_IDS = frozenset((
    "1912", "1916", "191E", "1926", "1927", "193B", "1932",  # Skylake 核显
    "1902", "1906", "190E", "1910", "1913", "1915", "1917",
    "699F", "6995", "67DF", "6BED",                            # AMD Lexa/Polaris
))
_SPOOF_NAME_HINTS = (
    "hd graphics 5", "hd 530", "iris 5", "p530",
    "rx 550", "rx550", "lexa", "radeon rx 560",
)

# 有第三方 kext 驱动路径的设备类别（AppleALC / itlwm / 等）
_DRIVER_HINTS = {
    "sound": ("realtek", "alc", "high definition audio", "conexant", "via", "idt"),
    "network": ("intel", "realtek", "broadcom", "atheros", "mediatek", "ax200", "ax210"),
    "bluetooth": ("intel", "broadcom", "realtek", "ax200", "ax210"),
}

# Windows 软件音频端点关键词：这些是渲染端点，不是 PCI 硬件
_AUDIO_ENDPOINT_HINTS = (
    "扬声器", "耳机", "麦克风", "digital output", "digital input",
    "streaming", "显示器音频", "display audio", "speaker", "headphone",
    "headset", "microphone", "line in", "stereo mix", "voicemeeter",
    "digital in", "数字输入", "数字输出", "录制", "播放",
)

# 真实音频硬件厂商 ID（保留这些，即使名称像端点也不误杀）
_REAL_AUDIO_VENDORS = frozenset((
    "10EC",  # Realtek
    "1002", "1022",  # AMD
    "8086",  # Intel
    "1102",  # Creative
    "13F6",  # C-Media
    "105E",  # Analog Devices
    "1B10",  # VIA
))

# 物理 NVMe SSD 常见 vendor（名字不含 NVMe 字样时按厂商放行，macOS 自带 IONVMeFamily）
# 注意：这里只放「macOS 自带 IONVMeFamily 即可驱动」的厂商，凡是真不支持的盘
# （Optane / 2200S 等）由 UNSUPPORTED_NVME_SSD_IDS 精确点名，不在此表放行。
# vendors 务必覆盖常见 OEM SSD：缺一个就会让「名字里没有 nvme」的盘被误判 unsupported。
_NVME_SSD_VENDORS = frozenset((
    "144D",  # Samsung (PM981/970 EVO…)
    "15B7",  # Western Digital / SanDisk
    "1C5C",  # SK Hynix
    "1E0F",  # Kioxia / Toshiba
    "1E4B",  # Phison (OEM NVMe)
    "1987",  # Phison
    "126F",  # Silicon Motion
    "1344",  # Micron / Crucial（2200S 之外的盘均原生支持，2200S 由黑名单精确点名）
    "9E1A",  # Micron (alternate OEM ID)
    "1179",  # Toshiba
    "1E2E",  # Phison
    "1CC1",  # Phison
    "1B4B",  # Marvell
    "2646",  # Kingston
    "0951",  # Kingston
    "C0A9",  # ADATA
    "10EC",  # Realtek (OEM NVMe bridge，少数机型)
))


def _vendor_pid(device_id):
    """从 '1002-AA01' / '1002:AA01' 取 (vendor, pid)，均大写。"""
    raw = str(device_id or "").replace(":", "-").strip().upper()
    if "-" not in raw:
        return "", ""
    v, p = raw.split("-", 1)
    return v[:4], p[:4]


def is_software_audio_endpoint(group, name, props):
    """判断是否为 Windows 软件音频端点（应从设备列表过滤）。

    关键守卫：有真实厂商 Device ID 的（10EC/8086/1002/...）一律是真声卡，
    哪怕名字里带「扬声器 / 耳机 / Speaker」等端点词也绝不能删——很多笔记本
    就把 Realtek 声卡命名成「扬声器 Realtek High Definition Audio」。
    旧版只看名字命中就删，把这些真声卡误杀，导致声卡在界面消失/误判。
    """
    if group not in ("Sound", "Audio"):
        return False
    device_id = str(props.get("Device ID") or "").strip()
    # 有真实声卡/音频厂商 ID → 保留（最高优先级，名字再像端点也不删）
    if device_id and _vendor_of(device_id) in _REAL_AUDIO_VENDORS:
        return False
    # 无 Device ID 的空条目一律不是可判定硬件
    if not device_id:
        return True
    # 其余（非真实音频厂商的 ID）名字命中端点词才删
    low = str(name or "").lower()
    if any(k.lower() in low for k in _AUDIO_ENDPOINT_HINTS):
        return True
    return False


def _vendor_of(device_id):
    return str(device_id or "").replace(":", "-").split("-")[0].upper()


def classify_device(group, name, props, compat, oclp, selected_macos=None):
    """自研判定单个设备的支持路径。

    返回 (supported: bool, support_kind: str, spoof: bool)。
      support_kind ∈ native / driver / oclp / spoof / unsupported
    """
    props = props or {}
    device_id = props.get("Device ID") or ""
    vendor, pid = _vendor_of(device_id), _vendor_pid(device_id)[1]
    low = (str(name or "") + " " + str(props.get("Name") or "")).lower()

    def has_range(seq):
        return bool(seq) and bool(seq[0])

    # 1) 仿冒路径（显卡）：即使原生不支持，也能通过 DeviceProperties 仿冒驱动
    if group == "GPU":
        if (pid in _SPOOF_GPU_IDS or
                any(k in low for k in _SPOOF_NAME_HINTS)):
            return True, "spoof", True
        # 通用仿冒表（复用自研 pci_ids.SPOOF_GPU_IDS）
        try:
            from STAY_efi import pci_ids
            if device_id.replace(":", "-") in getattr(pci_ids, "SPOOF_GPU_IDS", {}):
                return True, "spoof", True
        except Exception:
            pass

    # 2) OCLP 路径：有 OCLP 支持区间即算支持（用户明确要求）
    if oclp and oclp[0]:
        return True, "oclp", False

    # 3) 第三方驱动路径：声卡靠 AppleALC、网卡靠 itlwm/IntelOLED 等
    #    这些设备 STAY 引擎原生表常为 None，但装对应 kext 就能用
    if group in ("Sound", "Audio"):
        # 真实声卡硬件（有厂商 ID）一律有 AppleALC 路径
        if vendor in _REAL_AUDIO_VENDORS and device_id:
            return True, "driver", False
        if any(k in low for k in _DRIVER_HINTS["sound"]):
            return True, "driver", False
    if group == "Network" and any(k in low for k in _DRIVER_HINTS["network"]):
        return True, "driver", False
    if group == "Bluetooth" and any(k in low for k in _DRIVER_HINTS["bluetooth"]):
        return True, "driver", False
    if group in ("SD Controller", "Biometric"):
        # 这类设备多数靠第三方 kext 或无实质影响，不阻塞启动
        return True, "driver", False

    # 虚拟/软件设备（Windows 自带 + 第三方模拟器），不是要装进 macOS 的物理硬件，
    # 一律不算阻塞。MuMu 模拟器的 Virtual Display Adapter 就属于这类。
    if ("microsoft" in low or "kernel debug" in low or "存储空间" in low
            or any(k in low for k in ("virtual display", "mumu", "virtualbox", "vmware",
                                      "qemu", "hyper-v", "parallels", "virtual gpu"))):
        return True, "native", False

    # 芯片组原生 SATA/AHCI 控制器、NVMe 固态控制器：macOS 自带 AppleAHCI / IONVMeFamily
    # 驱动，STAY 引擎查不到 ID 就打 Unchecked，实为误报。
    if group == "Storage Controllers":
        if any(k in low for k in ("ahci", "sata", "nvme", "nvm express")):
            return True, "native", False
        if vendor == "8086" and pid in ("A102", "A103", "8C02", "8C03", "2922"):
            return True, "native", False
        # 名字不含 NVMe 字样的物理 NVMe SSD（三星 PM981 等）：macOS 自带 IONVMeFamily 驱动。
        if vendor in _NVME_SSD_VENDORS:
            return True, "native", False

    # 4) 原生支持路径
    if has_range(compat):
        return True, "native", False

    # 5) 兜底：CPU 通常总能跑（除非明确无 SSE4）；存储看是否 known unsupported
    if group == "CPU":
        return True, "native", False

    return False, "unsupported", False


def enrich_devices(devices, report=None, selected_macos=None):
    """给 collect_devices 的原始设备列表补上自研判定字段，并过滤软件端点。

    入参 devices 是 stay_engine.collect_devices 吐出的字典列表。
    返回清洗+判定后的新列表（顺序不变，CPU 始终在最前）。
    """
    out = []
    for dev in devices:
        group = dev.get("group") or ""
        name = dev.get("name") or ""
        props = {"Device ID": dev.get("device_id") or ""}

        # 过滤 Windows 软件音频端点（声卡全红的根因）
        if is_software_audio_endpoint(group, name, props):
            continue

        supported, kind, spoof = classify_device(
            group, name, props,
            dev.get("compat") or [], dev.get("oclp") or [],
            selected_macos)
        dev = dict(dev)
        dev["supported"] = supported
        dev["support_kind"] = kind
        dev["spoof"] = spoof
        # 关键：C# 的 Unsupported 属性会读 text 里是否含 "Unsupported"。
        # 自研判定已确认有支持路径时，必须把 STAY 引擎的原始措辞换成中性描述，
        # 否则界面仍会误判为红色（native 设备尤其容易漏）。
        if supported and ("unsupported" in str(dev.get("text") or "").lower()
                          or "unchecked" in str(dev.get("text") or "").lower()):
            dev["text"] = {
                "native": "macOS 原生支持",
                "driver": "第三方驱动支持",
                "oclp": "OCLP 补丁支持",
                "spoof": "设备仿冒支持",
            }.get(kind, "受支持")
        out.append(dev)
    return out
