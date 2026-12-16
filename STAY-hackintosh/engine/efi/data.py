"""独立 EFI 引擎自有数据表。

数据按 OpenCore Configuration.pdf、Dortania 指南、OpenCorePkg AcpiSamples
和各驱动项目官方 README 整理；不导入 OpCore-Simplify 的任何模块。
"""

# ── macOS / Darwin ───────────────────────────────────────────────────────────

MACOS_VERSIONS = (
    ("High Sierra", "10.13", 17),
    ("Mojave", "10.14", 18),
    ("Catalina", "10.15", 19),
    ("Big Sur", "11", 20),
    ("Monterey", "12", 21),
    ("Ventura", "13", 22),
    ("Sonoma", "14", 23),
    ("Sequoia", "15", 24),
    ("Tahoe", "26", 25),
)

MACOS_BY_DARWIN = {major: (name, version) for name, version, major in MACOS_VERSIONS}


def macos_name(darwin):
    try:
        major = int(str(darwin).split(".")[0])
    except Exception:
        return ""
    found = MACOS_BY_DARWIN.get(major)
    return "macOS {} {}".format(found[0], found[1]) if found else ""


def version_options(apple_ceiling=0):
    """列出可选择的 macOS 版本。

    OCLP 只针对「超出 Apple 官方原生支持上限」的版本：硬件太老却要装新系统，
    才需要打补丁。老版本系统本身就是原生支持的，永远不需要 OCLP。
    早期把 10.13/10.14/10.15 写死成"需 OCLP"是逻辑颠倒的遗留 bug。
    """
    result = []
    for name, version, major in MACOS_VERSIONS:
        result.append({
            "darwin": str(major),
            "name": "macOS {} {}".format(name, version),
            "requires_oclp": bool(apple_ceiling) and major > apple_ceiling,
        })
    return result


# ── kext 目录 ───────────────────────────────────────────────────────────────

_RELEASE = "github_release"
_URL = "url"


def _rel(owner, repo, *patterns):
    return {"type": _RELEASE, "owner": owner, "repo": repo, "patterns": list(patterns)}


def _url(url):
    return {"type": _URL, "url": url}


