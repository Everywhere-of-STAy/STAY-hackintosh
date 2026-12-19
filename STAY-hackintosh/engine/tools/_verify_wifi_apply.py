#!/usr/bin/env python3
"""网卡驱动注入常驻回归：用 mock EFI 验证六个方案都按项目 README 写入。

不触网：_download 被替换成本地合成 zip。覆盖：
  Darwin→营销版本映射 / 按版本选包 / Kernel Add 顺序 / 冲突移除 /
  依赖 kext 补齐 / Kernel Block / boot-args / NVRAM / SecureBootModel /
  MateBook 13 三张网卡自动识别。
"""
import os
import plistlib
import shutil
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from Scripts.extra_drivers import wifi, wifi_apply  # noqa: E402

BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
PASSED = 0
FAILED = []


def check(condition, message):
    global PASSED
    if condition:
        PASSED += 1
    else:
        FAILED.append(message)
        print("  FAIL  " + message)


def _info(name):
    return plistlib.dumps({"CFBundleExecutable": name.split(".")[0]})


def make_zip(path, bundles):
    """bundles: ['Foo.kext', 'Parent.kext/Contents/PlugIns/Child.kext']。"""
    with zipfile.ZipFile(path, "w") as z:
        for bundle in bundles:
            exe = bundle.split("/")[-1].split(".")[0]
            z.writestr(bundle + "/Contents/Info.plist", _info(exe))
            z.writestr(bundle + "/Contents/MacOS/" + exe, b"binary")


PACKAGE_KEXTS = {
    "SimpleBCM-v1.2.1-RELEASE.zip": ["SimpleBCM.kext"],
    "ForbiddenItlwm-0.6.0-beta.4-Tahoe.zip": ["ForbiddenItlwm.kext"],
    "ForbiddenItlwm-0.6.0-beta.4-Sequoia.zip": ["ForbiddenItlwm.kext"],
    "ForbiddenItlwm-0.6.0-beta.4-Sonoma.zip": ["ForbiddenItlwm.kext"],
    "BTLEAdvFixup-0.9.4-Tahoe.zip": ["BTLEAdvFixup.kext"],
    "BTLEAdvFixup-0.9.4-Sequoia.zip": ["BTLEAdvFixup.kext"],
    "BTLEAdvFixup-0.9.4-Sonoma.zip": ["BTLEAdvFixup.kext"],
    "AirportIntel.V1.4.Beta.kext.zip": ["AirportIntel.kext"],
    "BTLEAdvFixup.V1.4.Beta.kext.zip": ["BTLEAdvFixup.kext"],
    "AirPort_RTW89-0.7.1.zip": [
        "AirPort_RTW89.kext",
        "AirPort_RTW89.kext/Contents/PlugIns/AirPortRTW89Front.kext",
        "AirPort_RTW89.kext/Contents/PlugIns/OwlyAirLinkBridge.kext",
        "BroadTek.kext",
    ],
    "AirPort_RTW89-0.7.1-tools.zip": [],
    "AirportRTW-Tahoe-Release.zip": ["AirportRTW.kext"],
    "AirportRTW-Sequoia-Release.zip": ["AirportRTW.kext"],
    "AirportRTW-Sonoma14.4-Release.zip": ["AirportRTW.kext"],
    "MtkWireless-1.1.3-RELEASE.zip": ["MtkWirelessWifi.kext", "MtkWirelessBT.kext"],
    "AMFIPass-v1.4.1-RELEASE.zip": ["AMFIPass.kext"],
    "IOSkywalkFamily-v1.2.0.zip": ["IOSkywalkFamily.kext"],
    "IO80211FamilyLegacy-v1.0.0.zip": ["IO80211FamilyLegacy.kext"],
    "BlueToolFixup-v2.6.9-RELEASE.zip": ["BlueToolFixup.kext"],
    "IntelBluetooth-v2.4.0.zip": ["IntelBluetoothFirmware.kext", "IntelBTPatcher.kext"],
}


def _entry(bundle):
    return {"BundlePath": bundle, "Enabled": True, "ExecutablePath": "Contents/MacOS/X",
            "PlistPath": "Contents/Info.plist", "MinKernel": "", "MaxKernel": ""}


