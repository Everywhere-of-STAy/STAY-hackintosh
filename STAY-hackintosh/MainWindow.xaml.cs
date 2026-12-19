using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using Microsoft.UI.Windowing;
using StayHackintosh.Models;
using StayHackintosh.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;

namespace StayHackintosh;

public sealed partial class MainWindow : Window
{
    private readonly HttpDownloader _downloader = new();
    private readonly DispatcherTimer _repoSearchTimer = new()
    {
        Interval = TimeSpan.FromMilliseconds(220)
    };
    private bool _startupRestoring;                          // 恢复上次页面时不触发重型加载

    private HardwareInfo? _hardware;
    private EngineSession? _session;
    private EnginePlan? _plan;

    // 用户在「自定义选项」页改过的项；没改的保持 STAY EFI 引擎自己的判定。
    private EngineOptions _options = new();
    private readonly List<(CheckBox Box, string Name, bool Initial)> _kextChecks = new();
    private readonly List<(CheckBox Box, string Name, bool Initial)> _patchChecks = new();
    private readonly Dictionary<string, ComboBox> _deviceCombos = new();
    private string _currentPageTag = "hardware";   // 底部流程当前步骤
    private ComboBox? _smbiosCombo;
    private string _baselineSmbios = "";
    private string _smbiosSelected = "";
    private bool _suppressCustomEvents;

    private CancellationTokenSource? _cts;
    // 生成 EFI / 制作启动盘各自持有独立的取消源：这两个操作有专门的「取消」按钮，
    // 必须只取消自己，不能和硬件检测、驱动下载共用一个 _cts 导致取消错对象。
    private CancellationTokenSource? _buildCts;
    private CancellationTokenSource? _stickCts;
    private bool _suppressVersionChange;

    // 启动盘页
    private string? _lastEfiBuildDir;
    private StickDisk? _selectedStickDisk;
    private int _selectedDarwin;
    private bool _stickDisksLoaded;   // 磁盘扫描较慢（PowerShell 冷启动），首次加载后缓存，手动刷新才重扫

    // 主题页
    private ThemeInfo? _theme;
    private List<ThemeInfo> _themes = new();
    private string _themeTab = "diy";
    private bool _themeLibraryLoaded;
    private ThemeRepoCatalog _repoCatalog = new();
    private List<ThemeRepoItem> _repoThemes = new();
    private ThemeRepoItem? _repoItem;
    private bool _repoLoaded;
    private int _repoPreviewGeneration;          // 缩略图批次代号：切筛选时让旧回调失效
    private bool _repoSuppressFilterEvent;       // 初始化下拉框时压住 SelectionChanged
    private string? _diyBackgroundSource;                       // 用户选的背景 PNG
    private readonly Dictionary<string, string> _diyIcons = new(); // 启动项 -> 用户选的图标路径
    private static readonly string[] DiyIconKinds =
        { "Apple", "Windows", "Linux", "Recovery", "Tools", "Restart", "ShutDown" };