KEXT_CATALOG = [
    {"name": "Lilu", "desc": "通用内核补丁框架，多数驱动的前置依赖", "category": "Required", "bundle": "Lilu", "deps": (), "source": _rel("acidanthera", "Lilu", "Lilu-*-RELEASE.zip")},
    {"name": "VirtualSMC", "desc": "Apple SMC 仿真，供电/电池/风扇传感器基础", "category": "Required", "bundle": "VirtualSMC", "deps": ("Lilu",), "source": _rel("acidanthera", "VirtualSMC", "VirtualSMC-*-RELEASE.zip")},
    {"name": "RestrictEvents", "desc": "屏蔽不兼容 CPU 名称并修复 AMD 平台系统更新提示", "category": "Required", "bundle": "RestrictEvents", "deps": ("Lilu",), "source": _rel("acidanthera", "RestrictEvents", "RestrictEvents-*-RELEASE.zip")},
    {"name": "SMCBatteryManager", "desc": "笔记本电池信息", "category": "VirtualSMC Plugins", "bundle": "VirtualSMC", "deps": ("Lilu", "VirtualSMC"), "source": _rel("acidanthera", "VirtualSMC", "VirtualSMC-*-RELEASE.zip")},
    {"name": "SMCLightSensor", "desc": "环境光传感器", "category": "VirtualSMC Plugins", "bundle": "VirtualSMC", "deps": ("Lilu", "VirtualSMC"), "source": _rel("acidanthera", "VirtualSMC", "VirtualSMC-*-RELEASE.zip")},
    {"name": "SMCProcessor", "desc": "CPU 温度/频率读数", "category": "VirtualSMC Plugins", "bundle": "VirtualSMC", "deps": ("Lilu", "VirtualSMC"), "source": _rel("acidanthera", "VirtualSMC", "VirtualSMC-*-RELEASE.zip")},
    {"name": "SMCSuperIO", "desc": "风扇/超级 I/O 传感器", "category": "VirtualSMC Plugins", "bundle": "VirtualSMC", "deps": ("Lilu", "VirtualSMC"), "source": _rel("acidanthera", "VirtualSMC", "VirtualSMC-*-RELEASE.zip")},
    {"name": "AppleALC", "desc": "声卡驱动，覆盖 Realtek/IDT/Conexant 等常见 codec", "category": "Audio", "bundle": "AppleALC", "deps": ("Lilu",), "source": _rel("acidanthera", "AppleALC", "AppleALC-*-RELEASE.zip")},
    {"name": "WhateverGreen", "desc": "显卡驱动与帧缓冲补丁；新版已修复 AMD 冲突，不要为 macOS 26 删除", "category": "GPU", "bundle": "WhateverGreen", "deps": ("Lilu",), "source": _rel("acidanthera", "WhateverGreen", "WhateverGreen-*-RELEASE.zip")},
    {"name": "IntelMausi", "desc": "Intel 有线网卡", "category": "Network", "bundle": "IntelMausi", "deps": (), "source": _rel("acidanthera", "IntelMausi", "IntelMausi-*-RELEASE.zip")},
    {"name": "RealtekRTL8111", "desc": "Realtek RTL8111/8168 有线网卡", "category": "Network", "bundle": "RealtekRTL8111", "deps": (), "source": _url("https://github.com/Mieze/RTL8111_driver_for_OS_X/releases/download/2.4.2/RealtekRTL8111-V2.4.2.zip")},
    {"name": "RealtekRTL8100", "desc": "Realtek RTL8100/8101 老款百兆网卡", "category": "Network", "bundle": "RealtekRTL8100", "deps": (), "source": _url("https://github.com/lzhoang2801/lzhoang2801.github.io/raw/main/public/extra-files/RealtekRTL8100-v2.0.1.zip")},
    {"name": "AppleIGB", "desc": "Intel I210/I211/I225/I350 服务器网卡", "category": "Network", "bundle": "AppleIGB", "deps": (), "source": _url("https://github.com/lzhoang2801/lzhoang2801.github.io/raw/main/public/extra-files/AppleIGB-v5.11.4.zip")},
    {"name": "AirportBrcmFixup", "desc": "Broadcom Wi-Fi 注入与 5GHz 解锁", "category": "Network", "bundle": "AirportBrcmFixup", "deps": ("Lilu",), "source": _rel("acidanthera", "AirportBrcmFixup", "AirportBrcmFixup-*-RELEASE.zip")},
    {"name": "BlueToolFixup", "desc": "Broadcom 蓝牙固件加载修复", "category": "Network", "bundle": "BrcmPatchRAM", "deps": ("Lilu",), "source": _rel("acidanthera", "BrcmPatchRAM", "BrcmPatchRAM-*-RELEASE.zip")},
    {"name": "AMFIPass", "desc": "AMFI 宽松加载辅助 kext，特殊显卡驱动场景需要", "category": "Required", "bundle": "AMFIPass", "deps": (), "source": _url("https://github.com/dortania/OpenCore-Legacy-Patcher/raw/main/payloads/Kexts/Acidanthera/AMFIPass-v1.4.1-RELEASE.zip")},
    {"name": "XHCI-unsupported", "desc": "部分 Intel/AMD 芯片组 USB 控制器注入", "category": "USB", "bundle": "XHCI-unsupported", "deps": (), "source": _url("https://github.com/daliansky/OS-X-USB-Inject-All/releases/download/v0.8.0/XHCI-unsupported.kext.zip")},
    {"name": "CtlnaAHCIPort", "desc": "SATA 端口注入，部分台式机需要", "category": "Storage", "bundle": "CtlnaAHCIPort", "deps": (), "source": _url("https://raw.githubusercontent.com/lzhoang2801/lzhoang2801.github.io/refs/heads/main/public/extra-files/CtlnaAHCIPort-v3.4.1.zip")},
    {"name": "SATA-unsupported", "desc": "老平台 SATA 控制器注入", "category": "Storage", "bundle": "SATA-unsupported", "deps": (), "source": _url("https://raw.githubusercontent.com/lzhoang2801/lzhoang2801.github.io/refs/heads/main/public/extra-files/SATA-unsupported-v0.9.2.zip")},
    {"name": "VoodooTSCSync", "desc": "多 CPU 插座 TSC 同步", "category": " CPU", "bundle": "VoodooTSCSync", "deps": (), "source": _url("https://github.com/lzhoang2801/lzhoang2801.github.io/raw/main/public/extra-files/VoodooTSCSync-v1.1.zip")},
]

