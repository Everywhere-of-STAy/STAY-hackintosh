using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using StayHackintosh.Services;

namespace StayHackintosh;

public sealed partial class MainWindow
{
    // ── 主题画刷借用：统一从 XAML 里已由 ThemeResource 解析的源控件取画刷 ──
    // 直接索引 Application.Current.Resources 的 ThemeResource 会拿到不随主题变化的
    // Default 死灰色（unpackaged 应用主题设在窗口根），导致动态卡片背景发灰。
    // 这几个属性每次都从源控件现取，主题切换时源控件重绘，取到的就是最新画刷。
    private Brush CardBackgroundBrush => TbsCard.Background ?? EngineStatusText.Foreground;
    private Brush CardStrokeBrush => TbsCard.BorderBrush ?? EngineStatusText.Foreground;
    private Brush SubtleBackgroundBrush => TbsSubtle.Background ?? EngineStatusText.Foreground;
    private Brush SecondaryTextBrushEx => TbsSecondary.Foreground ?? EngineStatusText.Foreground;

    // ── 捐赠：内嵌微信收款码弹窗（首次启动自动弹出，也可从按钮再次打开）──
    private const string SettingDonateShown = "DonateShown";
    private DispatcherTimer? _donateTimer;

    private void BtnDonate_Click(object sender, RoutedEventArgs e)
        => _ = ShowDonateDialogAsync(firstRun: false);

    /// <summary>
    /// 首次启动时延迟弹出捐赠窗口。用 DispatcherTimer 等首帧画完再弹，
    /// 不阻塞窗口显示（保持秒开）；标记先写，避免用户连点或多个窗口重复弹。
    /// </summary>
    internal void ScheduleFirstRunDonateOnLoaded()
    {
        ScheduleFirstRunDonate();
    }

