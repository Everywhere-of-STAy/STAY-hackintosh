"""独立 EFI 引擎自有数据表。

数据按 OpenCore Configuration.pdf、Dortania 指南、OpenCorePkg AcpiSamples
和各驱动项目官方 README 整理；不导入 STAY EFI 引擎的任何模块。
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
    {"name": "SimpleHDA", "desc": "Tahoe（Darwin 25）恢复 AppleHDA，配合 AppleALC 无需 rooted 补丁", "category": "Audio", "bundle": "SimpleHDA", "deps": ("Lilu", "AppleALC"), "min_kernel": "25.0.0", "max_kernel": "25.99.99", "source": _rel("laobamac", "SimpleHDA", "SimpleHDA-Tahoe-*-RELEASE.zip")},
    {"name": "WhateverGreen", "desc": "显卡驱动与帧缓冲补丁；新版已修复 AMD 冲突，不要为 macOS 26 删除", "category": "GPU", "bundle": "WhateverGreen", "deps": ("Lilu",), "source": _rel("acidanthera", "WhateverGreen", "WhateverGreen-*-RELEASE.zip")},
    {"name": "IntelMausi", "desc": "Intel 有线网卡", "category": "Network", "bundle": "IntelMausi", "deps": (), "source": _rel("acidanthera", "IntelMausi", "IntelMausi-*-RELEASE.zip")},
    {"name": "RealtekRTL8111", "desc": "Realtek RTL8111/8168 有线网卡", "category": "Network", "bundle": "RealtekRTL8111", "deps": (), "source": _url("https://github.com/Mieze/RTL8111_driver_for_OS_X/releases/download/2.4.2/RealtekRTL8111-V2.4.2.zip")},
    {"name": "RealtekRTL8100", "desc": "Realtek RTL8100/8101 老款百兆网卡", "category": "Network", "bundle": "RealtekRTL8100", "deps": (), "source": _url("https://github.com/lzhoang2801/lzhoang2801.github.io/raw/main/public/extra-files/RealtekRTL8100-v2.0.1.zip")},
    {"name": "AppleIGB", "desc": "Intel I210/I211/I225/I350 服务器网卡", "category": "Network", "bundle": "AppleIGB", "deps": (), "source": _url("https://github.com/lzhoang2801/lzhoang2801.github.io/raw/main/public/extra-files/AppleIGB-v5.11.4.zip")},
    {"name": "AirportBrcmFixup", "desc": "Broadcom Wi-Fi 注入与 5GHz 解锁", "category": "Network", "bundle": "AirportBrcmFixup", "deps": ("Lilu",), "source": _rel("acidanthera", "AirportBrcmFixup", "AirportBrcmFixup-*-RELEASE.zip")},
    {"name": "BlueToolFixup", "desc": "Broadcom 蓝牙固件加载修复", "category": "Network", "bundle": "BrcmPatchRAM", "deps": ("Lilu",), "min_kernel": "21.0.0", "source": _rel("acidanthera", "BrcmPatchRAM", "BrcmPatchRAM-*-RELEASE.zip")},
    {"name": "AMFIPass", "desc": "AMFI 宽松加载辅助 kext，特殊显卡驱动场景需要", "category": "Required", "bundle": "AMFIPass", "deps": (), "min_kernel": "20.0.0", "source": _url("https://github.com/dortania/OpenCore-Legacy-Patcher/raw/main/payloads/Kexts/Acidanthera/AMFIPass-v1.4.1-RELEASE.zip")},
    {"name": "XHCI-unsupported", "desc": "部分 Intel/AMD 芯片组 USB 控制器注入", "category": "USB", "bundle": "XHCI-unsupported", "deps": (), "source": _url("https://github.com/daliansky/OS-X-USB-Inject-All/releases/download/v0.8.0/XHCI-unsupported.kext.zip")},
    {"name": "CtlnaAHCIPort", "desc": "SATA 端口注入，部分台式机需要", "category": "Storage", "bundle": "CtlnaAHCIPort", "deps": (), "min_kernel": "20.0.0", "source": _url("https://raw.githubusercontent.com/lzhoang2801/lzhoang2801.github.io/refs/heads/main/public/extra-files/CtlnaAHCIPort-v3.4.1.zip")},
    {"name": "SATA-unsupported", "desc": "老平台 SATA 控制器注入", "category": "Storage", "bundle": "SATA-unsupported", "deps": (), "source": _url("https://raw.githubusercontent.com/lzhoang2801/lzhoang2801.github.io/refs/heads/main/public/extra-files/SATA-unsupported-v0.9.2.zip")},
    {"name": "VoodooTSCSync", "desc": "多 CPU 插座 TSC 同步", "category": " CPU", "bundle": "VoodooTSCSync", "deps": (), "source": _url("https://github.com/lzhoang2801/lzhoang2801.github.io/raw/main/public/extra-files/VoodooTSCSync-v1.1.zip")},
    {"name": "SMCDellSensors", "desc": "戴尔笔记本风扇/温度传感器", "category": "VirtualSMC Plugins", "bundle": "VirtualSMC", "deps": ("Lilu", "VirtualSMC"), "source": _rel("acidanthera", "VirtualSMC", "VirtualSMC-*-RELEASE.zip")},
    {"name": "CryptexFixup", "desc": "无 AVX2 的老 CPU 在现代 macOS 上补 Cryptex 兼容", "category": "Extras", "bundle": "CryptexFixup", "deps": ("Lilu",), "min_kernel": "22.0.0", "source": _rel("acidanthera", "CryptexFixup", "CryptexFixup-*-RELEASE.zip")},
    {"name": "AppleMCEReporterDisabler", "desc": "禁用 AppleMCEReporter，避免部分新平台/AMD 报错", "category": "Extras", "bundle": "AppleMCEReporterDisabler", "deps": (), "source": _rel("acidanthera", "AppleMCEReporterDisabler", "AppleMCEReporterDisabler-*-RELEASE.zip")},
    {"name": "NVMeFix", "desc": "NVMe 电源管理/节能修复", "category": "Storage", "bundle": "NVMeFix", "deps": ("Lilu",), "min_kernel": "18.0.0", "source": _rel("acidanthera", "NVMeFix", "NVMeFix-*-RELEASE.zip")},
    # ── 2.8 新机型 / 笔记本 / 网络蓝牙 扩充（下载源均经 GitHub latest 实测）──
    {"name": "ECEnabler", "desc": "读取大于 8 位的 EC 电池字段（笔记本电池电量显示）", "category": "Laptop", "bundle": "ECEnabler", "deps": (), "source": _rel("1Revenger1", "ECEnabler", "ECEnabler-*-RELEASE.zip")},
    {"name": "BrightnessKeys", "desc": "笔记本 F1-F12 亮度快捷键", "category": "Laptop", "bundle": "BrightnessKeys", "deps": (), "source": _rel("acidanthera", "BrightnessKeys", "BrightnessKeys-*-RELEASE.zip")},
    {"name": "HibernationFixup", "desc": "修复睡眠/休眠唤醒与休眠镜像问题（笔记本常用）", "category": "Laptop", "bundle": "HibernationFixup", "deps": ("Lilu",), "source": _rel("acidanthera", "HibernationFixup", "HibernationFixup-*-RELEASE.zip")},
    {"name": "RTCMemoryFixup", "desc": "规避 CMOS/RTC 内存冲突导致的卡启动/时间异常", "category": "Laptop", "bundle": "RTCMemoryFixup", "deps": (), "source": _rel("acidanthera", "RTCMemoryFixup", "RTCMemoryFixup-*-RELEASE.zip")},
    {"name": "CpuTscSync", "desc": "同步多核 TSC，修复笔记本/新平台 TSC 不同步", "category": "CPU", "bundle": "CpuTscSync", "deps": ("Lilu",), "source": _rel("acidanthera", "CpuTscSync", "CpuTscSync-*-RELEASE.zip")},
    {"name": "VoodooPS2Controller", "desc": "PS/2 键盘、触控板、小红点驱动（笔记本内置输入）", "category": "Laptop", "bundle": "VoodooPS2Controller", "deps": (), "source": _rel("acidanthera", "VoodooPS2", "VoodooPS2Controller-*-RELEASE.zip")},
    {"name": "VoodooSMBus", "desc": "SMBus 触控板（Synaptics RMI4）", "category": "Laptop", "bundle": "VoodooSMBus", "deps": (), "source": _rel("VoodooSMBus", "VoodooSMBus", "VoodooSMBus-v*.zip")},
    {"name": "IntelBluetoothFirmware", "desc": "Intel 无线网卡自带蓝牙固件上传", "category": "Network", "bundle": "IntelBluetoothFirmware", "deps": (), "source": _rel("OpenIntelWireless", "IntelBluetoothFirmware", "IntelBluetooth-*.zip")},
    {"name": "IntelBTPatcher", "desc": "Intel 蓝牙补丁（macOS 12+ 配合 BlueToolFixup）", "category": "Network", "bundle": "IntelBluetoothFirmware", "deps": ("Lilu",), "min_kernel": "21.0.0", "source": _rel("OpenIntelWireless", "IntelBluetoothFirmware", "IntelBluetooth-*.zip")},
    {"name": "IntelBluetoothInjector", "desc": "Intel 蓝牙注入（macOS 11 及更老）", "category": "Network", "bundle": "IntelBluetoothFirmware", "deps": (), "max_kernel": "20.99.99", "source": _rel("OpenIntelWireless", "IntelBluetoothFirmware", "IntelBluetooth-*.zip")},
    {"name": "BrcmFirmwareData", "desc": "Broadcom 蓝牙固件数据（补丁 RAM 系列依赖）", "category": "Network", "bundle": "BrcmPatchRAM", "deps": (), "source": _rel("acidanthera", "BrcmPatchRAM", "BrcmPatchRAM-*-RELEASE.zip")},
    {"name": "BrcmPatchRAM3", "desc": "Broadcom 蓝牙固件上传（macOS 10.15+）", "category": "Network", "bundle": "BrcmPatchRAM", "deps": ("BrcmFirmwareData",), "min_kernel": "19.0.0", "max_kernel": "20.99.99", "source": _rel("acidanthera", "BrcmPatchRAM", "BrcmPatchRAM-*-RELEASE.zip")},
    {"name": "BrcmBluetoothInjector", "desc": "Broadcom 蓝牙注入（macOS 11 及更老）", "category": "Network", "bundle": "BrcmPatchRAM", "deps": (), "max_kernel": "20.99.99", "source": _rel("acidanthera", "BrcmPatchRAM", "BrcmPatchRAM-*-RELEASE.zip")},
    {"name": "LucyRTL8125Ethernet", "desc": "Realtek RTL8125 2.5GbE 有线网卡", "category": "Network", "bundle": "LucyRTL8125Ethernet", "deps": (), "source": _rel("Mieze", "LucyRTL8125Ethernet", "LucyRTL8125Ethernet-V*.zip")},
    {"name": "AtherosE2200Ethernet", "desc": "Atheros Killer E2200/E2400 有线网卡", "category": "Network", "bundle": "AtherosE2200Ethernet", "deps": (), "source": _rel("Mieze", "AtherosE2200Ethernet", "AtherosE2200Ethernet-V*.zip")},
    {"name": "RealtekCardReader", "desc": "Realtek PCIe SD 读卡器", "category": "Laptop", "bundle": "RealtekCardReader", "deps": (), "source": _rel("0xFireWolf", "RealtekCardReader", "RealtekCardReader_*_RELEASE.zip")},
    {"name": "RealtekCardReaderFriend", "desc": "让 Realtek 读卡器显示为内置读卡器", "category": "Laptop", "bundle": "RealtekCardReaderFriend", "deps": (), "source": _rel("0xFireWolf", "RealtekCardReaderFriend", "RealtekCardReaderFriend_*_RELEASE.zip")},
    {"name": "EmeraldSDHC", "desc": "非 Realtek 的 SDHC 读卡器（O2/Genesis 等）", "category": "Laptop", "bundle": "EmeraldSDHC", "deps": (), "source": _rel("acidanthera", "EmeraldSDHC", "EmeraldSDHC-*-RELEASE.zip")},
    {"name": "SMCAMDProcessor", "desc": "AMD Ryzen 温度/频率/功耗传感器", "category": "VirtualSMC Plugins", "bundle": "SMCAMDProcessor", "deps": ("Lilu", "VirtualSMC"), "source": _rel("trulyspinach", "SMCAMDProcessor", "SMCAMDProcessor.kext.zip")},
    {"name": "AMDRyzenCPUPowerManagement", "desc": "AMD Ryzen 原生电源管理/变频", "category": "CPU", "bundle": "AMDRyzenCPUPowerManagement", "deps": ("Lilu",), "source": _rel("trulyspinach", "SMCAMDProcessor", "AMDRyzenCPUPowerManagement.kext.zip")},
    {"name": "NootedRed", "desc": "AMD Ryzen Vega 核显驱动（Ryzen 2000-5000 APU，与 WhateverGreen 互斥）", "category": "GPU", "bundle": "NootedRed", "deps": ("Lilu",), "min_kernel": "19.0.0", "source": _rel("ChefKissInc", "NootedRed", "NootedRed-*-RELEASE.zip")},
    # ── 2.8b 学习实测 AMD/新平台 EFI（R9000P / Firebat / TongFang）补充 ──
    {"name": "ForgedInvariant", "desc": "AMD Ryzen 多核 TSC 同步（Zen2+ 笔记本/新平台实测用，替代 Intel 版 CpuTscSync）", "category": "CPU", "bundle": "ForgedInvariant", "deps": ("Lilu",), "source": _rel("ChefKissInc", "ForgedInvariant", "ForgedInvariant-*-RELEASE.zip")},
    {"name": "VoodooI2C", "desc": "I2C 总线驱动（ELAN/FocalTech/PixArt I2C-HID 触控板必需，自带 GPIO/Services/Input 插件）", "category": "Laptop", "bundle": "VoodooI2C", "deps": (), "source": _rel("VoodooI2C", "VoodooI2C", "VoodooI2C-*-RELEASE.zip")},
    {"name": "VoodooI2CHID", "desc": "I2C-HID 触控板/触摸屏驱动（配合 VoodooI2C）", "category": "Laptop", "bundle": "VoodooI2CHID", "deps": ("VoodooI2C",), "source": _rel("VoodooI2C", "VoodooI2C", "VoodooI2C-*-RELEASE.zip")},
    {"name": "RTL812xLucy", "desc": "Realtek RTL8125/8126 2.5GbE 有线网卡（Mieze 新版，macOS 26 Tahoe 推荐）", "category": "Network", "bundle": "RTL812xLucy", "deps": (), "source": _rel("Mieze", "RTL812xLucy", "RTL812xLucy-V*.zip")},
]

KEXT_BY_NAME = {item["name"]: item for item in KEXT_CATALOG}


# ── ACPI 补丁目录 ───────────────────────────────────────────────────────────
# 官方原则：补丁库要全，但按硬件选择；过度补丁是启动失败的主要原因。
# kind = ssdt（使用 OpenCorePkg 官方 AML）、patch（二进制补丁）、manual（需定制 DSDT）。

ACPI_CATALOG = [
    # 2.7.1 修复：SSDT-EC 与 SSDT-EC-USBX 绝不能同时加载。
    # SSDT-EC-USBX 是 SSDT-EC + SSDT-USBX 的合体（Dortania 官方），两者都造一个假 EC(Device EC)，
    # 同时加载会产生两个同名 EC 设备 → AE_ALREADY_EXISTS，ACPI 启动失败。
    # 规则：Skylake 及更新(gen>=6) 用 USBX 合体版（同时补 USB 供电）；Broadwell 及更老用单独的 FakeEC。
    {"name": "FakeEC", "kind": "ssdt", "asset": "SSDT-EC.aml", "desc": "仿造嵌入式控制器（Broadwell 及更老平台）", "rule": "ec-legacy"},
    {"name": "USBX", "kind": "ssdt", "asset": "SSDT-EC-USBX.aml", "desc": "仿造 EC + 补 USB 电源属性（Skylake 及更新平台）", "rule": "ec-modern"},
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
    # 11 代及以上 Intel 无对应真机，黑苹果按社区共识伪装成最后一代 Intel 的
    # Comet Lake 机型（iMac20,x / MacBookPro16,x）。绝不能用 MacBookPro18,x /
    # iMac21,x —— 那些是 Apple Silicon(M1)，ARM 机型套在 x86 CPU 上会电源管理/驱动异常。
    (13, "MacPro7,1", "iMac20,1", "MacPro7,1"),
    (12, "MacBookPro16,1", "iMac20,1", "MacPro7,1"),
    (11, "MacBookPro16,1", "iMac20,1", "MacPro7,1"),
    (10, "MacBookPro16,1", "iMac20,1", "MacPro7,1"),
    (9, "MacBookPro15,1", "iMac19,1", "MacPro7,1"),
    (8, "MacBookPro15,1", "iMac19,1", "MacPro7,1"),
    (7, "MacBookPro14,3", "iMac18,3", "MacPro7,1"),
    (6, "MacBookPro14,3", "iMac17,1", "MacPro7,1"),
)


def choose_smbios(cpu_vendor, generation, laptop, darwin_major=0, codename="",
                  has_igpu=True, cores=0):
    """按硬件挑 SMBIOS 机型。

    真实 Mac 的机型与 CPU 代际/平台是对应的：核显机器匹配同代 iMac/MacBook，
    独显台式机匹配工作站机型。Tahoe(26) 官方只认 2019-2020 几款 Intel 机型，
    老平台装 26 时提升到认可的机型，避免"关于本机/系统更新"被拒。
    """
    cn = (codename or "").lower()

    # AMD 平台：Apple 从未出 AMD CPU 的 Mac，统一用最接近的 Intel 高端机型。
    if cpu_vendor == "AMD":
        if darwin_major >= 25:
            return "MacBookPro16,3" if laptop else "MacPro7,1"
        return "MacBookPro15,1" if laptop else "iMacPro1,1"

    # 独显台式机：工作站机型最贴合（CPU 与 GPU 分离），Tahoe 用官方认可的 MacPro7,1。
    if not laptop and not has_igpu:
        return "MacPro7,1" if darwin_major >= 25 else "iMacPro1,1"

    # Tahoe 笔记本：官方只认 MacBookPro16,x / MacBookAir9,1
    if laptop and darwin_major >= 25:
        return "MacBookPro16,1" if cores >= 6 else "MacBookPro16,2"

    # 核显/笔记本：按真实机型对应表匹配（同代 Mac 用什么 CPU）。
    low = cores < 4 if cores else False
    table = (
        ("sandy bridge",  "MacBookPro8,1",  "MacBookPro8,2",  "iMac12,1"),
        ("ivy bridge",    "MacBookPro10,2", "MacBookPro10,1", "iMac13,1"),
        ("haswell",       "MacBookPro11,1", "MacBookPro11,5", "iMac14,4"),
        ("broadwell",     "MacBookPro12,1", "MacBookPro11,5", "iMac16,2"),
        ("skylake",       "MacBookPro13,1", "MacBookPro13,3", "iMac17,1"),
        ("kaby lake",     "MacBookPro14,1", "MacBookPro14,3", "iMac18,1"),
        ("amber lake",    "MacBookPro14,1", "MacBookPro14,3", "iMac18,1"),
        ("coffee lake",   "MacBookPro15,2", "MacBookPro15,1", "iMac19,1"),
        ("whiskey lake",  "MacBookPro15,2", "MacBookPro15,1", "iMac19,1"),
        ("comet lake",    "MacBookPro16,2", "MacBookPro16,1", "iMac20,1"),
        ("ice lake",      "MacBookAir9,1",  "MacBookAir9,1",  "iMac20,1"),
        # Apple 最后一代 Intel 是 10 代 Comet Lake；11 代起没有真机，继续沿用
        # Comet Lake 机型。MacBookPro18,x / iMac21,x 是 Apple Silicon(M1)，禁止使用。
        ("tiger lake",    "MacBookPro16,2", "MacBookPro16,1", "iMac20,1"),
        ("alder lake",    "MacBookPro16,2", "MacBookPro16,1", "iMac20,1"),
        ("raptor lake",   "MacBookPro16,2", "MacBookPro16,1", "iMac20,1"),
    )
    for key, mb_low, mb_high, imac in table:
        if key in cn:
            if laptop:
                return mb_low if low else mb_high
            return imac

    # 代号未知时按代际兜底
    for gen, laptop_model, desktop_model, workstation in INTEL_SMBIOS:
        if generation >= gen:
            return laptop_model if laptop else desktop_model
    return "MacBookPro14,3" if laptop else "iMac17,1"


# ── 系统内驱动（不能注入 EFI，只能下载到 macOS 安装） ──────────────────────

GPU_DRIVERS = [
    {"key": "garnet", "group": "rdna4", "priority": 2, "preferred_ids": {'7590': 1, '7550': 3}, "title": "Garnet · AMD RDNA 4", "project": "https://github.com/InSnh-Gd/Garnet", "macos": "macOS 26 Tahoe", "ids": ("7590", "7550"), "names": ("RX 9060 XT", "RX 9070", "Navi 44", "Navi 48"), "package": {"name": "Garnet-0.2.0-RDNA4-macOS26.zip", "url": "https://github.com/InSnh-Gd/Garnet/releases/download/v0.2.0/Garnet-0.2.0-RDNA4-macOS26.zip", "sha256": "494fc1b5b14290a7d63fb998a267325b4f50ea562190776e825a8bc93e4937a1"}, "note": "仅 macOS 26；RX 9060 XT 已真机验证，RX 9070 实验性。"},
    {"key": "nullarc", "group": "rdna3apu", "priority": 1, "preferred_ids": {}, "title": "nullarc · AMD RDNA 3 APU", "project": "https://github.com/luuumi-dev/nullarc", "macos": "macOS 26 Tahoe", "ids": ("15BF", "15C8", "15C9", "1900"), "names": ("780M", "760M", "740M", "Phoenix", "Hawk Point"), "package": {"name": "nullarc-0.4.0-alpha.zip", "url": "https://github.com/luuumi-dev/nullarc/releases/download/v0.4.0-alpha/nullarc-0.4.0-alpha.zip", "sha256": ""}, "packages": [{"name": "PhxBringup.kext-0.4.0-alpha.zip", "url": "https://github.com/luuumi-dev/nullarc/releases/download/v0.4.0-alpha/PhxBringup.kext-0.4.0-alpha.zip", "sha256": ""}], "note": "内屏已支持（Metal 3、120Hz 合成、亮度可调）；外接显示器(HDMI/USB-C)与硬件视频编解码尚未支持。仅 Firebat U6C 等少数机型实测，需配套 boot-args，务必备份 EFI。"},
    {"key": "xegfx", "group": "intelxe", "priority": 2, "preferred_ids": {'7D67': 1, '7D51': 1, '7DD1': 1, '56A0': 1}, "title": "XeGfx · Intel Core Ultra / Arc", "project": "https://github.com/watchthelight-labs/WTLIntelGfx", "macos": "macOS 15 / 26", "ids": ("7D67", "7D51", "7DD1", "7D41", "7D55", "7DD5", "7D45", "7D40", "56A0", "56A1", "5690"), "names": ("Meteor Lake", "Arrow Lake", "Alchemist", "Arc"), "package": {"name": "XeGfx-0.0.48.zip", "url": "https://github.com/watchthelight-labs/WTLIntelGfx/releases/download/v0.0.48/XeGfx-0.0.48.zip", "sha256": "55735d7ea6347ea371892dcdb338182d9d4dae32a5f0d0c0a072d02a39294d95"}, "packages": [{"name": "XeGfxIntelFB-0.10.zip", "url": "https://github.com/watchthelight-labs/WTLIntelGfx/releases/download/xeintelfb-0.10/XeGfxIntelFB-0.10.zip", "sha256": "9b722d8a6b5159caebb269e8d753cb11b4b0c02d48d18634b9375bb1f875b2ea"}], "note": "测试驱动；主 kext 不进 EFI，按项目说明装进系统。"},
    {"key": "lisuan", "group": "lisuan", "priority": 1, "preferred_ids": {}, "title": "Lisuan · 砺算 LX 7G100", "project": "https://github.com/vfishv/LisuanMacOSx86Driver", "macos": "macOS 15 Sequoia", "ids": ("5006",), "names": ("LX 7G100", "7G100", "砺算"), "package": {"name": "Lisuan7G100-macOS15-x86_64-v1.3.19.tar.gz", "url": "https://github.com/vfishv/LisuanMacOSx86Driver/releases/download/v1.3.19/Lisuan7G100-macOS15-x86_64-v1.3.19.tar.gz", "sha256": "1d2c9d6e4829ff436729d17beb0ab0957388c7502dd942e9f1e1f24a9d189251"}, "note": "仅 macOS 15；非商业许可。"},
    {"key": "amdradeon4", "group": "rdna4", "priority": 2, "preferred_ids": {'7550': 2, '7590': 2, '7551': 1}, "title": "AMDRadeonRDNA4 · 原生 Metal", "project": "https://github.com/RX4Darwin/AMDRadeonRDNA4.kext", "macos": "macOS 26 Tahoe", "ids": ("7550", "7590", "7551"), "names": ("RX 9070", "RX 9060", "R9700", "Navi 48", "Navi 44"), "package": {"name": "AMDRadeonRDNA4-0.5.5-RELEASE.zip", "url": "https://github.com/RX4Darwin/AMDRadeonRDNA4.kext/releases/download/v0.5.5/AMDRadeonRDNA4-0.5.5-RELEASE.zip", "sha256": "7e58c5cda03804e8b092b9afa4962bd9e7cc1a6631353a074b54f22e12b62c76"}, "note": "原生 Metal；按包内说明装进系统 Auxiliary KC。"},
    {"key": "intelxe", "group": "intelxe", "priority": 1, "preferred_ids": {'E20B': 1, 'E20C': 2, 'E211': 3, 'E212': 3, 'E223': 4}, "title": "IntelXe · Arc Battlemage 独显（B580/B570/Pro B60/B50）", "project": "https://github.com/yusufklncc/intel-gpu-macos-driver", "macos": "macOS 26 Tahoe / 15 Sequoia", "ids": ("E20B", "E20C", "E211", "E212", "E223", "E220", "E221", "E222"), "names": ("Battlemage", "Arc B580", "Arc B570", "Pro B60", "Pro B50", "Pro B70", "BMG-G21", "BMG-G31"), "package": {"name": "intel-gpu-macos-driver-0.1.8-tahoe.zip", "url": "https://github.com/yusufklncc/intel-gpu-macos-driver/releases/download/v0.1.8/intel-gpu-macos-driver-0.1.8-tahoe.zip", "sha256": ""}, "packages": [
        {"name": "intel-gpu-macos-driver-0.1.8-tahoe.zip", "url": "https://github.com/yusufklncc/intel-gpu-macos-driver/releases/download/v0.1.8/intel-gpu-macos-driver-0.1.8-tahoe.zip", "sha256": ""},
        {"name": "intel-gpu-macos-driver-0.1.8-sequoia.zip", "url": "https://github.com/yusufklncc/intel-gpu-macos-driver/releases/download/v0.1.8/intel-gpu-macos-driver-0.1.8-sequoia.zip", "sha256": ""},
        {"name": "intel-gpu-macos-driver-0.1.8-efi.zip", "url": "https://github.com/yusufklncc/intel-gpu-macos-driver/releases/download/v0.1.8/intel-gpu-macos-driver-0.1.8-efi.zip", "sha256": ""},
    ], "note": "B580(8086:E20B) 实测，B570(E20C) 0.1.4 起来自用户报告；Pro B60(E211)/B50(E212) 0.1.5+ 未测，Pro B70(E223) 需 -intelxe_allow_g31（仅内核无 Metal）。EFI 需 IntelXe.kext + SSDT-ARCOFF.aml；BIOS 开 Above 4G Decoding + Resizable BAR，单台 DP 显示器；放宽 SIP/AMFI 用 IntelXe Manager 安装/回滚。仅 x86_64，AMD 平台需 AMD 内核补丁。"},
    {"key": "whateverxe", "group": "intelxe", "priority": 1, "preferred_ids": {}, "title": "WhateverXe · Intel Iris Xe", "project": "https://github.com/b00t0x/WhateverXe", "macos": "macOS 11 - 26", "ids": (), "names": ("Iris Xe", "Tiger Lake", "Alder Lake", "Raptor Lake"), "package": {"name": "WhateverXe-0.9.0-RELEASE.zip", "url": "https://github.com/b00t0x/WhateverXe/releases/download/0.9.0/WhateverXe-0.9.0-RELEASE.zip", "sha256": "cd360df8065b0a4a2ee360885f3b4eff20736e8a9a4dccc229e9bafc14c33e28"}, "note": "Tiger/Alder/Raptor Lake 实测；Meteor Lake 不支持，要走 XeGfx。"},
    {"key": "nullmoth", "group": "nvidia", "priority": 1, "preferred_ids": {}, "title": "NullMoth · NVIDIA Turing+", "project": "https://github.com/nullmoth/nvidia-macos-driver", "macos": "macOS 15 / 26", "ids": (), "names": ("GeForce RTX", "Quadro RTX", "Turing", "Ampere", "Ada Lovelace", "Blackwell"), "package": {"name": "nullmoth-nvidia-3.4.1.tar.gz", "url": "https://github.com/nullmoth/nvidia-macos-driver/releases/download/v3.4.1/nullmoth-nvidia-3.4.1.tar.gz", "sha256": ""}, "note": "Turing 及更新 NVIDIA 卡可用；进系统后解压运行安装脚本。"},
    {"key": "radeonized", "group": "amdapu", "priority": 1, "preferred_ids": {'1681': 1}, "title": "Radeonized · Radeon 680M/660M (Rembrandt)", "project": "https://github.com/FranciumOS-org/Radeonized", "macos": "macOS 15 Sequoia / 26 Tahoe", "ids": ("1681", "1682", "163E", "164D"), "names": ("Radeon 680M", "Radeon 660M", "Rembrandt"), "package": {"name": "Radeonized-0.1.1.zip", "url": "https://github.com/FranciumOS-org/Radeonized/releases/download/v0.1.1/Radeonized-0.1.1.zip", "sha256": ""}, "note": "MIT 开源：内核 kext + Lilu 插件 + RBAMDFramebuffer，内屏 Metal 3/亮度/刷新率已实测（1681）；需 BIOS 切 iGPU-only(Eco) 模式（混合输出内屏可能接独显），放宽 SIP 加载未签名 kext，用仓库内 Radeonize app 安装/回滚；USB-C DP 外接与 WebGL 抗锯齿未完成。"},
    {"key": "rdna4-ekrem", "group": "rdna4", "priority": 1, "preferred_ids": {'7550': 1, '7590': 2, '7551': 1}, "title": "RDNA4 驱动 · RX 9070/9060 (一键安装)", "project": "https://github.com/ekremx25/9070XT-9060XT-Hackintosh-macOS", "macos": "macOS 26 Tahoe", "ids": ("7550", "7590", "7551"), "names": ("RX 9070 XT", "RX 9070", "RX 9060 XT", "Navi 48"), "package": {"name": "RDNA4-macOS-0.10.1.dmg", "url": "https://github.com/ekremx25/9070XT-9060XT-Hackintosh-macOS/releases/download/v0.10.1/RDNA4-macOS-0.10.1.dmg", "sha256": ""}, "note": "2026 新驱动：内核+显示+Metal+硬解，一键安装器会自动备份并支持开机菜单回滚 config。安装前务必把 EFI 备份到 U 盘。RX 9070 XT 实测，RX 9060 XT 实验性。"},
]

WIFI_DRIVERS = [
    {"key": "simplebcm", "group": "broadcom", "priority": 1, "title": "SimpleBCM · Broadcom Wi-Fi", "project": "https://github.com/laobamac/SimpleBCM", "macos": "Sonoma / Sequoia / Tahoe / GoldenGate", "vendors": ("broadcom",), "names": ("bcm43", "broadcom"), "package": {"name": "SimpleBCM-v1.2.1-RELEASE.zip", "url": "https://github.com/laobamac/SimpleBCM/releases/download/v1.2.1/SimpleBCM-v1.2.1-RELEASE.zip", "sha256": "3fbe9243616734291c22a6b2d19fe4f8d91f759c81d83839e984fad3b0fbf245"}, "note": "一个 kext 覆盖多代 Broadcom Wi-Fi；按包内 fragment 合并，勿与旧驱动叠加。"},
    {"key": "forbiddenitlwm", "group": "intel", "priority": 2, "min_version": 23, "max_version": 25, "title": "ForbiddenItlwm · Intel Wi-Fi + 隔空投送", "project": "https://github.com/retropineaple/ForbiddenItlwm", "macos": "Tahoe 26.7 / Sequoia 15.8 / Sonoma 14.8", "vendors": ("intel",), "names": ("ax200", "ax201", "ax210", "ax211", "9560", "9260", "ac 8"), "packages": [
        {"name": "ForbiddenItlwm-0.6.0-beta.4-Tahoe.zip", "url": "https://github.com/retropineaple/ForbiddenItlwm/releases/download/v0.6.0-beta.4/ForbiddenItlwm-0.6.0-beta.4-Tahoe.zip", "sha256": "241f234189043b0d1a7394a097598f5b7361acc4e03cdf2fe65a857294e6a6aa"},
        {"name": "ForbiddenItlwm-0.6.0-beta.4-Sequoia.zip", "url": "https://github.com/retropineaple/ForbiddenItlwm/releases/download/v0.6.0-beta.4/ForbiddenItlwm-0.6.0-beta.4-Sequoia.zip", "sha256": "1f72688046e894ac6528b21e0540f060f02eb87f72694fc3e6bdbd7024f95d56"},
    ], "note": "实验性 beta 驱动，务必备份 EFI；不要与 AirportItlwm 同时加载。"},
    {"key": "airportrtw89", "group": "realtek", "priority": 2, "min_version": 24, "preferred_versions": {24: 1}, "title": "AirPort_RTW89 · Realtek Wi-Fi + 隔空投送", "project": "https://github.com/FranciumOS-org/AirPort_RTW89", "macos": "Tahoe / Sequoia", "vendors": ("realtek",), "names": ("rtw89", "realtek wi-fi"), "package": {"name": "AirPort_RTW89-0.8.0.zip", "url": "https://github.com/FranciumOS-org/AirPort_RTW89/releases/download/v0.8.0-BETA/AirPort_RTW89-0.8.0.zip", "sha256": ""}, "note": "从 Linux rtw89 移植的原生 Wi-Fi 驱动；Sequoia 15 上优先选用。"},
    {"key": "rtluirlink", "group": "realtek", "priority": 2, "min_version": 25, "preferred_versions": {25: 1}, "title": "RTLAirLink · Realtek Wi-Fi（Tahoe）", "project": "https://github.com/xnpty/RTLAirLink", "macos": "Tahoe 26", "vendors": ("realtek",), "names": ("rtw89", "realtek wi-fi"), "package": {"name": "RTLAirLink-v1.1.0-x86_64.zip", "url": "https://github.com/xnpty/RTLAirLink/releases/download/v1.1.0/RTLAirLink-v1.1.0-x86_64.zip", "sha256": ""}, "note": "Tahoe 26 上依赖栈较完整，优先选用。"},
    {"key": "wtlwireless", "group": "mediatek", "priority": 1, "title": "WTLWireless · MediaTek Wi-Fi 7", "project": "https://github.com/watchthelight-labs/WTLWireless", "macos": "Tahoe / Sequoia", "vendors": ("mediatek",), "names": ("mt7925",), "package": {"name": "WTLWireless-0.15.5-RELEASE.zip", "url": "https://github.com/watchthelight-labs/WTLWireless/releases/download/0.15.5/WTLWireless-0.15.5-RELEASE.zip", "sha256": ""}, "note": "目前少数支持 MT7925 Wi-Fi 7 的 macOS 驱动。"},
    {"key": "eric-be200", "group": "intel", "priority": 1, "min_version": 24, "title": "Eric AirportItlwm · Intel BE200 Wi-Fi 7", "project": "https://github.com/Ersiter/Eric-AirportItlwm", "macos": "macOS 26 Tahoe / 15 Sequoia", "vendors": ("intel",), "names": ("be200", "be201", "ax200", "ax201", "ax210", "ax211", "9260", "9560"), "packages": [
        {"name": "AirportItlwm-BE200-macOS26-Tahoe-20261109-Fix31-Release.zip", "url": "https://github.com/Ersiter/Eric-AirportItlwm/releases/download/FIX31-20261109/AirportItlwm-BE200-macOS26-Tahoe-20261109-Fix31-Release.zip", "sha256": ""},
        {"name": "AirportItlwm-BE200-macOS15-Sequoia-20261109-Fix31-Release.zip", "url": "https://github.com/Ersiter/Eric-AirportItlwm/releases/download/FIX31-20261109/AirportItlwm-BE200-macOS15-Sequoia-20261109-Fix31-Release.zip", "sha256": ""},
    ], "note": "2026 新驱动：首个支持 Intel BE200/BE201 Wi-Fi 7 且带 WPA3 SAE/H2E 的 macOS 驱动，也覆盖 AX200/210 等。按系统选一个包，不要与其它 Wi-Fi 驱动同时加载。"},
]
