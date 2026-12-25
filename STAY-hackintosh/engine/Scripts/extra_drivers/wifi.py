#!/usr/bin/env python3
"""STAY EFI 引擎之外的无线网卡 / 隔空投送驱动层（可选，不改上游一行代码）。

覆盖六个项目：

    laobamac/SimpleBCM            Broadcom Wi-Fi（Sonoma 14 / Sequoia 15 / Tahoe 26 / GoldenGate 27）
    retropineaple/ForbiddenItlwm  Intel Wi-Fi 6/6E + AirDrop（Sonoma 14.8.9 / Sequoia 15.8.x / Tahoe 26.7.x）
    Kaixi2004/AirportIntel        Intel Wi-Fi + AirDrop（仅 Sonoma 14.8.9，基于 ForbiddenItlwm）
    FranciumOS-org/AirPort_RTW89  Realtek RTW89 Wi-Fi 6/6E/7 + AirDrop（Sequoia 15 / Tahoe 26）
    souissiak1-maker/AirportRTW   Realtek RTW88 Wi-Fi 4/5 老卡（含 RTL8822CE；补齐 MateBook 13 锐龙版）
    Dino-VN/MtkWireless           MediaTek MT792x Wi-Fi + AirDrop（仅 Tahoe 26；R9000P 2022 的 MT7922）

本层做四件事：按硬件报告识别网卡、按 Darwin 版本挑对应驱动包（含 SHA-256）、
给出与项目 README 一致的安装步骤和风险提示，并在用户在界面选中后由
wifi_apply.py 把这些要求真正写进 EFI（Kernel→Add/Block、NVRAM、SecureBootModel）。

注入是有界的：只在 STAY 引擎已经生成的 EFI 上叠加网卡方案，改动前备份
config.plist.pre-wifi；任一方案失败都不推翻引擎原 EFI。各项目都要求先在
备份 EFI / U 盘上验证，升级系统前也要先撤掉对应启动参数。
"""

import re
import sys

# 硬件报告里 "Device ID": "8086-2723" → vendor 前缀；网卡名是 Network 字典的键。
# Broadcom / Intel 之外（Realtek 等）不命中，STAY 引擎照常处理。
_VENDOR = {
    "broadcom": "14E4",
    "intel": "8086",
    "realtek": "10EC",
    "mediatek": "14C3",
}

# 用于把以太网 / 蓝牙从 Wi-Fi 里排除掉（Realtek 有线卡特别多，必须严格）。
_NOT_WIFI = (
    "bluetooth", "bt ", "ethernet", "gbE", "gbe", "lan", "netxtreme",
    "axial", "i210", "i211", "i218", "i219", "825", "rtl8111", "rtl8168",
    "rtl8125", "rtl8211", "pci express gigabit", "fast ethernet",
)


def plain(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "")


def log(message=""):
    sys.stdout.write("{}\n".format(message))
    sys.stdout.flush()


# ── 驱动定义 ────────────────────────────────────────────────────────────────
# packages 每项：name / url / sha256 / macos（版本对应）/ primary（是否主 kext）
# 每个 macOS 版本的主 kext 与 BTLEAdvFixup 必须配套使用，且不能和 AirportItlwm 同时加载。

_REL_FORBIDDEN = "https://github.com/retropineaple/ForbiddenItlwm/releases/download/v0.6.0-beta.4/"
_REL_AIRPORT = ("https://github.com/Kaixi2004/AirportIntel/releases/download/"
                "AirportIntel-V1.4-%E5%85%AC%E6%B5%8B%E7%89%88/")
_REL_SIMPLE = "https://github.com/laobamac/SimpleBCM/releases/download/v1.2.1/"
_REL_RTW89 = "https://github.com/FranciumOS-org/AirPort_RTW89/releases/download/v0.7.1-BETA/"
_REL_RTW88 = "https://github.com/souissiak1-maker/AirportRTW/releases/download/V2.3.3/"
_REL_MTK = "https://github.com/Dino-VN/MtkWireless/releases/download/v1.1.3/"

