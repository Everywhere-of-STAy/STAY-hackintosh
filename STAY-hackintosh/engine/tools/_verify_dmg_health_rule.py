#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归验证：EFI 健康自检的 DmgLoading 规则必须与引擎联动规则一致。

引擎 config_prodigy.py:891 / stick.py:110 明确：
  SBM=Disabled → DmgLoading=Any；SBM=Default → DmgLoading=Signed。
HealthCheck 旧标准无脑要求 Signed，会把引擎正确产物误判为警告。
本守卫复刻 C# 联动判定，断言 4 种组合的结论与引擎一致。
"""
import re
import sys

CS = "../../Services/EfiHealthCheckService.cs"
ENGINE = "../Scripts/config_prodigy.py"


def verdict(sbm, dmg):
    sbm_disabled = (sbm or "").lower() == "disabled"
    dmg_any = (dmg or "").lower() == "any"
    dmg_signed = (dmg or "").lower() == "signed"
    return "Ok" if (sbm_disabled and dmg_any) or (not sbm_disabled and dmg_signed) else "Warning"


def main():
    passed = failed = 0

    def check(name, cond):
        nonlocal passed, failed
        if cond:
            passed += 1
            print("  PASS  " + name)
        else:
            failed += 1
            print("  FAIL  " + name)

    # 源码级守卫：C# 里必须是联动判定，不能再无脑 equals Signed。
    src = open(CS, encoding="utf-8").read()
    check("C# 用 sbmDisabled 联动变量", "bool sbmDisabled" in src)
    check("C# 用 dmgCompatible 组合判定", "dmgCompatible" in src)
    check("C# 覆盖 Any 组合", "dmgAny" in src and "dmgAny" in src)
    check("C# 不再无脑要求 Signed 判 Ok",
          'string.Equals(dmg, "Signed", StringComparison.OrdinalIgnoreCase)\n            ? new HealthIssue(HealthSeverity.Ok, "DmgLoading"' not in src)

    eng = open(ENGINE, encoding="utf-8").read()
    check("引擎仍是 SBM=Default→Signed 否则 Any",
          'config["Misc"]["Security"]["DmgLoading"] = "Signed" if secure_boot_model == "Default" else "Any"' in eng)

    print("== 4 种组合判定 ==")
    cases = [
        ("Disabled", "Any", "Ok", "引擎实际产物（非 T2 修复组合）"),
        ("Default", "Signed", "Ok", "T2 签名校验组合"),
        ("Disabled", "Signed", "Warning", "旧模板错配：会卡 EXITBS"),
        ("Default", "Any", "Warning", "T2 却放开 DMG：错配"),
    ]
    for sbm, dmg, want, label in cases:
        got = verdict(sbm, dmg)
        check(f"{label}：SBM={sbm},Dmg={dmg} → {want}", got == want)

    print("\n结果：%d 通过 / %d 失败" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