KEXT_BY_NAME = {item["name"]: item for item in KEXT_CATALOG}


# ── ACPI 补丁目录 ───────────────────────────────────────────────────────────
# 官方原则：补丁库要全，但按硬件选择；过度补丁是启动失败的主要原因。
# kind = ssdt（使用 OpenCorePkg 官方 AML）、patch（二进制补丁）、manual（需定制 DSDT）。

ACPI_CATALOG = [
    {"name": "FakeEC", "kind": "ssdt", "asset": "SSDT-EC.aml", "desc": "仿造嵌入式控制器，修复 macOS 找不到 EC 的启动问题", "rule": "always"},
    {"name": "USBX", "kind": "ssdt", "asset": "SSDT-EC-USBX.aml", "desc": "为 USB 电源管理补充属性，修复睡眠唤醒和供电异常", "rule": "always"},
    {"name": "PLUG", "kind": "ssdt", "asset": "SSDT-PLUG.aml", "desc": "为 Intel CPU 提供 CPU 电源管理插件入口", "rule": "intel"},
    {"name": "PLUG-ALT", "kind": "ssdt", "asset": "SSDT-PLUG-ALT.aml", "desc": "PLUG 的替代实现，用于特殊拓扑", "rule": "manual"},
    {"name": "PNLF", "kind": "ssdt", "asset": "SSDT-PNLF.aml", "desc": "笔记本内屏亮度控制", "rule": "laptop_intel"},
    {"name": "SBUS-MCHC", "kind": "ssdt", "asset": "SSDT-SBUS-MCHC.aml", "desc": "补齐 Intel SMBus 控制器，便于 AppleSMBus 驱动", "rule": "intel"},
    {"name": "IMEI", "kind": "ssdt", "asset": "SSDT-IMEI.aml", "desc": "补齐 Intel Management Engine 设备，避免设备树缺项", "rule": "intel"},
    {"name": "PMC", "kind": "ssdt", "asset": "SSDT-PMC.aml", "desc": "300 系芯片组补充 PMC 设备以修复原生 NVRAM", "rule": "intel_300"},
    {"name": "RTCAWAC", "kind": "ssdt", "asset": "SSDT-AWAC-DISABLE.aml", "desc": "禁用 AWAC 时钟改用 RTC，修复现代 Intel 平台启动", "rule": "modern_intel"},
    {"name": "RTC0", "kind": "ssdt", "asset": "SSDT-RTC0.aml", "desc": "补充 RTC0 设备，用于老平台时钟兼容", "rule": "manual"},
    {"name": "RTC0-RANGE", "kind": "ssdt", "asset": "SSDT-RTC0-RANGE.aml", "desc": "为 RTC0 声明内存范围", "rule": "manual"},
    {"name": "UNC", "kind": "ssdt", "asset": "SSDT-UNC.aml", "desc": "多核 CPU 的 UNC 设备注入（部分平台必需）", "rule": "many_cores"},
    {"name": "ALS0", "kind": "ssdt", "asset": "SSDT-ALS0.aml", "desc": "补充环境光传感器", "rule": "manual"},
    {"name": "BRG0", "kind": "ssdt", "asset": "SSDT-BRG0.aml", "desc": "补充缺失 PCI 桥接设备，Surface 设备常见", "rule": "surface"},
    {"name": "EHCx-DISABLE", "kind": "ssdt", "asset": "SSDT-EHCx-DISABLE.aml", "desc": "禁用旧 EHCI USB 控制器以避免冲突", "rule": "manual"},
    {"name": "HV-PLUG", "kind": "ssdt", "asset": "SSDT-HV-PLUG.aml", "desc": "虚拟机 CPU 电源管理插件", "rule": "manual"},
    {"name": "HV-VMBUS", "kind": "ssdt", "asset": "SSDT-HV-VMBUS.aml", "desc": "Hyper-V VMBus 设备注入", "rule": "manual"},
    {"name": "HV-DEV", "kind": "ssdt", "asset": "SSDT-HV-DEV.aml", "desc": "Hyper-V 设备树补充", "rule": "manual"},
    {"name": "XOSI", "kind": "patch", "find": "5F4F5349", "replace": "584F5349", "desc": "把 _OSI 改为 XOSI，配合定制 OSID 处理系统识别", "rule": "manual"},
    {"name": "DMAR", "kind": "patch", "find": "444D4152", "replace": "444D4141", "desc": "DMAR 重命名，用于绕开部分 Thunderbolt/VT-d 兼容问题", "rule": "manual"},
    {"name": "GPI0", "kind": "patch", "find": "47504930", "replace": "4750494E", "desc": "GPI0 重命名，定制触控板/I2C 方案时使用", "rule": "manual"},
    {"name": "MCHC", "kind": "patch", "find": "4D434843", "replace": "58434843", "desc": "MCHC 重命名，配合定制 SMBus 补丁", "rule": "manual"},
    {"name": "APIC", "kind": "manual", "desc": "APIC 处理器/中断表修补，必须按真实 DSDT 定制", "rule": "manual"},
    {"name": "BATP", "kind": "manual", "desc": "电池状态补丁，必须按真实 EC/Battery 方法定制", "rule": "manual"},
    {"name": "BUS0", "kind": "manual", "desc": "EC 总线方法补丁，必须按真实 DSDT 定制", "rule": "manual"},
    {"name": "RCSP", "kind": "manual", "desc": "RC 设备电源资源补丁，必须按真实 DSDT 定制", "rule": "manual"},
    {"name": "CMOS", "kind": "manual", "desc": "CMOS 内存补丁，老平台 RTC 冲突时使用", "rule": "manual"},
    {"name": "FixHPET", "kind": "manual", "desc": "HPET 兼容修补，需按表签名和长度定制", "rule": "manual"},
    {"name": "PM Legacy", "kind": "manual", "desc": "旧平台电源管理补丁，需定制", "rule": "manual"},
    {"name": "RMNE", "kind": "manual", "desc": "内存方法重命名补丁，需定制", "rule": "manual"},
    {"name": "PRW", "kind": "manual", "desc": "PRW 唤醒资源补丁，需定制", "rule": "manual"},
    {"name": "Surface Patch", "kind": "ssdt", "asset": "SSDT-BRG0.aml", "desc": "Surface 专用桥接设备补全", "rule": "surface"},
    {"name": "USB Reset", "kind": "manual", "desc": "USB 控制器复位补丁，需定制", "rule": "manual"},
    {"name": "WMIS", "kind": "manual", "desc": "WMI 方法重命名/修补，需定制", "rule": "manual"},
]

