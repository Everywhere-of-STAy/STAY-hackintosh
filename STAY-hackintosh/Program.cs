using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Threading;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;

namespace StayHackintosh
{
    /// <summary>
    /// 应用入口。
    ///
    /// 自己写 Main 而不用 XAML 编译器生成的默认入口，是为了配合单文件发布
    /// （托管程序集全部打包进 exe，见 STAY-hackintosh.csproj）。
    ///
    /// 注意：Windows App SDK 的目录初始化**不在这里**，而是由 WindowsAppSDK targets
    /// 自动注入的 [ModuleInitializer] 完成——它必须在 Main 之前、且早于任何 WinAppSDK
    /// 类型被触碰时执行，否则 XAML 激活会失败。本项目没有 Boot.cs，不要再设置相关
    /// 环境变量，否则会覆盖 SDK 注入的 MICROSOFT_WINDOWSAPPRUNTIME_BASE_DIRECTORY。
    /// </summary>
    public static class Program
    {
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int MessageBoxW(IntPtr hWnd, string text, string caption, uint type);

        // 提权接力确认信号：提权进程首帧画出来就 Set，正在等待的普通进程才肯退出。
        // 用「全局命名事件」而非进程退出码——runas 在 UAC 确认前 Process 就已存在，
        // 靠 HasExited 判断会误判。
        // 每次提权用独立 Guid 事件名并经 --elevated-event 传给提权进程：
        // 旧代码所有实例共用同一个 AutoReset 事件，多开时一次 Set 只唤醒一个等待者，
        // 其余普通实例白等 90 秒无窗口，同时还可能冒出多个提权窗口。
        private const string ElevationEventPrefix = @"Local\STAY-hackintosh-elevated-";
        private const string ElevationEventArg = "--elevated-event=";

        [STAThread]
        private static void Main(string[] args)
        {
            // 最外层兜底：解包 / 提权 / COM 初始化 / XAML 激活任何一步抛异常，
            // 旧代码只会静默退出（WinExe 无控制台）→ 用户看到「双击没反应」。
            // 这里用 MessageBox 直接把错误摆到用户面前，并落盘 crash.log 供排查。
            try
            {
                StayHackintosh.Services.PerfLog.Mark("MAIN_ENTER");
                GuardFolderDeployment();

                // 带 --elevated 标记的进程是 runas 拉起的提权实例。
                // 确认信号不再在这里发——这里窗口还没建，XAML 激活一旦失败，
                // 普通实例已经收到信号退出，就变成「两个进程都没窗口」= 打不开。
                // 信号改由 App.OnLaunched 的首帧 Loaded 回调发（见 App.xaml.cs），
                // 即「提权窗口真正画出来」后才让普通实例退出。
                bool elevated = Array.Exists(args, a =>
                    string.Equals(a, "--elevated", StringComparison.OrdinalIgnoreCase));
                if (!elevated)
                {
                    EnsureAdministrator();
                }

                WinRT.ComWrappersSupport.InitializeComWrappers();
                StayHackintosh.Services.PerfLog.Mark("COMWRAPPERS_DONE");

                Application.Start(p =>
                {
                    var context = new DispatcherQueueSynchronizationContext(
                        DispatcherQueue.GetForCurrentThread());
                    System.Threading.SynchronizationContext.SetSynchronizationContext(context);
                    new App();
                });
                StayHackintosh.Services.PerfLog.Mark("MAIN_EXIT");
            }
            catch (Exception ex)
            {
                WriteCrash("MAIN", ex);
                // WinExe 没有控制台，不弹窗用户就只会看到「双击没反应」。
                try
                {
                    MessageBoxW(IntPtr.Zero,
                        "启动失败，错误信息如下：\n\n" + ex.Message +
                        "\n\n详细日志已写入：\n" + CrashLogPath +
                        "\n\n建议：右键「以管理员身份运行」，并把日志发给开发者。",
                        "STAY-hackintosh 启动失败", 0x10);
                }
                catch { /* 连 MessageBox 都失败时已无能为力，日志至少留下 */ }
            }
        }

