#!/usr/bin/env python3
"""OpCore-Simplify 之外的实验性显卡驱动支持层（可选，不改上游一行代码）。

覆盖六个项目，每类硬件只在 OpCore 原生判定「不支持」时才介入：

    InSnh-Gd/Garnet                 AMD Radeon RX 9000（RDNA 4，macOS 26 专用）
    RX4Darwin/AMDRadeonRDNA4.kext   AMD RDNA 4 原生 Metal（RX 9070/9060，Garnet 的替代方案）
    luuumi-dev/nullarc              AMD Radeon 780M / 760M / 740M（Phoenix / Hawk Point, RDNA 3）
    watchthelight-labs/WTLIntelGfx  Intel Core Ultra 核显（Meteor / Arrow Lake，驱动叫 XeGfx）
    yusufklncc/intel-gpu-macos      Intel Arc Battlemage（B580/B570，Xe2 独显）
    b00t0x/WhateverXe               Intel Iris Xe（Tiger / Alder / Raptor Lake）

WhateverXe 已被 OpCore 原生认得（gpu_data.WhateverXeDeviceIDs，kext 与 boot-args 都在上游），
所以这里只把它识别出来给用户看、给出驱动包链接，不改 EFI。

另外两类 OpCore 会把卡标成 (None, None)，最终在 check_gpu_compatibility 里以
「You cannot install macOS without a supported GPU」中止。这里的做法是包一层
check_gpu_compatibility：先让 OpCore 自己跑，再只对命中的卡写回驱动支持的兼容区间，
然后照 OpCore 自己的 _widest_compatibility / _restrict_native_compatibility 重算。
其余判定、kext 选择、EFI 生成全部还是 OpCore 自己的。

build 之后 apply() 才碰 config.plist：nullarc 要求在 OC/Kexts 放 PhxBringup.kext
并改 boot-args / SIP / SecureBootModel；XeGfx / Garnet 的主 kext 都在 macOS 里装，
EFI 层只给 XeGfx 加 boot-arg，Garnet 完全不动（Full-BAR 助手由 Garnet.app 写入）；
WhateverXe 完全不动。所有驱动包下载都走 ocs._robust_fetch 的 gh-proxy 多节点加速。
"""

import os
import re
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def plain(text):
    return _ANSI.sub("", text or "")


def log(message=""):
    sys.stdout.write("{}\n".format(message))
    sys.stdout.flush()


# ── 驱动定义 ────────────────────────────────────────────────────────────────
# compat = (最高 Darwin, 最低 Darwin)，写回硬件报告后交给 OpCore 自己重算区间。
# package = 驱动包元数据，界面照它显示下载入口；sha256 为 None 表示上游未提供。

