using System.Security.Cryptography;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using StayHackintosh.Models;
using StayHackintosh.Services;

namespace StayHackintosh;

/// <summary>
/// 独立的「系统内驱动」页面：只下载必须进入 macOS 才能安装的包。
/// 这里不调用 EFI 引擎、不写 config、不注入 kext，和 OpenCore 构建流程完全解耦。
/// </summary>
public sealed partial class MainWindow
{
    private const string SysDriverFolderName = "STAY-hackintosh-drivers";
    // 下载中切页再回来不能重建卡片：Progress 绑定的 TextBlock 会被移出可视化树，
    // 进度就再也显示不出来，按钮的禁用状态也会丢。
    private readonly HashSet<string> _downloadingSysDrivers = new(StringComparer.OrdinalIgnoreCase);

    private string GetSysDriverFolder()
    {
        // 用户要求：系统内驱动统一放系统盘根目录。无权限时回退到“下载”目录。
        var systemRoot = Path.GetPathRoot(Environment.SystemDirectory) ?? @"C:\";
        var rootPath = Path.Combine(systemRoot, SysDriverFolderName);
        try
        {
            Directory.CreateDirectory(rootPath);
            return rootPath;
        }
        catch (Exception ex)
        {
            AppendSysDriverLog(LocalizationService.Lf("无法写入 {0}（{1}），改用“下载”目录。", rootPath, ex.Message));
        }

        var fallback = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
            "Downloads", SysDriverFolderName);
        Directory.CreateDirectory(fallback);
        return fallback;
    }

    private void RenderSysDriverPage()
    {
        if (_downloadingSysDrivers.Count > 0) return; // 保留正在显示进度的卡片
        SysDriverHost.Children.Clear();

        var drivers = _plan?.SystemDrivers ?? new List<SystemDriverInfo>();
        if (drivers.Count == 0)
        {
            SysDriverHost.Children.Add(new TextBlock
            {
                Text = LocalizationService.L("尚无驱动列表。请先到「硬件检测」完成一次检测与分析；检测完成后这里会自动列出可下载的系统内驱动。"),
                TextWrapping = TextWrapping.Wrap,
                Foreground = SecondaryTextBrushEx
            });
            return;
        }

        foreach (var driver in drivers)
            SysDriverHost.Children.Add(BuildSysDriverCard(driver));
    }

    private Border BuildSysDriverCard(SystemDriverInfo driver)
    {
        var body = new StackPanel { Spacing = 6 };

        body.Children.Add(new TextBlock
        {
            Text = driver.Title,
            FontSize = 15,
            FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
            TextWrapping = TextWrapping.Wrap
        });
        body.Children.Add(new TextBlock
        {
            Text = $"{driver.Project} · {driver.MatchText}",
            FontSize = 12,
            TextWrapping = TextWrapping.Wrap,
            Foreground = SecondaryTextBrushEx
        });
        body.Children.Add(new TextBlock
        {
            Text = LocalizationService.L("为什么必须进系统：") + driver.Why,
            FontSize = 12,
            TextWrapping = TextWrapping.Wrap
        });

        foreach (var step in driver.Install)
        {
            if (string.IsNullOrWhiteSpace(step)) continue;
            body.Children.Add(new TextBlock
            {
                Text = "• " + step,
                FontSize = 12,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(12, 0, 0, 0)
            });
        }

        if (!string.IsNullOrWhiteSpace(driver.Note))
            body.Children.Add(new TextBlock
            {
                Text = LocalizationService.L("说明：") + driver.Note,
                FontSize = 12,
                TextWrapping = TextWrapping.Wrap,
                Foreground = SecondaryTextBrushEx
            });

        var buttons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            Margin = new Thickness(0, 4, 0, 0)
        };
        foreach (var package in driver.AllPackages)
        {
            if (string.IsNullOrWhiteSpace(package.Url)) continue;
            var status = new TextBlock
            {
                Text = "",
                FontSize = 11,
                TextWrapping = TextWrapping.Wrap,
                Foreground = SecondaryTextBrushEx
            };
            var button = new Button
            {
                Content = string.IsNullOrWhiteSpace(package.Sha256)
                    ? "下载 " + package.Name
                    : "下载 " + package.Name + " · SHA-256",
                Tag = new ValueTuple<GpuDriverPackage, TextBlock>(package, status)
            };
            button.Click += SysDriverDownload_Click;

            var slot = new StackPanel { Spacing = 4 };
            slot.Children.Add(button);
            slot.Children.Add(status);
            buttons.Children.Add(slot);
        }
        body.Children.Add(buttons);

        return new Border
        {
            Background = CardBackgroundBrush,
            BorderBrush = CardStrokeBrush,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(12),
            Padding = new Thickness(14),
            Child = body
        };
    }

    private async void SysDriverDownload_Click(object sender, RoutedEventArgs e)
    {
        if (sender is not Button button ||
            button.Tag is not ValueTuple<GpuDriverPackage, TextBlock> tag)
            return;

        var package = tag.Item1;
        var status = tag.Item2;
        var downloadKey = package.Url + "|" + package.Name;
        if (!_downloadingSysDrivers.Add(downloadKey)) return; // 防止重复点击同一包

        button.IsEnabled = false;
        status.Text = LocalizationService.L("准备下载…");

        try
        {
            // GetSysDriverFolder 里可能创建目录失败，必须放在 try 内，async void 不能直接抛。
            var folder = GetSysDriverFolder();
            var dest = Path.Combine(folder, Path.GetFileName(package.Name));
            AppendSysDriverLog(LocalizationService.Lf("下载：{0}", package.Name));
            AppendSysDriverLog(LocalizationService.Lf("保存位置：{0}", dest));

            var progress = new Progress<DownloadProgress>(p =>
            {
                SysDriverProgressBar.Visibility = Visibility.Visible;
                SysDriverProgressBar.Value = p.Percent;
                SysDriverProgressText.Text = LocalizationService.Lf("正在下载 {0} · {1} · {2} · {3:0}%", package.Name, p.SizeText, p.SpeedText, p.Percent);
                status.Text = $"{p.Percent:0}% · {p.SizeText} · {p.SpeedText}";
            });
            var log = new Progress<string>(s => AppendSysDriverLog("  " + s));

            await _downloader.DownloadAsync(package.Url, dest, progress, log, CancellationToken.None);

            if (!string.IsNullOrWhiteSpace(package.Sha256))
            {
                status.Text = LocalizationService.L("已下载，正在校验 SHA-256…");
                var expected = package.Sha256.Trim().Replace("-", "").ToLowerInvariant();
                // 几百 MB 的 zip 在 UI 线程哈希会卡住界面，放到线程池。
                var actual = await Task.Run(() => ComputeSha256(dest));
                if (string.Equals(actual, expected, StringComparison.OrdinalIgnoreCase))
                {
                    status.Text = LocalizationService.L("已下载 · SHA-256 校验通过");
                    AppendSysDriverLog(LocalizationService.Lf("SHA-256 校验通过：{0}", actual));
                }
                else
                {
                    status.Text = LocalizationService.L("已下载，但 SHA-256 不匹配");
                    AppendSysDriverLog(LocalizationService.Lf("警告：SHA-256 不匹配。期望 {0}，实际 {1}。请重新下载或换镜像。", expected, actual));
                }
            }
            else
            {
                status.Text = LocalizationService.L("已下载（上游未提供 SHA-256）");
            }

            AppendSysDriverLog(LocalizationService.L("完成。把驱动包拷到目标 Mac，按卡片里的步骤安装。"));
        }
        catch (Exception ex)
        {
            status.Text = LocalizationService.L("失败：") + ex.Message;
            AppendSysDriverLog(LocalizationService.L("下载失败：") + ex.Message);
        }
        finally
        {
            _downloadingSysDrivers.Remove(downloadKey);
            button.IsEnabled = true;
            SysDriverProgressBar.Visibility = Visibility.Collapsed;
        }
    }

    private void BtnRefreshSysDrivers_Click(object sender, RoutedEventArgs e)
    {
        RenderSysDriverPage();
        AppendSysDriverLog($"已重新读取：{_plan?.SystemDrivers.Count ?? 0} 条系统内驱动。");
    }

    private async void BtnOpenSysDriverFolder_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            var folder = GetSysDriverFolder();
            await Windows.System.Launcher.LaunchFolderPathAsync(folder);
        }
        catch (Exception ex)
        {
            AppendSysDriverLog(LocalizationService.L("打开下载目录失败：") + ex.Message);
        }
    }

    private void AppendSysDriverLog(string line)
    {
        AppendProgress(SysDriverProgressBar, SysDriverProgressText, SysDriverLogText, line);
    }

    private static string ComputeSha256(string path)
    {
        using var stream = File.OpenRead(path);
        using var sha = SHA256.Create();
        return Convert.ToHexString(sha.ComputeHash(stream)).ToLowerInvariant();
    }
}
