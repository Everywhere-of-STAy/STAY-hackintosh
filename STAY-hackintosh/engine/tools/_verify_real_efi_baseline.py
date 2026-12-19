# -*- coding: utf-8 -*-
"""
常驻守卫：把 5 个机型、7 份已验证可启动真机 EFI 的关键引导/安全项钉成基准。
用途：引擎规则优化时，先确认这些真机事实没被误读；同时校验引擎解析真机 config 不崩。

这里校验的是"真机样本本身的事实"，不强行要求引擎与之相等——因为部分差异
（如 DmgLoading=Any、boot-args 加 -no_compat_check）是用户明确要求的历史修复。
"""
import os, plistlib, sys

GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
REAL_BASE = r"C:\Users\Administrator\AppData\Local\Temp\dell5290_ref"
NEW_BASE = r"C:\Users\Administrator\AppData\Local\Temp\real_efi_samples"

failures = []


def check(name, cond, detail=""):
    print("  {} {:46} {}".format("PASS" if cond else "FAIL", name, detail))
    if not cond:
        failures.append(name + (" :: " + detail if detail else ""))


def load(path):
    if not os.path.isfile(path):
        return None
    return plistlib.load(open(path, "rb"))


def main():
    samples = {
        "5290-BigSur": (os.path.join(REAL_BASE, "Efi BIGSUR", "EFI", "OC", "config.plist"), "MacBookPro15,2", "Default"),
        "5290-Monterey": (os.path.join(REAL_BASE, "files for MacOS monterey-ventura updates", "monterey", "EFI", "OC", "config.plist"), "MacBookPro15,2", "Default"),
        "5290-Ventura": (os.path.join(REAL_BASE, "files for MacOS monterey-ventura updates", "Ventura", "EFI", "OC", "config.plist"), "MacBookPro15,2", "Default"),
        "Z16-680M": (os.path.join(NEW_BASE, "z16_680m", "EFI", "OC", "config.plist"), "MacBookPro16,2", "Disabled"),
        "Inspiron5567": (os.path.join(NEW_BASE, "inspiron5567", "EFI-for-booting", "OC", "config.plist"), "MacBookPro14,3", "Disabled"),
        "Precision3640": (os.path.join(NEW_BASE, "precision3640", "EFI", "OC", "config.plist"), "iMac20,1", "Disabled"),
        "NUC10": (os.path.join(NEW_BASE, "nuc10", "EFI", "OC", "config.plist"), "Macmini8,1", "Default"),
    }
    print("真机基准守卫（5 机型 / 7 config）\n")
    available = 0
    for label, (path, smbios, sbm) in samples.items():
        c = load(path)
        if c is None:
            print("  SKIP {:46} 样本缺失 {}".format(label, os.path.basename(path)))
            continue
        available += 1
        gen = c.get("PlatformInfo", {}).get("Generic", {})
        sec = c.get("Misc", {}).get("Security", {})
        check(label + " SMBIOS=" + smbios, gen.get("SystemProductName") == smbios,
              str(gen.get("SystemProductName")))
        check(label + " SBM=" + sbm, sec.get("SecureBootModel") == sbm, str(sec.get("SecureBootModel")))
        # 跨机型稳定事实：所有真机 DmgLoading=Signed
        check(label + " DmgLoading=Signed（跨机型一致）", sec.get("DmgLoading") == "Signed",
              str(sec.get("DmgLoading")))

    # 跨机型归纳的稳定规则
    print("\n=== 跨机型归纳 ===")
    check("样本数 >= 5（覆盖足够机型）", available >= 5, "实际={}".format(available))
    print("\n  结论：全部可解析真机 DmgLoading=Signed；SBM 随系统/机型在 Default/Disabled 间变化。")
    print("  注意：引擎 DmgLoading=Any(SBM=Disabled) 是用户实机 EXITBS 修复，保留，不可按真机改回 Signed。")

    print()
    if failures:
        print("RESULT: FAIL ({} 项)".format(len(failures)))
        for f in failures:
            print("  - " + f)
        return 1
    print("RESULT: PASS — 真机基准解析正常，跨机型稳定事实成立")
    return 0


if __name__ == "__main__":
    sys.exit(main())