    public MainWindow()
    {
        PerfLog.Mark("MW_CTOR_BEGIN");
        AppThemeService.WriteDiag("CTOR: begin InitializeComponent");
        InitializeComponent();
        PerfLog.Mark("XAML_PARSED");
        AppThemeService.WriteDiag("CTOR: InitializeComponent done");

        try
        {
            // 尽量用满屏幕：主题商店一屏能看到更多缩略图
            // GetWorkArea 返回 DIP，Resize/Move 也收 DIP，单位一致。
            // 尺寸再夹一层工作区上限：小屏/高 DPI 下不让窗口超出可视区，
            // 否则按钮会跑到屏幕外点不到。
            var work = GetWorkArea();
            var workW = work.Right - work.Left;
            var workH = work.Bottom - work.Top;
            // 理想尺寸：工作区的 92%/94%，再夹到 [最小, 上限]，且绝不超出工作区。
            var w = Math.Clamp((int)(workW * 0.92), Math.Min(1100, workW - 40), Math.Min(1360, workW - 40));
            var h = Math.Clamp((int)(workH * 0.94), Math.Min(760, workH - 40), Math.Min(900, workH - 40));
            AppWindow.Resize(new Windows.Graphics.SizeInt32(w, h));
            AppWindow.Move(new Windows.Graphics.PointInt32(
                work.Left + Math.Max(0, (workW - w) / 2),
                work.Top + Math.Max(0, (workH - h) / 2)));
        }
        catch { /* 某些环境不支持 */ }
        PerfLog.Mark("MW: window sized");

        // 原生 WinUI 3 标题栏 + 云母（Mica Alt）材质，窗口由系统绘制边框与最小/最大化/关闭按钮。
        // BaseAlt 比 Base 更明显地透出桌面壁纸色调；底层装饰层改为半透明后云母才真正可见。
        // 老系统不支持 BaseAlt 时回落普通 Mica，再不支持则由纯色画刷兜底。
        try
        {
            SystemBackdrop = new Microsoft.UI.Xaml.Media.MicaBackdrop
            {
                Kind = Microsoft.UI.Composition.SystemBackdrops.MicaKind.BaseAlt
            };
        }
        catch (Exception ex)
        {
            AppThemeService.WriteDiag("MicaAlt: " + ex.Message);
            try { SystemBackdrop = new Microsoft.UI.Xaml.Media.MicaBackdrop(); }
            catch (Exception ex2) { AppThemeService.WriteDiag("Mica: " + ex2.Message); }
        }
        PerfLog.Mark("MW: backdrop set");

        _repoSearchTimer.Tick += RepoSearchTimer_Tick;
        InitProgressLogs();

        // 必须早于 SelectedIndex：否则 SelectionChanged → ShowPage("home") 会把
        // settings.json 里的 LastPage 覆盖成 home，启动恢复永远失效。
        _startupRestoring = true;
        StepNav.SelectedIndex = 0;
        OutputPathBox.Text = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Desktop", "OpenCore-EFI");
        // 主题 DIY 的两个下拉框只服务「主题」页，延后到首次进入该页时再填充，
        // 启动路径上就不用为一个用不到的 ComboBox 付构造 + 布局的钱。

        // 恢复用户设置：上次停留的页面（需要在所有控件初始化完成后）。
        // 恢复期间不触发主题仓库下载 / 磁盘扫描，先保证窗口尽快显示。
        _startupRestoring = true;
        try { RestoreLastPageIfNeeded(); }
        finally { _startupRestoring = false; }
        PerfLog.Mark("MW: page restored");

        var restoredTag = _currentPageTag;
        if (restoredTag is "theme" or "image")
        {
            Microsoft.UI.Dispatching.DispatcherQueue.GetForCurrentThread()?.TryEnqueue(
                Microsoft.UI.Dispatching.DispatcherQueuePriority.Low, () =>
                {
                    if (_currentPageTag != restoredTag) return;
                    if (restoredTag == "theme")
                    {
                        EnsureThemeEditorControlsInitialized();
                        if (!_themeLibraryLoaded) { _themeLibraryLoaded = true; LoadThemeLibrary(); }
                        if (!_repoLoaded) { _repoLoaded = true; LoadThemeRepository(); }
                    }
                    else _ = EnsureStickListsAsync();
                });
        }
    }

    /// <summary>只同步原生标题栏的明暗模式，不覆盖任何 WinUI 控件配色。</summary>
    internal void ApplyWindowBorderColor(AppThemeService.Theme theme)
    {
        try
        {
            var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(this);
            int dark = theme.Dark ? 1 : 0;
            DwmSetWindowAttribute(hwnd, DwmwaUseImmersiveDarkMode, ref dark, sizeof(int));
        }
        catch (Exception ex) { AppThemeService.WriteDiag("TitleBarTheme: " + ex.Message); }
    }

    private const int DwmwaUseImmersiveDarkMode = 20;

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

