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
    // ── 6. 制作启动盘 ──────────────────────────────────────────────────────
    // 引擎把进度分成两类行发回来：
    //   PHASE   <阶段> <说明>        阶段切换（准备 / 下载 / 校验 / 写 EFI …）
    //   PROGRESS <百分比> <已写> <总量> <说明>   带字节数，界面据此算速度和剩余时间
    // 这两类行进进度条，不进日志框；其余行原样写进日志。

    private DateTimeOffset _stickPhaseStart;
    private DateTimeOffset _stickSampleAt;
    private long _stickSampleBytes;
    private long _stickLastBytes;
    private long _stickTotalBytes;

    private void StickLog(string line)
    {
        if (line.StartsWith("PHASE ", StringComparison.Ordinal))
        {
            ApplyStickPhase(line[6..]);
            return;
        }
        if (line.StartsWith("PROGRESS ", StringComparison.Ordinal))
        {
            ApplyStickProgress(line[9..]);
            return;
        }
        StickLogText.Text += line + Environment.NewLine;
    }

    /// <summary>阶段行：切换进度条标题，确定/不确定两种形态。</summary>
    private void ApplyStickPhase(string payload)
    {
        var sp = payload.IndexOf(' ');
        var key = sp < 0 ? payload : payload[..sp];
        var text = (sp < 0 ? "" : payload[(sp + 1)..]).Trim();

        StickProgressCard.Visibility = Visibility.Visible;
        StickPhaseText.Text = text.Length > 0 ? text : key;

        switch (key)
        {
            case "download":
            case "verify":
                // 这两个阶段引擎会按字节上报进度，进度条走确定态。
                StickProgressBar.IsIndeterminate = false;
                StickProgressBar.Value = 0;
                StickPercentText.Text = "0%";
                _stickPhaseStart = DateTimeOffset.UtcNow;
                _stickSampleAt = _stickPhaseStart;
                _stickSampleBytes = 0;
                _stickLastBytes = 0;
                _stickTotalBytes = 0;
                StickSpeedText.Text = LocalizationService.L("正在开始…");
                break;
            case "done":
                StickProgressBar.IsIndeterminate = false;
                StickProgressBar.Value = 100;
                StickPercentText.Text = "100%";
                StickSpeedText.Text = LocalizationService.L("全部完成。");
                break;
            default:
                // 其余阶段（核对、格式化、写 EFI）引擎不按字节上报，走不确定态。
                StickProgressBar.IsIndeterminate = true;
                StickPercentText.Text = "";
                StickSpeedText.Text = text.Length > 0 ? text : "";
                break;
        }
    }

    /// <summary>进度行：百分比 + 已写/总量 + 速度 + 剩余时间。</summary>
    private void ApplyStickProgress(string payload)
    {
        var parts = payload.Split(' ', 4);
        if (parts.Length < 3) return;
        if (!int.TryParse(parts[0], out var pct)) return;
        if (!long.TryParse(parts[1], out var done)) return;
        if (!long.TryParse(parts[2], out var total)) return;

        StickProgressCard.Visibility = Visibility.Visible;
        StickProgressBar.IsIndeterminate = false;
        StickProgressBar.Value = Math.Clamp(pct, 0, 100);
        StickPercentText.Text = pct + "%";

        var now = DateTimeOffset.UtcNow;
        var span = (now - _stickSampleAt).TotalSeconds;
        double speed = 0;
        if (span > 0.3)
        {
            speed = (done - _stickSampleBytes) / span;
            _stickSampleBytes = done;
            _stickSampleAt = now;
        }
        _stickLastBytes = done;
        _stickTotalBytes = total;

        // 剩余时间用「本阶段平均速度」算：瞬时速度会抖，15 GB 的镜像尤其明显。
        var avgSpan = (now - _stickPhaseStart).TotalSeconds;
        var avgSpeed = avgSpan > 0.5 ? done / avgSpan : 0;
        var remain = avgSpeed > 1 && total > done ? (total - done) / avgSpeed : 0;

        var label = parts.Length > 3 ? parts[3].Trim() : "";
        var head = label.Length > 0 ? label + " · " : "";
        StickSpeedText.Text = head
            + $"{FormatBytes(done)} / {FormatBytes(total)}"
            + (speed > 1 ? $" · {FormatBytes((long)speed)}/s" : "")
            + (remain > 0 ? $" · 剩余约 {FormatDuration(remain)}" : "");
    }

    private static string FormatBytes(long bytes)
    {
        if (bytes >= 1L << 30) return (bytes / (double)(1L << 30)).ToString("0.00") + " GB";
        if (bytes >= 1L << 20) return (bytes / (double)(1L << 20)).ToString("0") + " MB";
        if (bytes >= 1L << 10) return (bytes / (double)(1L << 10)).ToString("0") + " KB";
        return bytes + " B";
    }

    private static string FormatDuration(double seconds)
    {
        if (seconds <= 0) return "0 秒";
        if (seconds < 60) return $"{(int)Math.Round(seconds)} 秒";
        var minutes = (int)(seconds / 60);
        var rest = (int)(seconds % 60);
        if (minutes < 60) return rest > 0 ? $"{minutes} 分 {rest} 秒" : $"{minutes} 分钟";
        var hours = minutes / 60;
        return $"{hours} 小时 {minutes % 60} 分";
    }

    private void SelectStickVersion(string? version)
    {
        if (string.IsNullOrWhiteSpace(version)) return;
        var text = version.Trim();
        var parts = text.Split('.');
        if (!int.TryParse(parts[0], out var major)) return;
        if (StickVersionCombo.ItemsSource is not IEnumerable<StickVersion> list) return;

        // _plan.MacOsVersion / plan.MacOsVersion 是 Darwin 版本（21/23/25），
        // 而 StickVersion.Marketing 是 12/14/26。旧代码拿 Darwin 去比 Marketing，
        // 永远匹配不上，结果总是回退到列表第一项（Tahoe 26）。
        var match = list.FirstOrDefault(v => v.Major == major);
        if (match == null && major >= 10)
        {
            // 兼容调用方偶尔传营销号（"26"、"10.15"）的情况。
            var marketing = parts.Length >= 2 && parts[0] == "10" ? $"10.{parts[1]}" : text;
            match = list.FirstOrDefault(v => v.Marketing == marketing);
        }
        if (match != null) StickVersionCombo.SelectedItem = match;
    }

    private async Task EnsureStickListsAsync()
    {
        var log = new Progress<string>(StickLog);
        // 版本表：null 或空都重载，避免首次加载失败后再也不试。
        if (StickVersionCombo.ItemsSource is not IEnumerable<StickVersion> versions || !versions.Any())
        {
            try
            {
                StickVersionCombo.ItemsSource = await StickWriterService.ListVersionsAsync(log, CancellationToken.None);
                SelectStickVersion(_plan?.MacOsVersion);
                if (StickVersionCombo.SelectedItem == null && StickVersionCombo.Items.Count > 0)
                    StickVersionCombo.SelectedIndex = 0;   // 默认 Sequoia/Tahoe 首个，保证下载按钮立即可用
            }
            catch (Exception ex) { StickLog(LocalizationService.L("读取版本表失败：") + ex.Message); }
        }
        // 磁盘扫描要冷启动 PowerShell（约 3 秒），已加载过就不再重扫；点「刷新磁盘」才强制更新。
        if (!_stickDisksLoaded)
        {
            try { await RefreshStickDisksAsync(); }
            catch (Exception ex) { StickLog(LocalizationService.L("读取磁盘列表失败：") + ex.Message); }
        }
    }

    private async Task RefreshStickDisksAsync()
    {
        var disks = await StickWriterService.ListDisksAsync(new Progress<string>(StickLog), CancellationToken.None);
        StickDiskList.ItemsSource = disks.Where(d => d.IsUsb).ToList();
        _stickDisksLoaded = true;
        StickDiskHint.Text = disks.Any(d => !d.IsUsb)
            ? "已隐藏内置磁盘（系统盘不可选）；U 盘和移动硬盘均可选。"
            : "";
    }

    private async void BtnRefreshDisks_Click(object sender, RoutedEventArgs e)
    {
        BtnRefreshDisks.IsEnabled = false;
        try { await RefreshStickDisksAsync(); }
        catch (Exception ex) { StickLog(LocalizationService.L("刷新失败：") + ex.Message); }
        finally { BtnRefreshDisks.IsEnabled = true; }
    }

    private void StickDiskList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        _selectedStickDisk = StickDiskList.SelectedItem as StickDisk;
        BtnWriteStick.IsEnabled = _selectedStickDisk != null;
        StickDiskHint.Text = _selectedStickDisk == null
            ? "请选择一个 U 盘。"
            : $"已选 磁盘 {_selectedStickDisk.Number} · {_selectedStickDisk.Name} · {_selectedStickDisk.SizeText}" +
              (_selectedStickDisk.Eligible ? "" : " · 该磁盘不安全：" + string.Join("；", _selectedStickDisk.Reasons));
    }

    private void StickVersionCombo_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (StickVersionCombo.SelectedItem is StickVersion v) _selectedDarwin = v.Major;
    }

    private void BtnUseGeneratedEfi_Click(object sender, RoutedEventArgs e)
    {
        var dir = _lastEfiBuildDir;
        if (string.IsNullOrWhiteSpace(dir))
            dir = GetSetting<string>(SettingOutput);
        if (!string.IsNullOrWhiteSpace(dir) && Directory.Exists(Path.Combine(dir, "EFI")))
        {
            StickEfiBox.Text = dir;
            StickLog(LocalizationService.L("已填入刚生成的 EFI 目录：") + dir);
        }
        else
            StickLog(LocalizationService.L("尚未找到已生成的 EFI。请先到「生成 EFI」生成，或点「浏览…」手动选择目录。"));
    }

    /// <summary>
    /// 文件夹选择：优先用 Win32 IFileOpenDialog（任何权限/环境都能弹窗），
    /// 失败再退回 WinRT FolderPicker。旧版只用 FolderPicker，在部分系统上静默失败
    /// 或抛 0x80004005，表现就是「浏览…点了没反应 / 打不开窗口」（微软已知问题 #4625）。
    /// </summary>
    private static async Task<string?> PickFolderAsync()
    {
        var hwnd = IntPtr.Zero;
        try
        {
            hwnd = WinRT.Interop.WindowNative.GetWindowHandle(
                App.MainWindowInstance ?? throw new InvalidOperationException("窗口未就绪"));
        }
        catch (Exception ex)
        {
            AppThemeService.WriteDiag("PickFolder hwnd: " + ex);
        }

        // 主路径：Win32 经典对话框，在专用 STA 线程上跑（线程池 MTA 会让对话框静默不弹）。
        if (hwnd != IntPtr.Zero)
        {
            try
            {
                var (shown, path) = await Win32FolderPicker.TryPickStaAsync(hwnd);
                if (shown) return path; // 对话框弹出过：选定路径或用户取消，都不再弹后备
            }
            catch (Exception ex)
            {
                AppThemeService.WriteDiag("PickFolder Win32: " + ex);
            }
        }

        // 后备：Win32 对话框压根没弹出来（构造失败/异常）才用 WinRT FolderPicker。
        try
        {
            var picker = new Windows.Storage.Pickers.FolderPicker();
            picker.FileTypeFilter.Add("*");
            if (hwnd != IntPtr.Zero) WinRT.Interop.InitializeWithWindow.Initialize(picker, hwnd);
            var folder = await picker.PickSingleFolderAsync();
            return folder?.Path;
        }
        catch (Exception ex)
        {
            AppThemeService.WriteDiag("PickFolder WinRT: " + ex);
            return null;
        }
    }

    private async void BtnBrowseStickEfi_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFolderAsync();
        if (path != null) StickEfiBox.Text = path;
        else StickLog(LocalizationService.L("未选择目录，或系统文件选择器不可用。可直接把 EFI 目录路径粘贴到输入框。"));
    }

    private async void BtnBrowseRecovery_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFolderAsync();
        if (path != null) StickRecoveryBox.Text = path;
        else StickLog(LocalizationService.L("未选择目录，或系统文件选择器不可用。可直接把恢复镜像目录路径粘贴到输入框。"));
    }

    private async void BtnProbeImage_Click(object sender, RoutedEventArgs e)
    {
        if (_selectedDarwin <= 0) { StickProbeText.Text = LocalizationService.L("请先选择 macOS 版本。"); return; }
        BtnProbeImage.IsEnabled = false;
        StickProbeText.Text = LocalizationService.L("正在向 Apple 查询…");
        try
        {
            var probe = await StickWriterService.ProbeAsync(_selectedDarwin,
                new Progress<string>(StickLog), CancellationToken.None);
            StickProbeText.Text = LocalizationService.Lf("{0}（{1}）· {2} · {3} 个数据块 · 签名已验证", probe.Name, probe.Product, probe.SizeText, probe.Chunks);
        }
        catch (Exception ex) { StickProbeText.Text = LocalizationService.L("探测失败：") + ex.Message; }
        finally { BtnProbeImage.IsEnabled = true; }
    }

    private async void BtnWriteStick_Click(object sender, RoutedEventArgs e)
    {
        if (_selectedStickDisk == null) return;
        var build = StickEfiBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(build) || !Directory.Exists(Path.Combine(build, "EFI")))
        {
            StickLog(LocalizationService.L("请先选择包含 EFI 子文件夹的目录（第 4 步生成后会自动填入）。"));
            return;
        }
        if (_selectedDarwin <= 0) { StickLog(LocalizationService.L("请先选择 macOS 版本。")); return; }

        if (!SkipStickConfirm)
        {
            try
            {
                var dialog = new ContentDialog
                {
                    Title = LocalizationService.L("确认清空 U 盘并制作启动盘"),
                    Content = LocalizationService.Lf("将完全清空 磁盘 {0}：{1}（{2}）。\n", _selectedStickDisk.Number, _selectedStickDisk.Name, _selectedStickDisk.SizeText) +
                              $"U 盘上的所有数据都会丢失，且无法撤销。\n\n" +
                              $"写入内容：{StickEfiBox.Text}\\EFI（STAY 引擎原样） + Apple 恢复镜像\n" +
                              $"目标系统：{StickVersionCombo.Text}",
                    PrimaryButtonText = LocalizationService.L("确认制作"),
                    CloseButtonText = LocalizationService.L("取消"),
                    DefaultButton = ContentDialogButton.Close,
                    XamlRoot = (this.Content as FrameworkElement)?.XamlRoot
                };
                if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
            }
            catch (Exception ex)
            {
                StickLog(LocalizationService.L("确认对话框失败，已取消：") + ex.Message);
                return;
            }
        }

        _stickCts?.Dispose();
        _stickCts = new CancellationTokenSource();
        BtnWriteStick.IsEnabled = false;
        BtnCancelStick.IsEnabled = true;
        StickRing.IsActive = true;
        StickLogText.Text = "";
        // 进度条从零开始：上一次制作留下的百分比不能继承。
        StickProgressCard.Visibility = Visibility.Visible;
        StickProgressBar.IsIndeterminate = true;
        StickProgressBar.Value = 0;
        StickPercentText.Text = "";
        StickPhaseText.Text = LocalizationService.L("准备中…");
        StickSpeedText.Text = "";
        try
        {
            var code = await StickWriterService.WriteAsync(_selectedStickDisk, build, _selectedDarwin,
                StickRecoveryBox.Text?.Trim(), ChkAllowLarge.IsChecked == true,
                ChkEraseOs.IsChecked == true, ChkFastWrite.IsChecked == true,
                new Progress<string>(StickLog), _stickCts.Token);
            if (code == 0)
            {
                StickLog(LocalizationService.L("启动盘制作完成。"));
                StickPhaseText.Text = LocalizationService.L("启动盘制作完成");
                StickProgressBar.IsIndeterminate = false;
                StickProgressBar.Value = 100;
                StickPercentText.Text = "100%";
                StickSpeedText.Text = LocalizationService.L("全部完成。");
            }
            else
            {
                StickLog(LocalizationService.Lf("制作失败（退出码 {0}）。", code));
                StickPhaseText.Text = LocalizationService.L("制作失败");
                // 把日志里最后一条「失败原因」直接顶到视线焦点，别让用户对着
                // 「请查看下方日志」却看到一片空白（异步输出竞态曾吞掉 STOP 行）。
                var reasonLine = (StickLogText.Text ?? "")
                    .Split('\n')
                    .Select(l => l.Trim())
                    .LastOrDefault(l => l.StartsWith(LocalizationService.L("失败原因："), StringComparison.Ordinal)
                                     || l.StartsWith("STOP ", StringComparison.Ordinal)
                                     || l.StartsWith("FAIL_CHECK ", StringComparison.Ordinal)
                                     || l.StartsWith("FAIL_FORMAT ", StringComparison.Ordinal));
                StickSpeedText.Text = string.IsNullOrWhiteSpace(reasonLine)
                    ? LocalizationService.L("请查看下方日志。")
                    : reasonLine;
            }
        }
        catch (OperationCanceledException) { StickLog(LocalizationService.L("已取消。")); StickPhaseText.Text = LocalizationService.L("已取消"); }
        catch (Exception ex) { StickLog(LocalizationService.L("制作失败：") + ex.Message); StickPhaseText.Text = LocalizationService.L("制作失败"); }
        finally
        {
            BtnWriteStick.IsEnabled = true;
            BtnCancelStick.IsEnabled = false;
            StickRing.IsActive = false;
            _stickCts?.Dispose();
            _stickCts = null;
        }
    }

    private void BtnCancelStick_Click(object sender, RoutedEventArgs e) => _stickCts?.Cancel();

    private void AppendLog(string line)
    {
        AppendProgress(BuildProgressBar, BuildProgressText, BuildLogText, line);
    }
}