DRIVERS = {
    "garnet": {
        "title": "Garnet · AMD RDNA 4",
        "project": "https://github.com/InSnh-Gd/Garnet",
        "compat": ("25.99.99", "25.0.0"),       # 仅 macOS 26 Tahoe，验证 build 25G332
        "darwin": "25.99.99",
        "tested": True,
        "vendor": "AMD",
        "ids": {"7590", "7550"},                # RX 9060 XT / RX 9070 系列
        "exclude_ids": {"7551"},                # R9700：安装器 preflight 明确拦截
        "name_hints": ("RX 9060 XT", "RX 9070"),
        "codename_hints": ("Navi 44", "Navi 48", "RDNA 4"),
        "package": {
            "name": "Garnet-0.2.0-RDNA4-macOS26.zip",
            "url": "https://github.com/InSnh-Gd/Garnet/releases/download/v0.2.0/Garnet-0.2.0-RDNA4-macOS26.zip",
            "sha256": "494fc1b5b14290a7d63fb998a267325b4f50ea562190776e825a8bc93e4937a1",
        },
        "kext_package": None,                    # 主 kext 由 Garnet.app 装进系统，不进 EFI/OC/Kexts
        "boot_args": (),                         # 常规使用无需额外 boot-arg
        "csr": None,                             # 安装器会按 AMFI 模式自行处理
        "install": (
            "在目标 Mac 解包 ZIP 并运行 Garnet.app 安装器：Garnet.kext / GarnetAccel.kext 会装入 /Library/Extensions，不放 EFI",
            "若选 Full-BAR (8/16 GiB)，用 Garnet.app → OpenCore Assistant 写入 GarnetPCIBarCompat.kext；Small-BAR 不需要",
            "CA 签名包且 EFI 已有 Lilu + AMFIAnchor 才选 AMFIAnchor 模式，否则安装器用 legacy amfi=0x80",
            "系统更新前加 garnet=0 或先卸载；驱动出错用 release 里的 GarnetRecover.efi 恢复",
        ),
        "note": "仅 macOS 26.x（验证 25G332）；RX 9060 XT (1002:7590) 已真机验证，"
                "RX 9070/GRE (1002:7550) 实验性，R9700 (1002:7551) 安装器不支持；"
                "需要可恢复的独立机器，虚拟机与混合显卡不可用。",
    },
    "nullarc": {
        "title": "nullarc · AMD RDNA 3",
        "project": "https://github.com/luuumi-dev/nullarc",
        "compat": ("25.99.99", "25.0.0"),       # macOS 26 Tahoe 26.6+（实测 26.6.2）
        "darwin": "25.99.99",
        "tested": True,
        "vendor": "AMD",
        "ids": {"15BF", "15C8", "15C9"},         # 780M / 760M / 740M
        "name_hints": ("780M", "760M", "740M"),
        "codename_hints": ("Phoenix", "Hawk Point", "gfx1103"),
        "package": {
            "name": "nullarc-0.4.0-alpha.zip",
            "url": "https://github.com/luuumi-dev/nullarc/releases/download/v0.4.0-alpha/nullarc-0.4.0-alpha.zip",
            "sha256": None,
        },
        "kext_package": {
            "name": "PhxBringup.kext-0.4.0-alpha.zip",
            "url": "https://github.com/luuumi-dev/nullarc/releases/download/v0.4.0-alpha/PhxBringup.kext-0.4.0-alpha.zip",
            "sha256": None,
        },
        "boot_args": ("amfi=0x80", "amfi_get_out_of_my_way=0x1", "-amfipassbeta", "phxdebug=1"),
        "csr": "7F080000",
        "install": (
            "EFI/OC/Kexts 放入 PhxBringup.kext（本工具已自动下载）",
            "boot 后执行 release 里的 sudo ./install.sh --windowserver，再重启两次",
            "外置屏 PHY、VCN 视频解码仍在开发中；睡眠/唤醒只有显示层可用",
        ),
        "note": "只在一台 Firebat U6C（Ryzen 7 H 255）上实测，其它机型未验证；"
                "amfi=0x80 会关掉全系统 library validation，FairPlay 视频不可用。",
    },
    "xegfx": {
        "title": "XeGfx · Intel Core Ultra / Arc",
        "project": "https://github.com/watchthelight-labs/WTLIntelGfx",
        "compat": ("25.99.99", "24.0.0"),       # Arrow Lake 实测 Tahoe；Meteor Lake 实测 Sequoia
        "darwin": "25.99.99",
        "tested": True,
        "vendor": "Intel",
        # 这些是 OpCore 不认的 Xe-LPG / Xe-HPG。Tiger/Alder/Raptor 走下面的 WhateverXe。
        "ids": {
            "7D67", "7D51", "7DD1", "7D41",     # Arrow Lake
            "7D55", "7DD5", "7D45", "7D40",     # Meteor Lake
            "56A0", "56A1", "5690",             # Arc Alchemist
        },
        "name_hints": (),
        "codename_hints": ("Meteor Lake", "Arrow Lake", "Alchemist"),
        "package": {
            "name": "XeGfx-0.0.48.zip",
            "url": "https://github.com/watchthelight-labs/WTLIntelGfx/releases/download/v0.0.48/XeGfx-0.0.48.zip",
            "sha256": "55735d7ea6347ea371892dcdb338182d9d4dae32a5f0d0c0a072d02a39294d95",
        },
        # 0.0.48 之后单独发布的内屏 framebuffer kext：修任意 GGTT base 的硬件光标 + boot guard 计数
        "extra_packages": (
            {
                "name": "XeGfxIntelFB-0.10.zip",
                "url": "https://github.com/watchthelight-labs/WTLIntelGfx/releases/download/xeintelfb-0.10/XeGfxIntelFB-0.10.zip",
                "sha256": "9b722d8a6b5159caebb269e8d753cb11b4b0c02d48d18634b9375bb1f875b2ea",
            },
        ),
        "kext_package": None,                    # 走 Auxiliary KC，不进 EFI/OC/Kexts
        "boot_args": ("xegfx.nvram_trace=0",),   # 上游实测：关掉 NVRAM trace 后长时间运行稳定得多
        "csr": None,                             # 沿用 OpCore 的 csr（Tahoe 的 030A0000 已允许第三方 kext）
        "install": (
            "主 kext 不进 EFI/OC/Kexts：解包 XeGfx-0.0.48.zip 后在 macOS 里 sudo tools/install.sh 装入 Auxiliary KC",
            "内屏另装 XeGfxIntelFB-0.10.zip：解包后 sudo ./install.sh 装入 Auxiliary KC（自带 uninstall.sh 和 SHA256SUMS）",
            "启动后 sudo kmutil load -b org.watchthelight.XeGfx，再由 sysctl debug.xegfx_stage=1 逐级起卡（stage 1-4 见项目 README）",
            "桌面需要 XeGfxAccel + Metal 插件；Arc 不在 bus 0 时加 xegfx.pci_scan_all=1；长期运行建议 xegfx.nvram_trace=0（引擎已写 boot-arg）",
        ),
        "note": "仍是测试驱动（XeGfx 0.0.48 / XeGfxIntelFB 0.10）：Arrow Lake 7D67 在 Tahoe 26.7 上实测数小时，"
                "Meteor Lake 7D55 在 Sequoia 上有测试者报告；XeGfxIntelFB 只解决内屏 framebuffer 与硬件光标，"
                "需配合主 kext 使用，驱动不会开机自动加载；Lunar Lake / Battlemage 需要 xe 驱动，暂不支持。",
    },
    "lisuan": {
        "title": "Lisuan · 砺算 LX 7G100",
        "project": "https://github.com/vfishv/LisuanMacOSx86Driver",
        "compat": ("24.99.99", "24.0.0"),       # 仅 macOS 15 Sequoia（实测 15.7.9 / 24G830）
        "darwin": "24.99.99",
        "tested": True,
        "vendor": "Lisuan",
        "ids": {"5006"},                        # PCI 4c54:5006，LX 7G100 创始版
        "name_hints": ("LX 7G100", "7G100", "砺算"),
        "codename_hints": (),
        "package": {
            "name": "Lisuan7G100-macOS15-x86_64-v1.3.19.tar.gz",
            "url": "https://github.com/vfishv/LisuanMacOSx86Driver/releases/download/v1.3.19/Lisuan7G100-macOS15-x86_64-v1.3.19.tar.gz",
            "sha256": "1d2c9d6e4829ff436729d17beb0ab0957388c7502dd942e9f1e1f24a9d189251",
        },
        "kext_package": None,                    # 驱动栈在 macOS 内安装，不进 EFI/OC/Kexts
        "boot_args": ("amfi=0x80", "amfi_get_out_of_my_way=0x1"),
        "csr": "7F080000",                       # 与 NullMoth 同类：需放宽 AMFI 加载第三方 kext
        "install": (
            "在目标 Mac 解包 tar.gz，按仓库 how2Build.md 编译并安装 LsDRM/LsGopFB/LsAccel 等 kext",
            "OpenCore boot-args 需含 amfi=0x80 amfi_get_out_of_my_way=0x1（本工具已写入）",
            "需从砺算官方驱动中心下载 libvulkan_gf.so / libSC.so，仓库不含闭源二进制",
            "强烈建议留一张免驱 AMD 亮机卡备用，内核驱动崩溃时可进桌面排查",
        ),
        "note": "仅 macOS 15 Sequoia（实测 15.7.9）；PCI 4c54:5006（LX 7G100 创始版，48CU/12GB）。"
                "Metal 3 / Vulkan 1.3 可用但有已知显示撕裂/分辨率切换问题；"
                "PolyForm Noncommercial 协议，仅非商业使用；alcid 无关。",
    },
    "amdradeon4": {
        "title": "AMDRadeonRDNA4 · AMD RDNA 4（原生 Metal）",
        "project": "https://github.com/RX4Darwin/AMDRadeonRDNA4.kext",
        "compat": ("25.99.99", "26.0.0"),       # 仅 macOS 26 Tahoe（主测 26.6.2）
        "darwin": "25.99.99",
        "tested": True,
        "vendor": "AMD",
        "ids": {"7550", "7590", "7551"},        # RX 9070 XT/9070/GRE、RX 9060 XT、R9700
        "name_hints": ("RX 9070", "RX 9060", "R9700"),
        "codename_hints": ("Navi 48", "Navi 44", "RDNA 4"),
        "package": {
            "name": "AMDRadeonRDNA4-0.5.5-RELEASE.zip",
            "url": "https://github.com/RX4Darwin/AMDRadeonRDNA4.kext/releases/download/v0.5.5/AMDRadeonRDNA4-0.5.5-RELEASE.zip",
            "sha256": "7e58c5cda03804e8b092b9afa4962bd9e7cc1a6631353a074b54f22e12b62c76",
        },
        "kext_package": None,                    # 随 installer 装进系统 Auxiliary KC
        "boot_args": (),
        "csr": "03000000",                       # 需放宽 AMFI/ISS，详见包内 README
        "install": (
            "解包 RELEASE.zip，按包内 README 用安装脚本把 AMDRadeonRDNA4.kext 与 Metal 驱动装进系统（不进 EFI/OC/Kexts）",
            "在 OpenCore 里设 csr-active-config=03000000 并按需放宽 AMFI；保留可启动的备份 EFI",
            "内屏/外接 DP+HDMI 均支持，含 HDR10/FreeSync/HiDPI；H.264/HEVC/AV1/VP9 硬解硬编已启用",
            "与 Garnet 是同一批 RDNA 4 卡的两种替代方案，二者只能选一，不要同时装",
        ),
        "note": "BSD-3-Clause；原生 Metal（自带 AMDRadeonRDNA4MTLDriver.bundle，非虚拟 GPU）。"
                "RX 9070 XT/9070 已实测，9060 XT 有用户实测；R9700 与部分 rev 仍待验证。"
                "本驱动是系统级安装，EFI 层只写兼容区间。",
    },
    "intelxe2": {
        "title": "IntelXe · Intel Arc Battlemage（Xe2 独显）",
        "project": "https://github.com/yusufklncc/intel-gpu-macos-driver",
        "compat": ("25.99.99", "24.0.0"),       # Tahoe 26 已测；Sequoia 15 同源构建未复测
        "darwin": "25.99.99",
        "tested": True,
        "vendor": "Intel",
        "ids": {"E20B", "E20C", "E211", "E212"}, # Arc B580/B570、Pro B60/B50（BMG-G21）
        "name_hints": ("Arc B580", "Arc B570", "Arc Pro B60", "Arc Pro B50"),
        "codename_hints": ("Battlemage", "BMG-G21"),
        "package": {
            "name": "intel-gpu-macos-driver-0.1.8-tahoe.zip",
            "url": "https://github.com/yusufklncc/intel-gpu-macos-driver/releases/download/v0.1.8/intel-gpu-macos-driver-0.1.8-tahoe.zip",
            "sha256": "0e7d2d85851ad48e8164227ba1e0054f683847ba606bbdfc869c117ccd5ddcf3",
        },
        "kext_package": None,                    # 由 IntelXe Manager 装进系统
        "boot_args": (),
        "csr": None,
        "install": (
            "下载 0.1.8-tahoe.zip 与同页的 IntelXe-Manager-0.1.8.zip；用 Manager 安装（它会先验 sha256 签名）",
            "需放宽 SIP/AMFI、Above 4G decoding 与 Resizable BAR 开启；只支持 x86_64 + OpenCore",
            "当前仅支持单台 DisplayPort 显示器，第二屏暂不支持；Apple Silicon 不适用",
            "与 XeGfx 覆盖的是不同硬件：XeGfx 管 Core Ultra 核显，本驱动管 Arc Battlemage 独显",
        ),
        "note": "实验性：作者仅在 Arc B580(Sequoia→Tahoe 26.7.1) 实机验证，B570 有用户报告可用，"
                "Pro B60/B50 同芯片但未测；基于 Linux xe + Mesa ANV + Metal-on-Vulkan，"
                "Metal/OpenCL 约同卡 Windows 的 83-87%，含 VideoToolbox H.264/HEVC/AV1 编解码。"
                "PolyForm Noncommercial 许可，仅非商业使用；安装失败可用备份 EFI 恢复。",
    },
    "whateverxe": {
        "title": "WhateverXe · Intel Iris Xe",
        "project": "https://github.com/b00t0x/WhateverXe",
        "compat": None,                          # OpCore 原生判定，不覆盖
        "darwin": None,
        "tested": True,
        "vendor": "Intel",
        "ids": None,                             # 运行时取 OpCore 的 gpu_data.WhateverXeDeviceIDs
        "name_hints": (),
        "codename_hints": (),
        "package": {
            "name": "WhateverXe-0.9.0-RELEASE.zip",
            "url": "https://github.com/b00t0x/WhateverXe/releases/download/0.9.0/WhateverXe-0.9.0-RELEASE.zip",
            "sha256": "cd360df8065b0a4a2ee360885f3b4eff20736e8a9a4dccc229e9bafc14c33e28",
        },
        "kext_package": None,                    # OpCore 自己下载 WhateverXe.kext
        "boot_args": (),                         # OpCore 自己写 -allow3d -disablegfxfirmware -igfxdvmt
        "csr": None,
        "install": (
            "OpCore 已经自动选中 WhateverXe.kext 并写好 boot-args，EFI 无需再改",
            "进系统后安装 WhateverXe Graphics pkg：https://github.com/b00t0x/WhateverXe-Graphics/releases",
            "并装 AMFIAnchor + AMFIAnchorInjector.kext；WhateverGreen 与 WhateverXe 不能同时启用",
        ),
        "note": "Tiger Lake / Alder Lake / Raptor Lake 已在 Big Sur 至 Tahoe 上实测；"
                "Meteor Lake（Xe-LPG）明确不支持，要走 XeGfx。",
    },
}


