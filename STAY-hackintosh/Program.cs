using System;
using System.Runtime.InteropServices;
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

        [STAThread]
        private static void Main(string[] args)
        {
            StayHackintosh.Services.PerfLog.Mark("MAIN_ENTER");
            GuardFolderDeployment();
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