def new_efi(tmp, name):
    efi = os.path.join(tmp, name, "EFI")
    kexts = os.path.join(efi, "OC", "Kexts")
    os.makedirs(kexts)
    os.makedirs(os.path.join(kexts, "Lilu.kext", "Contents", "MacOS"))
    cfg = {
        "Kernel": {
            "Add": [_entry("Lilu.kext"), _entry("AirportItlwm.kext"),
                    _entry("IntelBTPatcher.kext"), _entry("IOSkywalkFamily.kext")],
            "Block": [{"Identifier": "com.apple.iokit.IOSkywalkFamily", "Strategy": "Exclude",
                       "Arch": "x86_64", "MinKernel": "23.0.0", "MaxKernel": "", "Enabled": True}],
        },
        "NVRAM": {"Add": {BOOT_GUID: {"boot-args": "-v"}}, "Delete": {BOOT_GUID: []}},
        "Misc": {"Security": {"SecureBootModel": "Default"}},
    }
    with open(os.path.join(efi, "OC", "config.plist"), "wb") as fh:
        plistlib.dump(cfg, fh)
    return efi


def load(efi):
    with open(os.path.join(efi, "OC", "config.plist"), "rb") as fh:
        return plistlib.load(fh)


def bundles(cfg):
    return [e.get("BundlePath") for e in cfg["Kernel"]["Add"]]


def entry(cfg, name):
    return next((e for e in cfg["Kernel"]["Add"] if e.get("BundlePath") == name), {})


def args(cfg):
    return str(cfg["NVRAM"]["Add"][BOOT_GUID].get("boot-args", "")).split()


def run(efi, key, darwin):
    return wifi_apply.apply(efi, key, darwin, lambda _m: None)