def _pid(gpu):
    """报告里的 '1002-15BF' → '15BF'。"""
    return str(gpu.get("Device ID") or "").split("-")[-1].strip().upper()


# OpCore 未加载时的后备：与 Scripts/datasets/gpu_data.py 的 WhateverXeDeviceIDs 一致
# （Tiger Lake / Alder Lake / Raptor Lake，60 个 ID）。加载后一律以上游的表为准。
_WHATEVERXE_FALLBACK = set("""
4626 4628 462A 4680 4682 4688 468A 468B 4690 4692 4693
46A0 46A1 46A2 46A3 46A6 46A8 46AA 46B0 46B1 46B2 46B3 46C0 46C1 46C2 46C3
46D0 46D1 46D2 46D3 46D4
9A40 9A49 9A59 9A60 9A68 9A70 9A78 9AC0 9AC9 9AD9 9AF8
A720 A721 A780 A781 A782 A783 A788 A789 A78A A78B A7A0 A7A1 A7A8 A7A9 A7AA A7AB A7AC A7AD
""".split())


def _whateverxe_ids():
    """优先复用 OpCore 的 ID 表（上游更新自动跟随），没加载时用内置后备。"""
    try:
        from Scripts.datasets import gpu_data  # noqa: PLC0415 - 引擎加载后才可导入
        ids = set(gpu_data.WhateverXeDeviceIDs)
        if ids:
            return ids
    except Exception:  # noqa: BLE001 - 兜底：OpCore 没加载时不影响主流程
        pass
    return _WHATEVERXE_FALLBACK