    /// <summary>取当前窗口所在显示器的可用工作区（物理像素）。</summary>
    private Win32Rect GetWorkArea()
    {
        // 必须用 DIP（设备无关像素）：AppWindow.Resize/Move 的参数单位是 DIP，
        // 而 Win32 GetMonitorInfo 的 rcWork 是物理像素。高 DPI 屏（125%/150%）
        // 上把物理像素当 DIP 用，窗口会被放大到超出屏幕，导致按钮跑出可视区、
        // 点不到、显示不全——正是「全屏后 UI 位置错误」的根因。
        // DisplayArea.WorkArea 由 WinAppSDK 按 DIP 返回，与 AppWindow 天生配套。
        try
        {
            var area = DisplayArea.GetFromWindowId(AppWindow.Id, DisplayAreaFallback.Nearest)?.WorkArea;
            if (area is { Width: > 0, Height: > 0 })
                return new Win32Rect
                {
                    Left = area.Value.X, Top = area.Value.Y,
                    Right = area.Value.X + area.Value.Width,
                    Bottom = area.Value.Y + area.Value.Height,
                };
        }
        catch { /* 回落到下面的安全值 */ }
        return new Win32Rect { Left = 0, Top = 0, Right = 1600, Bottom = 900 };
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Win32Rect { public int Left, Top, Right, Bottom; }

    // ── 导航 ────────────────────────────────────────────────────────────────
    // 侧边栏列主步骤 + 工具页；settings 是工具页，不参与 StepOrder 步骤计数。
    private static readonly string[] SidebarTags = { "home", "guide", "hardware", "compat", "custom", "build", "sysdriver", "usbmap", "ssdt", "theme", "image" };
    // USB 定制并入主流程，紧跟在「生成 EFI」之后：关闭 XhciPortLimit 后必须靠
    // USBMap 映射端口，否则 macOS 11.3+ 只能用 15 个端口，蓝牙/前置 USB 会失效。
    private static readonly string[] StepOrder = { "hardware", "compat", "custom", "build", "usbmap", "theme", "image" };
    private static readonly string[] StepNames = { "硬件检测", "兼容性", "自定义选项", "生成 EFI", "USB 定制", "主题", "制作启动盘" };

    private void BtnOpenSettings_Click(object sender, RoutedEventArgs e) => ShowPage("settings");

    private void BtnHomeStart_Click(object sender, RoutedEventArgs e)
    {
        ShowPage("hardware");
        BtnDetect_Click(sender, e);
    }

    private void BtnHomeGuide_Click(object sender, RoutedEventArgs e) => ShowPage("guide");
    private void BtnGuideStart_Click(object sender, RoutedEventArgs e) => ShowPage("hardware");
    private void BtnGuideBuild_Click(object sender, RoutedEventArgs e) => ShowPage("build");
    private void BtnGuideStick_Click(object sender, RoutedEventArgs e) => ShowPage("image");

    private void StepNav_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        var tag = (StepNav.SelectedItem as ListViewItem)?.Tag as string ?? "hardware";
        ShowPage(tag);
    }

    /// <summary>按 tag 切页；sysdriver 是侧边栏里的独立工具页，不参与主流程步骤计数。</summary>
    private void ShowPage(string tag)
    {
        _currentPageTag = tag;
        PageHome.Visibility = tag == "home" ? Visibility.Visible : Visibility.Collapsed;
        PageGuide.Visibility = tag == "guide" ? Visibility.Visible : Visibility.Collapsed;
        PageHardware.Visibility = tag == "hardware" ? Visibility.Visible : Visibility.Collapsed;
        PageCompat.Visibility = tag == "compat" ? Visibility.Visible : Visibility.Collapsed;
        PageCustom.Visibility = tag == "custom" ? Visibility.Visible : Visibility.Collapsed;
        PageBuild.Visibility = tag == "build" ? Visibility.Visible : Visibility.Collapsed;
        PageSysDriver.Visibility = tag == "sysdriver" ? Visibility.Visible : Visibility.Collapsed;
        PageUsbMap.Visibility = tag == "usbmap" ? Visibility.Visible : Visibility.Collapsed;
        PageSsdt.Visibility = tag == "ssdt" ? Visibility.Visible : Visibility.Collapsed;
        PageTheme.Visibility = tag == "theme" ? Visibility.Visible : Visibility.Collapsed;
        PageImage.Visibility = tag == "image" ? Visibility.Visible : Visibility.Collapsed;
        PageSettings.Visibility = tag == "settings" ? Visibility.Visible : Visibility.Collapsed;

        // 侧边栏同步：主步骤高亮，网卡页不高亮任何项。
        var navIndex = Array.IndexOf(SidebarTags, tag);
        if (navIndex >= 0 && StepNav.SelectedIndex != navIndex)
        {
            StepNav.SelectionChanged -= StepNav_SelectionChanged;
            StepNav.SelectedIndex = navIndex;
            StepNav.SelectionChanged += StepNav_SelectionChanged;
        }
        else if (navIndex < 0 && StepNav.SelectedIndex >= 0)
        {
            StepNav.SelectionChanged -= StepNav_SelectionChanged;
            StepNav.SelectedItem = null;
            StepNav.SelectionChanged += StepNav_SelectionChanged;
        }

        // 进入主题页时加载主题库与 EFI 目录；进入启动盘页时加载版本表与磁盘列表。
        if (!_startupRestoring && tag == "theme")
        {
            EnsureThemeEditorControlsInitialized();
            if (!_themeLibraryLoaded)
            {
                _themeLibraryLoaded = true;
                LoadThemeLibrary();
            }
            if (!_repoLoaded)
            {
                _repoLoaded = true;
                LoadThemeRepository();
            }
            if (!string.IsNullOrWhiteSpace(_lastEfiBuildDir) && string.IsNullOrWhiteSpace(ThemeEfiBox.Text))
                ThemeEfiBox.Text = _lastEfiBuildDir;
        }
        // 进入制作启动盘页时加载版本表与磁盘列表。此前这里漏了 image 分支，
        // 只有"恢复上次页面"路径会加载，导致正常点进来时版本下拉框为空、
        // _selectedDarwin 一直是默认值，探测与制作都被"请先选择 macOS 版本"拦下。
        if (!_startupRestoring && tag == "image")
        {
            _ = EnsureStickListsAsync();
        }
        // 页面内容渲染。启动恢复页面时不在构造期同步做，延后到首帧之后，
        // 这样窗口能先出现在屏幕上，页面的控件再补上。
        if (_startupRestoring)
        {
            var startupTag = tag;
            Microsoft.UI.Dispatching.DispatcherQueue.GetForCurrentThread()?.TryEnqueue(
                Microsoft.UI.Dispatching.DispatcherQueuePriority.Low, () =>
                {
                    if (_currentPageTag == startupTag) RenderPageContent(startupTag);
                });
        }
        else
        {
            RenderPageContent(tag);
        }
        RememberCurrentPage(tag);
        UpdateStepFooter(tag);
        // 旧版本在这里每次切页都调 RefreshGlassResources，但它实际只往 crash.log
        // 写一行诊断，既没有刷新玻璃又多一次磁盘 IO；已移除。
    }

