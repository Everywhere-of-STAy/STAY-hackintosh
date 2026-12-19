# -*- coding: utf-8 -*-
"""常驻守卫：Kaby Lake GT2 笔记本核显 platform-id 通用规则。

真机证据（跨机型，非单一机型过拟合）：
  - Dell Inspiron 5567 (i7-7500U / HD 620 / 5916) 真机 EFI: AAPL,ig-platform-id=00001659
  - Dell Latitude 5290 (i5-8350U / UHD 620 / 5917) 真机 EFI: 1659 平台家族
  - 引擎 igpu_properties() 第 188 行原意就是把 5916/5917/5921 归到 00001659，
    但 Laptop 分支无条件覆盖成 00001B59，回填判断又漏了 5916/5921，
    导致 5916 笔记本拿到错误的 1B59 + con1 定制。

覆盖：
  - 5916/5917/5921 Laptop 统一 00001659；
  - 其它 Kaby Lake GT2 笔记本 (5912/591B/591C/591E/5926/5927/5923) 保持 00001B59 + con1；
  - 桌面 / NUC 路径不受影响；
  - 5290 的 5917 定制仍生效。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts.config_prodigy import ConfigProdigy  # noqa: E402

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


def gpu(platform, did, monitor=None, is_5290=False):
    cp = ConfigProdigy()
    return cp.igpu_properties(
        platform, ("UHD 620", {"Device ID": "8086-" + did}),
        monitor or {}, "21.6.0", is_5290)


def main():
    print("=" * 72)
    print("[1] 5916/5917/5921 笔记本统一 00001659（真机对齐）")
    for did in ("5916", "5917", "5921", "87C0"):
        g = gpu("Laptop", did)
        check("Laptop " + did + " -> 00001659",
              g.get("AAPL,ig-platform-id") == "00001659",
              "got={}".format(g.get("AAPL,ig-platform-id")))

    print("\n[2] 其它 Kaby Lake GT2 笔记本保持 00001B59 + con1（不误伤）")
    for did in ("5912", "591B", "591C", "591E", "5926", "5927", "5923"):
        g = gpu("Laptop", did)
        check("Laptop " + did + " -> 00001B59 + con1",
              g.get("AAPL,ig-platform-id") == "00001B59"
              and "framebuffer-con1-alldata" in g,
              "got={}".format(g.get("AAPL,ig-platform-id")))

    print("\n[3] 桌面 / NUC 路径不受影响")
    desk = gpu("Desktop", "5916", {"m": {"Resolution": "1920x1080",
                                          "Connected GPU": "UHD 620"}})
    check("Desktop 5916 仍非 1B59 回填逻辑",
          desk.get("AAPL,ig-platform-id") == "00001259",
          "got={}".format(desk.get("AAPL,ig-platform-id")))
    nuc = gpu("NUC", "5917")
    check("NUC 5917 -> 00001E59", nuc.get("AAPL,ig-platform-id") == "00001E59",
          "got={}".format(nuc.get("AAPL,ig-platform-id")))

    print("\n[4] 5290 的 5917 定制仍生效")
    g5290 = gpu("Laptop", "5917", is_5290=True)
    check("5290 5917 -> 02002659 + con0",
          g5290.get("AAPL,ig-platform-id") == "02002659"
          and "framebuffer-con0-alldata" in g5290,
          "got={}".format(g5290.get("AAPL,ig-platform-id")))

    print("\n[5] 5916 不再套用 5290 专属 con0（即使 is_5290 也不叠 con0）")
    g5916_5290 = gpu("Laptop", "5916", is_5290=True)
    check("5290 + 5916 不套 con0 定制",
          "framebuffer-con0-alldata" not in g5916_5290,
          "got={}".format(g5916_5290.get("AAPL,ig-platform-id")))

    print("\n结果: {} PASS, {} FAIL".format(PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