def detect(hardware_report):
    """返回 {driver_key: [gpu_name, ...]}，只列命中的驱动，按项目顺序排。"""
    found = {}
    gpus = hardware_report.get("GPU") or {}
    wx_ids = _whateverxe_ids()

    for key in ("garnet", "amdradeon4", "nullarc", "xegfx", "intelxe2", "lisuan", "whateverxe"):
        spec = DRIVERS[key]
        ids = wx_ids if key == "whateverxe" else spec["ids"]
        if not ids:
            continue
        hit = []
        for name, gpu in gpus.items():
            if str(gpu.get("Manufacturer") or "").lower() != spec["vendor"].lower():
                continue
            pid = _pid(gpu)
            if pid in spec.get("exclude_ids", ()):
                continue
            codename = str(gpu.get("Codename") or "")
            named = any(h.lower() in str(name).lower() for h in spec["name_hints"])
            coded = any(h.lower() in codename.lower() for h in spec["codename_hints"])
            if pid in ids or named or (spec["vendor"] == "AMD" and coded):
                hit.append(name)
        if hit:
            found[key] = hit
    return found


def native(detect_result, key):
    """OpCore 是否已经原生支持该驱动覆盖的硬件（WhateverXe 是）。"""
    return key == "whateverxe" and bool(detect_result.get("whateverxe"))


