# -*- coding: utf-8 -*-
"""常驻守卫：HEDT/Xeon 平台 RTC 区间缺口修复（SSDT-RTC0-RANGE）。

背景：用户另一台机型（Xeon E5-2680 v4 / X99，日志 14核28线程）开机报
  "RTC: noncontiguous device register map entries"
X99/X299/C422 固件把 RTC 的 _CRS IO 区间拆成 0x70-0x71 与 0x74-0x77，
漏掉 0x72-0x73，Big Sur+ 在 PCI Configuration 阶段卡住/重启。
解法是注入 SSDT-RTC0-RANGE 补齐区间。

覆盖：
  1. HEDT 芯片组/CPU 的各种报告写法都选中 RTC0（含 C612/X99/C610 简写、
     靠 CPU 识别的 Xeon E5 v4、X299、C422）；
  2. 普通机型（笔记本 R9000P、Core Ultra HX）不误选 RTC0；
  3. fix_system_clock_hedt 生成的 _CRS 区间是 0x70 len=0x04 + 0x74 len=0x04
     （补上 0x72/0x73），且产物名是 SSDT-RTC0-RANGE.aml。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts import acpi_guru  # noqa: E402
from Scripts.datasets import acpi_patch_data  # noqa: E402

PASS = 0
FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  {} {}".format(label, detail))
    else:
        FAIL += 1
        print("  FAIL  {} {}".format(label, detail))


def report(chipset, cpu_name, codename, platform="Desktop", manufacturer="Intel"):
    """构造 select_acpi_patches 需要的最小硬件报告。"""
    return {
        "CPU": {
            "Processor Name": cpu_name, "Codename": codename,
            "Manufacturer": manufacturer, "SIMD Features": "SSE4.1, SSE4.2, AVX2",
            "Core Count": "14", "CPU Count": "01",
        },
        "Motherboard": {
            "Platform": platform, "Chipset": chipset, "Name": "Workstation",
            "Manufacturer": "ASUS",
        },
        # select_acpi_patches 会取 list(GPU.items())[-1]，必须给一个条目；
        # 独立显卡（非 Integrated GPU）避免触发 ALS/PNLF 分支。
        "GPU": {"dedicated": {"Manufacturer": "NVIDIA", "Device ID": "10DE-1C82",
                              "Device Type": "Independent GPU", "Codename": "Pascal"}},
        "Network": {},
        "System Devices": {},
        "Input": {},
    }


def rtc0_selected(hw):
    ac = acpi_guru.ACPIGuru()
    ac.patches = [acpi_patch_data.PatchInfo(p.name, p.description, p.function_name)
                  for p in acpi_patch_data.patches]  # 隔离共享状态
    ac.select_acpi_patches(hw, {})
    idx = next((i for i, p in enumerate(ac.patches) if p.name == "RTC0"), None)
    return idx is not None and ac.patches[idx].checked


print("\n[1] HEDT/Xeon 机型必须选中 RTC0")
hedt_cases = [
    ("C610/X99", "Intel Xeon CPU E5-2680 v4 @ 2.40GHz", "Broadwell-EP"),
    ("C612", "Intel Xeon CPU E5-2680 v4 @ 2.40GHz", "Broadwell-EP"),
    ("X99", "Intel Xeon CPU E5-2680 v4 @ 2.40GHz", "Broadwell-EP"),
    ("C610", "Intel Xeon CPU E5-2683 v3 @ 2.00GHz", "Haswell-EP"),
    ("Wellsburg", "Intel Xeon CPU E5-1650 v3 @ 3.50GHz", "Haswell-EP"),
    ("X299", "Intel Core i9-7980XE @ 2.60GHz", "Skylake-X"),
    ("C422", "Intel Xeon CPU W-2150B @ 3.00GHz", "Skylake-W"),
    ("C621", "Intel Xeon CPU Gold 5218 @ 2.30GHz", "Cascade Lake-SP"),
    # 芯片组报告缺失/写错，但 CPU 是 Xeon，靠 CPU 兜底
    ("Unknown", "Intel Xeon CPU E5-2680 v4 @ 2.40GHz", "Broadwell-EP"),
]
for chipset, cpu, codename in hedt_cases:
    hw = report(chipset, cpu, codename)
    check("RTC0 命中 {}/{}".format(chipset, cpu.split(" @")[0]),
          rtc0_selected(hw))

print("\n[2] 普通机型不得误选 RTC0")
normal_cases = [
    ("B650", "AMD Ryzen 9 7950X", "Zen 4", "Desktop", "AMD"),
    ("Z790", "Intel Core i9-13900K", "Raptor Lake", "Desktop", "Intel"),
    ("HM770", "Intel Core i7-13650HX", "Raptor Lake-HX", "Laptop", "Intel"),
    ("WM890", "Intel Core Ultra 7 255HX", "Arrow Lake-HX", "Laptop", "Intel"),
    ("B650", "AMD Ryzen 7 6800H", "Rembrandt", "Laptop", "AMD"),
]
for chipset, cpu, codename, platform, mfg in normal_cases:
    hw = report(chipset, cpu, codename, platform, mfg)
    check("RTC0 不误选 {}/{}".format(chipset, cpu),
          not rtc0_selected(hw))

print("\n[3] fix_system_clock_hedt 生成的区间与产物名")
import inspect
src = inspect.getsource(acpi_guru.ACPIGuru.fix_system_clock_hedt)
check("产物名 SSDT-RTC0-RANGE", "SSDT-RTC0-RANGE" in src)
check("_CRS 首段 0x70 长度补到 0x04", "0x0070" in src and src.count("0x04") >= 2)
check("保留第二段 0x74", "0x0074" in src)
check("仍用 PNP0B00 识别 RTC", "PNP0B00" in src)

print("\n结果: {} PASS, {} FAIL".format(PASS, FAIL))
sys.exit(1 if FAIL else 0)
