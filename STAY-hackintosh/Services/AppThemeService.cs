using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Windows.UI.ViewManagement;

namespace StayHackintosh.Services;

/// <summary>
/// 工具自身的主题。界面保持原生 WinUI 3：控件模板、背景、边框都不覆盖，
/// 只切换 Light/Dark 与 WinUI 的强调色，因此换主题后仍是标准 WinUI 3 观感。
/// </summary>
public static class AppThemeService
{
    private const string SettingKey = "AppTheme";

    public sealed record Theme(string Key, string Label, string Description,
        string Window, string Sidebar, string Alt, string Card, string Text, string TextSecondary,
        string Accent, string AccentText, string Stroke, bool Dark)
    {
        // 这些画刷只用于设置页的预览卡片，不影响 WinUI 控件。
        public SolidColorBrush WindowBrush => MakeBrush(Window);
        public SolidColorBrush SidebarBrush => MakeBrush(Sidebar);
        public SolidColorBrush CardBrush => MakeBrush(Card);
        public SolidColorBrush AccentBrush => MakeBrush(Accent);
        public SolidColorBrush TextBrush => MakeBrush(Text);
        public SolidColorBrush SubTextBrush => MakeBrush(TextSecondary);
        public SolidColorBrush StrokeBrush => MakeBrush(Stroke);
    }

    // 明暗 + 强调色主题：配色只用于预览卡片，真正应用到 WinUI 的只有
    // ElementTheme（Light/Dark）和 AccentFillColor* 强调色画刷。
    public static readonly IReadOnlyList<Theme> Themes = new[]
    {
        new Theme("system", "跟随系统", "明暗跟随 Windows，强调色用系统蓝",
            "#FFF3F3F3", "#FFE9E9E9", "#FFFFFFFF", "#FFFFFFFF", "#FF1B1B1B", "#FF616161",
            "#FF2563EB", "#FFFFFFFF", "#FFE5E5E5", false),
        new Theme("light", "浅色", "WinUI 原生浅色 + 经典蓝",
            "#FFF3F3F3", "#FFE9E9E9", "#FFFFFFFF", "#FFFFFFFF", "#FF1B1B1B", "#FF616161",
            "#FF2563EB", "#FFFFFFFF", "#FFE5E5E5", false),
        new Theme("dark", "深色", "WinUI 原生深色 + 柔和蓝",
            "#FF202020", "#FF2B2B2B", "#FF333333", "#FF2D2D2D", "#FFF3F3F3", "#FF9A9A9A",
            "#FF5B8CFF", "#FFFFFFFF", "#FF414141", true),

        new Theme("mist", "晨雾蓝", "清爽浅蓝，默认强调色",
            "#FFF2F6FC", "#FFE6EEFA", "#FFEDF3FB", "#FFFFFFFF", "#FF14243B", "#FF4F5F75",
            "#FF2563EB", "#FFFFFFFF", "#FFD2E0F2", false),
        new Theme("sakura", "樱色", "浅粉点缀品红强调色",
            "#FFFDF2F6", "#FFF9E4ED", "#FFFDF0F5", "#FFFFFFFF", "#FF3A2430", "#FF705365",
            "#FFC2185B", "#FFFFFFFF", "#FFF0D9E3", false),
        new Theme("matcha", "抹茶绿", "米白底 + 森绿强调，护眼浅色",
            "#FFF3F7EE", "#FFE4EEDD", "#FFEDF4E6", "#FFFFFFFC", "#FF203021", "#FF53634E",
            "#FF357A43", "#FFFFFFFF", "#FFD5E3C9", false),
        new Theme("cream", "奶油黄", "暖白底 + 琥珀金，温和不刺眼",
            "#FFFFF8E9", "#FFF4E6C4", "#FFFDF3D9", "#FFFFFFFA", "#FF3B2E15", "#FF6E5C40",
            "#FFB45309", "#FFFFFFFF", "#FFEFDDB4", false),
        new Theme("mint", "薄荷青", "浅青底 + 青绿强调，干净清爽",
            "#FFEFFAF8", "#FFDFF4F0", "#FFE8F7F3", "#FFFFFFFF", "#FF12332F", "#FF466A65",
            "#FF0F766E", "#FFFFFFFF", "#FFCBE8E3", false),
        new Theme("violet", "紫罗兰", "淡紫底 + 深紫强调",
            "#FFF5F1FF", "#FFEAE2FA", "#FFF0EAFD", "#FFFFFFFF", "#FF2B1B45", "#FF594A75",
            "#FF6D28D9", "#FFFFFFFF", "#FFE0D6F5", false),
        new Theme("coral", "珊瑚橙", "暖白底 + 活力橙强调",
            "#FFFFF5F0", "#FFFBE9DF", "#FFFFF0E8", "#FFFFFFFF", "#FF402315", "#FF7A5544",
            "#FFEA580C", "#FFFFFFFF", "#FFF0DACC", false),

        new Theme("ocean", "深海蓝（深色）", "深蓝灰底 + 亮蓝强调",
            "#FF111827", "#FF1B2433", "#FF253044", "#FF1F2937", "#FFF3F4F6", "#FF9AA8BC",
            "#FF3B82F6", "#FFFFFFFF", "#FF334155", true),
        new Theme("nebula", "星云紫（深色）", "紫黑底 + 淡紫强调",
            "#FF17122B", "#FF221A3D", "#FF2E2352", "#FF241C45", "#FFF3EEFF", "#FFB6A9D8",
            "#FFA78BFA", "#FF1A1030", "#FF483A78", true),
        new Theme("forest", "松林绿（深色）", "墨绿底 + 鲜绿强调",
            "#FF0F1B16", "#FF17271F", "#FF20352B", "#FF1A2C23", "#FFECFDF3", "#FF9BBBA9",
            "#FF34D399", "#FF062015", "#FF2B4738", true),
        new Theme("graphite", "石墨灰（深色）", "中性深灰 + 银蓝强调",
            "#FF18191C", "#FF222327", "#FF2C2D32", "#FF25262B", "#FFF2F3F5", "#FFA2A7B2",
            "#FF94A3B8", "#FF101114", "#FF3A3C43", true),
    };

