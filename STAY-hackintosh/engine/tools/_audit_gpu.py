#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""显卡判定全面审计：枚举常见显卡 + R9000P 2022 全套设备，检查是否被判 (None,None) 中止。

每个 case 用子进程跑，避免 exit_program() 的 sys.exit 中断。
审计目标：任何"采集器可能给出的 codename 形式"（精确/笼统/空/型号名）都不该
让一张有支持路径的卡被误判为不支持。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (说明, gpu_name, manufacturer, codename, device_id, 期望: native/oclp/noabort)
CASES = [
    # ---- R9000P 2022 (Legion 5 Pro 16ARH7H) 实机设备 ----
    ("R9000P 680M 核显 (codename空)", "AMD Radeon 680M", "AMD", "", "1002-1681", "noabort"),
    ("R9000P 680M Rembrandt", "AMD Radeon 680M", "AMD", "Rembrandt", "1002-1681", "noabort"),
    ("R9000P RTX3060 Laptop", "NVIDIA GeForce RTX 3060 Laptop GPU", "NVIDIA", "Ampere", "10DE-2560", "noabort"),
    ("R9000P RTX3070Ti Laptop", "NVIDIA GeForce RTX 3070 Ti Laptop GPU", "NVIDIA", "Ampere", "10DE-24E0", "noabort"),
    ("R9000P RTX3060 codename空", "NVIDIA GeForce RTX 3060 Laptop GPU", "NVIDIA", "", "10DE-2560", "noabort"),
    # ---- 今天修的两张（回归守卫）----
    ("5700XT codename=RDNA", "Radeon RX 5700 XT", "AMD", "RDNA", "1002-731F", "native"),
    ("5700XT codename空", "Radeon RX 5700 XT", "AMD", "", "1002-731F", "native"),
    ("镭7 Radeon VII codename空", "Radeon VII", "AMD", "", "1002-66A0", "native"),
    ("镭7 Radeon VII Vega20", "Radeon VII", "AMD", "Vega 20", "1002-66A0", "native"),
    # ---- 常见 AMD 免驱卡 codename 各种形式 ----
    ("RX6600XT codename空", "Radeon RX 6600 XT", "AMD", "", "1002-73FF", "native"),
    ("RX6600XT codename=RDNA2", "Radeon RX 6600 XT", "AMD", "RDNA2", "1002-73FF", "native"),
    ("RX6800XT Navi21", "Radeon RX 6800 XT", "AMD", "Navi 21", "1002-73BF", "native"),
    # 6700XT device ID 写法守卫：裸 DDDD / 冒号写法都不能被误判 Unsupported（旧 [5:] 硬砍 bug）。
    ("6700XT 裸ID 73DF", "AMD Radeon RX 6700 XT", "AMD", "", "73DF", "native"),
    ("6700XT 冒号ID", "AMD Radeon RX 6700 XT", "AMD", "", "1002:73DF", "native"),
    ("6700XT 横杠ID", "AMD Radeon RX 6700 XT", "AMD", "Navi 22", "1002-73DF", "native"),
    ("RX580 codename空", "Radeon RX 580", "AMD", "", "1002-67DF", "native"),
    ("RX580 Polaris", "Radeon RX 580", "AMD", "Polaris", "1002-67DF", "native"),
    ("Vega56 codename空", "Radeon RX Vega 56", "AMD", "", "1002-6860", "native"),
    ("Vega64 Vega10", "Radeon RX Vega 64", "AMD", "Vega 10", "1002-687F", "native"),
    # ---- NVIDIA 常见路径 ----
    ("RTX4060 Ada", "NVIDIA GeForce RTX 4060", "NVIDIA", "Ada Lovelace", "10DE-2882", "noabort"),
    ("RTX4090 codename空", "NVIDIA GeForce RTX 4090", "NVIDIA", "", "10DE-2684", "noabort"),
    ("GTX1660 Turing", "NVIDIA GeForce GTX 1660", "NVIDIA", "Turing", "10DE-2184", "noabort"),
    # ---- Intel ----
    ("UHD630", "Intel(R) UHD Graphics 630", "Intel", "Coffee Lake", "8086-3E92", "noabort"),
]

CHILD = r'''
import sys
sys.path.insert(0, sys.argv[1])
from Scripts.compatibility_checker import CompatibilityChecker
import Scripts.utils as U
U.Utils.exit_program = lambda self: None
U.Utils.request_input = lambda self, *a, **k: None
name, mfg, codename, did = sys.argv[2:6]
rep = {"CPU": {"Processor Name":"T","SIMD Features":"SSE4 SSE4.2 AVX2 FMA3 BMI2 AVX512F"},
       "Motherboard": {"Platform":"Desktop"},
       "GPU": {name: {"Manufacturer":mfg,"Codename":codename,"Device ID":did,"Bus Type":"PCI"}},
       "Monitor": {}}
c = CompatibilityChecker(); c.hardware_report = rep; c.ocl_patched_macos_version = None
c.check_cpu_compatibility(); c.check_gpu_compatibility()
g = rep["GPU"][name]
print("COMPAT=" + repr(g.get("Compatibility")))
print("OCLP=" + repr(g.get("OCLP Compatibility")))
'''


def main():
    child = os.path.join(ROOT, "tools", "_audit_gpu_child.py")
    with open(child, "w", encoding="utf-8") as f:
        f.write(CHILD)
    bad = 0
    try:
        for desc, name, mfg, codename, did, expect in CASES:
            r = subprocess.run([sys.executable, child, ROOT, name, mfg, codename, did],
                               capture_output=True, text=True)
            lines = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)
            compat = lines.get("COMPAT", "ERR")
            oclp = lines.get("OCLP", "-")
            aborted = "(None, None)" in compat
            native = not aborted and "None" not in compat.split("'")[0] if "'" in compat else False
            if expect == "native":
                ok = (not aborted) and ("None" not in compat.split(",")[1] if "," in compat else False)
            elif expect == "noabort":
                ok = not aborted
            else:
                ok = not aborted
            bad += 0 if ok else 1
            print("{} {:34} compat={:24} oclp={}".format(
                "PASS" if ok else "FAIL", desc[:34], compat, oclp))
    finally:
        try:
            os.remove(child)
        except OSError:
            pass
    print()
    print("审计结果：{} / {} 通过，{} 个异常".format(len(CASES) - bad, len(CASES), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
