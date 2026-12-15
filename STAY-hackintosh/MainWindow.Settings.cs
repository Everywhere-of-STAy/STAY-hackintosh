using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using StayHackintosh.Services;

namespace StayHackintosh;

public sealed partial class MainWindow
{
    // ── 设置页：工具主题 / 生成目录 / 杂项 ──────────────────────────────
    private const string SettingOutput = "OutputDir";
    private const string SettingRememberPage = "RememberPage";
    private const string SettingAutoOpen = "AutoOpenOutput";
    private const string SettingSkipConfirm = "SkipStickConfirm";
    private const string SettingLastPage = "LastPage";

    private bool _suppressSettingsEvents;
    private DispatcherTimer? _outputSaveTimer;

    private static T? GetSetting<T>(string key, T? fallback = default)
        => AppSettingsService.Get(key, fallback);

    private static void SetSetting<T>(string key, T value)
        => AppSettingsService.Set(key, value);

    private void InitSettingsPage()
    {
        _suppressSettingsEvents = true;
        try
        {
            ThemeGallery.ItemsSource = AppThemeService.Themes;
            var current = AppThemeService.CurrentKey;
            ThemeGallery.SelectedItem = AppThemeService.Themes.FirstOrDefault(t => t.Key == current);
            AppThemeHint.Text = AppThemeService.Current?.Description ?? "";

            // 语言下拉：Tag 存代码，显示名固定用各自语言书写（避免翻译后看不懂）。
            LanguageCombo.Items.Clear();
            foreach (var (code, name) in LocalizationService.Languages)
                LanguageCombo.Items.Add(new ComboBoxItem { Content = name, Tag = code });
            var sel = LocalizationService.SelectedCode;
            LanguageCombo.SelectedItem = LanguageCombo.Items
                .OfType<ComboBoxItem>().FirstOrDefault(i => (string?)i.Tag == sel)
                ?? LanguageCombo.Items.FirstOrDefault();

            var output = GetSetting(SettingOutput, OutputPathBox.Text?.Trim() ?? "");
            if (!string.IsNullOrWhiteSpace(output))
            {
                SettingsOutputBox.Text = output;
                OutputPathBox.Text = output;
            }
            ChkRememberPage.IsChecked = GetSetting(SettingRememberPage, true);
            ChkAutoOpenOutput.IsChecked = GetSetting(SettingAutoOpen, false);
            ChkSkipConfirm.IsChecked = GetSetting(SettingSkipConfirm, false);
        }
        finally
        {
            _suppressSettingsEvents = false;
        }
    }

    /// <summary>启动时应用用户上次停留的页面（仅在主流程页之间）。</summary>
    public void RestoreLastPageIfNeeded()
    {
        if (!GetSetting(SettingRememberPage, true)) return;
        var tag = GetSetting<string>(SettingLastPage);
        if (string.IsNullOrWhiteSpace(tag)) return;
        if (Array.IndexOf(SidebarTags, tag) < 0 && tag != "settings") return;
        ShowPage(tag);
    }

    public bool AutoOpenOutput => GetSetting(SettingAutoOpen, false);
    public bool SkipStickConfirm => GetSetting(SettingSkipConfirm, false);

    private void RememberCurrentPage(string tag)
    {
        if (_startupRestoring) return; // 启动恢复本身不能把 LastPage 写回去
        if (!GetSetting(SettingRememberPage, true)) return;
        SetSetting(SettingLastPage, tag);
    }

    private void ThemeGallery_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_suppressSettingsEvents || ThemeGallery.SelectedItem is not AppThemeService.Theme theme) return;
        AppThemeService.Apply(theme.Key);
        AppThemeHint.Text = theme.Description;
    }

    private void SettingsOutputBox_TextChanged(object sender, TextChangedEventArgs e)
    {
        if (_suppressSettingsEvents) return;
        // 每敲一个字符都同步写 settings.json 会卡 UI；防抖后只写一次。
        _outputSaveTimer ??= new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(400) };
        _outputSaveTimer.Tick -= OutputSaveTimer_Tick;
        _outputSaveTimer.Tick += OutputSaveTimer_Tick;
        _outputSaveTimer.Stop();
        _outputSaveTimer.Start();
    }

    private void OutputSaveTimer_Tick(object? sender, object e)
    {
        _outputSaveTimer?.Stop();
        var value = SettingsOutputBox.Text?.Trim() ?? "";
        if (string.IsNullOrWhiteSpace(value)) return;
        SetSetting(SettingOutput, value);
        OutputPathBox.Text = value;
    }

    private async void BtnBrowseSettingsOutput_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFolderAsync();
        if (path != null) SettingsOutputBox.Text = path;
    }

    private void ChkRememberPage_Changed(object sender, RoutedEventArgs e)
    {
        if (_suppressSettingsEvents) return;
        SetSetting(SettingRememberPage, ChkRememberPage.IsChecked == true);
    }

    private void ChkAutoOpenOutput_Changed(object sender, RoutedEventArgs e)
    {
        if (_suppressSettingsEvents) return;
        SetSetting(SettingAutoOpen, ChkAutoOpenOutput.IsChecked == true);
    }

    private void ChkSkipConfirm_Changed(object sender, RoutedEventArgs e)
    {
        if (_suppressSettingsEvents) return;
        SetSetting(SettingSkipConfirm, ChkSkipConfirm.IsChecked == true);
    }

    private void LanguageCombo_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_suppressSettingsEvents) return;
        if (LanguageCombo.SelectedItem is not ComboBoxItem item) return;
        var code = item.Tag as string ?? "system";
        if (code == LocalizationService.SelectedCode) return;
        LocalizationService.SelectedCode = code;
        LocalizationService.Apply();
        // 立即重绘整棵可视化树：静态 XAML 文案 + 已生成的动态控件。
        try { if (Content is FrameworkElement root) LocalizationService.Refresh(root); }
        catch (Exception ex) { AppThemeService.WriteDiag("I18N switch: " + ex.Message); }
    }

}