    private void ScheduleFirstRunDonate()
    {
        try
        {
            if (AppSettingsService.Get<bool>(SettingDonateShown, false)) return;
            AppSettingsService.Set(SettingDonateShown, true);

            _donateTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(1500) };
            _donateTimer.Tick += DonateTimer_Tick;
            _donateTimer.Start();
        }
        catch { }
    }

    private async void DonateTimer_Tick(object? sender, object e)
    {
        _donateTimer?.Stop();
        if (_donateTimer != null) _donateTimer.Tick -= DonateTimer_Tick;
        await ShowDonateDialogAsync(firstRun: true);
    }

    private async Task ShowDonateDialogAsync(bool firstRun)
    {
        try
        {
            var panel = new StackPanel { Spacing = 14, MaxWidth = 380 };
            panel.Children.Add(new TextBlock
            {
                Text = firstRun
                    ? LocalizationService.L("欢迎使用 STAY！如果这个小工具帮到了你，欢迎请作者喝杯咖啡。")
                    : LocalizationService.L("如果这个工具帮到了你，欢迎请作者喝杯咖啡。你的支持是持续维护的动力。"),
                TextWrapping = TextWrapping.Wrap,
                FontSize = 14
            });

            var qr = await DonateService.GetQrImageAsync();
            if (qr != null)
            {
                panel.Children.Add(new Border
                {
                    Background = new SolidColorBrush(Colors.White),
                    CornerRadius = new CornerRadius(12),
                    Padding = new Thickness(12),
                    HorizontalAlignment = HorizontalAlignment.Center,
                    Child = new Image { Source = qr, Width = 320, Height = 320, Stretch = Stretch.Uniform }
                });
            }

            // 从窗口里已由 XAML 解析好的控件借用主题画刷，避免代码里直接索引
            // ThemeResource 字典（那可能在运行时抛 KeyNotFoundException）。
            var secondaryBrush = EngineStatusText.Foreground;
            if (qr == null)
            {
                panel.Children.Add(new TextBlock
                {
                    Text = LocalizationService.L("（二维码未能加载，请重新下载本程序）"),
                    Foreground = secondaryBrush,
                    TextWrapping = TextWrapping.Wrap
                });
            }

            panel.Children.Add(new TextBlock
            {
                Text = LocalizationService.L("推荐使用微信扫码 · 收款人：Ew无处不在(*璐)"),
                TextWrapping = TextWrapping.Wrap,
                FontSize = 13,
                HorizontalAlignment = HorizontalAlignment.Center,
                Foreground = secondaryBrush
            });

            CheckBox? dontShowAgain = null;
            if (firstRun)
            {
                dontShowAgain = new CheckBox
                {
                    Content = LocalizationService.L("不再自动弹出（仍可从设置里打开）"),
                    IsChecked = true,
                    FontSize = 12
                };
                panel.Children.Add(dontShowAgain);
            }

            var dialog = new ContentDialog
            {
                Title = LocalizationService.L("支持作者"),
                Content = panel,
                CloseButtonText = LocalizationService.L("关闭"),
                DefaultButton = ContentDialogButton.Close,
                XamlRoot = (this.Content as FrameworkElement)?.XamlRoot
            };
            await dialog.ShowAsync();

            // 用户取消勾选「不再自动弹出」→ 清掉标记，下次启动还会提示。
            if (dontShowAgain?.IsChecked == false)
                AppSettingsService.Set(SettingDonateShown, false);
        }
        catch (Exception ex)
        {
            AppendLog(LocalizationService.L("打开捐赠窗口失败：") + ex.Message);
        }
    }

    // ── EFI 健康自检 ────────────────────────────────────────────────────
    private async void BtnEfiCheck_Click(object sender, RoutedEventArgs e)
    {
        var dir = OutputPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir)) dir = await PickFolderAsync();
        if (string.IsNullOrWhiteSpace(dir))
        {
            AppendLog(LocalizationService.L("请先选择或输入要检查的 EFI 输出目录。"));
            return;
        }

        BtnEfiCheck.IsEnabled = false;
        EfiCheckHost.Children.Clear();
        EfiCheckSummary.Text = LocalizationService.L("正在检查…");
        EfiCheckBorder.Visibility = Visibility.Visible;
        try
        {
            var issues = await Task.Run(() => EfiHealthCheckService.Check(dir));
            foreach (var issue in issues)
                EfiCheckHost.Children.Add(BuildIssueCard(issue));

            var warnings = issues.Count(i => i.Severity == HealthSeverity.Warning);
            var errors = issues.Count(i => i.Severity == HealthSeverity.Error);
            EfiCheckSummary.Text = errors > 0
                ? $"检查完成：{errors} 项错误、{warnings} 项警告。建议重新生成 EFI。"
                : warnings > 0
                    ? $"检查完成：{warnings} 项警告，其余正常。点「修复已有 EFI」可一键处理卡 EB 相关项。"
                    : "检查完成：未发现卡 EB 相关的常见问题。";
        }
        catch (Exception ex)
        {
            EfiCheckSummary.Text = LocalizationService.L("检查失败：") + ex.Message;
        }
        finally
        {
            BtnEfiCheck.IsEnabled = true;
        }
    }

    private Border BuildIssueCard(HealthIssue issue)
    {
        // 借用已由 XAML 解析好的主题画刷，绝不在代码里直接索引 ThemeResource 字典。
        var secondaryBrush = EngineStatusText.Foreground;
        var cardBg = EfiCheckBorder.Background;
        var cardStroke = EfiCheckBorder.BorderBrush;

        var (color, tag) = issue.Severity switch
        {
            HealthSeverity.Ok => (Colors.SeaGreen, "通过"),
            HealthSeverity.Info => (Colors.SteelBlue, "提示"),
            HealthSeverity.Warning => (Colors.DarkOrange, "警告"),
            _ => (Colors.Firebrick, "错误")
        };

        var content = new StackPanel { Spacing = 4 };
        var titleRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        titleRow.Children.Add(new Border
        {
            Background = new SolidColorBrush(color),
            CornerRadius = new CornerRadius(4),
            Padding = new Thickness(7, 2, 7, 2),
            VerticalAlignment = VerticalAlignment.Center,
            Child = new TextBlock { Text = tag, FontSize = 11, Foreground = new SolidColorBrush(Colors.White) }
        });
        titleRow.Children.Add(new TextBlock
        {
            Text = issue.Title,
            FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center
        });
        content.Children.Add(titleRow);
        content.Children.Add(new TextBlock
        {
            Text = issue.Detail,
            FontSize = 12,
            TextWrapping = TextWrapping.Wrap,
            Foreground = secondaryBrush
        });
        if (!string.IsNullOrWhiteSpace(issue.FixHint))
            content.Children.Add(new TextBlock
            {
                Text = LocalizationService.L("建议：") + issue.FixHint,
                FontSize = 12,
                TextWrapping = TextWrapping.Wrap,
                Foreground = new SolidColorBrush(Colors.DarkOrange)
            });

        return new Border
        {
            Background = cardBg,
            BorderBrush = cardStroke,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(8),
            Padding = new Thickness(12),
            Margin = new Thickness(0, 0, 0, 8),
            Child = content
        };
    }

    // ── 导出诊断包 ──────────────────────────────────────────────────────
    private async void BtnExportDiagnostics_Click(object sender, RoutedEventArgs e)
    {
        BtnExportDiagnostics.IsEnabled = false;
        DiagnosticsStatus.Text = LocalizationService.L("正在收集…");
        try
        {
            var efiDir = !string.IsNullOrWhiteSpace(_lastEfiBuildDir)
                ? _lastEfiBuildDir
                : OutputPathBox.Text?.Trim();
            var log = new Progress<string>(s => DiagnosticsStatus.Text = s);
            var zip = await DiagnosticBundleService.ExportAsync(
                _session?.ReportJson, efiDir, _plan, log);
            DiagnosticsStatus.Text = LocalizationService.Lf("已生成：{0}", zip);

            var dialog = new ContentDialog
            {
                Title = LocalizationService.L("诊断包已生成"),
                Content = LocalizationService.Lf("已保存到桌面：\n{0}\n\n反馈问题时请把这个文件一并附上。文件不含密码或序列号。", zip),
                PrimaryButtonText = LocalizationService.L("打开所在文件夹"),
                CloseButtonText = LocalizationService.L("关闭"),
                XamlRoot = (this.Content as FrameworkElement)?.XamlRoot
            };
            if (await dialog.ShowAsync() == ContentDialogResult.Primary)
            {
                try
                {
                    await Windows.System.Launcher.LaunchFolderPathAsync(
                        Path.GetDirectoryName(zip) ?? Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory));
                }
                catch { }
            }
        }
        catch (Exception ex)
        {
            DiagnosticsStatus.Text = LocalizationService.L("导出失败：") + ex.Message;
        }
        finally
        {
            BtnExportDiagnostics.IsEnabled = true;
        }
    }

    // ── 备份 EFI ────────────────────────────────────────────────────────
    private async void BtnBackupEfi_Click(object sender, RoutedEventArgs e)
    {
        var dir = OutputPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir)) dir = await PickFolderAsync();
        if (string.IsNullOrWhiteSpace(dir))
        {
            AppendLog(LocalizationService.L("请先选择或输入要备份的 EFI 输出目录。"));
            return;
        }

        BtnBackupEfi.IsEnabled = false;
        try
        {
            // 备份整个输出目录（含 EFI 与生成说明），放到同级带时间戳的新目录。
            var full = Path.GetFullPath(dir);
            var parent = Path.GetDirectoryName(full.TrimEnd(Path.DirectorySeparatorChar)) ?? full;
            var name = Path.GetFileName(full.TrimEnd(Path.DirectorySeparatorChar));
            if (string.IsNullOrWhiteSpace(name)) { name = "EFI"; parent = full; }
            var backup = Path.Combine(parent, name + "-备份-" + DateTime.Now.ToString("yyyyMMdd-HHmmss"));

            await Task.Run(() => CopyTree(full, backup));
            AppendLog(LocalizationService.Lf("EFI 已备份到：{0}", backup));

            var dialog = new ContentDialog
            {
                Title = LocalizationService.L("备份完成"),
                Content = LocalizationService.Lf("已备份到：\n{0}", backup),
                PrimaryButtonText = LocalizationService.L("打开备份目录"),
                CloseButtonText = LocalizationService.L("关闭"),
                XamlRoot = (this.Content as FrameworkElement)?.XamlRoot
            };
            if (await dialog.ShowAsync() == ContentDialogResult.Primary)
            {
                try { await Windows.System.Launcher.LaunchFolderPathAsync(backup); } catch { }
            }
        }
        catch (Exception ex)
        {
            AppendLog(LocalizationService.L("备份失败：") + ex.Message);
        }
        finally
        {
            BtnBackupEfi.IsEnabled = true;
        }
    }

    private static void CopyTree(string source, string destination)
    {
        Directory.CreateDirectory(destination);
        foreach (var sub in Directory.EnumerateDirectories(source, "*", SearchOption.AllDirectories))
            Directory.CreateDirectory(sub.Replace(source, destination, StringComparison.OrdinalIgnoreCase));
        foreach (var file in Directory.EnumerateFiles(source, "*", SearchOption.AllDirectories))
        {
            var target = file.Replace(source, destination, StringComparison.OrdinalIgnoreCase);
            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            File.Copy(file, target, overwrite: true);
        }
    }
}
