#!/usr/bin/env python3
"""守卫：R9000P 2022 原装 MT7922 (14C3-0616) 三条链路必须通。
1) 判定层不再判 (None,None) 阻塞；2) wifi 层识别到 mtkwireless；
3) Tahoe 26 推荐真实驱动包且 sha256 正确；4) 老系统不误推荐。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from Scripts.datasets import pci_data, kext_data  # noqa: E402
from Scripts.extra_drivers import wifi  # noqa: E402

PASS = FAIL = 0


def check(label, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS " + label)
    else:
        FAIL += 1
        print("FAIL " + label)


# 1) 识别表
check("14C3-0616 in MediaTekWiFiIDs", "14C3-0616" in pci_data.MediaTekWiFiIDs)
check("14C3-0616 in WirelessCardIDs", "14C3-0616" in pci_data.WirelessCardIDs)

# 2) 判定层：MT7922 必须拿到非 (None,None) 兼容区间，且不中止
import Scripts.utils as U  # noqa: E402
U.Utils.exit_program = lambda self, *a, **k: None
U.Utils.request_input = lambda self, *a, **k: ""
from Scripts.compatibility_checker import CompatibilityChecker  # noqa: E402

report = {
    "CPU": {"Processor Name": "Ryzen 7 6800H", "SIMD Features": "SSE4 SSE4.2 AVX2"},
    "Motherboard": {"Platform": "Laptop"},
    "GPU": {"Radeon 680M": {"Manufacturer": "AMD", "Codename": "Rembrandt",
                            "Device ID": "1002-1681", "Bus Type": "PCI"}},
    "Network": {"MediaTek Wi-Fi 6E MT7922": {
        "Manufacturer": "MediaTek", "Device ID": "14C3-0616", "Bus Type": "PCI"}},
    "Monitor": {}, "Sound": {}, "Input": {}, "Storage Controllers": {},
    "SD Controller": {}, "Biometric": {}, "Camera": {},
    "BIOS": {"Firmware Type": "UEFI"},
}
checker = CompatibilityChecker()
checker.hardware_report = report
checker.ocl_patched_macos_version = None
checker.check_cpu_compatibility()
try:
    checker.check_network_compatibility()
    compat = report["Network"]["MediaTek Wi-Fi 6E MT7922"].get("Compatibility")
    check("判定层 compat 非 (None,None): {}".format(compat), compat != (None, None))
except SystemExit:
    check("判定层未中止安装", False)
except Exception as exc:
    check("判定层无异常: {}".format(exc), False)

# 3) wifi 层识别
detected = wifi.detect(report)
check("wifi.detect 命中 mtkwireless: {}".format(detected), "mtkwireless" in detected)

# 4) Tahoe 26 推荐真实包 + sha256
rec = wifi.recommend_packages({"mtkwireless": ["MT7922"]}, "26.7.3")
check("Tahoe 26 推荐驱动包: {}".format(rec),
      rec.get("mtkwireless") == ["MtkWireless-1.1.3-RELEASE.zip"])
pkg = wifi.DRIVERS["mtkwireless"]["packages"][0]
check("sha256 为上游真实 digest",
      pkg["sha256"] == "1e6a2403a58ea630521b77f9d054e67d9a078f6188d9d1eee532a78d0ddaf65b")
check("下载链接指向 v1.1.3 RELEASE",
      pkg["url"].endswith("/v1.1.3/MtkWireless-1.1.3-RELEASE.zip"))

# 5) 老系统不误推荐
check("Sequoia 15 不推荐（仅 Tahoe 26）",
      wifi.recommend_packages({"mtkwireless": ["MT7922"]}, "15.8.1").get("mtkwireless", []) == [])

print("\nRESULT PASS={} FAIL={}".format(PASS, FAIL))
sys.exit(1 if FAIL else 0)
