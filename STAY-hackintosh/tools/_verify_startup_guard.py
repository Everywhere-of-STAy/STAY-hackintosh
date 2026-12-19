"""启动期防护静态守卫：验证 Program.cs 的 v1.0.4 修复结构没被回退。

这些不变量无法靠真实 UAC 单测（需要交互式桌面），用源码断言固化：
1. Main 最外层有 try-catch（异常不再静默）；
2. 异常分支弹 MessageBox（用户可见）；
3. 提权不再 Process.Start 后立即 Environment.Exit(0) 自杀；
4. 提权用命名事件确认后才退出；
5. 超时/被拒时保留当前进程继续运行；
6. 提权实例带 --elevated 标记并主动发信号。
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
src = (ROOT / "Program.cs").read_text(encoding="utf-8-sig")

checks = []


def check(name, cond):
    checks.append((name, bool(cond)))


# 1) Main 最外层 try-catch：Main 签名后紧跟 try
main_pos = src.find("private static void Main(string[] args)")
try_pos = src.find("try", main_pos)
com_pos = src.find("EnsureAdministrator()", main_pos)
check("Main 最外层 try-catch", 0 < try_pos < com_pos)

# 2) 异常分支弹 MessageBox + 写 crash.log
catch_pos = src.find("catch (Exception ex)", main_pos)
check("异常分支存在", catch_pos > 0)
check("异常弹 MessageBox", "MessageBoxW" in src[catch_pos:catch_pos + 700])
check("异常写 crash.log", "WriteCrash" in src[catch_pos:catch_pos + 700])

# 3) 不再有 Process.Start(psi) 紧跟 Environment.Exit(0) 的自杀式接力
ps = src.find("Process.Start(psi)")
if ps > 0:
    window = src[ps:ps + 600]
    check("无自杀式接力(Process.Start 后不直接 Exit)", "Environment.Exit(0)" not in window.split("if (confirmed)")[0])
else:
    check("Process.Start 存在", False)

# 4) 命名事件确认机制
check("命名事件确认", "EventWaitHandle" in src and "ElevationEventName" in src)
# 真实退出语句带缩进（注释里那次出现没有），用带缩进的精确匹配定位
real_exit = src.find("                    Environment.Exit(0);")
check("确认后才退出", "if (confirmed)" in src and 0 < real_exit and src.find("if (confirmed)") < real_exit)

# 5) 超时保留进程
check("超时保留当前进程", "ELEVATION_TIMEOUT_KEEP_RUNNING" in src)

# 6) --elevated 标记与主动发信号
check("--elevated 标记", '"--elevated"' in src)
check("提权实例主动发信号", "SignalElevation()" in src)

passed = sum(1 for _, ok in checks if ok)
for name, ok in checks:
    print(("PASS " if ok else "FAIL ") + name)
print(f"\n{passed}/{len(checks)} passed")
sys.exit(0 if passed == len(checks) else 1)
