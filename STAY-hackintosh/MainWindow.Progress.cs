using System;
using System.Collections.Generic;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using StayHackintosh.Services;

namespace StayHackintosh;

/// <summary>
/// 界面只展示一句中文阶段提示 + 一条进度条；引擎原始输出只写入隐藏控件供排错。
/// 阶段由引擎的中文日志识别。完成/失败后进入终态并锁定，
/// 避免收尾的"EFI 目录 / 目标系统 / SMBIOS"等日志把状态冲回默认的"正在处理"。
/// </summary>
public sealed partial class MainWindow
{
    private sealed class Phase
    {
        public string Text = "正在准备…";
        public double Percent = -1;   // -1 = 忙碌（不确定进度）
        public bool Locked;           // 终态锁定后，普通日志不再改动展示
    }

    /// <summary>
    /// 任务收尾时强制把进度条推到终态。引擎输出里不一定有「完成/成功/失败」关键词
    /// （被取消、崩溃、静默退出、措辞变化时都会缺失），只靠 AppendProgress 识别日志，
    /// 进度条就会永远冻在最后一个中间百分比。所有用进度条的任务请在 finally 调用本方法。
    /// success=null 表示取消/中性：不写"失败"，直接归零收起，避免误导。
    /// </summary>
    /// <summary>开始新任务前解除终态锁定（C# 版本不支持 null 条件赋值，用显式判断）。</summary>
    private static void UnlockProgress(ProgressBar bar)
    {
        if (bar?.Tag is Phase phase) phase.Locked = false;
    }

    private void FinishProgress(ProgressBar bar, TextBlock status, bool? success, string? message = null)
    {
        if (bar == null || status == null) return;
        var phase = bar.Tag as Phase;
        // 没有活跃任务（进度条从未启动）就不画蛇添足。
        if (phase == null) return;
        phase.Locked = true;
        if (success == true)
        {
            phase.Percent = 100;
            phase.Text = message ?? LocalizationService.L("完成");
        }
        else if (success == false)
        {
            phase.Percent = 0;
            phase.Text = message ?? LocalizationService.L("失败");
        }
        else
        {
            phase.Percent = 0;
            phase.Text = message ?? LocalizationService.L("已取消");
        }
        status.Text = phase.Text;
        bar.IsIndeterminate = false;
        bar.Value = phase.Percent;
    }

    private void AppendProgress(ProgressBar bar, TextBlock status, TextBlock hiddenLog, string line)
    {
        if (hiddenLog == null) return;

        // 每个页面开始新任务时都会清空日志控件；第一行即为新一轮，重置进度状态。
        bool fresh = string.IsNullOrEmpty(hiddenLog.Text);
        hiddenLog.Text += line + Environment.NewLine;
        if (bar == null || status == null || string.IsNullOrWhiteSpace(line)) return;

        var phase = bar.Tag as Phase;
        if (phase == null || fresh)
        {
            phase = new Phase();
            bar.Tag = phase;
            status.Text = phase.Text;
        }

        bar.Visibility = Visibility.Visible;
        var verdict = Verdict(line);
        if (verdict == null && phase.Locked) return;

        if (verdict == "done")
        {
            phase.Locked = true;
            phase.Percent = 100;
            phase.Text = "完成";
        }
        else if (verdict == "failed")
        {
            phase.Locked = true;
            phase.Percent = 0;
            phase.Text = "失败";
        }
        else
        {
            var stage = ShortStage(line);
            if (stage != null) phase.Text = stage;
            var percent = GuessPercent(line);
            if (percent.HasValue && percent.Value > phase.Percent) phase.Percent = percent.Value;
        }

        status.Text = phase.Text;
        if (phase.Percent < 0)
        {
            bar.IsIndeterminate = true;
        }
        else
        {
            bar.IsIndeterminate = false;
            bar.Value = phase.Percent;
        }
    }

    private static string? Verdict(string line)
    {
        var s = line ?? "";
        // USB 定制/探测等页面的终态用 ✓ / ✗ 标记（如"✓ 成功。""✓ 完成：N 个控制器"）。
        // 以前不识别这些，进度条永不锁定；最后一句"下一步：把 EFI 拷到 U 盘"又被
        // ShortStage 误判成"正在写入启动盘"，界面就此冻结在错误文字上。
        if (s.StartsWith("✓", StringComparison.Ordinal)) return "done";
        if (s.StartsWith("✗", StringComparison.Ordinal)) return "failed";

        if (s.Contains("================ 完成", StringComparison.Ordinal) ||
            s.Contains("EFI 目录：", StringComparison.Ordinal) ||
            s.Contains("全部通过", StringComparison.Ordinal) ||
            s.StartsWith("修复完成", StringComparison.Ordinal) ||
            s.StartsWith("制作完成", StringComparison.Ordinal) ||
            s.StartsWith("应用成功", StringComparison.Ordinal) ||
            s.StartsWith("成功：", StringComparison.Ordinal))
            return "done";

        if (s.StartsWith("生成失败", StringComparison.Ordinal) ||
            s.StartsWith("修复失败", StringComparison.Ordinal) ||
            s.StartsWith("制作失败", StringComparison.Ordinal) ||
            s.StartsWith("应用失败", StringComparison.Ordinal) ||
            s.StartsWith("失败：", StringComparison.Ordinal) ||
            s.Contains("错误：", StringComparison.Ordinal) ||
            s.Contains("Exception", StringComparison.Ordinal))
            return "failed";

        return null;
    }