def install_gpu_pass(checker, state, detected):
    """包装 check_gpu_compatibility：只对命中驱动且 OpCore 判为不支持的卡写回兼容区间。

    OpCore 在「所有 GPU 都不支持」时会 exit_program()；如果驱动救回了其中一张，
    这次 SystemExit 就不再抛出。兼容区间用 OpCore 自己的函数重算，不另写一套。
    """
    actionable = {k: v for k, v in detected.items() if k != "whateverxe"}
    if not actionable:
        return

    original = checker.check_gpu_compatibility

    def wrapped():
        exited = None
        try:
            original()
        except SystemExit as exc:  # OpCore 的 utils.exit_program()
            exited = exc

        marked = []
        gpus = checker.hardware_report.get("GPU") or {}
        for key, names in actionable.items():
            compat = DRIVERS[key]["compat"]
            for name in names:
                gpu = gpus.get(name)
                if gpu is None:
                    continue
                current = gpu.get("Compatibility")
                if current and current[0]:
                    continue  # OpCore 本来就支持这张卡，不覆盖它的判定
                gpu["Compatibility"] = compat
                gpu.pop("OCLP Compatibility", None)
                gpu["Codename"] = gpu.get("Codename") or "{} driver".format(DRIVERS[key]["title"])
                marked.append(name)

        state["marked"] = sorted(set(marked))
        if marked:
            compat = checker._widest_compatibility(  # noqa: SLF001 - 照 1401 的用法调 OpCore 自己的函数
                g.get("Compatibility") for g in gpus.values())
            checker._restrict_native_compatibility(compat)  # noqa: SLF001
        elif exited is not None:
            raise exited

    checker.check_gpu_compatibility = wrapped


def suggested_darwin(detected):
    """这些驱动没装之前系统里没有对应 GPU 驱动，默认停在驱动实测最久的版本。"""
    for key in ("garnet", "amdradeon4", "nullarc", "xegfx", "intelxe2", "lisuan"):
        if detected.get(key):
            return DRIVERS[key]["darwin"]
    return None


# ── build 之后写 config.plist ───────────────────────────────────────────────

def _fetch(url, dest, log_fn, sha256=None):
    """下载驱动 kext 包；走 ocs 的 gh-proxy 多节点加速，失败只警告不中断 EFI。"""
    try:
        # ocs.py 在 run() 里才 import 本模块，这里延迟 import 避免循环依赖。
        from ocs import _robust_fetch  # noqa: PLC0415
    except ImportError:
        _robust_fetch = None

    if _robust_fetch is not None:
        try:
            if _robust_fetch(url, dest, sha256):
                return True
        except Exception as exc:  # noqa: BLE001
            log_fn("  [显卡驱动] 加速下载异常：{}".format(exc))
        return False

    # 独立运行本模块时的兜底（正常引擎流程不会走到这里）。
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "HackintoshTool"})
        with urllib.request.urlopen(request, timeout=60) as response, open(dest + ".part", "wb") as handle:
            while True:
                chunk = response.read(1 << 16)
                if not chunk:
                    break
                handle.write(chunk)
        os.replace(dest + ".part", dest)
        return True
    except Exception as exc:  # noqa: BLE001 - 网络问题不能让 EFI 生成失败
        log_fn("  [显卡驱动] 下载 {} 失败：{}（请手动放入 EFI/OC/Kexts）".format(os.path.basename(dest), exc))
        try:
            os.remove(dest + ".part")
        except OSError:
            pass
        return False


def _normalize_zip_name(name):
    """统一 zip 条目分隔符与 ./ 前缀，避免检测与解压判断不一致。"""
    return name.replace("\\", "/").lstrip("./")


