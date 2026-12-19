#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常驻守卫：boot-args 必须无条件携带 -no_compat_check。

背景：有用户开机直接见 🚫（prohibitory symbol）。根因是生成的 SMBIOS 机型
与所装 macOS 版本不匹配，boot.efi 的机型兼容性校验拒载系统卷。解法是在
boot-args 里加 -no_compat_check 跳过该校验；对真机无害，故无条件写入。

守住三层，任何一层回退都让测试变红（不要删、不要放宽）：
  1. 源码级：config_prodigy.boot_args 的基础参数列表含 "-no_compat_check"；
  2. 行为级：多种硬件/版本/needs_oclp 组合下产出的 boot-args 都带它；
  3. 去重级：末尾 dict.fromkeys 去重后它只出现一次。
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts.config_prodigy import ConfigProdigy  # noqa: E402

PASS = 0
FAIL = 0
FLAG = "-no_compat_check"


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  {} {}".format(label, detail))
    else:
        FAIL += 1
        print("  FAIL  {} {}".format(label, detail))


def base_cpu(name, codename, simd, arch="x86_64", mfg="Intel"):
    return {"Processor Name": name, "Codename": codename, "Manufacturer": mfg,
            "SIMD Features": simd, "Architecture": arch, "Core Count": "08", "CPU Count": "01"}


def gpu_entry(name, manufacturer, device_id, dtype, codename=""):
    return {"Manufacturer": manufacturer, "Device ID": device_id,
            "Device Type": dtype, "Codename": codename, "OCLP Compatibility": False}


def base_config():
    return {"Booter": {"Quirks": {"ResizeAppleGpuBars": 0}}}


def base_report(cpu=None, gpus=None):
    return {
        "CPU": cpu or base_cpu("Intel Core i7-12700H", "Alder Lake", "SSE4.1, SSE4.2, AVX2"),
        "Motherboard": {"Platform": "Laptop", "Name": "Legion", "Manufacturer": "LENOVO"},
        "GPU": gpus or {"UHD": gpu_entry("Intel UHD 630", "Intel", "8086-9B41", "Integrated GPU", "Coffee Lake")},
        "Sound": {}, "Network": {}, "Bluetooth": {},
        "Storage Controllers": {}, "SD Controller": {}, "Biometric": {},
        "Monitor": {}, "Input": {}, "USB Controllers": {},
    }


# ---------- 1. 源码级 ----------
print("\n[1] 源码级：基础参数列表")
src = open(os.path.join(ROOT, "Scripts", "config_prodigy.py"), encoding="utf-8").read()
# 锁定它在 boot_args 的基础列表里（"-v" / "debug=0x100" / "keepsyms=1" 之后），
# 而不是被塞到某个条件分支里——必须无条件生效。
m = re.search(r'boot_args\s*=\s*\[(.*?)\]', src, re.S)
check("boot_args 基础列表存在", bool(m))
if m:
    check("基础列表含 -no_compat_check",
          '"{}"'.format(FLAG) in m.group(1) or "'{}'".format(FLAG) in m.group(1))


# ---------- 2. 行为级：多种组合 ----------
print("\n[2] 行为级：多种硬件/版本组合")
cp = ConfigProdigy()
cases = [
    ("Intel 老机型 + Tahoe 26", base_report(), "25.0.0", False, []),
    ("AMD 机型 + Sonoma 14", base_report(
        cpu=base_cpu("AMD Ryzen 7 6800H", "Zen 3", "SSE4.1, SSE4.2, AVX2", mfg="AMD"),
        gpus={"680M": gpu_entry("AMD Radeon 680M", "AMD", "1002-1681", "Integrated GPU", "Rembrandt")},
    ), "23.0.0", False, []),
    ("needs_oclp 老 NVIDIA", base_report(), "20.0.0", True, []),
    ("空 GPU / 无 kext", base_report(gpus={}), "24.0.0", False, []),
]
for label, report, macos, needs_oclp, kexts in cases:
    args = cp.boot_args(report, macos, needs_oclp, kexts, base_config())
    tokens = args.split()
    check(label + " 带 -no_compat_check", FLAG in tokens, args)
    check(label + " 仅出现一次", tokens.count(FLAG) == 1,
          "次数={}".format(tokens.count(FLAG)))


print("\nno-compat-check: {}/{}".format(PASS, PASS + FAIL))
sys.exit(1 if FAIL else 0)
