# -*- coding: utf-8 -*-
"""常驻守卫：引擎必须使用 OpCore-Simplify 作者的 OpenCore 1.0.9 构建。

背景：官方 acidanthera 仓库最新只到 1.0.8。1.0.9（lzhoang2801/OpenCorePkg）
修复 OcAppleKernelLib 的 AMP package 数与 CPUID 容量不匹配 —— 混合架构
P/E 核机型卡 EXITBS:START / EB.MM.AKM 的主因。用户实测换 1.0.9 能过 EB。

守卫三件事：
  1. OFFICIAL_OC_FALLBACK 指向 1.0.9 + 官方 sha + 正确来源；
  2. 内置包 Resources/ 与 assets/ 都是 1.0.9 且 sha 匹配；
  3. official_opencore_info() 实际返回 1.0.9（不会被内置包校验失败带回官方 1.0.8）。
"""
import hashlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

EXPECT_SHA = "941538d301d5b7d969018ed70722feb45370dc657fca0df71527e15513ec1262"
EXPECT_URL = "https://github.com/lzhoang2801/OpenCorePkg/releases/download/1.0.9/OpenCore-1.0.9-RELEASE.zip"

results = []


def arm(name, ok, detail=""):
    results.append(bool(ok))
    print(("  ok   " if ok else "  FAIL ") + name + (f"   [{detail}]" if detail else ""))


from Scripts import gathering_files as gf  # noqa: E402

fb = gf.OFFICIAL_OC_FALLBACK
arm("fallback 版本 = 1.0.9", fb.get("version") == "1.0.9", str(fb.get("version")))
arm("fallback sha 正确", str(fb.get("sha256", "")).lower() == EXPECT_SHA)
arm("fallback 来源 = lzhoang2801 1.0.9", fb.get("url") == EXPECT_URL)

for sub in ("Resources", "assets"):
    pkg = os.path.join(ROOT, sub, "OpenCore-1.0.9-RELEASE.zip")
    ok = os.path.isfile(pkg)
    arm(f"{sub}/ 内置 1.0.9 包存在", ok, pkg)
    if ok:
        digest = hashlib.sha256(open(pkg, "rb").read()).hexdigest()
        arm(f"{sub}/ 内置包 sha 匹配", digest == EXPECT_SHA, digest[:16])
    old = os.path.join(ROOT, sub, "OpenCore-1.0.8-RELEASE.zip")
    arm(f"{sub}/ 无残留 1.0.8 包", not os.path.isfile(old))

info = gf.official_opencore_info()
arm("official_opencore_info 返回 1.0.9", info.get("version") == "1.0.9", str(info.get("version")))
arm("official_opencore_info 命中内置包", bool(info.get("local_file")), str(info.get("local_file")))

print(f"opencore-version: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