ACPI_BY_NAME = {item["name"]: item for item in ACPI_CATALOG}


# ── SMBIOS 规则 ─────────────────────────────────────────────────────────────

INTEL_SMBIOS = (
    (13, "MacPro7,1", "MacPro7,1", "MacPro7,1"),
    (12, "MacBookPro18,3", "iMac20,1", "MacPro7,1"),
    (11, "MacBookPro18,3", "iMac20,1", "MacPro7,1"),
    (10, "MacBookPro16,1", "iMac20,1", "MacPro7,1"),
    (9, "MacBookPro15,1", "iMac19,1", "MacPro7,1"),
    (8, "MacBookPro15,1", "iMac19,1", "MacPro7,1"),
    (7, "MacBookPro14,3", "iMac18,3", "MacPro7,1"),
    (6, "MacBookPro14,3", "iMac17,1", "MacPro7,1"),
)


def choose_smbios(cpu_vendor, generation, laptop, darwin_major=0):
    # macOS 26 Tahoe 官方只接受 2019-2020 的少数机型。要让老平台也能装 26，
    # SMBIOS 必须用 Tahoe 认可的型号（MacPro7,1 / iMac20,x / MacBookPro16,x），
    # 否则会在"关于本机/系统更新"被拒绝。darwin_major>=25 时强制用这一组。
    if darwin_major >= 25:
        if laptop:
            return "MacBookPro16,1"
        return "MacPro7,1" if generation < 8 else "iMac20,1"
    if cpu_vendor == "AMD":
        return "MacBookPro16,3" if laptop else "MacPro7,1"
    for gen, laptop_model, desktop_model, workstation in INTEL_SMBIOS:
        if generation >= gen:
            if laptop:
                return laptop_model
            return workstation if generation >= 13 else desktop_model
    return "MacBookPro14,3" if laptop else "iMac17,1"