DRIVERS = {
    "simplebcm": {
        "title": "SimpleBCM · Broadcom Wi-Fi",
        "project": "https://github.com/laobamac/SimpleBCM",
        "vendor": "broadcom",
        "ids": {
            "43A0", "43B1", "4331", "4350", "4360", "43AE", "4727",
            "42A4", "43BA", "43B2", "43C5", "4352", "43A3",
        },
        "name_hints": (
            "broadcom", "bcm43", "802.11", "wireless", "wi-fi", "wifi", "airport",
        ),
        "tested": True,
        "macos": "Sonoma 14 / Sequoia 15 / Tahoe 26 / GoldenGate 27",
        "packages": [
            {
                "name": "SimpleBCM-v1.2.1-RELEASE.zip",
                "url": _REL_SIMPLE + "SimpleBCM-v1.2.1-RELEASE.zip",
                "sha256": "3fbe9243616734291c22a6b2d19fe4f8d91f759c81d83839e984fad3b0fbf245",
                "macos": "14 / 15 / 26 / 27 通用（macOS 27 的 Wi-Fi 与隔空投送已内置）",
                "primary": True,
            },
        ],
        "install": (
            "EFI/OC/Kexts 只放 SimpleBCM.kext，替换旧版；勿再单独加载 IOSkywalkFamily、"
            "IO80211FamilyLegacy、AirPortBrcmNIC",
            "合入包内 config.fragment.plist 后跑一遍 ocvalidate；"
            "删除已有的 com.apple.iokit.IOSkywalkFamily 的 Kernel → Block 规则",
            "可选 boot-args（Tahoe 26）：-sbcmawdlcc 修 AWDL 信道共存、-sbcmdma 开 DMA 优化；"
            "sbcmdelay=10000 可延迟 10 秒加载；-simplebcmoff 可整体禁用",
            "需要 AirportBrcmFixup 时按 Extra/config.AirportBrcmFixup.fragment.plist "
            "加 Lilu、AirportBrcmFixup、AirPortBrcmNIC_Injector",
        ),
        "note": "一个 kext 恢复 Sonoma 至 GoldenGate 27 的 Broadcom Wi-Fi；"
                "2.0d2 起把驱动内嵌进 kext，无需改系统文件或重建内核集合。"
                "选中后自动按上述要求注入 EFI，仍建议先在备份 EFI 上验证。",
    },
    "forbiddenitlwm": {
        "title": "ForbiddenItlwm · Intel Wi-Fi + 隔空投送",
        "project": "https://github.com/retropineaple/ForbiddenItlwm",
        "vendor": "intel",
        "ids": {
            "2723", "2725", "2726", "A370", "A371", "A0F0",  # AX200 / 210 / 211 / 201 / AX101
            "9DF0", "2526", "24F3", "3165", "3168", "8265",  # 9560 / 9260 / 7265 / AC 系列
        },
        "name_hints": (
            "wi-fi 6", "wifi 6", "ax200", "ax201", "ax210", "ax211", "ax1690",
            "wireless", "802.11", "9560", "9461", "9462", "9260", "7265", "ac 8",
        ),
        "tested": True,
        "macos": "Tahoe 26.7.x / Sequoia 15.8.x / Sonoma 14.8.9（每个 build 一份专属 kext）",
        "packages": [
            {
                "name": "ForbiddenItlwm-0.6.0-beta.4-Tahoe.zip",
                "url": _REL_FORBIDDEN + "ForbiddenItlwm-0.6.0-beta.4-Tahoe.zip",
                "sha256": "241f234189043b0d1a7394a097598f5b7361acc4e03cdf2fe65a857294e6a6aa",
                "macos": "Tahoe 26.7.x", "primary": True,
            },
            {
                "name": "BTLEAdvFixup-0.9.4-Tahoe.zip",
                "url": _REL_FORBIDDEN + "BTLEAdvFixup-0.9.4-Tahoe.zip",
                "sha256": "35a7fa2798a491bab2b8d7c0283d7c6c45996eb11ec040da925042d94ac82f4f",
                "macos": "Tahoe 26.7.x（配套）", "primary": False,
            },
            {
                "name": "ForbiddenItlwm-0.6.0-beta.4-Sequoia.zip",
                "url": _REL_FORBIDDEN + "ForbiddenItlwm-0.6.0-beta.4-Sequoia.zip",
                "sha256": "1f72688046e894ac6528b21e0540f060f02eb87f72694fc3e6bdbd7024f95d56",
                "macos": "Sequoia 15.8.x", "primary": True,
            },
            {
                "name": "BTLEAdvFixup-0.9.4-Sequoia.zip",
                "url": _REL_FORBIDDEN + "BTLEAdvFixup-0.9.4-Sequoia.zip",
                "sha256": "37c082fd5ec80eaa6815039cb7a6306d3fe0686ef62c6649296f0523859c1338",
                "macos": "Sequoia 15.8.x（配套）", "primary": False,
            },
            {
                "name": "ForbiddenItlwm-0.6.0-beta.4-Sonoma.zip",
                "url": _REL_FORBIDDEN + "ForbiddenItlwm-0.6.0-beta.4-Sonoma.zip",
                "sha256": "1905bc2b5a065a2f6928a2da96a3cb44502fe2deb2f76bc2c3cd81b038693d77",
                "macos": "Sonoma 14.8.9", "primary": True,
            },
            {
                "name": "BTLEAdvFixup-0.9.4-Sonoma.zip",
                "url": _REL_FORBIDDEN + "BTLEAdvFixup-0.9.4-Sonoma.zip",
                "sha256": "e929a0586a75d7804d8bf5323f53628eca77c1942f291822d8fcfba93564c2e3",
                "macos": "Sonoma 14.8.9（配套）", "primary": False,
            },
        ],
        "install": (
            "在备份 EFI 的 U 盘上，用与你 macOS build 一致的那份 ForbiddenItlwm.kext "
            "替换 AirportItlwm.kext，并放入同系统的 BTLEAdvFixup.kext；两者绝不和 AirportItlwm 同时加载",
            "boot-args 只需 -btleadv（实测项默认已开）；升级系统前先拔掉该参数引导一次，否则增量升级会失败",
            "不要用 OCLP 的 Modern Wireless 根补丁——它和本驱动冲突，会让 Wi-Fi 起不来；"
            "装过的话先撤销并删掉它写进 config.plist 的内容",
            "和下面的 AirportIntel 二选一：AirportIntel 是它的分支，只针对 Sonoma 14.8.9",
        ),
        "note": "实验性 beta 内核驱动（作者明确说明大部分代码由 AI 辅助编写），"
                "可能内核崩溃 / 重启循环 / Wi-Fi 蓝牙失效，务必先备份 EFI 再从 U 盘测试。"
                "AX200/201/210/211 与 AX1690i 有隔空投送；7265/9260/9560 等老卡只有普通 Wi-Fi。",
    },
    "airportintel": {
        "title": "AirportIntel · Intel Wi-Fi + 隔空投送（Sonoma）",
        "project": "https://github.com/Kaixi2004/AirportIntel",
        "vendor": "intel",
        "ids": {
            "2723", "2725", "2726", "A370", "A371", "A0F0",
            "9DF0", "2526", "24F3", "3165", "3168", "8265",
        },
        "name_hints": (
            "wi-fi 6", "wifi 6", "ax200", "ax201", "ax210", "ax211", "ax1690",
            "wireless", "802.11", "9560", "9461", "9462", "9260", "7265", "ac 8",
        ),
        "tested": True,
        "macos": "仅 Sonoma 14.8.9（其它版本会关闭 AirDrop，退化为普通 Wi-Fi）",
        "packages": [
            {
                "name": "AirportIntel.V1.4.Beta.kext.zip",
                "url": _REL_AIRPORT + "AirportIntel.V1.4.Beta.kext.zip",
                "sha256": None,  # 上游未附 .sha256
                "macos": "Sonoma 14.8.9", "primary": True,
            },
            {
                "name": "BTLEAdvFixup.V1.4.Beta.kext.zip",
                "url": _REL_AIRPORT + "BTLEAdvFixup.V1.4.Beta.kext.zip",
                "sha256": None,
                "macos": "Sonoma 14.8.9（配套）", "primary": False,
            },
        ],
        "install": (
            "EFI 分区里把 AirportItlwm.kext 换成 AirportIntel.kext，"
            "把 IntelBTPatcher.kext 换成 BTLEAdvFixup.kext，然后重启；"
            "不要同时加载 AirportItlwm 和 AirportIntel",
            "升级系统前用原版 AirportItlwm.kext 引导一次，否则增量升级可能失败",
            "不要用 OCLP 的 Modern Wireless 根补丁；装过就撤销并清掉 config.plist 里相关项",
            "睡眠唤醒后隔空投送失效时，装项目里的 Awdl Watch Dog 工具",
        ),
        "note": "基于 ForbiddenItlwm 适配 Sonoma 14.8.9 的分支（作者说明代码由 AI 辅助），"
                "实测 AX210 + iPhone 12 Pro：Mac→iPhone 约 20 MB/s、iPhone→Mac 约 25 MB/s。"
                "和 ForbiddenItlwm 二选一，别同时装。",
    },
    "airportrtw89": {
        "title": "AirPort_RTW89 · Realtek Wi-Fi + 隔空投送",
        "project": "https://github.com/FranciumOS-org/AirPort_RTW89",
        "vendor": "realtek",
        # Realtek Wi-Fi 的 vendor 也是 10EC，和有线 GbE 完全相同——只能靠 PCI ID 白名单严格命中，
        # 绝不能按名称里的 "Realtek" 泛匹配（会把 RTL8111/8168/8125 以太网误判成无线）。
        "ids": {
            "B852", "B85B",              # RTL8852BE
            "8852", "A85A",              # RTL8852AE
            "892D", "882D", "895D",      # RTL8922DE
            "B520",                      # RTL8852BTE
            "B851",                      # RTL8851BE
            "C852",                      # RTL8852CE
            "8922", "892B",              # RTL8922AE
        },
        "name_hints": (),                # 故意为空：Realtek 只能认 PCI ID，名称兜底会误伤以太网
        "tested": True,
        "macos": "Sequoia 15 / Tahoe 26（0.7.0 起默认开隔空投送与接力）",
        "packages": [
            {
                "name": "AirPort_RTW89-0.7.1.zip",
                "url": _REL_RTW89 + "AirPort_RTW89-0.7.1.zip",
                "sha256": None,  # 上游该 release 未附校验文件
                "macos": "15 / 26 通用（含 BroadTek；Kext Installer 会改 config.plist 并自动备份）",
                "primary": True,
            },
            {
                "name": "AirPort_RTW89-0.7.1-tools.zip",
                "url": _REL_RTW89 + "AirPort_RTW89-0.7.1-tools.zip",
                "sha256": None,
                "macos": "排障工具（collect_logs / rtw89ctl）",
                "primary": False,
            },
        ],
        "install": (
            "需要旧 Wi-Fi 栈：另下载 OCLP 的 IOSkywalkFamily、IO80211FamilyLegacy、AMFIPass 三个 kext，"
            "并把 Misc → Security → SecureBootModel 设为 Disabled",
            "最省事：解包后双击包内 Kext Installer（.command/.cmd/.sh），它会列出改动、"
            "备份成 config.plist.pre-airport-rtw89 再写入；手动装则按 README 固定 Kernel → Add 顺序："
            "Lilu → IOSkywalkFamily → IO80211FamilyLegacy → AMFIPass → AirPort_RTW89 → AirPortRTW89Front",
            "Kernel → Block 加 com.apple.iokit.IOSkywalkFamily（Strategy Exclude / Arch x86_64 / "
            "MinKernel 23.0.0）；Tahoe 再加 -amfipassbeta；隔空投送要放 OwlyAirLinkBridge 与 BroadTek，"
            "并加 -broadtekp2poff；WPA3 异常可加 -rtw89nowpa3",
            "支持 RTL8852BE/AE/CE、RTL8922DE 等 PCIe 卡（USB 版不支持）；"
            "只在 Sequoia 15 / Tahoe 26 实测，睡眠唤醒未验证",
        ),
        "note": "从 Linux rtw89 移植的原生 Wi-Fi 驱动，Wi-Fi 菜单与系统设置都像真 Mac；"
                "0.7.0 起带隔空投送与接力（作者实测 RTL8852BE + Tahoe 26.7.3 双向传输）。"
                "是预览版，务必留一个能引导当前 EFI 的 U 盘。"
                "选中后自动按上述要求注入 EFI（含 IOSkywalkFamily / IO80211FamilyLegacy / "
                "AMFIPass 三个依赖 kext）。",
    },
    "airportrtw": {
        "title": "AirportRTW · Realtek RTW88 Wi-Fi（Wi-Fi 4/5 老卡）",
        "project": "https://github.com/souissiak1-maker/AirportRTW",
        "vendor": "realtek",
        # RTW88 系列（Wi-Fi 4/5）。和上面的 airportrtw89（Wi-Fi 6/7）是两套后端，
        # 这里只放 RTW88 的 PCI ID；Realtek 有线卡同属 10EC，故严格白名单、不按名称兜底。
        "ids": {
            "C822", "C82F",              # RTL8822CE（MateBook 13 2020 锐龙版等）
            "B822",                      # RTL8822BE
            "C821", "B821",              # RTL8821CE
            "8821",                      # RTL8821AE
            "8812",                      # RTL8812AE
            "8814",                      # RTL8814AE
            "D723",                      # RTL8723DE
        },
        "name_hints": (),                # 故意为空：Realtek 只能认 PCI ID，名称兜底会误伤以太网
        "tested": True,
        "macos": "Sonoma 14 / Sequoia 15.2+ / Tahoe 26（Tahoe 为实验性原生前端）",
        "packages": [
            {
                "name": "AirportRTW-Tahoe-Release.zip",
                "url": _REL_RTW88 + "AirportRTW-Tahoe-Release.zip",
                "sha256": "0ea85ab1558b9dbb61d8af1611fa8cad64bddbe2dcd732d92eb848801a737d93",
                "macos": "Tahoe 26.x（实验性）", "primary": True,
            },
            {
                "name": "AirportRTW-Sequoia-Release.zip",
                "url": _REL_RTW88 + "AirportRTW-Sequoia-Release.zip",
                "sha256": "c34945ff6558bfa226be5398a4e97b8677e4280a9351b65fbcebc355f1521099",
                "macos": "Sequoia 15.2+", "primary": True,
            },
            {
                "name": "AirportRTW-Sonoma14.4-Release.zip",
                "url": _REL_RTW88 + "AirportRTW-Sonoma14.4-Release.zip",
                "sha256": "f69f70e62b3c49ad782c8864829edf83836915bfaf57a3115708901c4d419c3a",
                "macos": "Sonoma 14.4+", "primary": True,
            },
        ],
        "install": (
            "一个 AirportRTW.kext 内含 RTW88/RTW89 两套后端，按 PCI ID 自动选；"
            "本条目只针对 RTW88 老卡（含 RTL8822CE），与 airportrtw89 二选一，别同时装",
            "Kernel → Add 顺序：Lilu → AMFIPass → AirportRTW；"
            "再把 Misc → Security → SecureBootModel 设为 Disabled",
            "Sonoma 及更早：原生 AirPort 界面；Sequoia 15.2+ / Tahoe 26 走实验性原生前端。"
            "按项目 README，全程只需 Lilu → AMFIPass → AirportRTW，不需要 OCLP 旧 Wi-Fi 栈，"
            "也不需要额外 Block 规则（与 airportrtw89 不同），SecureBootModel 必须 Disabled",
            "仅 PCIe 卡；USB/SDIO 版不支持。隔空投送/AWDL 在旧卡上不保证可用。"
            "Tahoe 属实验性，务必留一个能引导当前 EFI 的 U 盘",
        ),
        "note": "补上项目原先缺失的 RTW88（Wi-Fi 4/5）老卡支持——"
                "MateBook 13 2020 锐龙版的 RTL8822CE（10EC-C822）此前在网卡驱动页无任何方案。"
                "由 Linux rtw88 移植，系统 Wi-Fi 菜单原生可用；"
                "同门的 Feixiao 仓库已下线，故选用仍在维护的 AirportRTW。选中后自动按上述要求注入 EFI。",
    },
    "mtkwireless": {
        "title": "MtkWireless · MediaTek MT792x Wi-Fi + 隔空投送",
        "project": "https://github.com/Dino-VN/MtkWireless",
        "vendor": "mediatek",
        "ids": {
            "0616", "7922", "7961", "0608",  # MT7922/RZ616、MT7922、MT7921、MT7921K/RZ608
        },
        # MediaTek 卡名各异（RZ616 / MT7922 / MediaTek Wi-Fi 6E 等），允许名称兜底。
        "name_hints": (
            "mt7922", "mt7921", "rz616", "rz608", "mediatek", "mtk wireless",
        ),
        "tested": True,
        "macos": "仅 Tahoe 26（MtkWirelessWifi.kext 用 macOS 26 的 Skywalk 栈，老系统勿装）",
        "packages": [
            {
                "name": "MtkWireless-1.1.3-RELEASE.zip",
                "url": _REL_MTK + "MtkWireless-1.1.3-RELEASE.zip",
                # sha256 来自上游 GitHub Release 资产 digest（v1.1.3）。
                "sha256": "1e6a2403a58ea630521b77f9d054e67d9a078f6188d9d1eee532a78d0ddaf65b",
                "macos": "Tahoe 26", "primary": True,
            },
        ],
        "install": (
            "把包内 MtkWirelessWifi.kext 与 MtkWirelessBT.kext 放进 EFI/OC/Kexts，"
            "Kernel → Add 顺序必须是 Lilu → BlueToolFixup（MinKernel 21.0.0）→ "
            "MtkWirelessWifi（MinKernel 25.0.0 / MaxKernel 25.99.99）→ MtkWirelessBT；"
            "Wi-Fi 本身不需要 Lilu，蓝牙 kext 才依赖 Lilu + BlueToolFixup",
            "必须移除其它 Wi-Fi kext：itlwm / AirportItlwm / SimpleBCM / AirPort_RTW89 "
            "以及任何禁用 Wi-Fi 设备的 SSDT，同一张卡只能有一套驱动",
            "原生 Wi-Fi 菜单、隔空投送、接力均可用；默认开 AWDL。"
            "可选 boot-args：-amtk_he=0 关 802.11ax、-amtk_awdl=0 关隔空投送",
            "R9000P 2022 的 MT7922/RZ616 是 14C3-0616（4c3,616）；"
            "只在 Tahoe 26 实测，务必先在备份 EFI 上测试",
        ),
        "note": "从 Linux MediaTek 驱动移植的原生 Wi-Fi 方案，系统设置与 Wi-Fi 菜单像真 Mac；"
                "v1.1.3 修复了 MT7922 的 deaf-RX、S3 睡眠掉电恢复与隔空投送稳定性。"
                "仅支持 Tahoe 26，且 GitHub 仓库明确不支持 macOS 27。"
                "选中后自动按上面步骤注入 EFI，并留一个能引导当前 EFI 的 U 盘。",
    },
}


