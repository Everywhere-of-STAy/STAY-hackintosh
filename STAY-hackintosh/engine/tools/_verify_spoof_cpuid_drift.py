# -*- coding: utf-8 -*-
"""常驻守卫：CPUID 伪装的下标漂移修复（IntelCPUGenerations 头部新增代导致）。

证据：
  - 上游 2024-10 原实现（commit ec1c4d35）是
    contains_any(IntelCPUGenerations, codename, end=38)（切片 [0:38]），当时
    清单头是 Raptor Lake-S，索引 37 是 Haswell-EX，语义 = "Haswell 及更新"。
  - 之后清单头部不断插入 Arrow/Lunar/Meteor/Raptor/Alder/Tiger 等新代（现 77 项），
    Haswell-EX 漂到 61，裸切片 [:39] 只到 Cannon Lake-U，把
    Haswell/Broadwell/Skylake/Kaby Lake/Whiskey Lake 全部漏掉。
  - spoof_cpuid 的 [:34] 当前恰好落在 Comet Lake-U（正确），但同样是裸下标，
    再新增代就会漂。两者统一改为代号锚点。

注意：12 代 Alder Lake → Comet Lake (55060A00) 是 Dortania/Olarila 教程要求的
CPUID 虚拟化，不能删除；本守卫锁定该行为不变。
"""
import os
import sys
import copy
import io
import contextlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts.config_prodigy import ConfigProdigy  # noqa: E402
from Scripts.datasets import cpu_data  # noqa: E402
from Scripts.datasets import kext_data  # noqa: E402

PASS = 0
FAIL = 0
NVRAM_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
COMET = "55060A00"
IVY = "A9060300"
ICELAKE = "E5060700"


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  {} {}".format(label, detail))
    else:
        FAIL += 1
        print("  FAIL  {} {}".format(label, detail))


def make_config():
    return {
        "#WARNING - 1": 1, "#WARNING - 2": 1, "#WARNING - 3": 1, "#WARNING - 4": 1,
        "ACPI": {"Add": [], "Delete": [], "Patch": []},
        "Booter": {"MmioWhitelist": [], "Patch": [], "Quirks": {"ResizeAppleGpuBars": 0}},
        "DeviceProperties": {"Add": {}, "Delete": {}},
        "Kernel": {"Add": [], "Block": [], "Emulate": {}, "Force": [], "Patch": [], "Quirks": {}},
        "Misc": {"BlessOverride": [], "Boot": {}, "Debug": {}, "Entries": [],
                 "Security": {}, "Tools": []},
        "NVRAM": {"Add": {NVRAM_GUID: {"#INFO (prev-lang:kbd)": {}},
                          "4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102": {}},
                  "Delete": {NVRAM_GUID: [], "4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102": []}},
        "PlatformInfo": {"Generic": {"ROM": "001122334455"}, "UpdateSMBIOSMode": "Custom"},
        "UEFI": {"APFS": {}, "Output": {}, "Drivers": [], "Input": {},
                 "Quirks": {}, "ReservedMemory": []},
    }


def make_hardware(name, codename, gpu_name, gpu_id, gpu_codename):
    return {
        "CPU": {"Processor Name": name, "Codename": codename,
                "Manufacturer": "Intel", "Core Count": "04",
                "SIMD Features": "SSE4.1, SSE4.2, AVX2"},
        "Motherboard": {"Platform": "Laptop", "Name": "TestBoard",
                        "Chipset": "Sunrise Point-LP", "Manufacturer": "Generic"},
        "BIOS": {"Firmware Type": "UEFI"},
        "GPU": {gpu_name: {"Device Type": "Integrated GPU", "Device ID": "8086-" + gpu_id,
                           "Manufacturer": "Intel", "Codename": gpu_codename}},
        "Monitor": {}, "Sound": {}, "Network": {}, "System Devices": {},
        "Input": {}, "USB Controllers": {}, "Bluetooth": {}, "Storage Controllers": {},
        "SD Controller": {}, "Biometric": {},
    }


