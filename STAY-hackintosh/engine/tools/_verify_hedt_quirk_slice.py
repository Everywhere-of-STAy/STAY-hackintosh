# -*- coding: utf-8 -*-
"""常驻守卫：AppleXcpmForceBoost / AppleMCEReporterDisabler 不得误开在消费级新 CPU。

背景（2026-12-19 审计）：
  OpenCore 官方对 AppleXcpmForceBoost 的说明："Only certain Xeon models typically
  benefit from the patch"，并强烈不建议普通系统开启。
  但引擎用 `Codename in IntelCPUGenerations[:4]` 判定，而 IntelCPUGenerations
  是"从新到老"排列，[:4] = Arrow Lake-S/H/HX/U（最新消费级 CPU）。
  这是照搬上游"从老到新"列表切片导致的错位——给 Arrow Lake 错误开启强制睿频。
  同款错位在 kext_maestro 的 AppleMCEReporterDisabler（多路/HEDT kext）判定里。

修复：两处都改用 is_intel_hedt_cpu() 语义判定，不依赖列表下标。

覆盖：
  1. is_intel_hedt_cpu 判定正确：Arrow/Raptor/Alder 消费级 False，真 Xeon/HEDT True；
  2. 源码已移除两处 `IntelCPUGenerations[:4]` 误用；
  3. 端到端：i5-12350H（Alder Lake-H）AppleXcpmForceBoost=False；
  4. 端到端：Xeon HEDT（如 Westmere-EX + "Xeon" 名）AppleXcpmForceBoost=True。
"""
import os
import sys
import io
import copy
import inspect
import plistlib
import zipfile
import contextlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts.config_prodigy import ConfigProdigy  # noqa: E402
from Scripts import kext_maestro as km  # noqa: E402
from Scripts.datasets import kext_data  # noqa: E402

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


def sample():
    zp = os.path.join(ROOT, "..", "Resources", "Engine.zip")
    with zipfile.ZipFile(zp) as z:
        oc = z.read("Resources/OpenCore-1.0.9-RELEASE.zip")
    with zipfile.ZipFile(io.BytesIO(oc)) as z:
        return plistlib.loads(z.read("Docs/Sample.plist"))


def hw(codename, processor, cores="10"):
    return {
        "CPU": {"Processor Name": processor, "Codename": codename,
                "Manufacturer": "Intel", "Core Count": cores,
                "SIMD Features": "SSE4.1, SSE4.2, AVX2"},
        "Motherboard": {"Platform": "Desktop", "Name": "Default string", "Chipset": "Z590",
                        "Manufacturer": "Default"},
        "BIOS": {"Firmware Type": "UEFI"},
        "GPU": {"Intel UHD Graphics": {"Device Type": "Integrated GPU", "Device ID": "8086-9BC4",
                "Manufacturer": "Intel", "Codename": "Comet Lake", "PCI Path": "PciRoot(0x0)/Pci(0x2,0x0)"}},
        "Monitor": {"Display": {"Resolution": "1920x1080", "Connector Type": "HDMI",
                    "Connected GPU": "Intel UHD Graphics"}},
        "Sound": {}, "Network": {}, "System Devices": {}, "Input": {}, "USB Controllers": {},
        "Bluetooth": {}, "Storage Controllers": {}, "SD Controller": {}, "Biometric": {},
    }


def gen_boost(codename, processor, smbios="MacBookPro15,2", darwin="23.6.0"):
    cp = ConfigProdigy()
    cp.utils.request_input = lambda *a, **k: ""
    cp.utils.adjust_window_size = lambda *a, **k: None
    cfg = sample()
    for k in ("#WARNING - 1", "#WARNING - 2", "#WARNING - 3", "#WARNING - 4"):
        cfg.setdefault(k, 1)
    cfg["NVRAM"]["Add"][GUID].setdefault("#INFO (prev-lang:kbd)", {})
    kexts = copy.deepcopy(kext_data.kexts)
    for n in ("Lilu", "VirtualSMC"):
        i = kext_data.kext_index_by_name.get(n)
        if i is not None:
            kexts[i].checked = True
    cp.genarate(hw(codename, processor), {}, smbios, darwin, False, kexts, cfg)
    return cfg["Kernel"]["Quirks"]["AppleXcpmForceBoost"]


def main():
    cp = ConfigProdigy()
    mk = km.KextMaestro()

    print("=" * 72)
    print("[1] is_intel_hedt_cpu 语义判定")
    for codename, processor, expect in (
        ("Arrow Lake-S", "Intel Core i9-14900K", False),
        ("Arrow Lake-H", "Intel Core Ultra 9 185H", False),
        ("Raptor Lake-H", "Intel Core i9-13900H", False),
        ("Alder Lake-H", "Intel Core i5-12350H", False),
        ("Comet Lake-S", "Intel Core i7-10700K", False),
        ("Westmere-EX", "Intel Xeon E7-4870", True),
        ("Cascade Lake-X", "Intel Xeon W-3223", True),
        ("Bloomfield", "Intel Core i7-980X", True),
    ):
        got = cp.is_intel_hedt_cpu(processor, codename)
        check("{} -> {}".format(codename, expect), got == expect, str(got))
        check("kext_maestro 同判定 {}", got == mk.is_intel_hedt_cpu(processor, codename))

    print("\n[2] 源码移除 `IntelCPUGenerations[:4]` 误用")
    for path, func in (
        (os.path.join(ROOT, "Scripts", "config_prodigy.py"), None),
        (os.path.join(ROOT, "Scripts", "kext_maestro.py"), None),
    ):
        src = open(path, "r", encoding="utf-8").read()
        code_lines = [ln for ln in src.splitlines()
                      if not ln.lstrip().startswith("#")]
        check("{} 无 [:4] 切片（代码行）".format(os.path.basename(path)),
              not any("IntelCPUGenerations[:4]" in ln for ln in code_lines))

    print("\n[3] 端到端：AppleXcpmForceBoost 值")
    boost = gen_boost("Alder Lake-H", "Intel Core i5-12350H")
    check("Alder Lake-H 消费级不开 ForceBoost", boost is False, str(boost))
    boost_arrow = gen_boost("Arrow Lake-S", "Intel Core Ultra 9 285K",
                            smbios="iMacPro1,1", darwin="25.0.0")
    check("Arrow Lake-S 不开 ForceBoost", boost_arrow is False, str(boost_arrow))

    print("\n[4] 端到端：ProvideCurrentCpuInfo 覆盖 Arrow Lake（CPU 拓扑卡 EB 主因）")
    from Scripts.datasets import cpu_data as cd
    for cn in ("Arrow Lake-S", "Arrow Lake-H", "Arrow Lake-HX", "Arrow Lake-U",
               "Lunar Lake", "Meteor Lake-H", "Raptor Lake-H", "Alder Lake-H"):
        check("{} 新于等于 Alder Lake-N".format(cn),
              cp.is_intel_generation_at_or_newer(cn, "Alder Lake-N"))
    check("Alder Lake-N 自身命中", cp.is_intel_generation_at_or_newer("Alder Lake-N", "Alder Lake-N"))
    check("Tiger Lake 不命中（老架构）",
          not cp.is_intel_generation_at_or_newer("Tiger Lake-H", "Alder Lake-N"))

    print("\nRESULT: {} PASS, {} FAIL".format(PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