def _split_id(device_id):
    """归一 VVVV-DDDD / VVVV:DDDD / 裸 DDDD 为 (vendor, pid)。"""
    parts = [p.strip().upper() for p in str(device_id or "").replace(":", "-").split("-") if p.strip()]
    if len(parts) >= 2 and len(parts[0]) == 4 and len(parts[1]) == 4:
        return parts[0], parts[1]
    if len(parts) == 1 and len(parts[0]) == 4:
        return "", parts[0]
    return "", ""


def _vendor(name, device_id):
    """从报告的 Device ID（如 8086-2723 / 8086:2723）取 vendor，取不到就用名称兜底。"""
    prefix, _ = _split_id(device_id)
    if prefix in _VENDOR.values():
        return prefix
    low = str(name or "").lower()
    if "broadcom" in low or "bcm43" in low:
        return _VENDOR["broadcom"]
    if "intel" in low and ("wireless" in low or "wi-fi" in low or "ax2" in low):
        return _VENDOR["intel"]
    if any(k in low for k in ("mediatek", "mt7922", "mt7921", "rz616", "rz608")):
        return _VENDOR["mediatek"]
    return ""


def _pid(device_id):
    return _split_id(device_id)[1]


def detect(hardware_report):
    """返回 {driver_key: [网卡名, ...]}，只列命中的驱动，按 DRIVERS 顺序。

    Network 里的以太网 / 蓝牙不算 Wi-Fi；Intel 的 AX 系列与 Broadcom 的 BCM43 系列
    才命中。ForbiddenItlwm 与 AirportIntel 会同时命中同一张 Intel 卡——这是有意的，
    它们互为替代方案，界面里也提示二选一。
    """
    found = {}
    cards = []
    for name, props in (hardware_report.get("Network") or {}).items():
        if not isinstance(props, dict):
            continue
        low = str(name).lower()
        # "Wireless LAN" 是 Wi-Fi 的标准叫法，里面含 "lan"；旧逻辑只要名字里
        # 有 "lan" 就当以太网排除，把 RTL8822CE 的 "Realtek 8822CE Wireless LAN
        # 802.11ac PCI-E NIC" 误杀。真实机器上报的正是这个名字。改为：明确的
        # Wi-Fi 特征词（wireless / wi-fi / wifi / 802.11）优先，命中则跳过
        # "lan" 这一条排除词；其它以太网关键词（ethernet/gbe/rtl8111…）照常排除。
        is_wifi = any(k in low for k in ("wireless", "wi-fi", "wifi", "802.11"))
        if any(bad.lower() in low for bad in _NOT_WIFI if not (bad.lower() == "lan" and is_wifi)):
            continue
        cards.append((name, _vendor(name, props.get("Device ID")), _pid(props.get("Device ID")), low))

    for key, spec in DRIVERS.items():
        hit = []
        # Realtek 的无线和有线同为 10EC，只允许 PCI ID 白名单命中，不做名称兜底。
        allow_names = spec["vendor"] != "realtek"
        for name, vendor, pid, low in cards:
            if vendor != _VENDOR[spec["vendor"]]:
                continue
            named = any(h.lower() in low for h in spec["name_hints"]) if allow_names else False
            if pid in spec["ids"] or named:
                hit.append(name)
        if hit:
            found[key] = hit
    return found


