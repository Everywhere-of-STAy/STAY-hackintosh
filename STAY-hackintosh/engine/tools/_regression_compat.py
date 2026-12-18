#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常驻回归测试：设备兼容性判定 → C# Unsupported/HasBlockingDevice 契约。

背景：用户反复报「已禁用/虚拟设备仍导致顶部红色『存在不受支持的设备』」。
这个脚本把那些真实 case 固化下来，作为以后改判定层的固定守卫（不要删）。

它做两件事：
  1. 用当前引擎 STAY_efi.compatibility.enrich_devices 对真实设备样本判定；
  2. 用与 C# DeviceVerdict / EnginePlan 完全一致的逻辑复算 Unsupported 与
     HasBlockingDevice，断言这些设备都不构成阻塞。

任何断言失败都说明判定契约被破坏，必须修复而不是放宽测试。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from STAY_efi import compatibility as compat  # noqa: E402


# ── 与 C# DeviceVerdict / EnginePlan 逐字对应的判定复刻 ──────────────────
def cs_enabled(dev):
    # Enabled => !string.Equals(Status, "disabled", OrdinalIgnoreCase)
    return str(dev.get("status") or "").lower() != "disabled"


def cs_unsupported(dev):
    supported = dev.get("supported", True)
    kind = str(dev.get("support_kind") or "")
    spoof = bool(dev.get("spoof"))
    oclp = dev.get("oclp") or []
    text = str(dev.get("text") or "")
    has_oclp = len(oclp) >= 2
    has_support_path = (
        spoof
        or kind.lower() in ("spoof", "oclp", "driver")
        or (kind.lower() != "unsupported"
            and (has_oclp or "仿冒" in text or "spoof" in text.lower() or "oclp" in text.lower()))
    )
    unsupported = (not has_support_path) and (
        (not supported)
        or kind.lower() == "unsupported"
        or "unsupported" in text.lower()
        or "unchecked" in text.lower()
        or "不受支持" in text
    )
    return unsupported


def has_blocking_device(devices):
    # HasBlockingDevice => Devices.Any(d => d.Enabled && d.Unsupported)
    return any(cs_enabled(d) and cs_unsupported(d) for d in devices)


# ── 真实设备样本：完全按 collect_devices 的原始结构构造 ──────────────────
# text 用 STAY 引擎 show_macos_compatibility 的原始英文措辞。
CASES = [
    # (说明, group, name, device_id, compat, oclp, text, status, 期望kind)
    ("Honor 虚拟显卡-已禁用", "GPU", "Honor Virtual Display Device", "",
     [None, None], [], "Unsupported", "disabled", "native"),
    ("MuMu 虚拟显卡-已禁用", "GPU", "Virtual Display Adapter", "",
     [None, None], [], "Unsupported", "disabled", "native"),
    ("三星 PM981 NVMe-名字无nvme", "Storage Controllers", "SAMSUNG MZVLB1T0",
     "144D-A804", [None, None], [], "Unchecked", "enabled", "native"),
    ("标准 NVMe Express 控制器", "Storage Controllers", "标准 NVMe Express 控制器",
     "1E4B-1202", [None, None], [], "Unchecked", "enabled", "native"),
    ("RX9060XT-有区间但被禁用", "GPU", "Radeon RX 9060 XT", "1002-7590",
     ["25.99.99", "25.0.0"], [], "Tahoe 26 to Tahoe 26", "disabled", "native"),
    ("Microsoft 内核调试网卡", "Network", "Microsoft Kernel Debug Network Adapter", "",
     [None, None], [], "Unchecked", "enabled", "native"),
    ("Realtek 声卡-第三方驱动", "Sound", "Realtek(R) Audio", "10EC-AA01",
     [None, None], [], "Unsupported", "enabled", "driver"),
    ("Realtek 网卡-第三方驱动", "Network", "Realtek PCIe GbE Family Controller",
     "10EC-8168", [None, None], [], "Unchecked", "enabled", "driver"),
    ("Intel HD530 核显-仿冒", "GPU", "Intel(R) HD Graphics 530", "8086-1912",
     [None, None], [], "Unsupported", "enabled", "spoof"),
]


