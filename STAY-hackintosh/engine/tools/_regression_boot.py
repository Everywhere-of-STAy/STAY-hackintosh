#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常驻回归测试：生成的 EFI 不会卡在 EXITBS:START（root_hash 校验失败）。

背景（用户 2026-12-17 实机截图）：
  EB.LD.OFSOPEN Err(0xE) <usr\\standalone\\OS.dmg.root_hash>
  EB.RH.LRH Err(0xE) → LOG:EXITBS:START
根因：SBM=Disabled 时 DmgLoading 仍为模板默认 Signed，OpenCore 去校验恢复镜像
的 root_hash 找不到而卡死。修复要求 SBM=Disabled ↔ DmgLoading=Any。

这个脚本守住两条产出路径，任何一条回退都让测试变红（不要删、不要放宽）：
  1. 生成源头 config_prodigy.py：SBM 与 DmgLoading 必须联动；
  2. U 盘写入兜底 stick._reveal_installer：把旧/错 config 纠正为 Any。
"""

import os
import plistlib
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

failures = []


def check(name, cond, detail=""):
    print("  {} {:44} {}".format("PASS" if cond else "FAIL", name, detail))
    if not cond:
        failures.append(name + (" :: " + detail if detail else ""))


def source_check():
    """源码级守卫：config_prodigy 里 DmgLoading 必须按 secure_boot_model 联动。"""
    print("=== 生成源头 config_prodigy.py ===")
    src = open(os.path.join(ROOT, "Scripts", "config_prodigy.py"), encoding="utf-8").read()
    check("DmgLoading 由 secure_boot_model 联动设置",
          'config["Misc"]["Security"]["DmgLoading"]' in src and "secure_boot_model" in src)
    # 必须存在 Disabled -> Any 的映射，而不是写死 Signed
    m = re.search(r'\["DmgLoading"\]\s*=\s*"Signed" if secure_boot_model == "Default" else "Any"', src)
    check("SBM=Disabled → DmgLoading=Any（非写死 Signed）", bool(m))


def usb_path_check():
    """行为守卫：_reveal_installer 把旧 config 的 Signed 纠正为 Any。"""
    print("\n=== U 盘写入兜底 stick._reveal_installer ===")
    from STAY_usbboot.stick import _reveal_installer, _BOOT_GUID

    root = tempfile.mkdtemp(prefix="stay-boot-reg-")
    try:
        oc = os.path.join(root, "EFI", "OC")
        os.makedirs(oc)
        boot_guid = _BOOT_GUID
        cfg = {
            "Misc": {
                "Security": {"SecureBootModel": "Disabled", "DmgLoading": "Signed"},
                "Boot": {"HideAuxiliary": True},
            },
            "NVRAM": {"Delete": {boot_guid: []}},
        }
        plist = os.path.join(oc, "config.plist")
        with open(plist, "wb") as f:
            plistlib.dump(cfg, f)

        _reveal_installer(root)

        with open(plist, "rb") as f:
            out = plistlib.load(f)
        sec = out["Misc"]["Security"]
        check("DmgLoading 纠正为 Any", sec.get("DmgLoading") == "Any",
              "实际=" + repr(sec.get("DmgLoading")))
        check("SecureBootModel 保持 Disabled", sec.get("SecureBootModel") == "Disabled")
        check("NVRAM 清理 secure-boot-model",
              "secure-boot-model" in out["NVRAM"]["Delete"].get(boot_guid, []))
        check("HideAuxiliary=False（安装项可见）",
              out["Misc"]["Boot"].get("HideAuxiliary") is False)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    print("EXITBS root_hash 守卫\n")
    source_check()
    usb_path_check()
    print()
    if failures:
        print("RESULT: FAIL ({} 项)".format(len(failures)))
        for f in failures:
            print("  - " + f)
        return 1
    print("RESULT: PASS — 两条产出路径都不会再写出 DmgLoading=Signed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