def macos_major(macos):
    """把引擎传入的 Darwin 版本换成 macOS 营销主版本（两者都能接受）。

    STAY 引擎全程用 Darwin 版本：25=Tahoe 26、24=Sequoia 15、23=Sonoma 14、
    26=GoldenGate 27。之前这里直接取第一段拿去对比 26/15/14，导致 Tahoe
    的 25.99.99 一个包都选不中（Intel / RTW88 / MTK 全部静默失效）。
    界面偶尔也会直接传营销版本，故两种格式都兼容。
    """
    text = str(macos or "").strip()
    parts = text.split(".")
    if not parts or not parts[0].isdigit():
        return ""
    value = int(parts[0])
    second = parts[1] if len(parts) > 1 else ""
    # 引擎传 Darwin（25.99.99 / 24.0.0）；测试与界面偶尔传营销版（26.7.3 / 26.2）。
    # 引擎选大版本时会把次要版本填 99，这是最可靠的判别位。
    if second == "99" or 17 <= value <= 25:
        return {22: "13", 23: "14", 24: "15", 25: "26", 26: "27"}.get(value, "")
    return str(value) if str(value) in ("13", "14", "15", "26", "27") else ""


def recommend_packages(detected, macos):
    """按目标 macOS 主版本挑出该用的那组包（主 kext + 配套 BTLEAdvFixup）。"""
    major = macos_major(macos)

    recommended = {}
    for key in detected:
        wanted = []
        for package in DRIVERS[key]["packages"]:
            tag = package["macos"]
            if key == "forbiddenitlwm":
                if str(major) == "26" and "Tahoe" in tag:
                    wanted.append(package["name"])
                elif str(major) == "15" and "Sequoia" in tag:
                    wanted.append(package["name"])
                elif str(major) == "14" and "Sonoma" in tag:
                    wanted.append(package["name"])
            elif key == "airportintel" and str(major) == "14":
                wanted.append(package["name"])
            elif key == "airportrtw":
                # RTW88 老卡按 macOS 主版本挑专属包（和 ForbiddenItlwm 同策略）
                if str(major) == "26" and "Tahoe" in tag:
                    wanted.append(package["name"])
                elif str(major) == "15" and "Sequoia" in tag:
                    wanted.append(package["name"])
                elif str(major) == "14" and "Sonoma" in tag:
                    wanted.append(package["name"])
            elif key == "mtkwireless" and str(major) == "26":
                wanted.append(package["name"])
            elif key in ("simplebcm", "airportrtw89"):
                wanted.append(package["name"])
        if wanted:
            recommended[key] = wanted
    return recommended