def main():
    tmp = tempfile.mkdtemp(prefix="stay-wifi-verify-")
    original_download = wifi_apply._download

    def fake_download(package):
        path = os.path.join(tmp, "_pkg", package["name"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.isfile(path):
            make_zip(path, PACKAGE_KEXTS.get(package["name"], []))
        return path

    wifi_apply._download = fake_download
    try:
        print("[1] Darwin 版本映射与按版本选包")
        check(wifi.macos_major("25.99.99") == "26", "Darwin 25 应映射到 Tahoe 26")
        check(wifi.macos_major("24.99.99") == "15", "Darwin 24 应映射到 Sequoia 15")
        check(wifi.macos_major("23.99.99") == "14", "Darwin 23 应映射到 Sonoma 14")
        check(wifi.macos_major("26.99.99") == "27", "Darwin 26 应映射到 GoldenGate 27")
        check(wifi.macos_major("26.2") == "26", "营销版本 26.2 应原样识别")
        intel = {"forbiddenitlwm": ["Intel AX201"]}
        check(any("Tahoe" in p for p in wifi.recommend_packages(intel, "25.99.99")["forbiddenitlwm"]),
              "Darwin 25 必须选 Tahoe 版 ForbiddenItlwm")
        check(any("Sequoia" in p for p in wifi.recommend_packages(intel, "24.99.99")["forbiddenitlwm"]),
              "Darwin 24 必须选 Sequoia 版 ForbiddenItlwm")
        check(any("Sonoma" in p for p in wifi.recommend_packages(intel, "23.99.99")["forbiddenitlwm"]),
              "Darwin 23 必须选 Sonoma 版 ForbiddenItlwm")

        print("[2] MateBook 13 三张网卡自动识别")
        report = {"Network": {
            "Intel(R) Wi-Fi 6 AX201 160MHz": {"Device ID": "8086-A0F0"},
            "Intel(R) Wireless-AC 9560": {"Device ID": "8086-A370"},
            "Realtek 8822CE Wireless LAN 802.11ac PCI-E NIC": {"Device ID": "10EC-C822"},
            "Realtek PCIe GbE Family Controller": {"Device ID": "10EC-8168"},
        }}
        found = wifi.detect(report)
        check("forbiddenitlwm" in found, "AX201 应命中 Intel 方案")
        check("Realtek PCIe GbE Family Controller" not in
              [n for names in found.values() for n in names], "以太网不能被识别成 Wi-Fi")
        rt_report = {"Network": {
            "Realtek 8822CE Wireless LAN 802.11ac PCI-E NIC": {"Device ID": "10EC-C822"}}}
        check("airportrtw" in wifi.detect(rt_report), "RTL8822CE 应命中 AirportRTW")
        check("airportrtw89" not in wifi.detect(rt_report), "RTL8822CE 不应命中 RTW89")

        print("[3] ForbiddenItlwm（Tahoe）：原生栈、顺序、NVRAM、版本绑定")
        efi = new_efi(tmp, "forbidden")
        run(efi, "forbiddenitlwm", "25.99.99")
        cfg = load(efi)
        got = bundles(cfg)
        check("AirportItlwm.kext" not in got, "必须移除 AirportItlwm")
        check("IntelBTPatcher.kext" in [e["BundlePath"] for e in cfg["Kernel"]["Add"]
                                       if not e.get("Enabled", True)], "IntelBTPatcher 必须禁用")
        check(got.index("Lilu.kext") < got.index("IntelBluetoothFirmware.kext") <
              got.index("BlueToolFixup.kext") < got.index("BTLEAdvFixup.kext") <
              got.index("ForbiddenItlwm.kext"), "ForbiddenItlwm 加载顺序错误")
        check("-btleadv" in args(cfg), "必须写入 -btleadv")
        check("boot-args" in cfg["NVRAM"]["Delete"][BOOT_GUID], "boot-args 必须列入 NVRAM Delete")
        check(entry(cfg, "ForbiddenItlwm.kext").get("MinKernel") == "25.0.0", "Tahoe kext 必须绑 MinKernel 25")
        check(entry(cfg, "ForbiddenItlwm.kext").get("MaxKernel") == "25.99.99", "Tahoe kext 必须绑 MaxKernel 25")
        check(not [b for b in cfg["Kernel"]["Block"] if b["Identifier"] == "com.apple.iokit.IOSkywalkFamily"],
              "必须删除 OCLP 遗留的 IOSkywalk Block")

        print("[4] SimpleBCM：Tahoe 才加 -sbcmawdlcc，删 Skywalk Block")
        efi = new_efi(tmp, "bcm25")
        run(efi, "simplebcm", "25.99.99")
        check("-sbcmawdlcc" in args(load(efi)), "Tahoe 必须加 -sbcmawdlcc")
        efi = new_efi(tmp, "bcm24")
        run(efi, "simplebcm", "24.99.99")
        cfg = load(efi)
        check("-sbcmawdlcc" not in args(cfg), "Sequoia 不应加 -sbcmawdlcc")
        check("SimpleBCM.kext" in bundles(cfg), "SimpleBCM kext 必须写入")
        check(not [b for b in cfg["Kernel"]["Block"] if b["Identifier"] == "com.apple.iokit.IOSkywalkFamily"],
              "SimpleBCM 必须删除 IOSkywalk Block")

        print("[5] AirportRTW（RTL8822CE）：只用 AMFIPass，不用 OCLP 旧栈")
        efi = new_efi(tmp, "rtw88")
        run(efi, "airportrtw", "25.99.99")
        cfg = load(efi)
        got = bundles(cfg)
        check("AirportRTW.kext" in got and "AMFIPass.kext" in got, "必须加载 AirportRTW + AMFIPass")
        check(got.index("Lilu.kext") < got.index("AMFIPass.kext") < got.index("AirportRTW.kext"),
              "顺序必须是 Lilu → AMFIPass → AirportRTW")
        check("IOSkywalkFamily.kext" not in got and "IO80211FamilyLegacy.kext" not in got,
              "RTW88 不应加载 OCLP 旧 Wi-Fi 栈")
        check(cfg["Misc"]["Security"]["SecureBootModel"] == "Disabled", "SecureBootModel 必须 Disabled")
        check(not [b for b in cfg["Kernel"]["Block"] if b["Identifier"] == "com.apple.iokit.IOSkywalkFamily"],
              "RTW88 不应新增 Skywalk Block")

        print("[6] AirPort_RTW89：OCLP 三件套 + Block + 插件顺序")
        efi = new_efi(tmp, "rtw89")
        run(efi, "airportrtw89", "25.99.99")
        cfg = load(efi)
        got = bundles(cfg)
        for name in ("IOSkywalkFamily.kext", "IO80211FamilyLegacy.kext", "AMFIPass.kext",
                     "AirPort_RTW89.kext", "BroadTek.kext",
                     "AirPortRTW89Front.kext", "OwlyAirLinkBridge.kext"):
            check(name in got, "RTW89 缺少 " + name)
        check(got.index("Lilu.kext") < got.index("IOSkywalkFamily.kext") <
              got.index("IO80211FamilyLegacy.kext") < got.index("AMFIPass.kext") <
              got.index("AirPort_RTW89.kext"), "RTW89 加载顺序错误")
        check(any(b["Identifier"] == "com.apple.iokit.IOSkywalkFamily" for b in cfg["Kernel"]["Block"]),
              "RTW89 必须写 Skywalk Block")
        check("-amfipassbeta" in args(cfg) and "-broadtekp2poff" in args(cfg), "RTW89 boot-args 缺失")
        check(cfg["Misc"]["Security"]["SecureBootModel"] == "Disabled", "RTW89 SecureBootModel 必须 Disabled")

        print("[7] MtkWireless：蓝牙 NVRAM、Min/Max、加载顺序")
        efi = new_efi(tmp, "mtk")
        run(efi, "mtkwireless", "25.99.99")
        cfg = load(efi)
        got = bundles(cfg)
        check(got.index("Lilu.kext") < got.index("BlueToolFixup.kext") <
              got.index("MtkWirelessWifi.kext") < got.index("MtkWirelessBT.kext"),
              "MTK 加载顺序错误")
        check("AirportItlwm.kext" not in got, "必须移除其它 Wi-Fi kext")
        nv = cfg["NVRAM"]["Add"][BOOT_GUID]
        check(nv.get("bluetoothInternalControllerInfo") == bytes(14), "MTK 蓝牙键应为 14 个零字节")
        check(nv.get("bluetoothExternalDongleFailed") == bytes(1), "MTK 蓝牙键应为 1 个零字节")
        dl = cfg["NVRAM"]["Delete"][BOOT_GUID]
        check("bluetoothInternalControllerInfo" in dl and "bluetoothExternalDongleFailed" in dl,
              "MTK 两个蓝牙键必须列入 NVRAM Delete")
        check(entry(cfg, "MtkWirelessWifi.kext").get("MinKernel") == "25.0.0" and
              entry(cfg, "MtkWirelessWifi.kext").get("MaxKernel") == "25.99.99",
              "MtkWirelessWifi 必须绑定 Darwin 25")
        check(entry(cfg, "BlueToolFixup.kext").get("MinKernel") == "21.0.0",
              "BlueToolFixup 必须 MinKernel 21")

        print("[8] AirportIntel（Sonoma）：专属 kext 版本绑定")
        efi = new_efi(tmp, "intel14")
        run(efi, "airportintel", "23.99.99")
        cfg = load(efi)
        check(entry(cfg, "AirportIntel.kext").get("MinKernel") == "23.4.0",
              "AirportIntel 必须绑 MinKernel 23.4.0")
        check("-btleadv" in args(cfg), "AirportIntel 必须写 -btleadv")
        check(not [b for b in cfg["Kernel"]["Block"] if b["Identifier"] == "com.apple.iokit.IOSkywalkFamily"],
              "AirportIntel 必须删除 Skywalk Block")

        print("[9] 备份与报告")
        efi = new_efi(tmp, "backup")
        run(efi, "simplebcm", "25.99.99")
        check(os.path.isfile(os.path.join(efi, "OC", "config.plist.pre-wifi")), "必须备份 config.plist")
        check(os.path.isfile(os.path.join(os.path.dirname(efi), "网卡驱动已应用.txt")), "必须写应用说明")

    finally:
        wifi_apply._download = original_download
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n通过 {}/{}".format(PASSED, PASSED + len(FAILED)))
    if FAILED:
        for msg in FAILED:
            print("  - " + msg)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