def _install_kext_from_zip(zip_path, kexts_dir, log_fn):
    """把 release zip 里的 PhxBringup.kext 解到 EFI/OC/Kexts。"""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = [_normalize_zip_name(n) for n in archive.namelist()]
            if not any(n.startswith("PhxBringup.kext/") or "/PhxBringup.kext/" in n for n in names):
                return False
            os.makedirs(kexts_dir, exist_ok=True)
            for member, normal in zip(archive.namelist(), names):
                if normal.startswith("PhxBringup.kext/") or "/PhxBringup.kext/" in normal:
                    archive.extract(member, kexts_dir)
        return os.path.isdir(os.path.join(kexts_dir, "PhxBringup.kext"))
    except Exception as exc:  # noqa: BLE001
        log_fn("  [显卡驱动] 解包 PhxBringup.kext 失败：{}".format(exc))
        return False


def apply(efi_dir, detected, log_fn):
    """在 OpCore 已经生成的 config.plist 上叠加各驱动的 EFI 层要求。"""
    import plistlib  # noqa: PLC0415

    changes = []
    config_path = os.path.join(efi_dir, "OC", "config.plist")
    if not os.path.isfile(config_path) or not detected:
        return {"applied": [], "changes": changes, "kext_downloaded": False}

    with open(config_path, "rb") as handle:
        cfg = plistlib.load(handle)

    def change(rule, before, after, why):
        changes.append({"rule": rule, "before": str(before), "after": str(after), "why": why})

    applied = []
    kext_downloaded = False

    if detected.get("garnet"):
        # 主 kext 由 Garnet.app 装进 Auxiliary KC；EFI 层不主动改，
        # Full-BAR 助手由安装器的 OpenCore Assistant 写入，避免版本错配。
        applied.append("garnet")
        log_fn("  [显卡驱动] Garnet：EFI 无需改动；主驱动由 Garnet.app 装入系统，Full-BAR 请参考兼容性页步骤")

    if detected.get("nullarc"):
        spec = DRIVERS["nullarc"]
        nvram = cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(BOOT_GUID, {})
        args = str(nvram.get("boot-args") or "").split()
        before_args = " ".join(args)
        for arg in spec["boot_args"]:
            if arg not in args:
                args.append(arg)
        nvram["boot-args"] = " ".join(args)
        if nvram["boot-args"] != before_args:
            change("nullarc-boot-args", before_args, nvram["boot-args"],
                   "loads the ad-hoc signed Metal driver into WindowServer")

        nvram["csr-active-config"] = bytes.fromhex(spec["csr"])
        change("nullarc-sip", "", spec["csr"], "nullarc needs SIP lowered to 0x87F")

        security = cfg.setdefault("Misc", {}).setdefault("Security", {})
        security["SecureBootModel"] = "Disabled"
        change("nullarc-secure-boot", "", "Disabled", "ad-hoc signed driver cannot load with Secure Boot on")

        # NVRAM Delete：OpenCore 的真实格式是字符串数组，不是 dict。
        # 旧代码写 setdefault(..., {}) 后 deletes[key]=False，遇到上游已生成的 list
        # 会直接 TypeError 让整个 EFI 生成失败；这里兼容被写坏的历史格式。
        deletes = cfg.setdefault("NVRAM", {}).setdefault("Delete", {}).setdefault(BOOT_GUID, [])
        if isinstance(deletes, dict):
            deletes = [key for key, value in deletes.items() if value]
            cfg["NVRAM"]["Delete"][BOOT_GUID] = deletes
        for key in ("boot-args", "csr-active-config"):
            if key not in deletes:
                deletes.append(key)

        # PhxBringup.kext 不在 OpCore 的 kext_data 里，要自己下载后加进 Kernel/Add
        kexts_dir = os.path.join(efi_dir, "OC", "Kexts")
        package = spec["kext_package"]
        if package:
            zip_path = os.path.join(os.path.dirname(efi_dir), package["name"])
            if not os.path.isfile(zip_path):
                _fetch(package["url"], zip_path, log_fn, package.get("sha256"))
            kext_downloaded = _install_kext_from_zip(zip_path, kexts_dir, log_fn)
        entries = cfg.setdefault("Kernel", {}).setdefault("Add", [])
        # 只有 PhxBringup.kext 真的落地了才写启用条目。下载/解包失败时仍写
        # Enabled=True 会让 OpenCore 去加载一个不存在的文件，可能导致启动失败。
        phx_present = os.path.isdir(os.path.join(kexts_dir, "PhxBringup.kext"))
        if phx_present and not any(e.get("BundlePath") == "PhxBringup.kext" for e in entries):
            entries.append({
                "Arch": "Any",
                "BundlePath": "PhxBringup.kext",
                "Comment": "",
                "Enabled": True,
                "ExecutablePath": "Contents/MacOS/PhxBringup",
                "MaxKernel": "",
                "MinKernel": "25.0.0",
                "PlistPath": "Contents/Info.plist",
            })
            change("nullarc-kext", "", "PhxBringup.kext", "brings up the RDNA3 APU before WindowServer starts")
        elif not phx_present:
            log_fn("  [显卡驱动] PhxBringup.kext 未就位，未写入 Kernel/Add（请手动放入 EFI/OC/Kexts）")

        # SSDT-ALIB 是参考机专用的 USB-C 电源事件修复，不自动放进通用 EFI
        applied.append("nullarc")
        log_fn("  [显卡驱动] nullarc：已写 boot-args / SIP / SecureBootModel / PhxBringup.kext")

    if detected.get("xegfx"):
        spec = DRIVERS["xegfx"]
        nvram = cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(BOOT_GUID, {})
        args = str(nvram.get("boot-args") or "").split()
        before_args = " ".join(args)
        for arg in spec["boot_args"]:
            if arg not in args:
                args.append(arg)
        nvram["boot-args"] = " ".join(args)
        if nvram["boot-args"] != before_args:
            change("xegfx-boot-args", before_args, nvram["boot-args"],
                   "turns off the NVRAM trace that caused long-run panics upstream")
        applied.append("xegfx")
        log_fn("  [显卡驱动] XeGfx：已写 boot-args；kext 请在 macOS 里用 release 的 install.sh 装")

    if detected.get("amdradeon4"):
        # 主 kext 与 Metal 驱动由 RELEASE 包内的安装脚本装进系统 Auxiliary KC；
        # csr/AMFI 由安装器按模式处理，EFI 层不自动写，避免与 nullarc 等驱动的 SIP 值冲突。
        applied.append("amdradeon4")
        log_fn("  [显卡驱动] AMDRadeonRDNA4：EFI 无需改动；按兼容性页步骤在 macOS 里装 kext 与 Metal 驱动")

    if detected.get("intelxe2"):
        # Arc Battlemage 全靠 IntelXe Manager 安装与校验，EFI 层无需改动。
        applied.append("intelxe2")
        log_fn("  [显卡驱动] IntelXe（Battlemage）：EFI 无需改动；用 IntelXe Manager 安装驱动包")

    if detected.get("lisuan"):
        spec = DRIVERS["lisuan"]
        nvram = cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(BOOT_GUID, {})
        args = str(nvram.get("boot-args") or "").split()
        before_args = " ".join(args)
        for arg in spec["boot_args"]:
            if arg not in args:
                args.append(arg)
        nvram["boot-args"] = " ".join(args)
        if nvram["boot-args"] != before_args:
            change("lisuan-boot-args", before_args, nvram["boot-args"],
                   "Lisuan LX 7G100 needs AMFI relaxed to load third-party kexts")
        if spec.get("csr"):
            nvram["csr-active-config"] = bytes.fromhex(spec["csr"])
            change("lisuan-sip", "", spec["csr"], "Lisuan driver needs SIP lowered to load unsigned kexts")
        sec = cfg.setdefault("Misc", {}).setdefault("Security", {})
        if sec.get("SecureBootModel") != "Disabled":
            sec["SecureBootModel"] = "Disabled"
            change("lisuan-secure-boot", "", "Disabled", "ad-hoc signed driver cannot load with Secure Boot on")
        applied.append("lisuan")
        log_fn("  [显卡驱动] Lisuan LX 7G100：已写 boot-args / SIP / SecureBootModel；kext 在 macOS 里按 how2Build.md 装")

    if detected.get("whateverxe"):
        applied.append("whateverxe")
        log_fn("  [显卡驱动] WhateverXe：OpCore 已原生支持，EFI 无需改动")

    with open(config_path, "wb") as handle:
        plistlib.dump(cfg, handle)

    for item in changes:
        log_fn("  [显卡驱动] {}: {}".format(item["rule"], item["after"] or item["before"]))
    return {"applied": applied, "changes": changes, "kext_downloaded": kext_downloaded}


