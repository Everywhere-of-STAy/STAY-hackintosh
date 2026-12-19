# -*- coding: utf-8 -*-
"""常驻守卫：混合架构 P/E 核机型注入 Cpuid1Data/Mask byte6=80/FF，防卡 EXITBS:START。

背景（2026-12-19 网上查证）：
  OpenCore 1.0.8 的 ProvideCurrentCpuInfo AMP 补丁把 cores-per-package 硬编码 128，
  移动版 Alder/Raptor Lake 在 CPUID.1 EBX[23:16] 只报 64，XNU 算出 0 线程/核后
  除零重启，表现为卡 EB 且无 verbose 输出。
  证据：Acidanthera issue 2568 / OpCore-Simplify issue 754 / PR 661（1.0.9 已修）。
  网上 workaround（issue 754）：Cpuid1Data byte6=80，Cpuid1Mask byte6=FF，EAX 不变。
  引擎已锁 1.0.9，但旧版 exe / 内置包校验失败回退 1.0.8 仍会中招，故注入保险。
  改后从 CPUID 读到 128，128/128=1，1.0.8 与 1.0.9 均自洽。

覆盖：
  1. 纯函数：受影响 codename（Alder/Raptor/Meteor/Lunar）注入 byte6=80/FF；
  2. 纯函数：非混合 codename（Comet Lake / Coffee Lake / AMD）原样返回；
  3. 纯函数：EAX spoof（bytes 0-3）保持不变；
  4. 纯函数：短字符串不越界崩；
  5. 端到端：i5-12350H 生成配置中 Cpuid1Data byte6=0x80、Mask byte6=0xFF；
  6. 端到端：ProvideCurrentCpuInfo 仍为 True，EAX 仍是 Comet Lake 55 06 0A 00。
"""
import os
import sys
import io
import copy
import plistlib
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts.config_prodigy import ConfigProdigy  # noqa: E402
from Scripts.datasets import kext_data, cpu_data  # noqa: E402

GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
PASS = FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  {} {}".format(label, detail))
    else:
        FAIL += 1
        print("  FAIL  {} {}".format(label, detail))


def b6(data):
    """取 16 字节 bytes 的第 6 字节（0-indexed = CPUID.1 EBX[23:16]）。"""
    return data[6] if isinstance(data, (bytes, bytearray)) and len(data) > 6 else None


def sample():
    zp = os.path.join(ROOT, "..", "Resources", "Engine.zip")
    with zipfile.ZipFile(zp) as z:
        oc = z.read("Resources/OpenCore-1.0.9-RELEASE.zip")
    with zipfile.ZipFile(io.BytesIO(oc)) as z:
        return plistlib.loads(z.read("Docs/Sample.plist"))


def hw_12350():
    return {
        "CPU": {"Processor Name": "Intel Core i5-12350H", "Codename": "Alder Lake-H",
                "Manufacturer": "Intel", "Core Count": "10",
                "SIMD Features": "SSE4.1, SSE4.2, AVX2"},
        "Motherboard": {"Platform": "Laptop", "Name": "Default string", "Chipset": "HM570",
                        "Manufacturer": "Shenzhen WEBU"},
        "BIOS": {"Firmware Type": "UEFI"},
        "GPU": {"Intel Iris Xe Graphics": {"Device Type": "Integrated GPU", "Device ID": "8086-46A3",
                "Manufacturer": "Intel", "Codename": "Alder Lake", "PCI Path": "PciRoot(0x0)/Pci(0x2,0x0)"}},
        "Monitor": {"Built-in Display": {"Resolution": "1920x1080", "Connector Type": "eDP",
                    "Connected GPU": "Intel Iris Xe Graphics"}},
        "Sound": {}, "Network": {}, "System Devices": {}, "Input": {}, "USB Controllers": {},
        "Bluetooth": {}, "Storage Controllers": {}, "SD Controller": {}, "Biometric": {},
    }


def main():
    cp = ConfigProdigy()
    cp.utils.request_input = lambda *a, **k: ""
    cp.utils.adjust_window_size = lambda *a, **k: None

    data_hex = "55060A00" + "0" * 24
    mask_hex = "FFFFFFFF" + "0" * 24

    print("=" * 72)
    print("[1] 纯函数：受影响 codename 注入 byte6=80/FF")
    for codename in ("Alder Lake-H", "Alder Lake-P", "Raptor Lake-H", "Raptor Lake-HX",
                     "Meteor Lake-H", "Lunar Lake"):
        d, m = cp.apply_amp_cpuid_workaround(data_hex, mask_hex, "Intel", codename)
        check("{} Data byte6=80".format(codename), d[12:14] == "80", d[12:14])
        check("{} Mask byte6=FF".format(codename), m[12:14] == "FF", m[12:14])

    print("\n[2] 纯函数：非混合 codename 原样返回")
    for codename, maker in (("Comet Lake-H", "Intel"), ("Coffee Lake-H", "Intel"),
                            ("Phoenix", "AMD")):
        d, m = cp.apply_amp_cpuid_workaround(data_hex, mask_hex, maker, codename)
        check("{} 保持原样".format(codename), d == data_hex and m == mask_hex)

    print("\n[3] 纯函数：EAX spoof 保留 + 短字符串不崩")
    d, m = cp.apply_amp_cpuid_workaround(data_hex, mask_hex, "Intel", "Alder Lake-H")
    check("EAX = 55060A00", d[:8] == "55060A00", d[:8])
    check("EAX mask = FFFFFFFF", m[:8] == "FFFFFFFF", m[:8])
    d2, m2 = cp.apply_amp_cpuid_workaround("55", "FF", "Intel", "Alder Lake-H")
    check("短字符串原样返回", d2 == "55" and m2 == "FF")

    print("\n[4] 端到端：i5-12350H 配置")
    cfg = sample()
    for k in ("#WARNING - 1", "#WARNING - 2", "#WARNING - 3", "#WARNING - 4"):
        cfg.setdefault(k, 1)
    cfg["NVRAM"]["Add"][GUID].setdefault("#INFO (prev-lang:kbd)", {})
    kexts = copy.deepcopy(kext_data.kexts)
    for n in ("Lilu", "WhateverGreen", "VirtualSMC", "AppleALC"):
        i = kext_data.kext_index_by_name.get(n)
        if i is not None:
            kexts[i].checked = True
    cp.genarate(hw_12350(), {}, "MacBookPro15,2", "23.6.0", False, kexts, cfg)

    em = cfg["Kernel"]["Emulate"]
    data = em.get("Cpuid1Data")
    mask = em.get("Cpuid1Mask")
    check("Cpuid1Data byte6=0x80", b6(data) == 0x80, hex(b6(data)) if b6(data) is not None else "N/A")
    check("Cpuid1Mask byte6=0xFF", b6(mask) == 0xFF, hex(b6(mask)) if b6(mask) is not None else "N/A")
    check("EAX spoof = 55 06 0A 00", list(data[:4]) == [0x55, 0x06, 0x0A, 0x00],
          data[:4].hex())
    check("ProvideCurrentCpuInfo=True",
          cfg["Kernel"]["Quirks"]["ProvideCurrentCpuInfo"] is True)

    print("\nRESULT: {} PASS, {} FAIL".format(PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
