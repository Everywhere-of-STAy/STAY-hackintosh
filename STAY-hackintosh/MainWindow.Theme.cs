using System.Text;
using System.Text.Json;
using StayHackintosh.Models;
using StayHackintosh.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;

namespace StayHackintosh;

public sealed partial class MainWindow
{
    private string? _lastRepoFilterTag;
    private string? _lastRepoFilterQuery;

    // ── 5. 主题：DIY 主题 / 导入主题 ───────────────────────────────────────
    private void LoadThemeLibrary()
    {
        _themes = ThemeEditorService.List();
        ThemeList.ItemsSource = _themes;
        ThemeStatusText.Text = _themes.Count == 0
            ? "主题库为空；可在「DIY 主题」生成一个，或在「导入主题」里选择外部主题包。"
            : $"本地主题 {_themes.Count} 个；选中后可应用到 EFI。";
    }

    private void ThemeTab_Click(object sender, RoutedEventArgs e)
    {
        var tag = (sender as Button)?.Tag as string ?? "diy";
        SetThemeTab(tag);
    }

    private void SetThemeTab(string tag)
    {
        _themeTab = tag;
        var accent = (Microsoft.UI.Xaml.Style)Application.Current.Resources["AccentButtonStyle"];
        TabDiyTheme.Style = tag == "diy" ? accent : null;
        TabImportTheme.Style = tag == "import" ? accent : null;
        TabRepoTheme.Style = tag == "repo" ? accent : null;
        DiyPanel.Visibility = tag == "diy" ? Visibility.Visible : Visibility.Collapsed;
        ImportPanel.Visibility = tag == "import" ? Visibility.Visible : Visibility.Collapsed;
        RepoPanel.Visibility = tag == "repo" ? Visibility.Visible : Visibility.Collapsed;
        if (tag == "repo" && !_repoLoaded)
        {
            _repoLoaded = true;
            LoadThemeRepository();
        }
    }

