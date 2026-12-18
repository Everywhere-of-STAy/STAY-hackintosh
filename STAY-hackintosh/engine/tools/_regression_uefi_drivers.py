"""回归：UEFI 驱动缺失时写盘前能从内置包补齐，补不齐仍报错。

真实 bug：config 启用了 HfsPlus.efi，Drivers 目录里没有（HfsPlus 来自
OcBinaryData，不在 OpenCore 本体包），invariants() 直接阻断写盘，导致全
世界用户制作启动盘失败。修法是校验前先 restore_missing_drivers()。
"""
import os
import plistlib
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
sys.path.insert(0, ENGINE)

from STAY_usbboot.stayboot import validate  # noqa: E402


def _base_config(drivers):
    return {
        "Kernel": {"Add": []},
        "ACPI": {"Add": []},
        "UEFI": {"Drivers": [
            {"Enabled": True, "Path": name} for name in drivers
        ]},
        "Misc": {"Tools": [], "Boot": {}},
        "PlatformInfo": {"Generic": {
            "SystemSerialNumber": "C02TEST00001",
            "MLB": "C02TEST00001",
            "SystemUUID": "00000000-0000-4000-8000-000000000001",
            "SystemProductName": "MacPro7,1",
        }},
    }


def _write(efi, cfg):
    oc = os.path.join(efi, "EFI", "OC")
    os.makedirs(os.path.join(oc, "Drivers"), exist_ok=True)
    os.makedirs(os.path.join(oc, "Kexts"), exist_ok=True)
    os.makedirs(os.path.join(efi, "EFI", "BOOT"), exist_ok=True)
    with open(os.path.join(oc, "config.plist"), "wb") as fh:
        plistlib.dump(cfg, fh)
    with open(os.path.join(efi, "EFI", "BOOT", "BOOTx64.efi"), "wb") as fh:
        fh.write(b"boot")


def case_missing_bundled_driver_restored():
    """config 要 HfsPlus.efi，盘上没有 → 应从内置 OcBinaryData 补齐并通过校验。"""
    tmp = tempfile.mkdtemp(prefix="uefi-drv-")
    try:
        efi = os.path.join(tmp, "EFI-root")
        _write(efi, _base_config(["HfsPlus.efi", "OpenRuntime.efi"]))
        # 只放 OpenRuntime，故意缺 HfsPlus
        with open(os.path.join(efi, "EFI", "OC", "Drivers", "OpenRuntime.efi"), "wb") as fh:
            fh.write(b"runtime")
        before = validate.invariants(efi)
        assert any("HfsPlus.efi" in f for f in before), before

        restored = validate.restore_missing_drivers(efi)
        assert "HfsPlus.efi" in restored, restored
        assert os.path.isfile(os.path.join(efi, "EFI", "OC", "Drivers", "HfsPlus.efi"))
        assert validate.invariants(efi) == [], validate.invariants(efi)
        print("  PASS 缺失的内置驱动被补齐并通过校验")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def case_unknown_driver_still_fails():
    """config 要一个内置包里没有的驱动 → 补不回来，invariants 仍报缺失。"""
    tmp = tempfile.mkdtemp(prefix="uefi-drv-")
    try:
        efi = os.path.join(tmp, "EFI-root")
        name = "DefinitelyNotARealDriver.efi"
        _write(efi, _base_config([name]))
        restored = validate.restore_missing_drivers(efi)
        assert name not in restored, restored
        fails = validate.invariants(efi)
        assert any(name in f for f in fails), fails
        print("  PASS 未知驱动补不回来，仍报缺失")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def case_no_missing_is_noop():
    """驱动齐全时不改动任何文件。"""
    tmp = tempfile.mkdtemp(prefix="uefi-drv-")
    try:
        efi = os.path.join(tmp, "EFI-root")
        _write(efi, _base_config(["OpenRuntime.efi"]))
        with open(os.path.join(efi, "EFI", "OC", "Drivers", "OpenRuntime.efi"), "wb") as fh:
            fh.write(b"runtime")
        assert validate.restore_missing_drivers(efi) == []
        assert validate.invariants(efi) == []
        print("  PASS 无缺失时不改动")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def case_never_picks_ia32_driver():
    """OpenCore 包里 IA32/X64 同名，补齐必须取 X64，不能拿 32 位驱动充数。"""
    bundled = validate._bundled_drivers()
    for name in ("OpenRuntime.efi", "OpenCanopy.efi", "OpenHfsPlus.efi"):
        entry = bundled.get(name.lower())
        assert entry, name
        member = entry[1].replace("\\", "/").upper()
        assert "/IA32/" not in member and not member.startswith("IA32/"), (name, entry)
    print("  PASS 同名驱动只取 X64，不取 IA32")


def case_disabled_driver_ignored():
    """未启用的驱动不参与补齐/校验。"""
    tmp = tempfile.mkdtemp(prefix="uefi-drv-")
    try:
        efi = os.path.join(tmp, "EFI-root")
        cfg = _base_config([])
        cfg["UEFI"]["Drivers"] = [{"Enabled": False, "Path": "HfsPlus.efi"}]
        _write(efi, cfg)
        assert validate.restore_missing_drivers(efi) == []
        assert validate.invariants(efi) == []
        print("  PASS 未启用驱动被忽略")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    print("== UEFI 驱动缺失回归 ==")
    case_missing_bundled_driver_restored()
    case_unknown_driver_still_fails()
    case_no_missing_is_noop()
    case_never_picks_ia32_driver()
    case_disabled_driver_ignored()
    print("RESULT: 5/5 PASS")
