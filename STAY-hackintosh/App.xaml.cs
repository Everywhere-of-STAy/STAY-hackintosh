using Microsoft.UI.Xaml;
using StayHackintosh.Services;

namespace StayHackintosh;

public partial class App : Application
{
    public static Window? MainWindowInstance { get; private set; }

    public App()
    {
        PerfLog.Mark("APP_CTOR_BEGIN");
        InitializeComponent();
        PerfLog.Mark("APP_CTOR_DONE");
        // 先注册异常处理器，任何启动期异常都写文件，避免“双击没反应”无从排查。
        UnhandledException += (_, e) =>
        {
            e.Handled = true;
            try
            {
                var dir = Path.Combine(Environment.GetFolderPath(
                    Environment.SpecialFolder.LocalApplicationData), "STAY-hackintosh");
                Directory.CreateDirectory(dir);
                File.AppendAllText(Path.Combine(dir, "crash.log"),
                    DateTime.Now.ToString("u") + "\n" + e.Exception + "\n\n");
            }
            catch { }
            System.Diagnostics.Debug.WriteLine(e.Exception);
        };
    }

    protected override void OnLaunched(LaunchActivatedEventArgs args)
    {
        PerfLog.Mark("LAUNCH_BEGIN");
        PerfLog.StartSampler();
        AppThemeService.WriteDiag("LAUNCH: begin, constructing window");
        // 先建窗口（玻璃画刷在窗口里初始化），再应用主题；失败绝不影响启动。
        MainWindowInstance = new MainWindow();
        AppThemeService.WriteDiag("LAUNCH: window constructed");
        // 语言先解析（只查内存字典，很轻），供随后构造动态文案与首帧翻译使用。
        try { LocalizationService.Apply(); }
        catch (Exception ex) { AppThemeService.WriteDiag("I18N@OnLaunched: " + ex); }
        try { AppThemeService.Apply(AppThemeService.CurrentKey); }
        catch (Exception ex) { AppThemeService.WriteDiag("Apply@OnLaunched: " + ex); }
        PerfLog.Mark("THEME_APPLIED");
        AppThemeService.WriteDiag("LAUNCH: theme applied, activating");
        MainWindowInstance.Activate();
        PerfLog.Mark("ACTIVATE_DONE");
        AppThemeService.WriteDiag("LAUNCH: activated");

        // 提权实例：确认信号在窗口首帧画出来后才发（见下面 Loaded 回调）。
        // 不能在 Main 里提前发——XAML 激活失败时普通实例会误以为接力成功而退出。
        bool isElevated = Array.Exists(Environment.GetCommandLineArgs(),
            a => string.Equals(a, "--elevated", StringComparison.OrdinalIgnoreCase));

        // 首帧真正画出来的时刻：用户「看到界面」的分界线。
        // WinUI 3 的 Window 没有 ContentRendered 事件，用内容根节点的 Loaded 近似。
        if (MainWindowInstance is MainWindow mw && mw.Content is FrameworkElement rootEl)
        {
            rootEl.Loaded += (_, _) =>
            {
                PerfLog.Mark("CONTENT_LOADED");
                // 提权实例的首帧真正画出来了，才通知等待中的普通实例退出。
                // 放到这里（而不是 Main 里提前发）是关键：XAML 激活失败时普通实例
                // 不会收到信号，于是保留自己继续运行，用户至少有一个窗口可用。
                if (isElevated)
                    Program.SignalElevation();
                // 首帧后翻译整棵可视化树里的静态文案（原文已由 XAML 解析好）。
                try { LocalizationService.Refresh(rootEl); }
                catch (Exception ex) { AppThemeService.WriteDiag("I18N refresh: " + ex); }
                SchedulePostStartupMarks();
                // 首帧画完后再安排捐赠弹窗，不占用启动路径；XamlRoot 此时已就绪。
                mw.ScheduleFirstRunDonateOnLoaded();
            };

            // 兜底：极少数情况下 rootEl.Loaded 不触发（窗口以特殊方式显示），
            // 3 秒后强制发一次信号，避免普通实例白等 90 秒后认定提权失败。
            // SignalElevation 幂等，Loaded 已发过则这里直接返回。
            if (isElevated)
            {
                _ = Task.Run(async () =>
                {
                    await Task.Delay(3000);
                    Program.SignalElevation();
                });
            }
        }
    }

    /// <summary>首帧之后再打几个点，用来看「窗口已出现但进程还在忙什么」。</summary>
    private static void SchedulePostStartupMarks()
    {
        _ = Task.Run(async () =>
        {
            foreach (var delay in new[] { 300, 700, 1500, 3000 })
            {
                await Task.Delay(delay == 300 ? 300 : delay - 0);
                PerfLog.Mark($"POST_{delay}ms");
            }
        });
    }
}
