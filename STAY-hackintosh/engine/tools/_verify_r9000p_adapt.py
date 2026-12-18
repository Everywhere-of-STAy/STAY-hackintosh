# -*- coding: utf-8 -*-
"""临时验证：R9000P 2021/2022 严格适配 + ARM 拦截 + NootedRed 分流。"""
import sys, os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # tools/ 的上级 = engine 根
sys.path.insert(0, ROOT)

from Scripts import kext_maestro, compatibility_checker
from Scripts.extra_drivers import gpu, nvidia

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

def base_cpu(name, codename, simd, arch="x86_64", mfg="AMD"):
    return {"Processor Name": name, "Codename": codename, "Manufacturer": mfg,
            "SIMD Features": simd, "Architecture": arch, "Core Count": "08", "CPU Count": "01"}

def gpu_entry(name, manufacturer, device_id, dtype, codename=""):
    return {"Manufacturer": manufacturer, "Device ID": device_id,
            "Device Type": dtype, "Codename": codename, "OCLP Compatibility": False}

# ---------- 1. NootedRed 分流（select_required_kexts） ----------
km = kext_maestro.KextMaestro()
km.utils.request_input = lambda *a, **k: None  # 屏蔽交互

def kexts_for(gpus):
    report = {
        "CPU": base_cpu("AMD Ryzen 7 6800H", "Zen 3", "SSE4.1, SSE4.2, AVX2"),
        "Motherboard": {"Platform": "Laptop", "Name": "Legion", "Manufacturer": "LENOVO"},
        "GPU": gpus, "Sound": {}, "Network": {}, "Bluetooth": {},
        "Storage Controllers": {}, "SD Controller": {}, "Biometric": {},
        "Monitor": {}, "Input": {}, "USB Controllers": {},
    }
    km.select_required_kexts(report, "25.0.0", False, [])
    return [k.name for k in km.kexts if k.checked]

print("\n[1] NootedRed 分流")
names22 = kexts_for({"680M": gpu_entry("AMD Radeon 680M", "AMD", "1002-1681", "Integrated GPU", "Rembrandt")})
check("R9000P 2022 680M 不装 NootedRed", "NootedRed" not in names22)

names21 = kexts_for({"Vega8": gpu_entry("AMD Radeon Vega 8", "AMD", "1002-1638", "Integrated GPU", "Cezanne")})
check("R9000P 2021 Vega8 装 NootedRed", "NootedRed" in names21)

names660 = kexts_for({"660M": gpu_entry("AMD Radeon 660M", "AMD", "1002-164D", "Integrated GPU", "Rembrandt")})
check("660M(164D) 也不装 NootedRed", "NootedRed" not in names660)

# ---------- 2. ARM 拦截（子进程：exit_program 会 sys.exit） ----------
print("\n[2] ARM 拦截")
import subprocess
arm_snippet = r'''
import sys
sys.path.insert(0, r"%s")
from Scripts import compatibility_checker
cc = compatibility_checker.CompatibilityChecker()
cc.utils.request_input = lambda *a, **k: None
cc.utils.head = lambda *a, **k: None
report = {
    "CPU": {"Processor Name": "Snapdragon SQ1", "Codename": "", "Manufacturer": "Unknown",
            "SIMD Features": "", "Architecture": "ARM", "Core Count": "08", "CPU Count": "01"},
    "Motherboard": {"Platform": "Laptop"}, "GPU": {}, "Sound": {}, "Network": {},
    "Bluetooth": {}, "Storage Controllers": {}, "SD Controller": {}, "Biometric": {},
}
cc.check_compatibility(report)
print("ARM_NOT_BLOCKED")
''' % ROOT
r = subprocess.run([sys.executable, "-c", arm_snippet], capture_output=True, text=True)
blocked = "ARM_NOT_BLOCKED" not in r.stdout and "ARM 架构处理器" in r.stdout
check("ARM 机器被拦截（exit_program）", blocked)

# ARM64 字符串变体 + 型号名兜底
arm_snippet2 = arm_snippet.replace('"Architecture": "ARM"', '"Architecture": "ARM64"')
r2 = subprocess.run([sys.executable, "-c", arm_snippet2], capture_output=True, text=True)
check("ARM64 架构字符串也拦截", "ARM_NOT_BLOCKED" not in r2.stdout and "ARM 架构处理器" in r2.stdout)

# ---------- 3. 系统内驱动页 ----------
print("\n[3] 系统内驱动页")
n22 = {"RTX 3060 Laptop": {}}
n21 = {"RTX 3060 Laptop": {}}
sd22 = gpu.system_drivers({}, nvidia_module=nvidia, nvidia_cards=n22, rdna2_apu=["AMD Radeon 680M"])
sd21 = gpu.system_drivers({}, nvidia_module=nvidia, nvidia_cards=n21, rdna2_apu=[])
by22 = {d["key"]: d for d in sd22}
by21 = {d["key"]: d for d in sd21}
check("2022 有 Radeonized 条目", "radeonized-rdna2-apu" in by22)
check("2022 Radeonized matched", by22.get("radeonized-rdna2-apu", {}).get("matched") is True)
check("2022 Radeonized 写明 iGPU-only", "iGPU-only" in by22.get("radeonized-rdna2-apu", {}).get("note", ""))
check("2021 无 Radeonized 命中", by21.get("radeonized-rdna2-apu", {}).get("matched") is False)
check("两款都标注支持设备", all("支持设备" in d["note"] for d in sd22))
nm = [d["key"] for d in sd22 if "nvidia" in d["key"] or "1401" in d["key"]]
check("NVIDIA/1401 仅 1 条", len(nm) == 1, str(nm))
check("Radeonized sha 正确", by22["radeonized-rdna2-apu"]["package"]["sha256"].startswith("48207e04"))

print("\n=== {} passed, {} failed ===".format(PASS, FAIL))
sys.exit(1 if FAIL else 0)