    private static readonly Theme SystemLight = Themes[1];
    private static readonly Theme SystemDark = Themes[2];

    // App.xaml 里声明的强调色覆盖键：高对比度时必须撤掉，交回 WinUI 系统高对比度字典。
    private static readonly string[] AccentOverrideKeys =
    {
        "SystemAccentColor", "SystemAccentColorLight1", "SystemAccentColorLight2", "SystemAccentColorLight3",
        "SystemAccentColorDark1", "SystemAccentColorDark2", "SystemAccentColorDark3",
        "AccentFillColorDefaultBrush", "AccentFillColorSecondaryBrush", "AccentFillColorTertiaryBrush",
        "AccentFillColorSelectedTextBackgroundBrush", "AccentStrokeColorDefaultBrush",
        "TextOnAccentFillColorPrimaryBrush", "TextOnAccentFillColorSelectedTextBrush"
    };

    private static AccessibilitySettings? _accessibilitySettings;
    private static bool _highContrastListenerReady;

    public static string CurrentKey
    {
        get
        {
            var stored = AppSettingsService.Get(SettingKey);
            if (string.Equals(stored, "midnight", StringComparison.OrdinalIgnoreCase)) return "ocean";
            return Themes.Any(t => t.Key == stored) ? stored! : "system";
        }
    }

    public static Theme? Current => Themes.FirstOrDefault(t => t.Key == CurrentKey);

    /// <summary>跟随系统时返回实际使用的浅色 / 深色模式。</summary>
    public static Theme GetEffectiveTheme()
    {
        var selected = Current ?? Themes[0];
        return selected.Key == "system"
            ? (SystemUsesLightTheme() ? SystemLight : SystemDark)
            : selected;
    }

