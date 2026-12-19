# -*- coding: utf-8 -*-
"""常驻守卫：EFI 生成源头健康项（卡 EB / 255HX 误判 / boot 修复项）。

覆盖本次集中修复，任何一条回退都让测试变红（不要删、不要放宽）：
  1. pci_did 三段式 '8086-7D67-0000' 必须取中间的 device ID（255HX 核显）；
  2. boot_args 含 -no_compat_check（开机 🚫 修复）；
  3. 生成源头 config_prodigy 写入 JumpstartHotPlug / ProvideConsoleGop /
     NVRAM Delete secure-boot-model（诊断页红灯项，此前只有 U 盘兜底）。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts import utils  # noqa: E402
from Scripts.config_prodigy import ConfigProdigy  # noqa: E402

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


print("\n[1] pci_did 三段式（Core Ultra 7 255HX）")
u = utils.Utils()
cases = {
    "7D67": "7D67",
    "8086-7D67": "7D67",
    "8086:7D67": "7D67",
    "8086-7D67-0000": "7D67",   # 关键：子系统 ID 恰好是 4 位 hex
    "1002-73DF-00": "73DF",
    "1002-73DF": "73DF",
}
for raw, exp in cases.items():
    check("pci_did({})".format(repr(raw)), u.pci_did(raw) == exp,
          "-> {} (期望 {})".format(repr(u.pci_did(raw)), repr(exp)))

print("\n[2] boot-args 含 -no_compat_check")
cp = ConfigProdigy()
hw = {
    "CPU": {"Processor Name": "Intel Core Ultra 7 255HX", "Codename": "Arrow Lake-HX",
            "Manufacturer": "Intel", "SIMD Features": "SSE4.1, SSE4.2, AVX2, AVX512"},
    "Motherboard": {"Platform": "Laptop", "Name": "Vulcan", "Manufacturer": "ASUS"},
    "GPU": {"iGPU": {"Manufacturer": "Intel", "Device ID": "8086-7D67-0000",
                     "Codename": "Arrow Lake-HX", "Device Type": "Integrated GPU",
                     "OCLP Compatibility": False}},
    "Monitor": {}, "Sound": {}, "Network": {},
}
args = cp.boot_args(hw, "25.0.0", False, [], {"Booter": {"Quirks": {"ResizeAppleGpuBars": 0}}})
check("boot-args 含 -no_compat_check", "-no_compat_check" in args.split(), args)

print("\n[3] 生成源头 config_prodigy.py 的启动修复项（源码级守卫）")
src = open(os.path.join(ROOT, "Scripts", "config_prodigy.py"), encoding="utf-8").read()
check('NVRAM Delete 含 "secure-boot-model"',
      'append(\n            "secure-boot-model")' in src or
      bool(re.search(r'\["Delete"\].*?\n\s*.*?append\(\s*"secure-boot-model"', src, re.S)))
check('UEFI/APFS JumpstartHotPlug=True',
      'config["UEFI"]["APFS"]["JumpstartHotPlug"] = True' in src)
check('UEFI/Output ProvideConsoleGop=True',
      'config["UEFI"]["Output"]["ProvideConsoleGop"] = True' in src)

print("\nno_compat/efi-health: {}/{}".format(PASS, PASS + FAIL))
sys.exit(1 if FAIL else 0)
