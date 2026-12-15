#!/usr/bin/env python3
"""OpCore-Simplify 之外的无线网卡 / 隔空投送驱动层（可选，不改上游一行代码、不自动改 EFI）。

覆盖八个项目：

    laobamac/SimpleBCM            Broadcom Wi-Fi（Sonoma 14 / Sequoia 15 / Tahoe 26 / GoldenGate 27）
    retropineaple/ForbiddenItlwm  Intel Wi-Fi 6/6E + AirDrop（Sonoma 14.8.9 / Sequoia 15.8.x / Tahoe 26.7.x）
    Kaixi2004/AirportIntel        Intel Wi-Fi + AirDrop（仅 Sonoma 14.8.9，基于 ForbiddenItlwm）
    Ersiter/Eric-AirportItlwm     Intel Wi-Fi 7（BE200/BE201，6GHz/WPA3/320MHz）
    FranciumOS-org/AirPort_RTW89  Realtek RTW89 Wi-Fi 6/6E/7 + AirDrop（Sequoia 15 / Tahoe 26）
    xnpty/RTLAirLink              Realtek RTW89（Tahoe 26，捆绑依赖栈，隔空投送实测）
    souissiak1-maker/AirportRTW   Realtek RTW88/RTW89 全系（含 Wi-Fi 4/5 老卡）
    watchthelight-labs/WTLWireless MediaTek MT7925 Wi-Fi 7（14C3）

为什么这里不像 gpu_drivers 那样自动写 config.plist：

    1. 这些驱动都是"替换"OpCore 自己选好的 Wi-Fi kext（AirportItlwm / itlwm /
       AirPortBrcmNIC-Tahoe / IOSkywalkFamily），不是补一张 OpCore 判为不支持的卡。
       自动替换会推翻 OpCore 的 kext 依赖与冲突组判定，违背"EFI 照搬 OpCore"的原则。
    2. ForbiddenItlwm 每个 macOS build 用一份专属 kext，SimpleBCM 要删 Kernel Block、
       禁用三条独立 Add；这些改动一旦和目标系统的 build 对不上就会开不了机。
    3. 三个项目都明确要求先在 U 盘上用备份 EFI 测试，且不能在系统升级前保留启动参数。

所以本层只做三件事：按硬件报告识别网卡、导出驱动包下载入口（含 SHA-256）、
给出与项目 README 一致的手动安装步骤和版本对应。 EFI 全程仍由 OpCore-Simplify 原样生成。
"""

import os
import re
import sys