def run_genarate(name, codename, gpu_name, gpu_id, gpu_codename, darwin="22.6.0"):
    cp = ConfigProdigy()
    cp.utils.request_input = lambda *a, **k: ""
    cp.utils.adjust_window_size = lambda *a, **k: None
    cfg = make_config()
    with contextlib.redirect_stdout(io.StringIO()):
        cp.genarate(make_hardware(name, codename, gpu_name, gpu_id, gpu_codename),
                    {}, "MacBookPro15,2", darwin, False,
                    copy.deepcopy(kext_data.kexts), cfg)
    em = cfg["Kernel"]["Emulate"]
    return bytes(em.get("Cpuid1Data") or b""), bytes(em.get("Cpuid1Mask") or b"")


def main():
    cp = ConfigProdigy()

    def spoof(name, codename, darwin="22.6.0"):
        return cp.spoof_cpuid(name, codename, darwin)

    print("[1] 12 代及更新的 CPUID 虚拟化保留（Dortania 教程要求，不可删）")
    for name, codename in (
            ("Intel Core i5-12350H", "Alder Lake-H"),
            ("Intel Core i7-13700K", "Raptor Lake-S"),
            ("Intel Core Ultra 7 155H", "Meteor Lake-H"),
            ("Intel Core Ultra 5 225H", "Arrow Lake-H"),
            ("Intel Core Ultra 7 258V", "Lunar Lake"),
            ("Intel Core i5-L16G7", "Lakefield"),
            ("Intel Core i5-11400", "Rocket Lake-S")):
        check("{} ({}) -> Comet Lake".format(name, codename),
              spoof(name, codename) == COMET, "got={}".format(spoof(name, codename)))

    print("\n[2] 原生支持代不伪装（Ice Lake / Comet Lake / Coffee Lake / Kaby Lake）")
    for name, codename, darwin in (
            ("Intel Core i7-1065G7", "Ice Lake-U", "22.6.0"),
            ("Intel Xeon W-3323", "Ice Lake-SP", "22.6.0"),
            ("Intel Core i7-10750H", "Comet Lake-H", "22.6.0"),
            ("Intel Core i7-8700K", "Coffee Lake-S", "22.6.0"),
            ("Intel Core i5-8250U", "Kaby Lake", "22.6.0"),
            ("Intel Core i5-7200U", "Kaby Lake-U", "22.6.0")):
        got = spoof(name, codename, darwin)
        check("{} ({}) darwin {} -> None".format(name, codename, darwin),
              got is None, "got={}".format(got))

    print("\n[3] 旧 macOS 上 Comet Lake → Coffee Lake；Tiger Lake → Ice Lake")
    check("Comet Lake-H @ darwin 18.6.0 -> Coffee Lake",
          spoof("Intel Core i7-10750H", "Comet Lake-H", "18.6.0") == "EB060800",
          "got={}".format(spoof("Intel Core i7-10750H", "Comet Lake-H", "18.6.0")))
    check("Tiger Lake-H -> Ice Lake",
          spoof("Intel Core i7-11800H", "Tiger Lake-H") == ICELAKE,
          "got={}".format(spoof("Intel Core i7-11800H", "Tiger Lake-H")))

    print("\n[4] 低端 Celeron/Pentium：Haswell 及更新 -> Ivy Bridge（漂移修复核心）")
    for name, codename in (
            ("Intel Celeron 2950M", "Haswell"),
            ("Intel Celeron 3855U", "Skylake"),
            ("Intel Pentium 4415U", "Kaby Lake"),
            ("Intel Pentium Gold G5400", "Coffee Lake-S"),
            ("Intel Pentium Gold G6400", "Comet Lake-S"),
            ("Intel Celeron N4500", "Tiger Lake-UP3"),
            ("Intel Celeron 7305", "Alder Lake-U")):
        check("{} ({}) low_end+spoof".format(name, codename),
              cp.is_low_end_haswell_plus(name, codename) and spoof(name, codename) == IVY,
              "got={}".format(spoof(name, codename)))

    print("\n[5] 低端边界：Haswell 之前不伪装；非低端机不受影响")
    for name, codename in (
            ("Intel Celeron 1037U", "Ivy Bridge"),
            ("Intel Celeron N4020", "Gemini Lake"),
            ("Intel Pentium G2020", "Ivy Bridge")):
        check("{} ({}) 不命中低端伪装".format(name, codename),
              not cp.is_low_end_haswell_plus(name, codename) and spoof(name, codename) is None,
              "got={}".format(spoof(name, codename)))
    check("Core i5 Haswell 不命中低端伪装",
          not cp.is_low_end_haswell_plus("Intel Core i5-4590", "Haswell")
          and spoof("Intel Core i5-4590", "Haswell") is None,
          "got={}".format(spoof("Intel Core i5-4590", "Haswell")))

    print("\n[6] HEDT 伪装保持不变")
    check("Haswell-E -> Haswell",
          spoof("Intel Core i7-5960X", "Haswell-E") == "C3060300",
          "got={}".format(spoof("Intel Core i7-5960X", "Haswell-E")))
    check("Broadwell-E -> Broadwell",
          spoof("Intel Core i7-6950X", "Broadwell-E") == "D4060300",
          "got={}".format(spoof("Intel Core i7-6950X", "Broadwell-E")))

    print("\n[7] 抵抗列表头部继续插入新代（防漂移回归）")
    original = list(cpu_data.IntelCPUGenerations)
    cpu_data.IntelCPUGenerations[:0] = ["Future Lake-X", "Future Lake-U"]
    try:
        check("插入新代后 Alder Lake-H 仍 -> Comet",
              spoof("Intel Core i5-12350H", "Alder Lake-H") == COMET)
        check("插入新代后 Celeron Haswell-H 仍 -> Ivy",
              spoof("Intel Celeron 2950M", "Haswell-H") == IVY)
        check("插入新代后 Kaby Lake 仍不伪装",
              spoof("Intel Core i5-8250U", "Kaby Lake") is None)
        check("插入新代后 Coffee Lake-S 仍不伪装",
              spoof("Intel Core i7-8700K", "Coffee Lake-S") is None)
    finally:
        cpu_data.IntelCPUGenerations[:] = original

    print("\n[8] 源码静态守卫：spoof 路径不再依赖裸下标切片")
    with open(os.path.join(ROOT, "Scripts", "config_prodigy.py"), encoding="utf-8") as f:
        src = f.read()
    check("无 IntelCPUGenerations[:39]", "IntelCPUGenerations[:39]" not in src)
    check("无 IntelCPUGenerations[:34]", "IntelCPUGenerations[:34]" not in src)
    check("锚点 Haswell-EX 存在", '"Haswell-EX"' in src)
    check("锚点 Comet Lake-U 存在", '"Comet Lake-U"' in src)

    print("\n[9] 端到端 genarate：i5-12350 12 代仍写入 Comet Lake 伪装")
    data, mask = run_genarate("Intel Core i5-12350H", "Alder Lake-H",
                              "Intel Iris Xe Graphics", "46A3", "Alder Lake")
    # 2026-12-19 AMP byte6 补丁：混合架构机型的 byte6 从 00 改为 80/FF
    # （防止 OC 1.0.8 的 ProvideCurrentCpuInfo 除零卡 EB），EAX 伪装不变。
    check("Cpuid1Data = 55060A00 + byte6=80",
          data == bytes.fromhex(COMET) + b"\x00" * 2 + b"\x80" + b"\x00" * 9,
          "got={}".format(data.hex()))
    check("Cpuid1Mask = FF*4 + byte6=FF",
          mask == b"\xff" * 4 + b"\x00" * 2 + b"\xff" + b"\x00" * 9,
          "got={}".format(mask.hex()))

    print("\n[10] 端到端 genarate：Celeron Skylake 拿到 Ivy Bridge 伪装")
    data2, _ = run_genarate("Intel Celeron 3855U", "Skylake",
                            "Intel HD Graphics 510", "1902", "Skylake")
    check("Cpuid1Data = A9060300 + 0*12",
          data2 == bytes.fromhex(IVY) + b"\x00" * 12, "got={}".format(data2.hex()))

    print("\n结果: {} PASS, {} FAIL".format(PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
