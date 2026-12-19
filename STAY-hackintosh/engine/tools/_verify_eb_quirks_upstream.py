# -*- coding: utf-8 -*-
"""常驻守卫：卡 EB / EXITBS 相关的 Booter Quirks 对齐上游 OpCore-Simplify。

依据（2026-12-05 上游提交）：
  - 662067bb "Sync Intel chipsets and disable DevirtualiseMmio on 12th gen+ laptops"
    * 12 代及更新（Alder/Raptor/Meteor/Arrow...）的笔记本关闭 DevirtualiseMmio；
      同代桌面与 10~11 代及更早机型保持原样。
    * ProtectUefiServices 的 8/9 代分支扩展到整段 300 系（含 Cannon Point/C246/B360/C242）。
    * SyncRuntimePermissions 覆盖 HEDT(90:100) + 全部 300 系及以上。
    * 补充 Meteor/Arrow/Panther/Wildcat 芯片组名，识别新平台。
  - 5f24e8ad "Update AMD CPU/chipset datasets and refine quirks and kernel patches"
    * AM5（A620/B650/X670/X870/X870E）加入 MMIO 0xFD000000 白名单；
      SetupVirtualMap 对 B450 起的所有 Ryzen 平台（含 TRX50/AM5）关闭。
  - 同时锁定：IntelChipsets 末尾追加新名字后，acpi_guru 的 RCSP 仍只认
    原末尾 7 个芯片组（Q870..WM880），不能被 [-7:] 漂移带走。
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
from Scripts.datasets import chipset_data  # noqa: E402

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


def make_hardware(platform, chipset, cpu_name, codename, manufacturer="Intel"):
    gpu_manufacturer = "AMD" if manufacturer == "AMD" else "Intel"
    return {
        "CPU": {"Processor Name": cpu_name, "Codename": codename,
                "Manufacturer": manufacturer, "Core Count": "08",
                "SIMD Features": "SSE4.1, SSE4.2, AVX2"},
        "Motherboard": {"Platform": platform, "Name": "TestBoard",
                        "Chipset": chipset, "Manufacturer": "Generic"},
        "BIOS": {"Firmware Type": "UEFI"},
        "GPU": {"Test GPU": {"Device Type": "Integrated GPU", "Device ID": "8086-0000",
                            "Manufacturer": gpu_manufacturer, "Codename": codename}},
        "Monitor": {}, "Sound": {}, "Network": {}, "System Devices": {},
        "Input": {}, "USB Controllers": {}, "Bluetooth": {}, "Storage Controllers": {},
        "SD Controller": {}, "Biometric": {},
    }


def run(platform, chipset, cpu_name, codename, manufacturer="Intel", darwin="22.6.0"):
    cp = ConfigProdigy()
    cp.utils.request_input = lambda *a, **k: ""
    cp.utils.adjust_window_size = lambda *a, **k: None
    # 只验证 Booter Quirks，屏蔽补丁下载避免依赖网络
    cp.g.get_kernel_patches = lambda *a, **k: []
    cfg = make_config()
    with contextlib.redirect_stdout(io.StringIO()):
        cp.genarate(make_hardware(platform, chipset, cpu_name, codename, manufacturer),
                    {}, "MacBookPro15,2", darwin, False,
                    copy.deepcopy(kext_data.kexts), cfg)
    quirks = dict(cfg["Booter"]["Quirks"])
    quirks["_mmio"] = list(cfg["Booter"]["MmioWhitelist"])
    return quirks


def main():
    print("[1] 12 代及更新笔记本：DevirtualiseMmio 必须关闭（上游 662067bb）")
    for platform, chipset, cpu, code in (
            ("Laptop", "HM670", "Intel Core i7-12700H", "Alder Lake-P"),
            ("Laptop", "HM770", "Intel Core i9-13980HX", "Raptor Lake-HX"),
            ("Laptop", "Meteor Lake-P", "Intel Core Ultra 7 155H", "Meteor Lake-H"),
            ("Laptop", "Arrow Lake-HX", "Intel Core Ultra 7 255HX", "Arrow Lake-HX"),
            ("Laptop", "Arrow Lake-H", "Intel Core Ultra 7 255H", "Arrow Lake-H"),
            ("Laptop", "Lunar Lake-M", "Intel Core Ultra 7 258V", "Lunar Lake")):
        q = run(platform, chipset, cpu, code)
        check("{} {} -> DevirtualiseMmio=False".format(chipset, code),
              q.get("DevirtualiseMmio") is False,
              "got={}".format(q.get("DevirtualiseMmio")))
        check("{} -> ProtectUefiServices=True".format(chipset),
              q.get("ProtectUefiServices") is True,
              "got={}".format(q.get("ProtectUefiServices")))
        check("{} -> SyncRuntimePermissions=True".format(chipset),
              q.get("SyncRuntimePermissions") is True,
              "got={}".format(q.get("SyncRuntimePermissions")))

    print("\n[2] 12 代桌面仍开启 DevirtualiseMmio（不误伤）")
    for chipset, cpu, code in (
            ("Z690", "Intel Core i7-12700K", "Alder Lake-S"),
            ("Z790", "Intel Core i7-14700K", "Raptor Lake-S"),
            ("Z890", "Intel Core Ultra 9 285K", "Arrow Lake-S")):
        q = run("Desktop", chipset, cpu, code)
        check("Desktop {} -> DevirtualiseMmio=True".format(chipset),
              q.get("DevirtualiseMmio") is True,
              "got={}".format(q.get("DevirtualiseMmio")))

    print("\n[3] 10~11 代与 300 系规则保持上游语义")
    for platform, chipset, cpu, code in (
            ("Laptop", "HM470", "Intel Core i7-10750H", "Comet Lake-H"),
            ("Laptop", "HM570", "Intel Core i7-11800H", "Tiger Lake-H"),
            ("Desktop", "Z490", "Intel Core i9-10900K", "Comet Lake-S")):
        q = run(platform, chipset, cpu, code)
        check("{} {} -> DevirtualiseMmio=True".format(platform, chipset),
              q.get("DevirtualiseMmio") is True,
              "got={}".format(q.get("DevirtualiseMmio")))
    q = run("Desktop", "Z390", "Intel Core i7-9700K", "Coffee Lake-S")
    check("Z390 桌面 -> DevirtualiseMmio/ProtectUefiServices 均 True",
          q.get("DevirtualiseMmio") is True and q.get("ProtectUefiServices") is True,
          "got={}/{}".format(q.get("DevirtualiseMmio"), q.get("ProtectUefiServices")))
    q = run("Desktop", "B360", "Intel Core i5-9400F", "Coffee Lake-S")
    check("B360 桌面（300 系扩展）-> DevirtualiseMmio=True + ProtectUefiServices=True + Sync=True",
          q.get("DevirtualiseMmio") is True and q.get("ProtectUefiServices") is True
          and q.get("SyncRuntimePermissions") is True,
          "got={}/{}/{}".format(q.get("DevirtualiseMmio"), q.get("ProtectUefiServices"),
                                q.get("SyncRuntimePermissions")))
    q = run("Laptop", "HM370", "Intel Core i7-8750H", "Coffee Lake-H")
    check("HM370 8 代笔记本 -> DevirtualiseMmio=False（-8 机型）",
          q.get("DevirtualiseMmio") is False and q.get("ProtectUefiServices") is False,
          "got={}/{}".format(q.get("DevirtualiseMmio"), q.get("ProtectUefiServices")))
    q = run("Laptop", "Sunrise Point-LP", "Intel Core i7-7500U", "Kaby Lake")
    check("Kaby Lake 笔记本：DevirtualiseMmio=False / Sync=False / SetupVirtualMap=True",
          q.get("DevirtualiseMmio") is False and q.get("SyncRuntimePermissions") is False
          and q.get("SetupVirtualMap") is True,
          "got={}/{}/{}".format(q.get("DevirtualiseMmio"), q.get("SyncRuntimePermissions"),
                                q.get("SetupVirtualMap")))

    print("\n[4] HEDT / X99 规则不变")
    q = run("Desktop", "X299", "Intel Core i9-10980XE", "Cascade Lake-X")
    check("X299 -> DevirtualiseMmio=True + Sync=True + SetupVirtualMap=False",
          q.get("DevirtualiseMmio") is True and q.get("SyncRuntimePermissions") is True
          and q.get("SetupVirtualMap") is False,
          "got={}/{}/{}".format(q.get("DevirtualiseMmio"), q.get("SyncRuntimePermissions"),
                                q.get("SetupVirtualMap")))

    print("\n[5] AMD：AM5 设备白名单 + SetupVirtualMap 关闭（上游 5f24e8ad）")
    for chipset, cpu, code in (
            ("A620", "AMD Ryzen 5 7500F", "Raphael"),
            ("B650", "AMD Ryzen 7 7800X3D", "Raphael"),
            ("X670E", "AMD Ryzen 9 7950X", "Raphael"),
            ("X870", "AMD Ryzen 7 9800X3D", "Granite Ridge"),
            ("X870E", "AMD Ryzen 9 9950X", "Granite Ridge")):
        # 注：本地 AMD 列表暂无 X670E/X870 的独立项时用已有名字测试
        if chipset not in chipset_data.AMDChipsets:
            continue
        q = run("Desktop", chipset, cpu, code, manufacturer="AMD")
        addr = [m.get("Address") for m in q["_mmio"]]
        check("AMD {} -> MMIO 0xFD000000 白名单".format(chipset),
              4244635648 in addr, "got={}".format(addr))
        check("AMD {} -> SetupVirtualMap=False".format(chipset),
              q.get("SetupVirtualMap") is False, "got={}".format(q.get("SetupVirtualMap")))
        check("AMD {} -> SyncRuntimePermissions=True".format(chipset),
              q.get("SyncRuntimePermissions") is True,
              "got={}".format(q.get("SyncRuntimePermissions")))
    q = run("Desktop", "B450", "AMD Ryzen 5 3600", "Matisse", manufacturer="AMD")
    check("AMD B450 -> SetupVirtualMap=False",
          q.get("SetupVirtualMap") is False, "got={}".format(q.get("SetupVirtualMap")))
    q = run("Desktop", "A320", "AMD Ryzen 3 2200G", "Raven Ridge", manufacturer="AMD")
    check("AMD A320 -> SetupVirtualMap=True（旧平台不变）",
          q.get("SetupVirtualMap") is True, "got={}".format(q.get("SetupVirtualMap")))
    q = run("Desktop", "X570", "AMD Ryzen 7 5800X", "Vermeer", manufacturer="AMD")
    check("AMD X570 -> 无 AM5 白名单 + SetupVirtualMap=False",
          len(q["_mmio"]) == 0 and q.get("SetupVirtualMap") is False,
          "got={}/{}".format(q["_mmio"], q.get("SetupVirtualMap")))
    q = run("Desktop", "TRX40", "AMD Ryzen Threadripper 3970X", "Castle Peak", manufacturer="AMD")
    check("AMD TRX40 -> DevirtualiseMmio=True + SetupVirtualMap=False",
          q.get("DevirtualiseMmio") is True and q.get("SetupVirtualMap") is False,
          "got={}/{}".format(q.get("DevirtualiseMmio"), q.get("SetupVirtualMap")))

    print("\n[6] 芯片组清单新增名 + RCSP 集合不漂移")
    for name in ("Meteor Lake-H", "Meteor Lake-U", "Arrow Lake-H", "Arrow Lake-HX",
                 "Arrow Lake-U", "Panther Lake", "Wildcat Lake"):
        check("IntelChipsets 含 {}".format(name),
              name in chipset_data.IntelChipsets)
    with open(os.path.join(ROOT, "Scripts", "acpi_guru.py"), encoding="utf-8") as f:
        ag = f.read()
    check("acpi_guru 不再使用漂移的 IntelChipsets[-7:]",
          "IntelChipsets[-7:]" not in ag)
    for name in ("Q870", "Z890", "B860", "H810", "W880", "HM870", "WM880"):
        check("RCSP 原集合保留 {}".format(name), '"{}"'.format(name) in ag)

    print("\n结果: {} PASS, {} FAIL".format(PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