# ── 系统内驱动（不能注入 EFI，只能下载到 macOS 安装） ──────────────────────

GPU_DRIVERS = [
    {"key": "garnet", "group": "rdna4", "priority": 2, "preferred_ids": {'7590': 1, '7550': 3}, "title": "Garnet · AMD RDNA 4", "project": "https://github.com/InSnh-Gd/Garnet", "macos": "macOS 26 Tahoe", "ids": ("7590", "7550"), "names": ("RX 9060 XT", "RX 9070", "Navi 44", "Navi 48"), "package": {"name": "Garnet-0.2.0-RDNA4-macOS26.zip", "url": "https://github.com/InSnh-Gd/Garnet/releases/download/v0.2.0/Garnet-0.2.0-RDNA4-macOS26.zip", "sha256": "494fc1b5b14290a7d63fb998a267325b4f50ea562190776e825a8bc93e4937a1"}, "note": "仅 macOS 26；RX 9060 XT 已真机验证，RX 9070 实验性。"},
    {"key": "nullarc", "group": "rdna3apu", "priority": 1, "preferred_ids": {}, "title": "nullarc · AMD RDNA 3 APU", "project": "https://github.com/luuumi-dev/nullarc", "macos": "macOS 26 Tahoe", "ids": ("15BF", "15C8", "15C9", "1900"), "names": ("780M", "760M", "740M", "Phoenix", "Hawk Point"), "package": {"name": "nullarc-0.4.0-alpha.zip", "url": "https://github.com/luuumi-dev/nullarc/releases/download/v0.4.0-alpha/nullarc-0.4.0-alpha.zip", "sha256": ""}, "packages": [{"name": "PhxBringup.kext-0.4.0-alpha.zip", "url": "https://github.com/luuumi-dev/nullarc/releases/download/v0.4.0-alpha/PhxBringup.kext-0.4.0-alpha.zip", "sha256": ""}], "note": "内屏已支持（Metal 3、120Hz 合成、亮度可调）；外接显示器(HDMI/USB-C)与硬件视频编解码尚未支持。仅 Firebat U6C 等少数机型实测，需配套 boot-args，务必备份 EFI。"},
    {"key": "xegfx", "group": "intelxe", "priority": 2, "preferred_ids": {'7D67': 1, '7D51': 1, '7DD1': 1, '56A0': 1}, "title": "XeGfx · Intel Core Ultra / Arc", "project": "https://github.com/watchthelight-labs/WTLIntelGfx", "macos": "macOS 15 / 26", "ids": ("7D67", "7D51", "7DD1", "7D41", "7D55", "7DD5", "7D45", "7D40", "56A0", "56A1", "5690"), "names": ("Meteor Lake", "Arrow Lake", "Alchemist", "Arc"), "package": {"name": "XeGfx-0.0.48.zip", "url": "https://github.com/watchthelight-labs/WTLIntelGfx/releases/download/v0.0.48/XeGfx-0.0.48.zip", "sha256": "55735d7ea6347ea371892dcdb338182d9d4dae32a5f0d0c0a072d02a39294d95"}, "packages": [{"name": "XeGfxIntelFB-0.10.zip", "url": "https://github.com/watchthelight-labs/WTLIntelGfx/releases/download/xeintelfb-0.10/XeGfxIntelFB-0.10.zip", "sha256": "9b722d8a6b5159caebb269e8d753cb11b4b0c02d48d18634b9375bb1f875b2ea"}], "note": "测试驱动；主 kext 不进 EFI，按项目说明装进系统。"},
    {"key": "lisuan", "group": "lisuan", "priority": 1, "preferred_ids": {}, "title": "Lisuan · 砺算 LX 7G100", "project": "https://github.com/vfishv/LisuanMacOSx86Driver", "macos": "macOS 15 Sequoia", "ids": ("5006",), "names": ("LX 7G100", "7G100", "砺算"), "package": {"name": "Lisuan7G100-macOS15-x86_64-v1.3.19.tar.gz", "url": "https://github.com/vfishv/LisuanMacOSx86Driver/releases/download/v1.3.19/Lisuan7G100-macOS15-x86_64-v1.3.19.tar.gz", "sha256": "1d2c9d6e4829ff436729d17beb0ab0957388c7502dd942e9f1e1f24a9d189251"}, "note": "仅 macOS 15；非商业许可。"},
    {"key": "amdradeon4", "group": "rdna4", "priority": 2, "preferred_ids": {'7550': 2, '7590': 2, '7551': 1}, "title": "AMDRadeonRDNA4 · 原生 Metal", "project": "https://github.com/RX4Darwin/AMDRadeonRDNA4.kext", "macos": "macOS 26 Tahoe", "ids": ("7550", "7590", "7551"), "names": ("RX 9070", "RX 9060", "R9700", "Navi 48", "Navi 44"), "package": {"name": "AMDRadeonRDNA4-0.5.5-RELEASE.zip", "url": "https://github.com/RX4Darwin/AMDRadeonRDNA4.kext/releases/download/v0.5.5/AMDRadeonRDNA4-0.5.5-RELEASE.zip", "sha256": "7e58c5cda03804e8b092b9afa4962bd9e7cc1a6631353a074b54f22e12b62c76"}, "note": "原生 Metal；按包内说明装进系统 Auxiliary KC。"},
    {"key": "intelxe", "group": "intelxe", "priority": 2, "preferred_ids": {}, "title": "IntelXe · Arc Battlemage", "project": "https://github.com/yusufklncc/intel-gpu-macos-driver", "macos": "macOS 15 / 26", "ids": (), "names": ("Battlemage", "Arc B580", "Arc B570", "Xe2"), "package": {"name": "intel-gpu-macos-driver-0.1.8-tahoe.zip", "url": "https://github.com/yusufklncc/intel-gpu-macos-driver/releases/download/v0.1.8/intel-gpu-macos-driver-0.1.8-tahoe.zip", "sha256": ""}, "note": "实验性驱动，仅在对应机型实测。"},
    {"key": "whateverxe", "group": "intelxe", "priority": 1, "preferred_ids": {}, "title": "WhateverXe · Intel Iris Xe", "project": "https://github.com/b00t0x/WhateverXe", "macos": "macOS 11 - 26", "ids": (), "names": ("Iris Xe", "Tiger Lake", "Alder Lake", "Raptor Lake"), "package": {"name": "WhateverXe-0.9.0-RELEASE.zip", "url": "https://github.com/b00t0x/WhateverXe/releases/download/0.9.0/WhateverXe-0.9.0-RELEASE.zip", "sha256": "cd360df8065b0a4a2ee360885f3b4eff20736e8a9a4dccc229e9bafc14c33e28"}, "note": "Tiger/Alder/Raptor Lake 实测；Meteor Lake 不支持，要走 XeGfx。"},
    {"key": "nullmoth", "group": "nvidia", "priority": 1, "preferred_ids": {}, "title": "NullMoth · NVIDIA Turing+", "project": "https://github.com/nullmoth/nvidia-macos-driver", "macos": "macOS 15 / 26", "ids": (), "names": ("GeForce RTX", "Quadro RTX", "Turing", "Ampere", "Ada Lovelace", "Blackwell"), "package": {"name": "nullmoth-nvidia-3.4.1.tar.gz", "url": "https://github.com/nullmoth/nvidia-macos-driver/releases/download/v3.4.1/nullmoth-nvidia-3.4.1.tar.gz", "sha256": ""}, "note": "Turing 及更新 NVIDIA 卡可用；进系统后解压运行安装脚本。"},
    {"key": "rdna4-ekrem", "group": "rdna4", "priority": 1, "preferred_ids": {'7550': 1, '7590': 2, '7551': 1}, "title": "RDNA4 驱动 · RX 9070/9060 (一键安装)", "project": "https://github.com/ekremx25/9070XT-9060XT-Hackintosh-macOS", "macos": "macOS 26 Tahoe", "ids": ("7550", "7590", "7551"), "names": ("RX 9070 XT", "RX 9070", "RX 9060 XT", "Navi 48"), "package": {"name": "RDNA4-macOS-0.10.1.dmg", "url": "https://github.com/ekremx25/9070XT-9060XT-Hackintosh-macOS/releases/download/v0.10.1/RDNA4-macOS-0.10.1.dmg", "sha256": ""}, "note": "2026 新驱动：内核+显示+Metal+硬解，一键安装器会自动备份并支持开机菜单回滚 config。安装前务必把 EFI 备份到 U 盘。RX 9070 XT 实测，RX 9060 XT 实验性。"},
]