    private void ThemeList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        _theme = e.AddedItems.FirstOrDefault() as ThemeInfo;
        if (_theme != null) ThemePackageBox.Text = _theme.Dir;
        if (_themeTab == "diy") RenderDiyPreview();
    }

    private void BtnRefreshThemes_Click(object sender, RoutedEventArgs e) => LoadThemeLibrary();

    private void BtnThemeUseGenerated_Click(object sender, RoutedEventArgs e)
    {
        ThemeEfiBox.Text = _lastEfiBuildDir ?? OutputPathBox.Text?.Trim() ?? "";
    }

    private async void BtnBrowseThemeEfi_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFolderAsync();
        if (path != null) ThemeEfiBox.Text = path;
    }

    private async void BtnBrowseThemePackage_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            var picker = new Windows.Storage.Pickers.FileOpenPicker();
            picker.FileTypeFilter.Add(".zip");
            var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(
                App.MainWindowInstance ?? throw new InvalidOperationException("窗口未就绪"));
            WinRT.Interop.InitializeWithWindow.Initialize(picker, hwnd);
            var file = await picker.PickSingleFileAsync();
            if (file != null) ThemePackageBox.Text = file.Path;
        }
        catch (Exception ex) { AppThemeService.WriteDiag("PickThemePackage: " + ex); }
    }

    private static string JsonText(JsonElement root, string name) =>
        root.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";

    private async void BtnInspectTheme_Click(object sender, RoutedEventArgs e)
    {
        var package = ThemePackageBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(package) || (!File.Exists(package) && !Directory.Exists(package)))
        {
            ThemeStatusText.Text = LocalizationService.L("请先选择一个存在的主题文件夹或 zip。");
            return;
        }
        var lines = new List<string>();
        var log = new Progress<string>(lines.Add);
        try
        {
            var code = await EngineRunner.RunThemeStudioAsync($"inspect \"{package}\"", log);
            var text = string.Join("\n", lines);
            if (code != 0)
            {
                AppendProgress(ThemeProgressBar, ThemeProgressText, ThemeLogText, text);
                ThemeStatusText.Text = LocalizationService.L("读取失败。");
                return;
            }
            try
            {
                using var doc = JsonDocument.Parse(text);
                var root = doc.RootElement;
                var sb = new StringBuilder();
                sb.AppendLine(LocalizationService.L("包       ：") + JsonText(root, "package"));
                sb.AppendLine("Resources ：" + (root.GetProperty("resources").GetBoolean() ? LocalizationService.L("有") : LocalizationService.L("无")));
                sb.AppendLine("config    ：" + (root.GetProperty("config").GetBoolean() ? LocalizationService.L("有") : LocalizationService.L("无")));
                sb.AppendLine(LocalizationService.L("图片变体  ：") + string.Join("、", root.GetProperty("images").EnumerateArray().Select(x => x.GetString())));
                if (root.TryGetProperty("theme", out var theme) && theme.ValueKind == JsonValueKind.Object)
                {
                    sb.AppendLine(LocalizationService.L("主题名称  ：") + JsonText(theme, "name"));
                    sb.AppendLine(LocalizationService.L("变体      ：") + JsonText(theme, "variant"));
                    sb.AppendLine(LocalizationService.L("风格      ：") + JsonText(theme, "style"));
                    sb.AppendLine(LocalizationService.L("强调色    ：") + JsonText(theme, "color"));
                    if (theme.TryGetProperty("icons", out var icons) && icons.ValueKind == JsonValueKind.Array)
                        sb.AppendLine(LocalizationService.L("图标      ：") + string.Join("、", icons.EnumerateArray().Select(x => x.GetString())));
                }
                if (root.TryGetProperty("picker", out var picker) && picker.ValueKind == JsonValueKind.Object)
                    foreach (var p in picker.EnumerateObject())
                        sb.AppendLine($"{p.Name,-10}：{p.Value.GetString()}");
                AppendProgress(ThemeProgressBar, ThemeProgressText, ThemeLogText, sb.ToString());
            }
            catch { AppendProgress(ThemeProgressBar, ThemeProgressText, ThemeLogText, text); }
            ThemeStatusText.Text = LocalizationService.L("已读取主题包内容。");
        }
        catch (Exception ex) { ThemeStatusText.Text = LocalizationService.L("失败：") + ex.Message; }
    }

    private string? ResolveThemeEfi()
    {
        var efi = ThemeEfiBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(efi)) efi = _lastEfiBuildDir;
        if (string.IsNullOrWhiteSpace(efi) || !Directory.Exists(efi) ||
            (!Directory.Exists(Path.Combine(efi, "EFI")) && !File.Exists(Path.Combine(efi, "OC", "config.plist"))))
            return null;
        return efi;
    }

    private async Task ApplyThemePackageAsync(string package, string efi)
    {
        var log = new Progress<string>(s =>
            AppendProgress(ThemeProgressBar, ThemeProgressText, ThemeLogText, s));
        try
        {
            await EngineRunner.ApplyThemeAsync(package, efi, log);
            ThemeStatusText.Text = LocalizationService.L("主题已应用（原 Resources 与 config.plist 已备份）。");
            FinishProgress(ThemeProgressBar, ThemeProgressText, true);
        }
        catch (OperationCanceledException)
        {
            ThemeStatusText.Text = LocalizationService.L("已取消。");
            FinishProgress(ThemeProgressBar, ThemeProgressText, null);
        }
        catch (Exception ex)
        {
            ThemeStatusText.Text = LocalizationService.L("失败：") + ex.Message;
            FinishProgress(ThemeProgressBar, ThemeProgressText, false);
        }
    }

    private async void BtnApplyTheme_Click(object sender, RoutedEventArgs e)
    {
        var package = ThemePackageBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(package) && _theme != null) package = _theme.Dir;
        if (string.IsNullOrWhiteSpace(package) || (!File.Exists(package) && !Directory.Exists(package)))
        {
            ThemeStatusText.Text = LocalizationService.L("请先选择主题文件夹或 zip。");
            return;
        }
        var efi = ResolveThemeEfi();
        if (efi == null)
        {
            ThemeStatusText.Text = LocalizationService.L("请先在第 4 步生成 EFI，或选择包含 EFI 子文件夹的目录。");
            return;
        }
        await ApplyThemePackageAsync(package, efi);
    }

    // ── DIY 主题 ───────────────────────────────────────────────────────────
    private async Task<ThemeInfo?> CreateDiyThemeAsync()
    {
        var name = string.IsNullOrWhiteSpace(DiyNameBox.Text) ? "我的主题" : DiyNameBox.Text.Trim();
        var variant = string.IsNullOrWhiteSpace(DiyVariantBox.Text) ? "Custom" : DiyVariantBox.Text.Trim();
        var style = (DiyStyleCombo.SelectedItem as ThemeStyleItem)?.Key ?? "aurora";
        var color = string.IsNullOrWhiteSpace(DiyColorBox.Text) ? "#59D2FE" : DiyColorBox.Text.Trim();
        var log = new Progress<string>(s => DiyStatusText.Text = s);
        try
        {
            var theme = await ThemeEditorService.CreateAsync(name, variant, style, color, log);
            LoadThemeLibrary();
            ThemeList.SelectedItem = theme;
            ThemePackageBox.Text = theme.Dir;
            _theme = theme;
            return theme;
        }
        catch (Exception ex) { DiyStatusText.Text = LocalizationService.L("失败：") + ex.Message; return null; }
    }

    private async void BtnDiyCreate_Click(object sender, RoutedEventArgs e)
    {
        var theme = await CreateDiyThemeAsync();
        if (theme == null) return;
        if (_diyBackgroundSource != null || _diyIcons.Count > 0)
        {
            DiyAssetStatusText.Text = LocalizationService.L("主题已生成，正在写入替换的资源…");
            if (!await ApplyDiyAssetsAsync(theme)) return;
        }
        RefreshDiyPreview(theme);
        DiyStatusText.Text = LocalizationService.L("已生成：") + theme.Name + "（" + theme.Variant + LocalizationService.L("）；可继续换背景/图标。");
    }

    private async void BtnDiyCreateApply_Click(object sender, RoutedEventArgs e)
    {
        var theme = await CreateDiyThemeAsync();
        if (theme == null) return;
        if (_diyBackgroundSource != null || _diyIcons.Count > 0)
            if (!await ApplyDiyAssetsAsync(theme)) return;
        RefreshDiyPreview(theme);
        await ApplyThemeToEfiAsync(theme, DiyStatusText);
    }

    private async void BtnDiyBackground_Click(object sender, RoutedEventArgs e)
    {
        // async void 里的异常会直接终止进程，文件对话框必须自己兜底。
        try
        {
            var picker = new Windows.Storage.Pickers.FileOpenPicker();
            picker.FileTypeFilter.Add(".png");
            WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(this));
            var file = await picker.PickSingleFileAsync();
            if (file == null) return;
            _diyBackgroundSource = file.Path;
            DiyBackgroundText.Text = Path.GetFileName(file.Path);
            DiyAssetStatusText.Text = LocalizationService.L("已选背景图，左侧已实时预览；点「应用替换到主题」写入。");
            RenderDiyPreview();
        }
        catch (Exception ex) { DiyAssetStatusText.Text = LocalizationService.L("选择背景图失败：") + ex.Message; }
    }

    private async void BtnDiyIcon_Click(object sender, RoutedEventArgs e)
    {
        var kind = (DiyIconCombo.SelectedItem as ComboBoxItem)?.Tag as string;
        if (string.IsNullOrWhiteSpace(kind)) { DiyAssetStatusText.Text = LocalizationService.L("请先选启动项。"); return; }
        try
        {
            var picker = new Windows.Storage.Pickers.FileOpenPicker();
            picker.FileTypeFilter.Add(".png");
            picker.FileTypeFilter.Add(".icns");
            WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(this));
            var file = await picker.PickSingleFileAsync();
            if (file == null) return;
            _diyIcons[kind] = file.Path;
            DiyIconText.Text = kind + " ← " + Path.GetFileName(file.Path);
            DiyAssetStatusText.Text = file.Path.EndsWith(".icns", StringComparison.OrdinalIgnoreCase)
                ? "已选 ICNS 图标；写入主题后可预览（WinUI 不直接显示 ICNS）。"
                : "已选 " + kind + " 图标，左侧已实时预览；点「应用替换到主题」写入。";
            RenderDiyPreview();
        }
        catch (Exception ex) { DiyAssetStatusText.Text = LocalizationService.L("选择图标失败：") + ex.Message; }
    }

    private void BtnDiyResetAssets_Click(object sender, RoutedEventArgs e)
    {
        _diyBackgroundSource = null;
        _diyIcons.Clear();
        DiyBackgroundText.Text = LocalizationService.L("未替换");
        DiyIconText.Text = LocalizationService.L("未替换");
        DiyAssetStatusText.Text = LocalizationService.L("已撤销未应用的替换，预览恢复为主题当前资源。");
        RenderDiyPreview();
    }

    private async Task<bool> ApplyDiyAssetsAsync(ThemeInfo theme)
    {
        var log = new Progress<string>(s => DiyAssetStatusText.Text = s);
        try
        {
            await ThemeEditorService.SetAssetsAsync(theme, _diyBackgroundSource, _diyIcons, log);
            RefreshDiyPreview(theme);
            DiyAssetStatusText.Text = LocalizationService.L("资源已写入主题（背景/图标已替换）。");
            return true;
        }
        catch (Exception ex) { DiyAssetStatusText.Text = LocalizationService.L("失败：") + ex.Message; return false; }
    }

    private async void BtnDiyApplyAssets_Click(object sender, RoutedEventArgs e)
    {
        var theme = _theme;
        if (theme == null) { DiyAssetStatusText.Text = "请先生成主题，或从主题库/EFI 导入一个主题。"; return; }
        await ApplyDiyAssetsAsync(theme);
    }

    private async void BtnDiyApplyEdited_Click(object sender, RoutedEventArgs e)
    {
        var theme = _theme;
        if (theme == null) { DiyAssetStatusText.Text = "请先生成主题。"; return; }
        if (_diyBackgroundSource != null || _diyIcons.Count > 0)
            if (!await ApplyDiyAssetsAsync(theme)) return;
        await ApplyThemeToEfiAsync(theme, DiyAssetStatusText);
    }

    private async Task ApplyThemeToEfiAsync(ThemeInfo theme, TextBlock status)
    {
        var efi = ResolveThemeEfi();
        if (efi == null) { status.Text = "请先在第 4 步生成 EFI，或选择 EFI 目录。"; return; }
        var log = new Progress<string>(s =>
            AppendProgress(ThemeProgressBar, ThemeProgressText, ThemeLogText, s));
        try
        {
            await EngineRunner.ApplyThemeAsync(theme.Dir, efi, log);
            status.Text = LocalizationService.L("主题已应用（原 Resources 与 config.plist 已备份）。");
        }
        catch (Exception ex) { status.Text = LocalizationService.L("失败：") + ex.Message; }
    }

    /// <summary>用当前主题 + 尚未写入的替换，实时渲染左侧大预览框。</summary>
    private void RefreshDiyPreview(ThemeInfo? theme = null)
    {
        if (theme != null) _theme = theme;
        RenderDiyPreview();
    }

    private void RenderDiyPreview()
    {
        var theme = _theme;
        DiyPreviewIcons.Children.Clear();
        DiyPreviewEmpty.Visibility = theme == null && _diyBackgroundSource == null
            ? Visibility.Visible : Visibility.Collapsed;
        DiyPreviewTitle.Text = theme == null
            ? "（尚未生成主题）"
            : theme.Name + " · " + theme.Variant +
              (_diyBackgroundSource != null || _diyIcons.Count > 0 ? " · 有未应用的替换" : "");

        var background = _diyBackgroundSource
                         ?? (theme == null ? null : ThemeEditorService.AssetPath(theme, "background"));
        DiyPreviewBackground.Source = LoadBitmap(background);

        var first = true;
        foreach (var kind in DiyIconKinds)
        {
            // 用户刚选的 PNG 立即预览；ICNS 交给 set-assets 写入后再显示。
            string? icon = null;
            if (_diyIcons.TryGetValue(kind, out var picked) &&
                picked.EndsWith(".png", StringComparison.OrdinalIgnoreCase) && File.Exists(picked))
                icon = picked;
            else if (theme != null)
                icon = ThemeEditorService.PreviewIconPath(theme, kind);

            var tile = new StackPanel { Spacing = 6, Width = 104 };
            var frame = new Border
            {
                Width = 92, Height = 92,
                CornerRadius = new Microsoft.UI.Xaml.CornerRadius(12),
                Background = new SolidColorBrush(Windows.UI.Color.FromArgb(46, 12, 18, 32)),
                BorderBrush = first
                    ? new SolidColorBrush(Windows.UI.Color.FromArgb(230, 89, 210, 254))
                    : new SolidColorBrush(Windows.UI.Color.FromArgb(90, 210, 226, 250)),
                BorderThickness = new Microsoft.UI.Xaml.Thickness(first ? 3 : 1),
                Padding = new Microsoft.UI.Xaml.Thickness(10)
            };
            var img = LoadBitmap(icon);
            frame.Child = img == null
                ? new TextBlock
                {
                    Text = LocalizationService.L("无图标"), FontSize = 12,
                    Foreground = new SolidColorBrush(Windows.UI.Color.FromArgb(180, 220, 230, 245)),
                    HorizontalAlignment = HorizontalAlignment.Center,
                    VerticalAlignment = VerticalAlignment.Center
                }
                : new Image { Source = img, Stretch = Stretch.Uniform };
            tile.Children.Add(frame);
            tile.Children.Add(new TextBlock
            {
                Text = kind switch
                {
                    "Apple" => "macOS", "ShutDown" => "关机", "Restart" => "重启",
                    "Recovery" => "恢复", "Tools" => "工具", _ => kind
                },
                FontSize = 12, HorizontalAlignment = HorizontalAlignment.Center,
                Foreground = new SolidColorBrush(Microsoft.UI.Colors.White)
            });
            DiyPreviewIcons.Children.Add(tile);
            first = false;
        }
    }

    private static BitmapImage? LoadBitmap(string? path)
    {
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return null;
        try { return new BitmapImage(new Uri(path, UriKind.Absolute)); }
        catch { return null; }
    }

    private async void BtnImportEfiTheme_Click(object sender, RoutedEventArgs e)
    {
        var efi = ResolveThemeEfi();
        if (efi == null) { ThemeStatusText.Text = "请先选择包含 EFI 子文件夹的目录。"; return; }
        var log = new Progress<string>(s => ThemeStatusText.Text = s);
        try
        {
            _theme = await ThemeEditorService.ImportFromEfiAsync(efi, log);
            LoadThemeLibrary();
            ThemeList.SelectedItem = _theme;
            ThemePackageBox.Text = _theme.Dir;
            ThemeStatusText.Text = LocalizationService.L("已从 EFI 导入主题：") + _theme.Variant;
        }
        catch (Exception ex) { ThemeStatusText.Text = LocalizationService.L("失败：") + ex.Message; }
    }

    // ── 主题仓库：chris1111/My-Simple-OC-Themes ────────────────────────────
    private void LoadThemeRepository()
    {
        _repoCatalog = ThemeRepositoryService.Load();
        var tags = new[] { "全部" }
            .Concat(_repoCatalog.Themes.Select(t => t.Tag)
                .Where(t => !string.IsNullOrWhiteSpace(t))
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .OrderBy(t => t, StringComparer.OrdinalIgnoreCase))
            .ToList();
        RepoFilterCombo.ItemsSource = tags;
        // 赋值 SelectedItem 会触发 SelectionChanged，先压住，避免同一批筛两次。
        _repoSuppressFilterEvent = true;
        try { RepoFilterCombo.SelectedItem = "全部"; }
        finally { _repoSuppressFilterEvent = false; }
        // 目录换了，强制重算一次筛选，哪怕标签和搜索词没变。
        _lastRepoFilterTag = null;
        _lastRepoFilterQuery = null;
        ApplyRepoFilter();
        RepoStatusText.Text = _repoCatalog.Themes.Count == 0
            ? "仓库目录未加载；点「刷新目录」从仓库获取。"
            : $"仓库目录：{_repoCatalog.Themes.Count} 个主题（{_repoCatalog.Updated}）。";
    }

    private void ApplyRepoFilter()
    {
        var tag = RepoFilterCombo.SelectedItem as string;
        var query = RepoSearchBox.Text?.Trim() ?? "";
        // 搜索框每敲一个字都重排列表 + 重启整批缩略图下载，太浪费；相同条件直接跳过。
        if (tag == _lastRepoFilterTag && query == _lastRepoFilterQuery && RepoList.ItemsSource != null) return;
        _lastRepoFilterTag = tag;
        _lastRepoFilterQuery = query;
        IEnumerable<ThemeRepoItem> list = _repoCatalog.Themes;
        if (!string.IsNullOrWhiteSpace(tag) && tag != "全部")
            list = list.Where(t => string.Equals(t.Tag, tag, StringComparison.OrdinalIgnoreCase));
        if (!string.IsNullOrWhiteSpace(query))
            list = list.Where(t => t.Name.Contains(query, StringComparison.OrdinalIgnoreCase)
                                || t.Tag.Contains(query, StringComparison.OrdinalIgnoreCase));
        _repoThemes = list.ToList();
        RepoList.ItemsSource = _repoThemes;
        StartRepoPreviewFetch();
    }

    /// <summary>
    /// 后台补齐缩略图：命中的直接读本地缓存，其余并发下载；
    /// 每张图一下载完就贴到对应的卡片上，不用等全部下载完。
    ///
    /// 这里不再取消上一批下载——下载本身要落盘缓存，中途取消等于白下。
    /// 改用递增的代号：旧的那一轮回调上来时发现代号过期，直接忽略。
    /// </summary>
    private void StartRepoPreviewFetch()
    {
        var generation = ++_repoPreviewGeneration;
        var items = _repoThemes.ToList();
        if (items.Count == 0) return;
        _ = FetchRepoPreviewsAsync(items, generation);
    }

    private async Task FetchRepoPreviewsAsync(List<ThemeRepoItem> items, int generation)
    {
        var ready = 0;
        try
        {
            await ThemePreviewCache.PrefetchAsync(items, (item, path) =>
            {
                if (generation != _repoPreviewGeneration) return;
                ready++;
                item.PreviewImage = LoadThumbnail(path);
                RepoStatusText.Text = LocalizationService.Lf("缩略图 {0}/{1} 已就绪。", ready, items.Count);
            });
            if (generation != _repoPreviewGeneration) return;
            RepoStatusText.Text = LocalizationService.Lf("仓库目录：{0} 个主题（{1}）。", _repoCatalog.Themes.Count, _repoCatalog.Updated);
        }
        catch { /* 缩略图失败不影响下载与应用 */ }
    }

    /// <summary>按显示宽度解码，避免把 4K 原图整张塞进内存。</summary>
    private static BitmapImage? LoadThumbnail(string? path)
    {
        if (string.IsNullOrWhiteSpace(path)) return null;
        try
        {
            var image = new BitmapImage();
            image.DecodePixelWidth = 480;
            image.UriSource = new Uri(path, UriKind.Absolute);
            return image;
        }
        catch { return null; }
    }

    private void RepoFilter_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_repoSuppressFilterEvent) return;
        ApplyRepoFilter();
    }

    private void RepoSearch_TextChanged(object sender, TextChangedEventArgs e)
    {
        // 输入防抖：停 220ms 再筛，避免每个字符都重建列表并重启缩略图批次。
        _repoSearchTimer.Stop();
        _repoSearchTimer.Start();
    }

    private void RepoSearchTimer_Tick(object? sender, object e)
    {
        _repoSearchTimer.Stop();
        ApplyRepoFilter();
    }

    private async void RepoList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        _repoItem = e.AddedItems.FirstOrDefault() as ThemeRepoItem;
        RepoPreviewImage.Source = null;
        if (_repoItem == null)
        {
            RepoSelectedText.Text = LocalizationService.L("未选择主题");
            return;
        }
        var item = _repoItem;   // 捕获本次选择：await 期间用户可能又切到别的主题
        RepoSelectedText.Text = item.Name + " · " + item.Tag;
        try
        {
            var path = await ThemePreviewCache.EnsureAsync(item);
            // 只有选中项没变才贴图，否则旧图会覆盖新选中项的预览（快速切换时串图）。
            if (!ReferenceEquals(_repoItem, item)) return;
            if (!string.IsNullOrWhiteSpace(path))
                RepoPreviewImage.Source = LoadThumbnail(path);
        }
        catch { /* 预览失败不影响下载与使用 */ }
    }

    private void ResetRepoLog() => RepoLogText.Text = "";

    private void RepoLog(string? line)
    {
        if (string.IsNullOrWhiteSpace(line)) return;
        RepoLogText.Text += line + Environment.NewLine;
    }

    private async void BtnRepoRefresh_Click(object sender, RoutedEventArgs e)
    {
        ResetRepoLog();
        try
        {
            var log = new Progress<string>(s => { RepoLog(s); RepoStatusText.Text = s; });
            _repoCatalog = await ThemeRepositoryService.RefreshAsync(log);
            _repoLoaded = true;
            LoadThemeRepository();
            RepoStatusText.Text = LocalizationService.Lf("目录已刷新：{0} 个主题。", _repoCatalog.Themes.Count);
        }
        catch (Exception ex)
        {
            var msg = LocalizationService.L("刷新失败：") + ex.Message;
            RepoLog(msg);
            RepoStatusText.Text = msg;
        }
    }

    private async Task<string> EnsureRepoPackageAsync(ThemeRepoItem? selected = null)
    {
        var item = selected ?? _repoItem;
        if (item == null) throw new InvalidOperationException("请先选择一个主题。");
        RepoProgressBar.Visibility = Visibility.Visible;
        RepoProgressBar.Value = 0;
        var progress = new Progress<DownloadProgress>(p =>
        {
            RepoProgressBar.Value = p.Percent;
            RepoStatusText.Text = LocalizationService.Lf("下载 {0} · {1} · {2:0}%", p.SizeText, p.SpeedText, p.Percent);
        });
        var log = new Progress<string>(s => { RepoLog(s); RepoStatusText.Text = s; });
        try
        {
            return await ThemeRepositoryService.DownloadAsync(item, progress, log);
        }
        finally
        {
            RepoProgressBar.Visibility = Visibility.Collapsed;
        }
    }

    private async void BtnRepoDownload_Click(object sender, RoutedEventArgs e)
    {
        ResetRepoLog();
        try
        {
            var zip = await EnsureRepoPackageAsync();
            RepoStatusText.Text = LocalizationService.L("已下载：") + zip;
        }
        catch (Exception ex)
        {
            var msg = LocalizationService.L("下载失败：") + ex.Message;
            RepoLog(msg);
            RepoStatusText.Text = msg;
        }
    }

    private async void BtnRepoImport_Click(object sender, RoutedEventArgs e)
    {
        // await 期间用户可能改了选择，必须提前捕获，不能解引用 _repoItem!。
        var item = _repoItem;
        if (item == null) { RepoStatusText.Text = "请先选择一个主题。"; return; }
        ResetRepoLog();
        try
        {
            var zip = await EnsureRepoPackageAsync(item);
            var log = new Progress<string>(s => { RepoLog(s); RepoStatusText.Text = s; });
            var theme = await ThemeRepositoryService.ImportAsync(zip, item.Name, log);
            LoadThemeLibrary();
            ThemeList.SelectedItem = theme;
            ThemePackageBox.Text = theme.Dir;
            _theme = theme;
            RepoStatusText.Text = LocalizationService.Lf("已导入本地主题库：{0}（{1}）；可在 DIY 主题里继续换背景/图标。", theme.Name, theme.Variant);
        }
        catch (Exception ex)
        {
            var msg = LocalizationService.L("导入失败：") + ex.Message;
            RepoLog(msg);
            RepoStatusText.Text = msg;
        }
    }

    private async void BtnRepoApply_Click(object sender, RoutedEventArgs e)
    {
        ResetRepoLog();
        try
        {
            var efi = ResolveThemeEfi();
            if (efi == null)
            {
                RepoStatusText.Text = LocalizationService.L("请先在第 4 步生成 EFI，或选择 EFI 目录。");
                return;
            }
            var zip = await EnsureRepoPackageAsync();
            var log = new Progress<string>(s =>
                AppendProgress(ThemeProgressBar, ThemeProgressText, ThemeLogText, s));
            await EngineRunner.ApplyThemeAsync(zip, efi, log);
            RepoStatusText.Text = LocalizationService.L("主题已应用到 EFI（原 Resources 与 config.plist 已备份）。");
            FinishProgress(ThemeProgressBar, ThemeProgressText, true);
        }
        catch (OperationCanceledException)
        {
            RepoStatusText.Text = LocalizationService.L("已取消。");
            FinishProgress(ThemeProgressBar, ThemeProgressText, null);
        }
        catch (Exception ex)
        {
            var msg = LocalizationService.L("应用失败：") + ex.Message;
            RepoLog(msg);
            RepoStatusText.Text = msg;
            FinishProgress(ThemeProgressBar, ThemeProgressText, false);
        }
    }
}