    private static string? ShortStage(string line)
    {
        var s = line ?? "";
        // 引导性提示不是进度阶段。定制 USB 成功后那句"下一步：把 EFI 拷到 U 盘…"
        // 含"U 盘"，会被下面的分支误判成"正在写入启动盘"，把界面冻在错误文字上。
        if (s.Contains("下一步", StringComparison.Ordinal) ||
            s.StartsWith("✓", StringComparison.Ordinal) ||
            s.StartsWith("✗", StringComparison.Ordinal)) return null;
        // 顺序：下载/校验进行中优先，避免"[下载完成] CPUFriend"被误判成睿频阶段。
        if (s.Contains("整理引导程序", StringComparison.Ordinal) ||
            s.Contains("准备引导", StringComparison.Ordinal) ||
            s.Contains("准备驱动", StringComparison.Ordinal) ||
            s.Contains("下载", StringComparison.Ordinal) ||
            s.Contains("校验", StringComparison.Ordinal)) return "正在准备引导程序与驱动";
        if (s.Contains("USBMap", StringComparison.OrdinalIgnoreCase) ||
            s.Contains("USB 定制", StringComparison.Ordinal) ||
            s.Contains("USB 端口", StringComparison.Ordinal)) return "正在定制 USB 端口";
        if (s.Contains("睿频", StringComparison.Ordinal) ||
            s.Contains("CPUFriend", StringComparison.OrdinalIgnoreCase)) return "正在写入睿频数据";
        if (s.Contains("增强", StringComparison.Ordinal) ||
            s.Contains("config.plist", StringComparison.OrdinalIgnoreCase) ||
            s.Contains("构建 EFI", StringComparison.Ordinal) ||
            s.Contains("正在生成 EFI", StringComparison.Ordinal)) return "正在构建 EFI";
        if (s.Contains("ACPI 表", StringComparison.Ordinal) ||
            s.Contains("加载 ACPI", StringComparison.Ordinal)) return "正在读取 ACPI 表";
        if (s.Contains("兼容", StringComparison.Ordinal)) return "正在检查兼容性";
        if (s.Contains("macOS 版本", StringComparison.Ordinal) ||
            s.Contains("目标 macOS", StringComparison.Ordinal) ||
            s.Contains("Darwin", StringComparison.OrdinalIgnoreCase)) return "正在匹配系统版本";
        if (s.Contains("硬件组合", StringComparison.Ordinal) ||
            s.Contains("设备选择", StringComparison.Ordinal)) return "正在匹配硬件组合";
        if (s.Contains("内核驱动", StringComparison.Ordinal) ||
            s.Contains("所需驱动", StringComparison.Ordinal) ||
            s.Contains("kext", StringComparison.OrdinalIgnoreCase)) return "正在匹配驱动";
        if (s.Contains("探测", StringComparison.Ordinal) ||
            s.Contains("端口", StringComparison.Ordinal)) return "正在探测端口";
        if (s.Contains("编译", StringComparison.Ordinal) ||
            s.Contains("compile", StringComparison.OrdinalIgnoreCase)) return "正在编译";
        if (s.Contains("主题", StringComparison.Ordinal)) return "正在应用主题";
        if (s.Contains("启动盘", StringComparison.Ordinal) ||
            s.Contains("U 盘", StringComparison.Ordinal)) return "正在写入启动盘";
        if (s.Contains("注入", StringComparison.Ordinal) ||
            s.Contains("写入", StringComparison.Ordinal)) return "正在写入配置";
        if (s.Contains("报告", StringComparison.Ordinal) ||
            s.Contains("SMBIOS", StringComparison.OrdinalIgnoreCase)) return "正在准备参数";
        return null;   // 无阶段信息：保留上一次文字，不回退
    }