WIFI_DRIVERS = [
    {"key": "simplebcm", "title": "SimpleBCM · Broadcom Wi-Fi", "project": "https://github.com/laobamac/SimpleBCM", "macos": "Sonoma / Sequoia / Tahoe / GoldenGate", "vendors": ("broadcom",), "names": ("bcm43", "broadcom", "802.11", "airport"), "package": {"name": "SimpleBCM-v1.2.1-RELEASE.zip", "url": "https://github.com/laobamac/SimpleBCM/releases/download/v1.2.1/SimpleBCM-v1.2.1-RELEASE.zip", "sha256": "3fbe9243616734291c22a6b2d19fe4f8d91f759c81d83839e984fad3b0fbf245"}, "note": "一个 kext 覆盖多代 Broadcom Wi-Fi；按包内 fragment 合并，勿与旧驱动叠加。"},
    {"key": "forbiddenitlwm", "title": "ForbiddenItlwm · Intel Wi-Fi + 隔空投送", "project": "https://github.com/retropineaple/ForbiddenItlwm", "macos": "Tahoe 26.7 / Sequoia 15.8 / Sonoma 14.8", "vendors": ("intel",), "names": ("ax200", "ax201", "ax210", "ax211", "9560", "9260", "ac 8"), "packages": [
        {"name": "ForbiddenItlwm-0.6.0-beta.4-Tahoe.zip", "url": "https://github.com/retropineaple/ForbiddenItlwm/releases/download/v0.6.0-beta.4/ForbiddenItlwm-0.6.0-beta.4-Tahoe.zip", "sha256": "241f234189043b0d1a7394a097598f5b7361acc4e03cdf2fe65a857294e6a6aa"},
        {"name": "ForbiddenItlwm-0.6.0-beta.4-Sequoia.zip", "url": "https://github.com/retropineaple/ForbiddenItlwm/releases/download/v0.6.0-beta.4/ForbiddenItlwm-0.6.0-beta.4-Sequoia.zip", "sha256": "1f72688046e894ac6528b21e0540f060f02eb87f72694fc3e6bdbd7024f95d56"},
    ], "note": "实验性 beta 驱动，务必备份 EFI；不要与 AirportItlwm 同时加载。"},
    {"key": "airportrtw89", "title": "AirPort_RTW89 · Realtek Wi-Fi + 隔空投送", "project": "https://github.com/FranciumOS-org/AirPort_RTW89", "macos": "Tahoe / Sequoia", "vendors": ("realtek",), "names": ("rtw89", "realtek wi-fi"), "package": {"name": "AirPort_RTW89-0.8.0.zip", "url": "https://github.com/FranciumOS-org/AirPort_RTW89/releases/download/v0.8.0-BETA/AirPort_RTW89-0.8.0.zip", "sha256": ""}, "note": "从 Linux rtw89 移植的原生 Wi-Fi 驱动。"},
    {"key": "rtluirlink", "title": "RTLAirLink · Realtek Wi-Fi（Tahoe）", "project": "https://github.com/xnpty/RTLAirLink", "macos": "Tahoe 26", "vendors": ("realtek",), "names": ("rtw89", "realtek wi-fi"), "package": {"name": "RTLAirLink-v1.1.0-x86_64.zip", "url": "https://github.com/xnpty/RTLAirLink/releases/download/v1.1.0/RTLAirLink-v1.1.0-x86_64.zip", "sha256": ""}, "note": "Tahoe 26 上依赖栈较完整。"},
    {"key": "wtlwireless", "title": "WTLWireless · MediaTek Wi-Fi 7", "project": "https://github.com/watchthelight-labs/WTLWireless", "macos": "Tahoe / Sequoia", "vendors": ("mediatek",), "names": ("mt7925", "wi-fi 7"), "package": {"name": "WTLWireless-0.15.5-RELEASE.zip", "url": "https://github.com/watchthelight-labs/WTLWireless/releases/download/0.15.5/WTLWireless-0.15.5-RELEASE.zip", "sha256": ""}, "note": "目前少数支持 MT7925 Wi-Fi 7 的 macOS 驱动。"},
    {"key": "eric-be200", "title": "Eric AirportItlwm · Intel BE200 Wi-Fi 7", "project": "https://github.com/Ersiter/Eric-AirportItlwm", "macos": "macOS 26 Tahoe / 15 Sequoia", "vendors": ("intel",), "names": ("be200", "be201", "ax200", "ax201", "ax210", "ax211", "9260", "9560"), "packages": [
        {"name": "AirportItlwm-BE200-macOS26-Tahoe-20261109-Fix31-Release.zip", "url": "https://github.com/Ersiter/Eric-AirportItlwm/releases/download/FIX31-20261109/AirportItlwm-BE200-macOS26-Tahoe-20261109-Fix31-Release.zip", "sha256": ""},
        {"name": "AirportItlwm-BE200-macOS15-Sequoia-20261109-Fix31-Release.zip", "url": "https://github.com/Ersiter/Eric-AirportItlwm/releases/download/FIX31-20261109/AirportItlwm-BE200-macOS15-Sequoia-20261109-Fix31-Release.zip", "sha256": ""},
    ], "note": "2026 新驱动：首个支持 Intel BE200/BE201 Wi-Fi 7 且带 WPA3 SAE/H2E 的 macOS 驱动，也覆盖 AX200/210 等。按系统选一个包，不要与其它 Wi-Fi 驱动同时加载。"},
]
