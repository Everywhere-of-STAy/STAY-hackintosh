# -*- coding: utf-8 -*-
"""常驻守卫：固态移动硬盘(SCSI/UASP)可被识别 + 启动提权信号时序正确。

回归点：
1. 固态移动硬盘走 UASP 时 BusType 报 SCSI，旧版只认 USB 导致界面隐藏/写盘被拒。
2. 提权确认信号必须在窗口首帧后发（App.OnLaunched Loaded），不能在 Main 里提前发，
   否则 XAML 激活失败时两个进程都没窗口 = 打不开。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USBB = os.path.join(ROOT, "STAY_usbboot", "stayboot", "usbwriter.py")
STICK = os.path.join(ROOT, "STAY_usbboot", "stick.py")
PROGRAM = os.path.join(ROOT, os.pardir, "Program.cs")
APPX = os.path.join(ROOT, os.pardir, "App.xaml.cs")
STICKCS = os.path.join(ROOT, os.pardir, "MainWindow.Stick.cs")

passed = 0
failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name)


def read(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


# ── 引擎：可移动盘判定 ──────────────────────────────────────────────────────
sys.path.insert(0, os.path.dirname(USBB))
import usbwriter as u  # noqa: E402

check("REMOVABLE_BUSES 含 USB 和 SCSI", {"USB", "SCSI"} <= u.REMOVABLE_BUSES)
check("USB 判定为可移动盘", u.is_removable_bus("USB"))
check("SCSI(UASP固态移动硬盘) 判定为可移动盘", u.is_removable_bus("SCSI"))
check("NVMe 内置盘不算可移动盘", not u.is_removable_bus("NVMe"))
check("SATA 内置盘不算可移动盘", not u.is_removable_bus("SATA"))

def disk(bus, boot=False, system=False):
    return {"Number": 2, "FriendlyName": "SSD", "SerialNumber": "ABC123",
            "BusType": bus, "IsBoot": boot, "IsSystem": system,
            "PartitionStyle": "GPT", "Size": 512 * u.GiB}

ok, _ = u.eligible(disk("SCSI"), allow_large=True)
check("SCSI 移动盘通过 eligible", ok)
ok, _ = u.eligible(disk("USB"), allow_large=True)
check("USB 盘通过 eligible", ok)
ok, why = u.eligible(disk("NVMe", system=True), allow_large=True)
check("内置 NVMe 系统盘被拒", not ok and any("system" in w for w in why))
ok, why = u.eligible(disk("SCSI", system=True), allow_large=True)
check("即使报 SCSI 的系统盘也被 IsSystem 拦住", not ok and any("system" in w for w in why))

# 生成的 PowerShell 脚本须用 -in/-notin，不再硬卡 USB
fmt = u.format_script(disk("SCSI"))
chk = u.check_script(disk("SCSI"))
check("format_script 用 -notin 可移动总线", "-notin @('USB','SCSI')" in fmt)
check("check_script 用 -notin 可移动总线", "-notin @('USB','SCSI')" in chk)
check("脚本里无残留 BusType -ne 'USB'", "-ne 'USB'" not in fmt and "-ne 'USB'" not in chk)
check("same_stick_ps 用 -in 可移动总线", "-in @('USB','SCSI')" in u.same_stick_ps(disk("SCSI")))

# cmd_disks 的 is_usb 用统一判定
stick_src = read(STICK)
check("cmd_disks is_usb 用 is_removable_bus", "usbwriter.is_removable_bus" in stick_src and '"is_usb": str(d.get("BusType") or "") == "USB"' not in stick_src)

# ── 启动：提权信号时序 ──────────────────────────────────────────────────────
prog = read(PROGRAM)
appx = read(APPX)
stickcs = read(STICKCS)

check("Main 里不再提前 SignalElevation", "SignalElevation();\n                    StayHackintosh.Services.PerfLog.Mark(\"ELEVATED_INSTANCE_SIGNALLED\")" not in prog)
check("SignalElevation 幂等(Interlocked)", "Interlocked.Exchange(ref _elevationSignalled" in prog)
check("App Loaded 回调里发提权信号", "Program.SignalElevation();" in appx and "CONTENT_LOADED" in appx)
check("App 有 3 秒超时兜底", "Task.Delay(3000)" in appx)
check("界面文案不再说只显示 USB", "只显示 USB 磁盘" not in stickcs)

print("\n%d/%d 通过" % (passed, passed + failed))
sys.exit(0 if failed == 0 else 1)