# 硬件报告里 "Device ID": "8086-2723" → vendor 前缀；网卡名是 Network 字典的键。
# Broadcom / Intel 之外（Realtek 等）不命中，OpCore 照常处理。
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
_REL_ERIC = "https://github.com/Ersiter/Eric-AirportItlwm/releases/download/FIX31-20261109/"
_REL_RTLAIR = "https://github.com/xnpty/RTLAirLink/releases/download/v1.1.0/"
_REL_WTLWIFI = "https://github.com/watchthelight-labs/WTLWireless/releases/download/0.15.5/"
_REL_AIRPORTRTW = "https://github.com/souissiak1-maker/AirportRTW/releases/download/V2.3.3/"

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
                "本工具不自动改 EFI，请在备份 EFI 上按包内 fragment 手动合并。",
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
                "是预览版，务必留一个能引导当前 EFI 的 U 盘。本工具不自动改 EFI，请用包内安装器。",
    },
    "ericitlwm": {
        "title": "Eric-AirportItlwm · Intel Wi-Fi 7（BE200）",
        "project": "https://github.com/Ersiter/Eric-AirportItlwm",
        "vendor": "intel",
        # Wi-Fi 7 BE200/BE201 + AX 系列；与 ForbiddenItlwm 互为替代，同一张卡只装一个。
        "ids": {
            "272B", "A840", "7740", "4D40",     # BE200/BE202/BE201、Killer BE1750
            "2725", "2726", "7A70", "7AF0",     # AX210/AX211/AX411
            "51F0", "51F1", "54F0", "7F70", "2729", "7E40",
            "2723", "2720", "02F0", "06F0",     # AX200/AX201/AX1650
        },
        "name_hints": ("BE200", "BE201", "BE202", "BE1750", "AX210", "AX211"),
        "tested": True,
        "macos": "Sonoma 14 / Sequoia 15 / Tahoe 26 / GoldenGate 27",
        "packages": [
            {
                "name": "AirportItlwm-BE200-macOS26-Tahoe-20261109-Fix31-Release.zip",
                "url": _REL_ERIC + "AirportItlwm-BE200-macOS26-Tahoe-20261109-Fix31-Release.zip",
                "sha256": "741171027ad07d03c5c745d93c9251ef129ffdb295d10de20285e9bd24b266f9",
                "macos": "26 Tahoe（26.4 及以后）· 主 kext，固件已内置",
                "primary": True,
            },
            {
                "name": "AirportItlwm-BE200-macOS15-Sequoia-20261109-Fix31-Release.zip",
                "url": _REL_ERIC + "AirportItlwm-BE200-macOS15-Sequoia-20261109-Fix31-Release.zip",
                "sha256": "3951b1aba7d0b4c42ad24b80453165c9d40409920caf6b8737dd5ca7df5adb93",
                "macos": "15 Sequoia（15.4 及以后）· 主 kext，固件已内置",
                "primary": True,
            },
        ],
        "install": (
            "按目标系统选 Tahoe / Sequoia 的 Release 包，解包后把 AirportItlwm.kext 放进 EFI/OC/Kexts，"
            "在 Kernel → Add 里启用（每次只加载一份 Intel 无线驱动）",
            "不要与 OCLP 的 Modern Wireless 根补丁或任何 IO80211 / Skywalk 替换混用；"
            "与 ForbiddenItlwm / AirportIntel 互斥，二选一",
            "需要隔空投送的实验性 AWDL 时加启动参数 -itlawdl；"
            "WPA3-Enterprise、MLO/eMLSR、隔空投送仍在开发中",
            "暂不支持 Wi-Fi 7 的 SC 代（BE211/BE213）；留一份能启动的备份 EFI 再用 U 盘测试",
        ),
        "note": "itlwm 分支，首个把 Wi-Fi 7（802.11be 320MHz）、6GHz、WPA3 SAE/H2E 带到 macOS 的开源驱动；"
                "BE200 在 macOS 26.7.3 实测 6GHz 320MHz 双流 2882 Mbit/s。GPL-2.0，固件随 kext 内置。",
    },
    "rtlairlink": {
        "title": "RTLAirLink · Realtek Wi-Fi + 隔空投送（Tahoe）",
        "project": "https://github.com/xnpty/RTLAirLink",
        "vendor": "realtek",
        "ids": {
            "B852", "B85B",              # RTL8852BE
            "B520",                      # RTL8852BTE
            "C852",                      # RTL8852CE
            "B851",                      # RTL8851BE
            "8852", "A85A",              # RTL8852AE
            "8922", "892B", "892D",      # RTL8922AE / 8922DE
        },
        "name_hints": (),                # Realtek 只认 PCI ID，名称兜底会误伤以太网
        "tested": True,
        "macos": "Tahoe 26（x86_64 / OpenCore 1.0.9 实测）",
        "packages": [
            {
                "name": "RTLAirLink-v1.1.0-x86_64.zip",
                "url": _REL_RTLAIR + "RTLAirLink-v1.1.0-x86_64.zip",
                "sha256": "2ac6794fbfea3ba9d22c7b376a7de8b2127629912db808604578d50ecdabc5cb",
                "macos": "26 Tahoe · 主包，已捆绑 Lilu/IOSkywalkFamily/IO80211FamilyLegacy/AMFIPass",
                "primary": True,
            },
        ],
        "install": (
            "解包后按包内 install-rtlairlink.sh / README 把 kext 集合放进 EFI/OC/Kexts 并写入 Kernel → Add；"
            "包内已捆绑 Lilu、IOSkywalkFamily、IO80211FamilyLegacy、AMFIPass，不要重复加载",
            "移除其他 Realtek 无线驱动（AirPort_RTW89 / AirportRTW），每次只保留一套；"
            "SecureBootModel 设为 Disabled",
            "实测 RTL8852BE：Wi-Fi 6、802.1X 企业网络、隔空投送 65+ MB/s、5GHz WPA3 即时热点、"
            "S3 睡眠唤醒与接力均可用",
            "其他 RTW89 卡（8852BTE/8852CE/8922AE 等）已解锁 AWDL 待社区测试；留备份 EFI 再用 U 盘验证",
        ),
        "note": "与 AirPort_RTW89 同为 Realtek RTW89 方案，但 RTLAirLink 在 Tahoe 26 上捆绑了完整依赖栈、"
                "实测项更多（含隔空投送速率与睡眠唤醒）。GPL-2.0。二者互为替代，不要同时装。",
    },
    "wtlwireless": {
        "title": "WTLWireless · MediaTek Wi-Fi 7（MT7925）",
        "project": "https://github.com/watchthelight-labs/WTLWireless",
        "vendor": "mediatek",
        "ids": {
            "7925",                      # MediaTek MT7925（Filogic 360，PCI 14C3:7925）
            "0717",                      # AMD RZ717（同 MT7925 芯片，AM5 主板）
        },
        "name_hints": ("MT7925", "RZ717", "Filogic"),
        "tested": True,
        "macos": "Tahoe 26.7.1–26.7.3（原生 Wi-Fi 菜单）；其他构建回退命令行前端",
        "packages": [
            {
                "name": "WTLWireless-0.15.5-RELEASE.zip",
                "url": _REL_WTLWIFI + "WTLWireless-0.15.5-RELEASE.zip",
                "sha256": "d91adf4a5bb6e74b65eb555ead08caebd7db1dfb129176e913db3b43c386f80f",
                "macos": "26 Tahoe · 主包，含 WTLWirelessNative + WTLWirelessBt",
                "primary": True,
            },
        ],
        "install": (
            "解包后按包内说明把 WTLWireless.kext（含 Native / Bt 子 kext）装进系统 Auxiliary KC，"
            "不是简单的 EFI 注入",
            "蓝牙需配 BlueToolFixup；Tahoe 还需 WTLLegionBtFix；"
            "原生 Wi-Fi 菜单仅特定 Tahoe 构建可用，其他构建用 mtkwifi 命令行",
            "支持 MT7925（联想 Legion 5 15IAX10 每日测试）与 AMD RZ717；"
            "MT7927/RZ738 需启动参数 mtk7927=1 且从未实机运行",
            "当前仅 WPA2-PSK，无 320MHz / MLO / WPA3；实测下行约 190 Mb/s；留备份 EFI 再测试",
        ),
        "note": "目前唯一支持 MediaTek MT7925 Wi-Fi 7 的 macOS 驱动，填补 14C3 芯片空白。"
                "实测稳定但功能有边界（无 WPA3/MLO）。前身 WTLWifiMenu / WTLMtkBluetooth 已归档合并入本仓库。",
    },
    "airportrtw": {
        "title": "AirportRTW · Realtek RTW88 / RTW89 全系",
        "project": "https://github.com/souissiak1-maker/AirportRTW",
        "vendor": "realtek",
        # RTW89 新卡 + RTW88 老卡（现有 AirPort_RTW89 只覆盖 RTW89）。
        "ids": {
            "B852", "B85B", "8852", "A85A", "C852", "B851",  # RTW89
            "8922", "892B", "892D",
            "8723", "8812", "8814", "8821", "8822",           # RTW88（8723DE/8812AE/8822CE 等）
        },
        "name_hints": (),
        "tested": False,                 # Sequoia/Tahoe 实验性
        "macos": "10.13–14 原生；Sequoia 15 / Tahoe 26 实验性（需 legacy Wi-Fi 栈 + OCLP 根补丁）",
        "packages": [
            {
                "name": "AirportRTW-Tahoe-Release.zip",
                "url": _REL_AIRPORTRTW + "AirportRTW-Tahoe-Release.zip",
                "sha256": "0ea85ab1558b9dbb61d8af1611fa8cad64bddbe2dcd732d92eb848801a737d93",
                "macos": "26 Tahoe · 实验性",
                "primary": True,
            },
            {
                "name": "AirportRTW-Sequoia-Release.zip",
                "url": _REL_AIRPORTRTW + "AirportRTW-Sequoia-Release.zip",
                "sha256": "c34945ff6558bfa226be5398a4e97b8677e4280a9351b65fbcebc355f1521099",
                "macos": "15 Sequoia · 实验性",
                "primary": True,
            },
        ],
        "install": (
            "只在 macOS 10.13–14 原生支持；Sequoia/Tahoe 需 Ventura 13 构建 + 恢复的 legacy Wi-Fi 栈 + OCLP 根补丁",
            "解包后按包内 README 把 kext 放进 EFI/OC/Kexts 并在 Kernel → Add 启用；"
            "不提供隔空投送/AWDL 支持",
            "覆盖 RTW89（RTL8851/8852/8922 系）与 RTW88（RTL8723DE/8812AE/8814AE/8821AE/8821CE/8822BE/8822CE，Wi-Fi 4/5）老卡",
            "与 RTLAirLink / AirPort_RTW89 互斥，同一张卡只装一套；Sequoia/Tahoe 属实验性，务必留备份 EFI",
        ),
        "note": "填补 RTW88 老卡（Wi-Fi 4/5）空白——现有 AirPort_RTW89 / RTLAirLink 只覆盖 RTW89。"
                "原生 Airport 风格界面，但新系统上需 OCLP 根补丁且无隔空投送，属实验性方案。GPL-2.0。",
    },
}


def _vendor(name, device_id):
    """从报告的 Device ID（如 8086-2723）取 vendor，取不到就用名称兜底。"""
    pid = str(device_id or "").strip().upper()
    if "-" in pid:
        prefix = pid.split("-", 1)[0]
        if prefix in _VENDOR.values():
            return prefix
    low = str(name or "").lower()
    if "broadcom" in low or "bcm43" in low:
        return _VENDOR["broadcom"]
    if "intel" in low and ("wireless" in low or "wi-fi" in low or "ax2" in low):
        return _VENDOR["intel"]
    return ""


def _pid(device_id):
    return str(device_id or "").split("-")[-1].strip().upper()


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
        if any(bad.lower() in low for bad in _NOT_WIFI):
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


def recommend_packages(detected, macos):
    """按目标 macOS 主版本挑出该用的那组包（主 kext + 配套 BTLEAdvFixup）。"""
    major = ""
    try:
        major = str(macos).split(".")[0]
    except (TypeError, ValueError):
        pass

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
