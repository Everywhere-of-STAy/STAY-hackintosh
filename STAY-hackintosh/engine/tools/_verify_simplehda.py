#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证 SimpleHDA 替代 AppleALC：Tahoe(25+) 只装 SimpleHDA，老系统只装 AppleALC。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts.kext_maestro import KextMaestro  # noqa: E402
from Scripts.datasets import kext_data  # noqa: E402


def report():
    return {
        "CPU": {"Manufacturer": "Intel", "Processor Name": "Intel Core i7-12700H",
                "Codename": "Alder Lake", "CPU Count": "1", "Core Count": "14",
                "SIMD Features": "SSE4 SSE4.2 AVX2"},
        "Motherboard": {"Platform": "Laptop", "Name": "Test Laptop"},
        "Sound": {"Realtek Audio": {"Device ID": "10EC-0287", "Bus Type": "PCI"}},
        "Input": {}, "GPU": {}, "Network": {}, "Biometric": {},
        "Storage Controllers": {}, "SD Controller": {},
        "USB Controllers": {}, "Monitor": {}, "Camera": {},
        "BIOS": {"Firmware Type": "UEFI"},
    }


def checked_names(macos):
    km = KextMaestro()
    km.select_required_kexts(report(), macos, needs_oclp=False, acpi_patches=[])
    return [k.name for k in km.kexts if k.checked]


def main():
    ok = True
    # Tahoe 26 (Darwin 25.2)
    tahoe = checked_names("25.2.0")
    a_on = "AppleALC" in tahoe
    s_on = "SimpleHDA" in tahoe
    r1 = (s_on and not a_on)
    ok &= r1
    print("{} Tahoe 26   : AppleALC={} SimpleHDA={} -> {}".format(
        "PASS" if r1 else "FAIL", a_on, s_on, "期望只装 SimpleHDA"))

    # Sequoia 15 (Darwin 24.5)
    seq = checked_names("24.5.0")
    a_on = "AppleALC" in seq
    s_on = "SimpleHDA" in seq
    r2 = (a_on and not s_on)
    ok &= r2
    print("{} Sequoia 15 : AppleALC={} SimpleHDA={} -> {}".format(
        "PASS" if r2 else "FAIL", a_on, s_on, "期望只装 AppleALC"))

    # SimpleHDA 不依赖 AppleALC
    idx = kext_data.kext_index_by_name["SimpleHDA"]
    no_dep = "AppleALC" not in kext_data.kexts[idx].requires_kexts
    ok &= no_dep
    print("{} 依赖检查   : SimpleHDA.requires={} -> {}".format(
        "PASS" if no_dep else "FAIL", kext_data.kexts[idx].requires_kexts,
        "期望无 AppleALC"))

    print()
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