def describe(detected, macos=None):
    """导出给界面的结果：网卡名、版本对应、驱动包（含 SHA-256）、安装步骤、风险提示。"""
    recommended = recommend_packages(detected, macos)
    result = []
    for key in DRIVERS:
        if key not in detected:
            continue
        spec = DRIVERS[key]
        result.append({
            "key": key,
            "title": spec["title"],
            "project": spec["project"],
            "cards": list(detected[key]),
            "tested": spec["tested"],
            "macos": spec["macos"],
            "packages": [dict(p) for p in spec["packages"]],
            "recommended": recommended.get(key, []),
            "install": list(spec["install"]),
            "note": spec["note"],
        })
    return result


def options(detected, macos=None):
    """给「自定义选项 → 网卡驱动」子页的完整方案清单（含未命中的，供用户主动选）。

    每个方案都列出：是否匹配当前网卡、命中名称、支持的 macOS、推荐包、下载入口、
    安装步骤和风险提示。界面据此画成可选卡片；用户选了哪个，就按哪个的推荐包与步骤安装。
    只要报告里网卡 vendor 对得上就标 matched=True（例如 Intel 卡会同时匹配
    ForbiddenItlwm 与 AirportIntel，二者互斥，由界面与说明提示二选一）。
    """
    recommended = recommend_packages(detected, macos)
    result = []
    for key, spec in DRIVERS.items():
        result.append({
            "key": key,
            "title": spec["title"],
            "project": spec["project"],
            "matched": key in detected,
            "cards": list(detected.get(key, [])),
            "vendor": spec["vendor"],
            "tested": spec["tested"],
            "macos": spec["macos"],
            "packages": [dict(p) for p in spec["packages"]],
            "recommended": recommended.get(key, []),
            "install": list(spec["install"]),
            "note": spec["note"],
        })
    return result