    public static void Apply(string key)
    {
        if (StayHackintosh.App.MainWindowInstance == null) return;

        EnsureHighContrastListener();

        // 系统高对比度下不能覆盖强调色，也不能叠半透明装饰：
        // 否则文字/背景对比度由主题色决定而非系统高对比度色，违反无障碍要求。
        if (IsHighContrast())
        {
            ApplyHighContrast();
            return;
        }

        // 旧版本键映射到现行主题，升级后设置页不会出现空白选中项。
        key = key switch
        {
            "midnight" => "ocean",
            _ => key
        };
        var selected = Themes.FirstOrDefault(t => t.Key == key) ?? Themes[0];
        PerfLog.Mark("APPLY: begin");
        AppSettingsService.Set(SettingKey, selected.Key);
        PerfLog.Mark("APPLY: settings persisted");

        var effective = selected.Key == "system"
            ? (SystemUsesLightTheme() ? SystemLight : SystemDark)
            : selected;

        // unpackaged 应用里 Application.RequestedTheme 会抛 COMException，设在窗口根节点。
        if (StayHackintosh.App.MainWindowInstance is { Content: FrameworkElement root })
        {
            try { root.RequestedTheme = effective.Dark ? ElementTheme.Dark : ElementTheme.Light; }
            catch (Exception ex) { WriteDiag("RequestedTheme@root: " + ex.Message); }
        }
        PerfLog.Mark("APPLY: RequestedTheme set");

        // 只改强调色画刷：WinUI 控件会通过 ThemeResource 自动跟随，观感仍是原生 Fluent。
        ApplyAccent(effective);
        ApplyBackdrop(effective);
        (StayHackintosh.App.MainWindowInstance as MainWindow)?.ApplyWindowBorderColor(effective);
        PerfLog.Mark("APPLY: done");
    }

    /// <summary>监听系统高对比度开关，运行期切换时立即回到（或恢复）应用主题。</summary>
    private static void EnsureHighContrastListener()
    {
        if (_highContrastListenerReady) return;
        _highContrastListenerReady = true;
        try
        {
            _accessibilitySettings = new AccessibilitySettings();
            _accessibilitySettings.HighContrastChanged += (_, _) =>
            {
                var main = StayHackintosh.App.MainWindowInstance;
                main?.DispatcherQueue.TryEnqueue(() =>
                {
                    try { Apply(CurrentKey); }
                    catch (Exception ex) { WriteDiag("HC changed: " + ex.Message); }
                });
            };
        }
        catch (Exception ex) { WriteDiag("HC listener: " + ex.Message); }
    }

    private static bool IsHighContrast()
    {
        try
        {
            if (_accessibilitySettings != null) return _accessibilitySettings.HighContrast;
        }
        catch { }
        try
        {
            using var key = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(
                @"Control Panel\Accessibility\HighContrast");
            var flags = key?.GetValue("Flags") as string;
            return flags != null && int.TryParse(flags, out var v) && (v & 1) != 0;
        }
        catch { return false; }
    }

    /// <summary>撤掉本地强调色覆盖，背景装饰全透明，让系统高对比度画刷完整生效。</summary>
    private static void ApplyHighContrast()
    {
        var res = Application.Current.Resources;
        var dict = (IDictionary<object, object>)res;
        foreach (var key in AccentOverrideKeys)
        {
            try { dict.Remove(key); }
            catch (Exception ex) { WriteDiag("HC remove " + key + ": " + ex.Message); }
        }
        var transparent = Windows.UI.Color.FromArgb(0, 0, 0, 0);
        SetBrush(res, "StayBackdropBrush", transparent);
        SetBrush(res, "StaySidebarBrush", transparent);
        SetGradientStart(res, "StayGlowTopBrush", transparent);
        SetGradientStart(res, "StayGlowBottomBrush", transparent);
        if (StayHackintosh.App.MainWindowInstance is { Content: FrameworkElement root })
        {
            try { root.RequestedTheme = ElementTheme.Default; }
            catch (Exception ex) { WriteDiag("HC RequestedTheme: " + ex.Message); }
        }
    }

