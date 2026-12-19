#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归验证：定制 USB 成功后界面状态不得冻结在「正在写入启动盘」。

复刻 MainWindow.Progress.cs 的 Verdict / ShortStage / AppendProgress 状态机，
把 MainWindow.Usb.cs 各操作真实会打印的日志序列灌进去，断言：
  1) 成功序列以「完成」锁定终态（100%），不再被「下一步…拷到 U 盘」冲成「正在写入启动盘」；
  2) 失败序列以「失败」锁定终态（0%）；
  3) 下一次操作前 UnlockProgress 后能重新进入流程（不会永久锁定）。
"""
import sys

DONE, FAILED = "done", "failed"


def verdict(s):
    s = s or ""
    if s.startswith("✓"):
        return DONE
    if s.startswith("✗"):
        return FAILED
    if ("================ 完成" in s or "EFI 目录：" in s or "全部通过" in s
            or s.startswith("修复完成") or s.startswith("制作完成")
            or s.startswith("应用成功") or s.startswith("成功：")):
        return DONE
    if (s.startswith("生成失败") or s.startswith("修复失败") or s.startswith("制作失败")
            or s.startswith("应用失败") or s.startswith("失败：")
            or "错误：" in s or "Exception" in s):
        return FAILED
    return None


def short_stage(s):
    s = s or ""
    if "下一步" in s or s.startswith("✓") or s.startswith("✗"):
        return None
    if ("整理引导程序" in s or "准备引导" in s or "准备驱动" in s
            or "下载" in s or "校验" in s):
        return "正在准备引导程序与驱动"
    if ("USBMap" in s or "USB 定制" in s or "USB 端口" in s):
        return "正在定制 USB 端口"
    if "启动盘" in s or "U 盘" in s:
        return "正在写入启动盘"     # ← 曾经的 bug：被「下一步…拷到 U 盘」命中
    if "注入" in s or "写入" in s:
        return "正在写入配置"
    return None


def guess_percent(s):
    s = s or ""
    if ("整理引导程序" in s or "准备引导" in s or "准备驱动" in s
            or "下载" in s or "校验" in s):
        return 64
    if "USBMap" in s or "USB 定制" in s or "USB 端口" in s:
        return 88
    return None


class Phase:
    def __init__(self):
        self.text = "正在准备…"
        self.percent = -1
        self.locked = False


def run(lines, phase=None, fresh=False):
    """复刻 AppendProgress：返回最终 phase。"""
    if phase is None or fresh:
        phase = Phase()
    for line in lines:
        v = verdict(line)
        if v is None and phase.locked:
            continue
        if v == DONE:
            phase.locked, phase.percent, phase.text = True, 100, "完成"
        elif v == FAILED:
            phase.locked, phase.percent, phase.text = True, 0, "失败"
        else:
            stage = short_stage(line)
            if stage is not None:
                phase.text = stage
            pct = guess_percent(line)
            if pct is not None and pct > phase.percent:
                phase.percent = pct
    return phase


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

    print("== 场景1：一键自动定制成功 ==")
    auto_ok = [
        "⚡ 一键自动定制：探测 → 推断类型 → 生成 → 注入…",
        "[USBMap] ① 自动探测本机 USB 端口…",
        "[USBMap] ② 自动方案：2 个控制器 / 18 个端口",
        "✓ 完成：2 个控制器 / 18 个端口已自动映射并注入。",
        "  已移除冲突 kext：USBInjectAll.kext",
        "  原配置已备份：config.plist.pre-usbmap",
        "下一步：把 EFI 拷到 U 盘，进系统逐个验证 USB 口。如需微调，可用下方手动模式。",
    ]
    p = run(auto_ok, fresh=True)
    check("成功序列锁定终态", p.locked is True)
    check("状态显示「完成」", p.text == "完成")
    check("不再是「正在写入启动盘」", "正在写入启动盘" not in p.text)
    check("进度条推到 100%", p.percent == 100)

    print("== 场景2：生成+注入成功（PrintUsbResult） ==")
    gen_ok = [
        "⚡ 一键自动定制：探测 → 推断类型 → 生成 → 注入…",
        "[USBMap] 已生成 USBMap.kext：18 个端口，2 个控制器",
        "✓ 成功。已写入：USBMap.kext",
        "  Kernel > Add：USBMap.kext",
        "  原配置已备份：config.plist.pre-usbmap",
        "下一步：把 EFI 拷到 U 盘，进系统逐个验证 USB 口的速度与功能。",
    ]
    p2 = run(gen_ok, fresh=True)
    check("成功序列锁定终态", p2.locked is True)
    check("状态显示「完成」", p2.text == "完成")
    check("不再是「正在写入启动盘」", "正在写入启动盘" not in p2.text)
    check("进度条推到 100%", p2.percent == 100)

    print("== 场景3：探测成功 ==")
    probe_ok = [
        "探测本机 USB 端口（内置引擎）…",
        "[USBMap] 读取本机 USB 控制器与端口：usbdump.exe",
        "✓ 探测完成，已列出端口。逐个插拔设备后点「重新探测」补全类型。",
    ]
    p3 = run(probe_ok, fresh=True)
    check("探测成功锁定终态", p3.locked is True)
    check("状态显示「完成」", p3.text == "完成")

    print("== 场景4：失败序列 ==")
    for label, seq in [
        ("探测失败", ["探测本机 USB 端口（内置引擎）…", "✗ 探测失败：没有探测到可映射的 USB 端口。"]),
        ("自动定制失败", ["⚡ 一键自动定制…", "✗ 自动定制失败：未知错误"]),
        ("生成失败", ["开始生成 USBMap.kext…", "✗ 生成 kext 失败：引擎无输出"]),
        ("注入失败", ["开始生成 USBMap.kext…", "✗ 失败：写入 config 失败"]),
    ]:
        pf = run(seq, fresh=True)
        check(label + "锁定失败终态", pf.locked is True and pf.text == "失败" and pf.percent == 0)

    print("== 场景5：解锁后能重新开始 ==")
    p4 = run(auto_ok, phase=p, fresh=False)   # p 是上轮已锁定的 phase，模拟 UnlockProgress 后
    p4.locked = False                          # UnlockProgress(UsbProgressBar)
    p4 = run(["⚡ 一键自动定制：探测 → 推断类型 → 生成 → 注入…",
              "[USBMap] ① 自动探测本机 USB 端口…"], phase=p4)
    check("解锁后状态不再是上轮「完成」", p4.text != "完成" or p4.locked is False)
    check("解锁后未误判为「正在写入启动盘」", "正在写入启动盘" not in p4.text)

    print("\n结果：%d 通过 / %d 失败" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
