# -*- coding: utf-8 -*-
"""常驻守卫：Dell Latitude 5290 2-in-1 按可启动参考 EFI 适配。

背景：用户反馈该机型（不是本机）用工具生成的 EFI 开机跑码一半弹 🚫，
参考仓库 https://github.com/Sainahab/Dell-Latitude-5290-2-in-1-Hackintosh-OpenCore-Bigsur-monterey-ventura
是可启动 EFI。逐项比对后，Booter Quirks 与 SMBIOS 已经一致，差异集中在：
  1. UHD 620 核显：工具默认 00001659，参考 EFI 用 02002659 + con0 定制；
  2. ALC295 声卡：工具随机/数据推荐到 13、77 等，参考 EFI 用 layout 30；
  3. NVRAM Delete：参考 EFI 清掉 ForceDisplayRotationInEFI。

覆盖：
  - 机型识别只认 Dell 5290，不误伤 7300 / 其它厂商；
  - 5917 核显生成值与参考 EFI 逐字节一致；
  - 非 5917 核显不套用 5290 定制；
  - 4K 外接屏时不剥掉定制依赖的 stolenmem/fbmem；
  - genarate 端到端产出 GPU / 声卡 / NVRAM / Quirks / boot-args 均对齐；
  - 非 5290 机型保持原行为。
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
from Scripts.datasets import kext_data  # noqa: E402

PASS = 0
FAIL = 0

NVRAM_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
GPU_PATH = "PciRoot(0x0)/Pci(0x2,0x0)"
AUDIO_PATH = "PciRoot(0x0)/Pci(0x1F,0x3)"

EXPECTED_GPU = {
    "AAPL,GfxYTile": "01000000",
    "AAPL,ig-platform-id": "02002659",
    "device-id": "16590000",
    "dpcd-max-link-rate": "0a000000",
    "enable-dpcd-max-link-rate-fix": "01000000",
    "enable-hdmi20": "01000000",
    "framebuffer-con0-alldata": "0000120002000000980000000105120000040000c70300000204120000040000c7030000",
    "framebuffer-con0-enable": "01000000",
    "framebuffer-fbmem": "00009000",
    "framebuffer-patch-enable": "01000000",
    "framebuffer-stolenmem": "00003001",
    "framebuffer-unifiedmem": "00000080",
}


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  {} {}".format(label, detail))
    else:
        FAIL += 1
        print("  FAIL  {} {}".format(label, detail))


def bytes_to_hex(value):
    return value.hex() if isinstance(value, bytes) else str(value)


def expected_gpu_hex():
    return {k: v.lower() for k, v in EXPECTED_GPU.items()}


def actual_gpu_hex(props):
    return {k: bytes_to_hex(v).lower() for k, v in props.items()}


def make_config():
    """genarate 需要的最小 config 骨架（不依赖第三方参考仓库）。"""
    return {
        "#WARNING - 1": 1, "#WARNING - 2": 1,
        "#WARNING - 3": 1, "#WARNING - 4": 1,
        "ACPI": {"Add": [], "Delete": [], "Patch": []},
        "Booter": {"MmioWhitelist": [], "Patch": [], "Quirks": {"ResizeAppleGpuBars": 0}},
        "DeviceProperties": {"Add": {}, "Delete": {}},
        "Kernel": {"Add": [], "Block": [], "Emulate": {}, "Force": [], "Patch": [], "Quirks": {}},
        "Misc": {"BlessOverride": [], "Boot": {}, "Debug": {}, "Entries": [],
                 "Security": {}, "Tools": []},
        "NVRAM": {"Add": {
                      NVRAM_GUID: {"#INFO (prev-lang:kbd)": {}},
                      "4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102": {},
                  },
                  "Delete": {NVRAM_GUID: [],
                             "4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102": []}},
        "PlatformInfo": {"Generic": {"ROM": "001122334455"}, "UpdateSMBIOSMode": "Custom"},
        "UEFI": {"APFS": {}, "Output": {}, "Drivers": [], "Input": {},
                 "Quirks": {}, "ReservedMemory": []},
    }


def make_hardware(name="Latitude 5290", manufacturer="Dell", device_id="8086-5917"):
    return {
        "CPU": {"Processor Name": "Intel Core i5-8350U", "Codename": "Coffee Lake",
                "Manufacturer": "Intel", "Core Count": "04",
                "SIMD Features": "SSE4.1, SSE4.2, AVX2"},
        "Motherboard": {"Platform": "Laptop", "Name": name, "Chipset": "Sunrise Point-LP",
                        "Manufacturer": manufacturer},
        "BIOS": {"Firmware Type": "UEFI"},
        "GPU": {"UHD 620": {"Device Type": "Integrated GPU", "Device ID": device_id,
                            "Manufacturer": "Intel", "Codename": "Kaby Lake"}},
        "Monitor": {},
        "Sound": {"Realtek ALC295": {"Device ID": "10EC-0295",
                                     "Controller Device ID": "8086-9D71"}},
        "Network": {},
        "System Devices": {"Audio": {"Device ID": "8086-9D71", "PCI Path": AUDIO_PATH}},
        "Input": {}, "USB Controllers": {}, "Bluetooth": {}, "Storage Controllers": {},
        "SD Controller": {}, "Biometric": {},
    }


def make_kexts():
    kexts = copy.deepcopy(kext_data.kexts)
    for name in ("WhateverGreen", "AppleALC"):
        kexts[kext_data.kext_index_by_name[name]].checked = True
    return kexts


def new_cp():
    cp = ConfigProdigy()
    # 守卫不能卡在交互菜单；5290 的 layout 30 是代码直接返回，不会读输入。
    cp.utils.request_input = lambda *a, **k: ""
    cp.utils.adjust_window_size = lambda *a, **k: None
    return cp


def run_genarate(name="Latitude 5290", manufacturer="Dell"):
    cp = new_cp()
    cfg = make_config()
    # 非 5290 的 ALC295 会弹交互选单；守卫里吞掉它，只保留断言输出。
    with contextlib.redirect_stdout(io.StringIO()):
        cp.genarate(make_hardware(name, manufacturer), {}, "MacBookPro15,2",
                    "22.0.0", False, make_kexts(), cfg)
    return cp, cfg


print("\n[1] 机型识别边界")
cp = new_cp()
check("识别 2-in-1", cp.is_dell_latitude_5290(
    {"Motherboard": {"Name": "Latitude 5290 2-in-1", "Manufacturer": "Dell"}}))
check("识别普通 5290", cp.is_dell_latitude_5290(
    {"Motherboard": {"Name": "Latitude 5290", "Manufacturer": "DELL Inc."}}))
check("缺厂商名时按机型名认定", cp.is_dell_latitude_5290(
    {"Motherboard": {"Name": "Latitude 5290"}}))
check("不误认 Latitude 7300", not cp.is_dell_latitude_5290(
    {"Motherboard": {"Name": "Latitude 7300", "Manufacturer": "Dell"}}))
check("不误认别厂 5290", not cp.is_dell_latitude_5290(
    {"Motherboard": {"Name": "Latitude 5290", "Manufacturer": "LENOVO"}}))

print("\n[2] 5917 核显逐字节对齐参考 EFI")
gpu = cp.igpu_properties("Laptop", ("UHD 620", {"Device ID": "8086-5917"}),
                         {}, "22.0.0", True)
check("5290 GPU 属性全量一致", actual_gpu_hex(gpu) == expected_gpu_hex(),
      "diff={}".format({k: (expected_gpu_hex().get(k), actual_gpu_hex(gpu).get(k))
                        for k in set(expected_gpu_hex()) | set(actual_gpu_hex(gpu))
                        if expected_gpu_hex().get(k) != actual_gpu_hex(gpu).get(k)}))

print("\n[3] 其他机型与其他核显保持原行为")
base_gpu = cp.igpu_properties("Laptop", ("UHD 620", {"Device ID": "8086-5917"}),
                              {}, "22.0.0", False)
check("非 5290 仍是 00001659", base_gpu["AAPL,ig-platform-id"] == "00001659")
check("非 5290 不带 con0 定制", "framebuffer-con0-alldata" not in base_gpu)
other_gpu = cp.igpu_properties("Laptop", ("UHD 630", {"Device ID": "8086-591B"}),
                               {}, "22.0.0", True)
check("5290 但非 5917 不套 con0", "framebuffer-con0-alldata" not in other_gpu)

monitor_4k = {"DP": {"Resolution": "3840x2160"}}
gpu_4k_5290 = cp.igpu_properties("Laptop", ("UHD 620", {"Device ID": "8086-5917"}),
                                 monitor_4k, "22.0.0", True)
gpu_4k_other = cp.igpu_properties("Laptop", ("UHD 620", {"Device ID": "8086-5917"}),
                                  monitor_4k, "22.0.0", False)
check("4K 下 5290 保留 stolenmem", gpu_4k_5290.get("framebuffer-stolenmem") == "00003001")
check("4K 下 5290 保留 fbmem", gpu_4k_5290.get("framebuffer-fbmem") == "00009000")
check("4K 下其它机型仍按旧逻辑移除 stolenmem", "framebuffer-stolenmem" not in gpu_4k_other)

print("\n[4] ALC295 声卡 layout")
layout, controller = cp.select_audio_codec_layout(
    make_hardware(), controller_required=True)
check("5290 锁定 layout 30", layout == 30, "got {}".format(layout))
check("返回音频控制器路径", controller is not None and controller.get("PCI Path") == AUDIO_PATH)
_, cfg_7300 = run_genarate("Latitude 7300", "Dell")
check("非 5290 不被强制 layout 30",
      cfg_7300["DeviceProperties"]["Add"].get(AUDIO_PATH, {}).get("layout-id", 0) != 30)

print("\n[5] genarate 端到端结果")
_, cfg = run_genarate()
gpu_add = cfg["DeviceProperties"]["Add"].get(GPU_PATH, {})
check("端到端 GPU 属性全量一致", actual_gpu_hex(gpu_add) == expected_gpu_hex(),
      "got={}".format(actual_gpu_hex(gpu_add)))
check("端到端 audio layout=30",
      cfg["DeviceProperties"]["Add"].get(AUDIO_PATH, {}).get("layout-id") == 30)
nvram_delete = cfg["NVRAM"]["Delete"][NVRAM_GUID]
check("清理 ForceDisplayRotationInEFI", "ForceDisplayRotationInEFI" in nvram_delete,
      "delete={}".format(nvram_delete))
check("保留 secure-boot-model 清理", "secure-boot-model" in nvram_delete)
check("保留 csr-active-config 清理", "csr-active-config" in nvram_delete)
boot_args = cfg["NVRAM"]["Add"][NVRAM_GUID]["boot-args"]
check("boot-args 含 -no_compat_check", "-no_compat_check" in boot_args,
      "boot-args={}".format(boot_args))
check("Ventura 下 SecureBootModel=Default",
      cfg["Misc"]["Security"]["SecureBootModel"] == "Default")
q = cfg["Booter"]["Quirks"]
expected_q = {
    "DevirtualiseMmio": False,
    "EnableWriteUnprotector": True,
    "RebuildAppleMemoryMap": False,
    "SetupVirtualMap": True,
    "SyncRuntimePermissions": False,
}
check("Booter Quirks 对齐参考 EFI",
      all(q.get(k) == v for k, v in expected_q.items()),
      "got={}".format({k: q.get(k) for k in expected_q}))

print("\n[6] 非 5290 端到端不新增旋转变量清理")
_, cfg_other = run_genarate("Latitude 7300", "Dell")
other_delete = cfg_other["NVRAM"]["Delete"][NVRAM_GUID]
check("非 5290 不追加 ForceDisplayRotationInEFI",
      "ForceDisplayRotationInEFI" not in other_delete,
      "delete={}".format(other_delete))
other_gpu = cfg_other["DeviceProperties"]["Add"].get(GPU_PATH, {})
check("非 5290 GPU 不被覆盖", other_gpu.get("AAPL,ig-platform-id", b"").hex()
      == "00001659")

print("\n结果: {} PASS, {} FAIL".format(PASS, FAIL))
sys.exit(1 if FAIL else 0)