    private static void ApplyAccent(Theme theme)
    {
        var res = Application.Current.Resources;
        var accent = Parse(theme.Accent);
        var secondary = Shift(theme.Accent, -0.12f);
        var tertiary = Shift(theme.Accent, -0.24f);
        var onAccent = Parse(theme.AccentText);

        // SystemAccentColor 系列是 WinUI 强调色的源头；派生画刷同步改一遍，
        // 这样侧栏选中、按钮、进度条都跟随主题，而控件模板仍是原生 Fluent。
        SetColor(res, "SystemAccentColor", accent);
        SetColor(res, "SystemAccentColorLight1", Shift(theme.Accent, 0.20f));
        SetColor(res, "SystemAccentColorLight2", Shift(theme.Accent, 0.40f));
        SetColor(res, "SystemAccentColorLight3", Shift(theme.Accent, 0.60f));
        SetColor(res, "SystemAccentColorDark1", Shift(theme.Accent, -0.12f));
        SetColor(res, "SystemAccentColorDark2", Shift(theme.Accent, -0.24f));
        SetColor(res, "SystemAccentColorDark3", Shift(theme.Accent, -0.36f));

        SetBrush(res, "AccentFillColorDefaultBrush", accent);
        SetBrush(res, "AccentFillColorSecondaryBrush", secondary);
        SetBrush(res, "AccentFillColorTertiaryBrush", tertiary);
        SetBrush(res, "AccentFillColorSelectedTextBackgroundBrush", accent);
        SetBrush(res, "AccentStrokeColorDefaultBrush", accent);
        SetBrush(res, "TextOnAccentFillColorPrimaryBrush", onAccent);
        SetBrush(res, "TextOnAccentFillColorSelectedTextBrush", onAccent);
    }

    /// <summary>
    /// 背景层：云母（Mica Alt）需要底色透明才能看见，所以主题 Window / Sidebar 色
    /// 只保留一层半透明着色；两团光晕仍用强调色叠上去。三个画刷改完，
    /// WinUI 控件模板与层级完全不动，主题色相差异和桌面壁纸质感同时可见。
    /// </summary>
    private static void ApplyBackdrop(Theme theme)
    {
        var res = Application.Current.Resources;
        // 直接用主题自带的底色/侧栏色。此前浅色统一 Shift(+0.35) 把色相抹成近白，
        // 导致晨雾蓝/樱色/抹茶绿等几个浅主题看起来几乎一样。
        var window = Parse(theme.Window);
        var sidebarColor = Parse(theme.Sidebar);
        var accent = Parse(theme.Accent);
        // 云母可见性：底色接近全透明，侧栏半透明；深色稍浓以保证文字对比度。
        var backdrop = Windows.UI.Color.FromArgb(theme.Dark ? (byte)0x30 : (byte)0x18,
                                                 window.R, window.G, window.B);
        var sidebar = Windows.UI.Color.FromArgb(theme.Dark ? (byte)0x70 : (byte)0x66,
                                                sidebarColor.R, sidebarColor.G, sidebarColor.B);
        // 光晕透明度提高，让主题色在背景上真正透出来；深色主题再亮一点。
        var topOpacity = theme.Dark ? (byte)0x70 : (byte)0x50;
        var bottomOpacity = theme.Dark ? (byte)0x52 : (byte)0x3C;
        var top = Windows.UI.Color.FromArgb(topOpacity, accent.R, accent.G, accent.B);
        var bottom = Windows.UI.Color.FromArgb(bottomOpacity, accent.R, accent.G, accent.B);

        SetBrush(res, "StayBackdropBrush", backdrop);
        SetBrush(res, "StaySidebarBrush", sidebar);
        SetGradientStart(res, "StayGlowTopBrush", top);
        SetGradientStart(res, "StayGlowBottomBrush", bottom);
    }

