using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;

namespace StayHackintosh.Services;

/// <summary>
/// 轻量本地化：把内嵌的 JSON 语言包（中文原文 → 译文）载入内存，提供 T(key) 翻译。
/// 中文为默认；未收录或译文中缺失的条目原样返回中文，保证降级安全。
/// 语言包作为嵌入资源打进单文件 exe，不落地、不联网。
/// </summary>
public static class LocalizationService
{
    private const string SettingKey = "AppLanguage";
    private const string Prefix = "StayHackintosh.Resources.Lang.";

    private static readonly Dictionary<string, Dictionary<string, string>> Packs = new(StringComparer.OrdinalIgnoreCase);
    private static string _current = "zh";
    private static bool _loaded;

    /// <summary>界面显示的语言列表（按展示顺序）。</summary>
    public static readonly (string Code, string Name)[] Languages =
    {
        ("system", "跟随系统 / Follow system"),
        ("zh", "简体中文"),
        ("en", "English"),
        ("zh-TW", "繁體中文"),
        ("ja", "日本語"),
        ("ko", "한국어"),
        ("fr", "Français"),
        ("de", "Deutsch"),
    };

    public static event Action? LanguageChanged;

    /// <summary>当前语言代码（system 会解析成 zh/en 之一）。</summary>
    public static string CurrentCode => _current;

    public static string SelectedCode
    {
        get
        {
            var v = AppSettingsService.Get(SettingKey);
            return string.IsNullOrWhiteSpace(v) ? "system" : v!;
        }
        set => AppSettingsService.Set(SettingKey, value);
    }

    /// <summary>首次使用时加载全部语言包（反射枚举嵌入资源名）。</summary>
    private static void EnsureLoaded()
    {
        if (_loaded) return;
        _loaded = true;
        try
        {
            var asm = typeof(LocalizationService).Assembly;
            foreach (var name in asm.GetManifestResourceNames())
            {
                if (!name.StartsWith(Prefix, StringComparison.Ordinal) || !name.EndsWith(".json", StringComparison.Ordinal))
                    continue;
                var code = name[Prefix.Length..^5];
                using var stream = asm.GetManifestResourceStream(name);
                if (stream == null) continue;
                using var doc = JsonDocument.Parse(stream);
                var dict = new Dictionary<string, string>(StringComparer.Ordinal);
                foreach (var p in doc.RootElement.EnumerateObject())
                {
                    var val = p.Value.GetString();
                    if (!string.IsNullOrEmpty(val)) dict[p.Name] = val!;
                }
                Packs[code] = dict;
            }
        }
        catch (Exception ex) { AppThemeService.WriteDiag("I18N load: " + ex.Message); }
    }

    /// <summary>应用语言选择（在窗口创建后、主题应用前调用）。</summary>
    public static void Apply()
    {
        EnsureLoaded();
        var sel = SelectedCode;
        if (string.Equals(sel, "system", StringComparison.OrdinalIgnoreCase))
            sel = SystemUsesChinese() ? "zh" : "en";
        if (!Packs.ContainsKey(sel)) sel = "zh";
        _current = sel;
        LanguageChanged?.Invoke();
    }

    /// <summary>翻译一条界面文案。key 为中文原文。</summary>
    public static string T(string key)
    {
        if (string.IsNullOrEmpty(key)) return key;
        EnsureLoaded();
        if (_current.Equals("zh", StringComparison.OrdinalIgnoreCase)) return key;
        if (Packs.TryGetValue(_current, out var dict) && dict.TryGetValue(key, out var v) && !string.IsNullOrEmpty(v))
            return v;
        return key; // 降级：未翻译则显示中文原文
    }

    /// <summary>T 的简短别名，方便在动态文案里调用。</summary>
    public static string L(string key) => T(key);

    /// <summary>
    /// 翻译带占位符的模板，如 Lf("检查完成：{0} 项错误", errors)。
    /// 先把整个中文模板翻译，再用 string.Format 填入参数。
    /// </summary>
    public static string Lf(string template, params object?[] args)
    {
        var fmt = T(template);
        try { return string.Format(fmt, args); }
        catch { return template; }
    }

    private static bool SystemUsesChinese()
    {
        try
        {
            var lang = Windows.Globalization.ApplicationLanguages.Languages.FirstOrDefault() ?? "";
            return lang.StartsWith("zh", StringComparison.OrdinalIgnoreCase);
        }
        catch { return true; }
    }

    /// <summary>
    /// 递归遍历可视化树，把控件上的固定文案替换成当前语言。
    /// 用附加属性保存中文原文，语言切换时可反复重新应用。
    /// </summary>
    public static void Refresh(FrameworkElement root)
    {
        if (_current.Equals("zh", StringComparison.OrdinalIgnoreCase))
        {
            // 切回中文：把已保存的原文还原
            RestoreAll(root);
            return;
        }
        ApplyTo(root);
    }

    /// <summary>对动态生成的子树单独翻译（如健康自检卡片、驱动卡片）。</summary>
    public static void RefreshSubtree(FrameworkElement subtree)
    {
        if (subtree == null) return;
        if (_current.Equals("zh", StringComparison.OrdinalIgnoreCase)) RestoreAll(subtree);
        else ApplyTo(subtree);
    }

    private static readonly DependencyProperty OriginalTextProperty =
        DependencyProperty.RegisterAttached("OriginalText", typeof(string), typeof(LocalizationService), new PropertyMetadata(null));

    private static string? GetOriginal(DependencyObject o) => o.GetValue(OriginalTextProperty) as string;
    private static void SetOriginal(DependencyObject o, string v) => o.SetValue(OriginalTextProperty, v);

    private static void ApplyTo(DependencyObject node)
    {
        if (node is TextBlock tb && !string.IsNullOrEmpty(tb.Text))
        {
            var orig = GetOriginal(tb) ?? tb.Text;
            SetOriginal(tb, orig);
            tb.Text = T(orig);
        }
        else if (node is Button btn && btn.Content is string bs && !string.IsNullOrEmpty(bs))
        {
            var orig = GetOriginal(btn) ?? bs;
            SetOriginal(btn, orig);
            btn.Content = T(orig);
        }
        else if (node is CheckBox cb && cb.Content is string cs && !string.IsNullOrEmpty(cs))
        {
            var orig = GetOriginal(cb) ?? cs;
            SetOriginal(cb, orig);
            cb.Content = T(orig);
        }
        else if (node is TextBox tx && !string.IsNullOrEmpty(tx.PlaceholderText))
        {
            var orig = GetOriginal(tx) ?? tx.PlaceholderText;
            SetOriginal(tx, orig);
            tx.PlaceholderText = T(orig);
        }

        int count = VisualTreeHelper.GetChildrenCount(node);
        for (int i = 0; i < count; i++)
            ApplyTo(VisualTreeHelper.GetChild(node, i));
    }

    private static void RestoreAll(DependencyObject node)
    {
        var orig = GetOriginal(node);
        if (!string.IsNullOrEmpty(orig))
        {
            if (node is TextBlock tb) tb.Text = orig;
            else if (node is Button btn && btn.Content is string) btn.Content = orig;
            else if (node is CheckBox cb && cb.Content is string) cb.Content = orig;
            else if (node is TextBox tx) tx.PlaceholderText = orig;
        }
        int count = VisualTreeHelper.GetChildrenCount(node);
        for (int i = 0; i < count; i++)
            RestoreAll(VisualTreeHelper.GetChild(node, i));
    }
}