    /// <summary>
    /// 主题 DIY 的下拉框初始化。启动时不做，等用户真的进到「主题」页再补，
    /// 省掉启动路径上无意义的 ComboBox 构造与布局。
    /// </summary>
    private bool _themeEditorControlsReady;

    private void EnsureThemeEditorControlsInitialized()
    {
        if (_themeEditorControlsReady) return;
        _themeEditorControlsReady = true;

        DiyStyleCombo.ItemsSource = ThemeEditorService.Styles
            .Where(s => s.Key != "imported")
            .Select(s => new ThemeStyleItem { Key = s.Key, Label = s.Label }).ToList();
        if (DiyStyleCombo.Items.Count > 0) DiyStyleCombo.SelectedIndex = 0;
        foreach (var kind in DiyIconKinds)
            DiyIconCombo.Items.Add(new ComboBoxItem
            {
                Content = kind switch
                {
                    "Apple" => "macOS (Apple)", "ShutDown" => "关机", "Restart" => "重启", _ => kind
                },
                Tag = kind
            });
        if (DiyIconCombo.Items.Count > 0) DiyIconCombo.SelectedIndex = 0;
    }

    /// <summary>把某个页面的内容真正填上（控件、列表、磁盘等）。</summary>
    private void RenderPageContent(string tag)
    {
        if (tag == "settings") InitSettingsPage();
        if (tag == "sysdriver") RenderSysDriverPage();
        if (tag == "usbmap") RenderUsbMapPage();
    }

    private void UpdateStepFooter(string tag)
    {
        // 首页 / 使用指南 / 系统内驱动 / EFI 编辑 / SSDT / 设置是独立工具页，不属于主流程。
        // USB 定制已并入主流程（在「生成 EFI」之后），因此不再隐藏流程导航。
        var isToolPage = tag is "home" or "guide" or "sysdriver" or "ssdt" or "settings";
        StepFooter.Visibility = isToolPage ? Visibility.Collapsed : Visibility.Visible;
        if (isToolPage) return;
        var index = Array.IndexOf(StepOrder, tag);
        if (index < 0) index = 0;
        BtnPrevStep.IsEnabled = index > 0;
        var isLast = index == StepOrder.Length - 1;
        BtnNextStep.IsEnabled = true;
        BtnNextStep.Content = isLast ? LocalizationService.L("完成") : LocalizationService.L("下一步：") + StepNames[index + 1];
        StepFooterHint.Text = LocalizationService.Lf("第 {0} / {1} 步 · {2}", index + 1, StepOrder.Length, StepNames[index]);
    }

    private void BtnPrevStep_Click(object sender, RoutedEventArgs e)
    {
        var index = Array.IndexOf(StepOrder, _currentPageTag);
        if (index > 0) ShowPage(StepOrder[index - 1]);
    }

    private void BtnNextStep_Click(object sender, RoutedEventArgs e)
    {
        var index = Array.IndexOf(StepOrder, _currentPageTag);
        if (index < 0) index = 0;
        if (index < StepOrder.Length - 1) ShowPage(StepOrder[index + 1]);
        else
        {
            // 最后一步：提示流程已完成，不再跳转。
            BtnNextStep.IsEnabled = false;
            StepFooterHint.Text = LocalizationService.L("流程已完成 · 各页仍可继续调整");
        }
    }
}
