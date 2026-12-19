# -*- coding: utf-8 -*-
"""常驻守卫：SecureBootModel 必须按 SMBIOS 的 T2 能力决定。

背景（用户 2026-12-19 实机截图 17:31:36）：
  x86\\legacyacap.im4m + <standard\\OS.dmg.root_hash> Err(0x0) → EXITBS:START
根因：非 T2 机型（2017 及更早）的 SecureBootModel=Default 会回退到 x86legacy
  manifest，boot.efi 校验 OS.dmg.root_hash 找不到签名文件而卡死。
  引擎原本只看 macOS 版本（darwin 20~22 一律 Default），漏判机型。

覆盖：
  - 非 T2 机型（MacBookPro11,x/13,x/14,x 等）在 darwin 20~22 → Disabled + Any；
  - T2 机型（MacBookPro15,x/16,x、iMac20,x、Macmini8,1 等）保持 Default（不破坏 5290/NUC）；
  - darwin>=23 一律 Disabled + Any（Tahoe EXITBS 修复不变）；
  - needs_oclp=True 一律 Disabled；
  - 真机 Inspiron 5567 (MacBookPro14,3) 与引擎输出一致。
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


def make_hardware():
    return {
        "CPU": {"Processor Name": "Intel Core i5-8250U", "Codename": "Kaby Lake",
                "Manufacturer": "Intel", "Core Count": "04",
                "SIMD Features": "SSE4.1, SSE4.2, AVX2"},
        "Motherboard": {"Platform": "Laptop", "Name": "TestBoard", "Chipset": "Sunrise Point-LP",
                        "Manufacturer": "Dell"},
        "BIOS": {"Firmware Type": "UEFI"},
        "GPU": {"UHD 620": {"Device Type": "Integrated GPU", "Device ID": "8086-5917",
                            "Manufacturer": "Intel", "Codename": "Kaby Lake"}},
        "Monitor": {}, "Sound": {}, "Network": {}, "System Devices": {},
        "Input": {}, "USB Controllers": {}, "Bluetooth": {}, "Storage Controllers": {},
        "SD Controller": {}, "Biometric": {},
    }


def make_kexts():
    return copy.deepcopy(kext_data.kexts)


def run(model, darwin, needs_oclp=False):
    cp = ConfigProdigy()
    cp.utils.request_input = lambda *a, **k: ""
    cp.utils.adjust_window_size = lambda *a, **k: None
    cfg = make_config()
    with contextlib.redirect_stdout(io.StringIO()):
        cp.genarate(make_hardware(), {}, model, darwin, needs_oclp, make_kexts(), cfg)
    sec = cfg["Misc"]["Security"]
    return sec.get("SecureBootModel"), sec.get("DmgLoading")


def main():
    print("=" * 72)
    print("[1] 非 T2 机型 darwin 20~22 → Disabled + Any（EXITBS root_hash 修复）")
    for model in ("MacBookPro11,5", "MacBookPro13,3", "MacBookPro14,3",
                  "iMac16,2", "iMac17,1", "Macmini7,1"):
        for darwin in ("20.6.0", "21.6.0", "22.6.0"):
            sbm, dmg = run(model, darwin)
            check("{} @ {} -> Disabled/Any".format(model, darwin),
                  sbm == "Disabled" and dmg == "Any", "got={}/{}".format(sbm, dmg))

    print("\n[2] T2 机型 darwin 20~22 → Default + Signed（不破坏 5290/NUC）")
    for model in ("MacBookPro15,2", "MacBookPro16,2", "iMac20,1",
                  "Macmini8,1", "MacPro7,1", "iMacPro1,1"):
        sbm, dmg = run(model, "22.6.0")
        check("{} @ 22.6.0 -> Default/Signed".format(model),
              sbm == "Default" and dmg == "Signed", "got={}/{}".format(sbm, dmg))

    print("\n[3] darwin>=23 一律 Disabled + Any（Tahoe EXITBS 修复不变）")
    for model in ("MacBookPro15,2", "MacBookPro14,3", "iMac20,1"):
        for darwin in ("23.6.0", "25.0.0", "26.0.0"):
            sbm, dmg = run(model, darwin)
            check("{} @ {} -> Disabled/Any".format(model, darwin),
                  sbm == "Disabled" and dmg == "Any", "got={}/{}".format(sbm, dmg))

    print("\n[4] needs_oclp=True 一律 Disabled")
    for model in ("MacBookPro15,2", "MacBookPro14,3"):
        sbm, dmg = run(model, "21.6.0", needs_oclp=True)
        check("{} OCLP -> Disabled/Any".format(model),
              sbm == "Disabled" and dmg == "Any", "got={}/{}".format(sbm, dmg))

    print("\n[5] 真机 Inspiron 5567 (MacBookPro14,3) 对齐")
    sbm, dmg = run("MacBookPro14,3", "21.6.0")
    check("Inspiron5567 真机 SBM=Disabled", sbm == "Disabled", "got=" + str(sbm))

    print("\n结果: {} PASS, {} FAIL".format(PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