    public static bool IsDark(string key)
        => key is "dark" or "ocean" or "nebula" or "forest" or "graphite"
           || (key == "system" && !SystemUsesLightTheme());

    private static bool SystemUsesLightTheme()
    {
        try
        {
            using var key = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(
                @"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize");
            return key?.GetValue("AppsUseLightTheme") is int v && v != 0;
        }
        catch { return true; }
    }

    private static void SetColor(ResourceDictionary res, string key, Windows.UI.Color color)
    {
        try
        {
            if (res.TryGetValue(key, out var value) && value is Windows.UI.Color existing)
            {
                if (existing == color) return;
            }
            res[key] = color;
        }
        catch (Exception ex) { WriteDiag("AccentColor " + key + ": " + ex.Message); }
    }

    /// <summary>就地改画刷颜色；已引用它的 WinUI 控件会立即重绘，且不改控件模板。</summary>
    private static void SetBrush(ResourceDictionary res, string key, Windows.UI.Color color)
    {
        try
        {
            if (res.TryGetValue(key, out var value) && value is SolidColorBrush existing)
            {
                existing.Color = color;
                return;
            }
            res[key] = new SolidColorBrush(color);
        }
        catch (Exception ex) { WriteDiag("AccentBrush " + key + ": " + ex.Message); }
    }

    /// <summary>就地改径向渐变画刷的中心色，边缘保持透明。</summary>
    private static void SetGradientStart(ResourceDictionary res, string key, Windows.UI.Color color)
    {
        try
        {
            if (res.TryGetValue(key, out var value) && value is RadialGradientBrush brush &&
                brush.GradientStops.Count > 0)
            {
                brush.GradientStops[0].Color = color;
                return;
            }
        }
        catch (Exception ex) { WriteDiag("GlowBrush " + key + ": " + ex.Message); }
    }

    public static SolidColorBrush MakeBrush(string hex) => new(Parse(hex));

    /// <summary>按比例提亮(amount&gt;0)或压暗(amount&lt;0)，返回 #AARRGGBB。</summary>
    private static Windows.UI.Color Shift(string hex, float amount)
    {
        var c = Parse(hex);
        byte Mix(byte ch)
        {
            var v = amount >= 0
                ? ch + (255 - ch) * amount
                : ch * (1 + amount);
            return (byte)Math.Clamp((int)Math.Round(v), 0, 255);
        }
        return Windows.UI.Color.FromArgb(c.A, Mix(c.R), Mix(c.G), Mix(c.B));
    }

    private static Windows.UI.Color Parse(string hex)
    {
        var fallback = Windows.UI.Color.FromArgb(255, 13, 11, 26);
        try
        {
            if (string.IsNullOrWhiteSpace(hex)) return fallback;
            hex = hex.Trim().TrimStart('#');
            if (hex.Length == 6) hex = "FF" + hex;
            if (hex.Length != 8) return fallback;
            return Windows.UI.Color.FromArgb(
                Convert.ToByte(hex[0..2], 16),
                Convert.ToByte(hex[2..4], 16),
                Convert.ToByte(hex[4..6], 16),
                Convert.ToByte(hex[6..8], 16));
        }
        catch { return fallback; }
    }

    public static void WriteDiag(string message)
    {
        try
        {
            var dir = Path.Combine(Environment.GetFolderPath(
                Environment.SpecialFolder.LocalApplicationData), "STAY-hackintosh");
            Directory.CreateDirectory(dir);
            File.AppendAllText(Path.Combine(dir, "crash.log"),
                DateTime.Now.ToString("HH:mm:ss.fff") + " " + message + "\n");
        }
        catch { }
    }
}
