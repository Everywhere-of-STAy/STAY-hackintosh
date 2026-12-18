#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""穷举 amd_gpu.py 权威表里每个区间/APU 的代表 ID，确认判定层不产生 (None,None)。

amd_gpu.py 是设备分类的权威来源；compatibility_checker.py 是能否安装的判定。
两者必须对账一致：凡 amd_gpu 标 NATIVE/NATIVE_LEGACY 的卡（Apple 有驱动），
判定层绝不能判 (None,None) 中止安装。这里把每个区间的端点+中点都跑一遍。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 从 amd_gpu.py 的 _RANGES 手工同步（NATIVE + NATIVE_LEGACY 的区间）
NATIVE_RANGES = [
    (0x6640, 0x665F, "Bonaire GCN2(legacy)"),
    (0x6600, 0x6667, "Mars/Oland GCN1(legacy)"),
    (0x6780, 0x679F, "Tahiti GCN1(legacy)"),
    (0x6800, 0x681F, "Pitcairn GCN1(legacy)"),
    (0x6820, 0x684F, "CapeVerde GCN1(legacy)"),
    (0x67A0, 0x67BF, "Hawaii GCN2(legacy)"),
    (0x6900, 0x693F, "Tonga GCN3(legacy)"),
    (0x7300, 0x730F, "Fiji GCN3(legacy)"),
    (0x66A0, 0x66AF, "Vega20 RadeonVII"),
    (0x67C0, 0x67DF, "Polaris10/20/30"),
    (0x67E0, 0x67FF, "Polaris11/21"),
    (0x6FDF, 0x6FDF, "Polaris20 2048SP"),
    (0x6980, 0x699F, "Polaris12"),
    (0x6860, 0x687F, "Vega10"),
    (0x69A0, 0x69AF, "Vega12"),
    (0x7310, 0x731F, "Navi10 5700XT"),
    (0x7340, 0x734F, "Navi14 5500"),
    (0x7360, 0x736F, "Navi12"),
    (0x73A0, 0x73BF, "Navi21 6800"),
    (0x73C0, 0x73DF, "Navi22 6700"),
    (0x73E0, 0x73FF, "Navi23 6600"),
    (0x7420, 0x743F, "Navi24 6500"),
]

CHILD = r'''
import sys
sys.path.insert(0, sys.argv[1])
from Scripts.compatibility_checker import CompatibilityChecker
import Scripts.utils as U
U.Utils.exit_program = lambda self: None
U.Utils.request_input = lambda self, *a, **k: None
did = sys.argv[2]
rep = {"CPU": {"Processor Name":"T","SIMD Features":"SSE4 SSE4.2 AVX2"},
       "Motherboard": {"Platform":"Desktop"},
       "GPU": {"Test": {"Manufacturer":"AMD","Codename":"","Device ID":"1002-"+did,"Bus Type":"PCI"}},
       "Monitor": {}}
c = CompatibilityChecker(); c.hardware_report = rep; c.ocl_patched_macos_version = None
c.check_cpu_compatibility(); c.check_gpu_compatibility()
print("COMPAT=" + repr(rep["GPU"]["Test"].get("Compatibility")))
'''


def main():
    child = os.path.join(ROOT, "tools", "_sweep_amd_child.py")
    with open(child, "w", encoding="utf-8") as f:
        f.write(CHILD)
    # 每个区间取 lo / mid / hi 三个代表点
    ids = []
    seen = set()
    for lo, hi, label in NATIVE_RANGES:
        for did in {lo, (lo + hi) // 2, hi}:
            h = "%04X" % did
            if h not in seen:
                seen.add(h)
                ids.append((h, label))
    bad = 0
    try:
        for did, label in ids:
            r = subprocess.run([sys.executable, child, ROOT, did],
                               capture_output=True, text=True)
            line = [x for x in r.stdout.splitlines() if x.startswith("COMPAT=")]
            compat = line[0][7:] if line else "ERR"
            ok = "(None, None)" not in compat and compat != "ERR"
            if not ok:
                bad += 1
                print("FAIL {} {:22} -> {}".format(did, label[:22], compat))
    finally:
        try:
            os.remove(child)
        except OSError:
            pass
    print("AMD 原生区间扫描：{} 个代表 ID，{} 个被误判中止".format(len(ids), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