        private static string CrashLogPath => Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "STAY-hackintosh", "crash.log");

        private static void WriteCrash(string stage, Exception ex)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(CrashLogPath)!);
                File.AppendAllText(CrashLogPath,
                    DateTime.Now.ToString("u") + " [" + stage + "]\n" + ex + "\n\n");
            }
            catch { }
        }

        /// <summary>
        /// 通知等待中的普通实例：提权进程的首帧已经画出来、窗口真的可见了。
        /// 由 App.OnLaunched 的 rootEl.Loaded 回调调用——不能在 Main 里过早发，
        /// 否则 XAML 激活失败时两个进程都没窗口，用户看到「双击没反应」。
        /// </summary>
        internal static void SignalElevation()
        {
            // 幂等：Loaded 回调和超时兜底可能都走到这里，只发一次。
            if (Interlocked.Exchange(ref _elevationSignalled, 1) != 0) return;
            try
            {
                var name = Array.Find(Environment.GetCommandLineArgs(),
                    a => a.StartsWith(ElevationEventArg, StringComparison.OrdinalIgnoreCase));
                if (string.IsNullOrEmpty(name)) return;
                using var ev = new EventWaitHandle(false, EventResetMode.AutoReset,
                    name[ElevationEventArg.Length..]);
                ev.Set();
                StayHackintosh.Services.PerfLog.Mark("ELEVATED_WINDOW_SIGNALLED");
            }
            catch (Exception ex) { StayHackintosh.Services.PerfLog.Mark("SIGNAL_FAIL: " + ex.Message); }
        }
        private static int _elevationSignalled;

        /// <summary>
        /// 以普通权限启动后按需提权。
        ///
        /// manifest 声明 asInvoker，是为了避免标准账户 / 关闭 UAC 的电脑上
        /// Windows 直接拒绝整个 exe（弹「此应用无法在你的电脑上运行」）。
        /// 本工具的采集 ACPI、写启动盘、挂载 EFI 分区确实需要管理员权限，
        /// 所以这里检测一次：不是管理员就用 runas 重启自身并弹一次 UAC。
        ///
        /// 关键修复（v1.0.4）：旧代码 Process.Start 后立即 Environment.Exit(0)
        /// 自杀，把「是否还能看到界面」全押在提权进程一定能起来上。而提权进程
        /// 是单文件、要再次解包 244 MB，期间无窗口；一旦 UAC 被拦截 / 解包失败 /
        /// 被杀软删文件，提权进程无声崩溃，用户看到的就是「双击没反应」。
        /// 现在改为「协作式接力」：普通实例等待提权进程的确认事件，只有确认
        /// 提权进程真的越过解包、进入 Main，才退出；超时或被拒则保留自己继续运行。
        /// 这样最坏情况也只是「普通权限进主界面」，而不是「什么都没有」。
        /// </summary>
        private static void EnsureAdministrator()
        {
            try
            {
                using var identity = WindowsIdentity.GetCurrent();
                var principal = new WindowsPrincipal(identity);
                if (principal.IsInRole(WindowsBuiltInRole.Administrator)) return;

                var exe = Environment.ProcessPath;
                if (string.IsNullOrEmpty(exe)) return;

                // 先建事件再拉起进程，避免竞态：提权进程可能在我们 WaitOne 之前就 Set。
                // 每次提权用独立事件名，避免多开时多个实例共用同一个 AutoReset 事件
                // 导致一次 Set 只唤醒一个、其余白等 90 秒无窗口。
                var eventName = ElevationEventPrefix + Guid.NewGuid().ToString("N");
                using var elevated = new EventWaitHandle(
                    false, EventResetMode.AutoReset, eventName);
                var psi = new ProcessStartInfo
                {
                    FileName = exe,
                    Arguments = "--elevated " + ElevationEventArg + eventName,
                    UseShellExecute = true,
                    Verb = "runas"
                };
                Process.Start(psi);
                StayHackintosh.Services.PerfLog.Mark("ELEVATION_STARTED_WAITING");

                // 首次解包 244 MB 可能要 20-45 秒，给足 90 秒；期间本实例保持存活，
                // 用户即使没看到 UAC 也仍有一个窗口最终会出现（普通权限）。
                bool confirmed = elevated.WaitOne(TimeSpan.FromSeconds(90));
                if (confirmed)
                {
                    StayHackintosh.Services.PerfLog.Mark("ELEVATION_CONFIRMED_EXIT");
                    Environment.Exit(0);
                }
                // 超时 / UAC 被拒：保留当前实例继续，绝不留下「无窗口」的沉默。
                StayHackintosh.Services.PerfLog.Mark("ELEVATION_TIMEOUT_KEEP_RUNNING");
            }
            catch (Exception ex)
            {
                // 用户点了「否」或策略禁止提权：保留普通权限实例继续运行。
                // 不开弹窗——UAC 被拒是用户主动选择，弹窗反而打扰；但落盘便于排查。
                StayHackintosh.Services.PerfLog.Mark("ELEVATION_DECLINED: " + ex.Message);
            }
        }

        /// <summary>
        /// 「秒开文件夹版」被拆散时的友好提示。
        ///
        /// 现在有两种发布形态：
        ///   · 文件夹版：exe + 一堆依赖 DLL 解压即用，第一次启动就是 0.15 秒。
        ///   · 单文件版：所有依赖打包进一个 exe，首次启动要解包到 %TEMP%。
        ///
        /// 单文件版的 AppContext.BaseDirectory 指向解包临时目录，和 exe 所在目录不同；
        /// 文件夹版两者相同。如果文件夹版的依赖 DLL 丢了（比如用户只拷了 exe），
        /// 启动会直接抛「找不到 Microsoft.ui.xaml.dll」，这里提前给一句人话提示。
        ///
        /// 框架依赖发布（SelfContained=false，体积只有自包含版的三分之一）时，
        /// XAML 框架不在本地，而是由已安装的 Windows App SDK 运行时提供；
        /// 这种模式下输出目录里有 Bootstrap.dll 而没有 Microsoft.ui.xaml.dll，
        /// 不能按「缺依赖」处理。
        /// </summary>
        private static void GuardFolderDeployment()
        {
            try
            {
                var exeDir = Environment.ProcessPath is { Length: > 0 } p
                    ? System.IO.Path.GetDirectoryName(p)
                    : null;
                if (string.IsNullOrEmpty(exeDir)) return;

                var baseDir = AppContext.BaseDirectory;
                bool singleFile = !string.Equals(
                    System.IO.Path.GetFullPath(exeDir).TrimEnd('\\'),
                    System.IO.Path.GetFullPath(baseDir).TrimEnd('\\'),
                    StringComparison.OrdinalIgnoreCase);
                StayHackintosh.Services.PerfLog.Mark(
                    $"DEPLOY: {(singleFile ? "single-file" : "folder")} base={baseDir}");

                if (singleFile) return;

                // 文件夹版：必须有 XAML 框架的原生 DLL 在旁边。
                // 框架依赖发布没有它（由已安装的 Windows App SDK 运行时提供），
                // 那种模式靠 Bootstrap.dll 认出来，不算缺依赖。
                bool hasLocalXaml = System.IO.File.Exists(
                    System.IO.Path.Combine(exeDir, "Microsoft.ui.xaml.dll"));
                bool frameworkDependent = System.IO.File.Exists(
                    System.IO.Path.Combine(exeDir, "Microsoft.WindowsAppRuntime.Bootstrap.dll"));
                if (!hasLocalXaml && !frameworkDependent)
                {
                    MessageBoxW(IntPtr.Zero,
                        "缺少运行依赖文件。\n\n" +
                        "STAY-hackintosh 需要和 Microsoft.ui.xaml.dll 等依赖放在同一个文件夹里，" +
                        "请解压完整的压缩包后再运行，不要只复制 exe。\n\n" +
                        "（若想要单文件版本，请使用 portable 压缩包。）",
                        "STAY-hackintosh", 0x10);
                    Environment.Exit(1);
                }
            }
            catch { /* 检查失败不该挡住启动 */ }
        }
    }
}