def _gpu_native_check():
    """常驻守卫：5700XT(Navi10) 与镭7(Radeon VII, Vega 20, 1002:66A0) 必须判为原生免驱。

    回归来源：镭7=Radeon VII（不是 Navi32/RDNA3），Apple 原生免驱（Mojave 起）。
    采集器 Get-GpuCodename 原本没有 Vega 20/Radeon VII 规则、5700XT 写成 'RDNA'，
    判定层又只认 codename 字符串缺 device ID 兜底，两卡都被判 (None,None) 中止安装。
    用户明确要求它们是免驱卡，必须走原生区间、不得中止。
    """
    import subprocess
    child = os.path.join(ROOT, "tools", "_repro_gpu_child.py")
    cases = [
        ("5700XT codename=RDNA", "Radeon RX 5700 XT", "AMD", "RDNA", "1002-731F"),
        ("5700XT codename=空", "Radeon RX 5700 XT", "AMD", "", "1002-731F"),
        ("镭7 VII codename=空", "Radeon VII", "AMD", "", "1002-66A0"),
        ("镭7 VII codename=型号名", "AMD Radeon VII (16 GB)", "AMD", "", "1002-66A0"),
        ("镭7 VII codename=Vega 20", "Radeon VII", "AMD", "Vega 20", "1002-66A0"),
    ]
    child_src = r'''
import sys
sys.path.insert(0, sys.argv[1])
from Scripts.compatibility_checker import CompatibilityChecker
import Scripts.utils as U
U.Utils.exit_program = lambda self: None
name, mfg, codename, did = sys.argv[2:6]
rep = {"CPU": {"Processor Name":"T","SIMD Features":"SSE4 SSE4.2 AVX2"},
       "Motherboard": {"Platform":"Desktop"},
       "GPU": {name: {"Manufacturer":mfg,"Codename":codename,"Device ID":did,"Bus Type":"PCI"}},
       "Monitor": {}}
c = CompatibilityChecker(); c.hardware_report = rep; c.ocl_patched_macos_version = None
c.check_cpu_compatibility(); c.check_gpu_compatibility()
print("COMPAT=" + repr(rep["GPU"][name].get("Compatibility")))
'''
    failed = 0
    with open(child, "w", encoding="utf-8") as f:
        f.write(child_src)
    try:
        for desc, name, mfg, codename, did in cases:
            r = subprocess.run([sys.executable, child, ROOT, name, mfg, codename, did],
                               capture_output=True, text=True)
            line = [x for x in r.stdout.splitlines() if x.startswith("COMPAT=")]
            compat = line[0][7:] if line else "EXIT"
            # 原生支持：compat 非 (None,None) 且 min_version 有值；OCLP 补丁不算
            ok = ("None, None" not in compat) and compat.count("'") >= 2
            failed += 0 if ok else 1
            print("  {} {:24} compat={}".format("PASS" if ok else "FAIL", desc[:24], compat))
    finally:
        try:
            os.remove(child)
        except OSError:
            pass
    return failed


def main():
    gpu_fail = _gpu_native_check()
    if gpu_fail:
        print("\nRESULT: FAIL ({} GPU case)".format(gpu_fail))
        return 1
    raw = []
    for desc, group, name, did, compat_r, oclp_r, text, status, _kind in CASES:
        raw.append({
            "group": group, "name": name, "device_type": "",
            "device_id": did, "compat": compat_r, "oclp": oclp_r,
            "text": text, "status": status,
        })

    enriched = compat.enrich_devices(raw, {})

    failed = 0
    print("=== 逐 case 判定 ===")
    for (desc, _g, name, *_rest), dev in zip(CASES, enriched):
        expect_kind = _rest[-1]
        ok_supported = dev["supported"] is True
        ok_kind = dev["support_kind"] == expect_kind
        blocked = cs_enabled(dev) and cs_unsupported(dev)
        ok = ok_supported and ok_kind and not blocked
        failed += 0 if ok else 1
        print("  {} {:26} supported={} kind={:7} blocked={}".format(
            "PASS" if ok else "FAIL", desc[:26], dev["supported"],
            dev["support_kind"], blocked))

    top = has_blocking_device(enriched)
    print()
    print("HasBlockingDevice:", top)
    if top:
        failed += 1
        for d in enriched:
            if cs_enabled(d) and cs_unsupported(d):
                print("  阻塞来源:", d["name"])

    print()
    if failed:
        print("RESULT: FAIL ({} 项)".format(failed))
        return 1
    print("RESULT: PASS ({} case 全部受支持，无一阻塞)".format(len(CASES)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