    private static double? GuessPercent(string line)
    {
        var s = line ?? "";
        // 下载/校验进行中优先，避免"[下载完成] CPUFriend"把进度直接推到 92。
        if (s.Contains("整理引导程序", StringComparison.Ordinal) ||
            s.Contains("准备引导", StringComparison.Ordinal) ||
            s.Contains("准备驱动", StringComparison.Ordinal) ||
            s.Contains("下载", StringComparison.Ordinal) ||
            s.Contains("校验", StringComparison.Ordinal)) return 64;
        if (s.Contains("USBMap", StringComparison.OrdinalIgnoreCase) ||
            s.Contains("USB 定制", StringComparison.Ordinal) ||
            s.Contains("USB 端口", StringComparison.Ordinal)) return 88;
        if (s.Contains("睿频", StringComparison.Ordinal) ||
            s.Contains("CPUFriend", StringComparison.OrdinalIgnoreCase)) return 92;
        if (s.Contains("增强", StringComparison.Ordinal) ||
            s.Contains("config.plist", StringComparison.OrdinalIgnoreCase) ||
            s.Contains("构建 EFI", StringComparison.Ordinal) ||
            s.Contains("正在生成 EFI", StringComparison.Ordinal)) return 80;
        if (s.Contains("下载", StringComparison.Ordinal) ||
            s.Contains("Download", StringComparison.OrdinalIgnoreCase)) return 60;
        if (s.Contains("校验", StringComparison.Ordinal) ||
            s.Contains("SHA", StringComparison.OrdinalIgnoreCase)) return 70;
        if (s.Contains("兼容", StringComparison.Ordinal)) return 30;
        if (s.Contains("macOS 版本", StringComparison.Ordinal) ||
            s.Contains("目标 macOS", StringComparison.Ordinal) ||
            s.Contains("Darwin", StringComparison.OrdinalIgnoreCase)) return 36;
        if (s.Contains("硬件组合", StringComparison.Ordinal) ||
            s.Contains("设备选择", StringComparison.Ordinal)) return 44;
        if (s.Contains("内核驱动", StringComparison.Ordinal) ||
            s.Contains("所需驱动", StringComparison.Ordinal) ||
            s.Contains("kext", StringComparison.OrdinalIgnoreCase)) return 52;
        if (s.Contains("ACPI 表", StringComparison.Ordinal) ||
            s.Contains("加载 ACPI", StringComparison.Ordinal)) return 20;
        if (s.Contains("报告", StringComparison.Ordinal) ||
            s.Contains("SMBIOS", StringComparison.OrdinalIgnoreCase)) return 10;
        return null;
    }

    // ===== 进度条日志展开 =====
    // 每个进度条旁边都有一个「查看日志」按钮（有日志时才出现），点开后在原位展开
    // 可滚动、可选中复制的等宽日志面板；再次点击收起。日志仍写入原有的隐藏
    // TextBlock，不影响 AppendProgress 的状态机。
    private readonly Dictionary<Button, (FrameworkElement Panel, ScrollViewer Scroll)> _progressLogHosts = new();

    private void InitProgressLogs()
    {
        RegisterProgressLog(BuildLogToggle, BuildLogPanel, BuildLogText, BuildLogScroll);
        RegisterProgressLog(SysDriverLogToggle, SysDriverLogPanel, SysDriverLogText, SysDriverLogScroll);
        RegisterProgressLog(UsbLogToggle, UsbLogPanel, UsbLogText, UsbLogScroll);
        RegisterProgressLog(SsdtLogToggle, SsdtLogPanel, SsdtLogText, SsdtLogScroll);
        RegisterProgressLog(ThemeLogToggle, ThemeLogPanel, ThemeLogText, ThemeLogScroll);
        RegisterProgressLog(RepoLogToggle, RepoLogPanel, RepoLogText, RepoLogScroll);
        RegisterProgressLog(StickLogToggle, StickLogPanel, StickLogText, StickLogScroll);
    }

    private void RegisterProgressLog(Button button, FrameworkElement panel, TextBlock log, ScrollViewer scroll)
    {
        _progressLogHosts[button] = (panel, scroll);
        log.RegisterPropertyChangedCallback(TextBlock.TextProperty, (_, _) =>
        {
            bool hasLog = !string.IsNullOrEmpty(log.Text);
            if (!hasLog)
            {
                // 新一轮任务清空日志时自动收起，保持「有日志才可展开」
                panel.Visibility = Visibility.Collapsed;
                SetLogChevron(button, false);
            }
            button.Visibility = hasLog ? Visibility.Visible : Visibility.Collapsed;
            if (hasLog && panel.Visibility == Visibility.Visible)
                AutoScrollLog(scroll);
        });
    }

    private void ProgressLogToggle_Click(object sender, RoutedEventArgs e)
    {
        if (sender is not Button button || !_progressLogHosts.TryGetValue(button, out var host)) return;
        bool open = host.Panel.Visibility != Visibility.Visible;
        host.Panel.Visibility = open ? Visibility.Visible : Visibility.Collapsed;
        SetLogChevron(button, open);
        if (open) AutoScrollLog(host.Scroll);
    }

    private void AutoScrollLog(ScrollViewer scroll)
    {
        // 等新文本完成布局后再滚到底部
        DispatcherQueue.TryEnqueue(() =>
        {
            if (scroll.Visibility == Visibility.Visible)
                scroll.ChangeView(null, scroll.ScrollableHeight, null, true);
        });
    }

    private static void SetLogChevron(Button button, bool open)
    {
        if (button.Content is not StackPanel panel) return;
        foreach (var child in panel.Children)
        {
            if (child is FontIcon icon)
            {
                icon.Glyph = open ? "\uE70E" : "\uE70D";
                break;
            }
        }
    }
}