def describe(detected, state):
    """导出给界面的结果：卡名、驱动状态、EFI 改动、驱动包地址。"""
    result = []
    for key in ("garnet", "amdradeon4", "nullarc", "xegfx", "intelxe2", "lisuan", "whateverxe"):
        if key not in detected:
            continue
        spec = DRIVERS[key]
        result.append({
            "key": key,
            "title": spec["title"],
            "project": spec["project"],
            "cards": detected[key],
            "native": native(detected, key),
            "marked": [c for c in state.get("marked", []) if c in detected[key]],
            "tested": spec["tested"],
            "package": spec["package"],
            "install": list(spec["install"]),
            "note": spec["note"],
            "driver": key in state.get("applied", []),
            "changes": [c for c in state.get("gpu_changes", [])
                        if c["rule"].startswith(key + "-")],
        })
    return result


def system_drivers(detected, nvidia_module=None, nvidia_cards=None):
    """必须进入 macOS 才能安装的驱动包，供界面的独立下载器页使用。

    这些包不能注入 EFI：Garnet / XeGfx 的主 kext 要装进 Auxiliary KC，
    WhateverXe Graphics 是系统级 Metal 组件；NullMoth NVIDIA 的 framebuffer /
    加速驱动由 install.sh 装进系统，EFI 里的 boot-args 与 SIP 只是给它铺路。
    matched 只作提示，不限制下载。packages 允许一个驱动带多个文件
    （NVIDIA 主包 + 固件 .run 必须一起下载）。
    """
    result = []

    def add(key, title, project, why, package, install, note, matched_key=None,
            extra_packages=(), matched=False):
        packages = [dict(package)] + [dict(p) for p in extra_packages]
        result.append({
            "key": key,
            "title": title,
            "project": project,
            "why": why,
            "package": packages[0],           # 兼容旧版界面
            "packages": packages,
            "install": list(install),
            "note": note,
            "matched": bool(matched or (matched_key and detected.get(matched_key))),
        })

    # 这些驱动的主驱动都要进系统安装，EFI 里只有一个可选的启动助手或 boot-arg。
    _why = {
        "garnet": "主驱动由 Garnet.app 装入 /Library/Extensions；EFI 只保留可选的 Full-BAR 助手。",
        "amdradeon4": "原生 Metal kext 由 RELEASE 包内安装脚本装入 Auxiliary KC；EFI 无需改动。",
        "nullarc": "EFI/OC/Kexts 只放 PhxBringup.kext 负责启动；WindowServer 驱动要在 macOS 里跑 install.sh --windowserver 才生效。",
        "xegfx": "主驱动要用 release 的 install.sh 装入 Auxiliary KC；EFI 只加 boot-arg。",
        "intelxe2": "IntelXe Manager 会校验 sha256 并把 kext 装入系统；EFI 无需改动。",
        "lisuan": "驱动栈要在 macOS 里编译安装 LsDRM/LsGopFB/LsAccel；EFI 只写 amfi boot-arg 与 SIP。",
    }
    for key in ("garnet", "amdradeon4", "nullarc", "xegfx", "intelxe2", "lisuan"):
        spec = DRIVERS[key]
        add(
            key,
            spec["title"],
            spec["project"],
            _why[key],
            spec["package"],
            spec["install"],
            spec["note"],
            key,
            extra_packages=spec.get("extra_packages", ()),
        )

    add(
        "whateverxe-graphics",
        "WhateverXe Graphics · Intel Iris Xe",
        "https://github.com/b00t0x/WhateverXe-Graphics",
        "EFI 里的 WhateverXe.kext 只负责启动；Metal 图形组件必须装进系统。",
        {
            "name": "WhateverXe-Graphics-0.4.6.pkg",
            "url": "https://github.com/b00t0x/WhateverXe-Graphics/releases/download/v0.4.6/WhateverXe-Graphics-0.4.6.pkg",
            "sha256": "70d5045937c3d34dabf6c5b7faf001bec904f6c64b6c1d4d0d350bea62200933",
        },
        (
            "先确认 EFI 里 WhateverXe.kext 已启用，且没有同时启用 WhateverGreen",
            "把 pkg 拷到目标 Mac，双击安装 WhateverXe-Graphics-0.4.6.pkg 后重启",
            "该版本需配 WhateverXe 0.8.7；安装器会处理 Metal 驱动与依赖",
            "Tiger Lake 已验证 H.264 低延迟编码；Alder Lake 的部分视频路径仍有问题",
        ),
        "与 WhateverXe 0.8.7 配套（Big Sur 至 Tahoe）；Tiger / Alder / Raptor Lake 适用，"
        "Meteor Lake（Xe-LPG）不支持，要走 XeGfx。",
        "whateverxe",
    )

    # NullMoth NVIDIA：包名/SHA 直接取 1401 模块，避免两处定义漂移。
    # 模块缺失时跳过这一条，不能给出未经校验的旧链接。
    if nvidia_module is None:
        try:
            from Scripts.extra_drivers import nvidia as nvidia_module  # noqa: PLC0415
        except Exception:  # noqa: BLE001 - 附加驱动层缺失不应拖垮页面
            nvidia_module = None
    if nvidia_module is not None:
        try:
            add(
                "nullmoth-nvidia",
                "NullMoth NVIDIA 驱动 · Turing 及更新独显",
                "https://github.com/nullmoth/nvidia-macos-driver",
                "EFI 里的 boot-args / SIP 只是给驱动铺路；framebuffer 和加速驱动必须进 macOS 用 install.sh 安装。",
                nvidia_module.PACKAGE,
                (
                    "把主包和 NVIDIA-Linux-x86_64-620.70.06.run 放到 Mac 的同一目录；"
                    "安装器要从 .run 里取 GPU 固件，不要直接运行 .run 文件",
                    "在 macOS 终端执行：tar -xzf " + nvidia_module.PACKAGE["name"] + " && cd pkgroot && sudo ./install.sh",
                    "装完重启；本工具已按驱动要求写好 EFI 的 boot-args 与 SIP，不要在 OpenCore 里改回去",
                    "仅支持 macOS 15 Sequoia / 26 Tahoe；笔记本内屏若接在核显上（Optimus / 无 MUX），需外接显示器或开启混合显卡模式",
                    "系统更新前先看项目说明；驱动出错可进恢复模式卸载",
                ),
                "仅覆盖 NVIDIA 官方 GSP 固件表中的独立显卡（Turing / Ampere / Ada / Blackwell 等）；"
                "Kepler / Maxwell / Pascal 老卡走 OCLP，不适用本驱动。",
                extra_packages=(nvidia_module.FIRMWARE_RUN,),
                matched=bool(nvidia_cards),
            )
        except (AttributeError, TypeError):
            pass
    return result
