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
    // ── 1. 硬件与兼容性 ──────────────────────────────────────
    private async void BtnDetect_Click(object sender, RoutedEventArgs e)
    {
        BtnDetect.IsEnabled = false;
        DetectRing.IsActive = true;

        _cts?.Dispose();
        _cts = new CancellationTokenSource();
        var ct = _cts.Token;

        try
        {
            DetectStatusText.Text = LocalizationService.L("读取系统信息…");
            _hardware = await Task.Run(HardwareDetector.Detect, ct);
            RenderHardware(_hardware);

            var log = new Progress<string>(s => DetectStatusText.Text = s);

            _session = await EngineRunner.ScanHardwareAsync(log, ct);
            _options = new EngineOptions();
            _plan = await EngineRunner.AnalyzeAsync(_session, null, log, ct);

            DetectStatusText.Text = LocalizationService.L("硬件报告已生成：") + _session.ReportJson;
            RenderCompatibility();
            RenderCustomOptions();
            RenderSysDriverPage();
            // 用 tag 跳页，避免侧边栏新增项后索引错位（此前写死 1 会跳到"使用指南"）。
            ShowPage("compat");
        }
        catch (OperationCanceledException)
        {
            DetectStatusText.Text = LocalizationService.L("已取消。");
        }
        catch (Exception ex)
        {
            DetectStatusText.Text = LocalizationService.L("失败：") + ex.Message;
        }
        finally
        {
            BtnDetect.IsEnabled = true;
            DetectRing.IsActive = false;
        }
    }

    private void RenderHardware(HardwareInfo hw)
    {
        HwPanel.Children.Clear();

        void Row(string label, string value)
        {
            var grid = new Grid { ColumnSpacing = 12, Margin = new Thickness(0, 2, 0, 2) };
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(120) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

            var lbl = new TextBlock
            {
                Text = label,
                Foreground = SecondaryTextBrushEx
            };
            var val = new TextBlock { Text = value, TextWrapping = TextWrapping.Wrap, IsTextSelectionEnabled = true };

            Grid.SetColumn(lbl, 0);
            Grid.SetColumn(val, 1);
            grid.Children.Add(lbl);
            grid.Children.Add(val);
            HwPanel.Children.Add(grid);
        }

        Row("处理器", $"{hw.CpuName}（{hw.CpuCodename}，{hw.PhysicalCores} 核 {hw.LogicalCores} 线程）");
        Row("主板", hw.Motherboard);
        Row("芯片组", hw.Chipset);
        Row("内存", $"{hw.MemoryGB} GB");

        foreach (var g in hw.Gpus)
            Row(g.IsIntegrated ? "核显" : "独显", $"{g.Name} · {g.PciId} · {g.VramText}");

        foreach (var a in hw.Audio.Take(3))
            Row("声卡", a.Name + (a.Codec != "未知" ? $"（{a.Codec}）" : ""));

        foreach (var n in hw.Network.Take(4))
            Row("网卡", n.Name + (n.Keystring != null ? $"（{n.Keystring}）" : ""));

        Row("启动模式", hw.UefiBoot ? (hw.SecureBoot ? "UEFI（Secure Boot 开启）" : "UEFI") : "Legacy BIOS");

        // ── BIOS 设置检测：卡 EXITBS:START / EB.MM.AKM 的主要成因 ──────────
        var biosHead = new TextBlock
        {
            Text = LocalizationService.L("BIOS 设置检测"),
            FontSize = 14,
            FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
            Margin = new Thickness(0, 12, 0, 4)
        };
        HwPanel.Children.Add(biosHead);

        if (hw.BiosHasBlocking)
        {
            HwPanel.Children.Add(new TextBlock
            {
                Text = LocalizationService.L("✖ 有 BIOS 设置不合格，可能导致卡在启动（EXITBS / EB.MM.AKM）"),
                Foreground = new SolidColorBrush(Microsoft.UI.Colors.OrangeRed),
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 0, 0, 4)
            });
        }

        foreach (var c in hw.BiosChecks)
        {
            // ✔ 合格 / ✖ 不合格 / ? 需手动确认（Windows 读不到 BIOS 项）
            string mark = !c.Known ? "?" : (c.Ok ? "✔" : "✖");
            var color = !c.Known ? Microsoft.UI.Colors.Gray
                      : (c.Ok ? Microsoft.UI.Colors.SeaGreen : Microsoft.UI.Colors.OrangeRed);
            var line = new TextBlock
            {
                Text = $"{mark} {c.Name}：{c.Current}　→　{c.Expected}",
                Foreground = new SolidColorBrush(color),
                TextWrapping = TextWrapping.Wrap,
                IsTextSelectionEnabled = true,
                Margin = new Thickness(0, 2, 0, 2)
            };
            HwPanel.Children.Add(line);
        }

        HwPanel.Children.Add(new TextBlock
        {
            Text = LocalizationService.L("标「?」的项 Windows 无法读取，请在开机进 BIOS 时按右侧要求确认。"),
            Foreground = SecondaryTextBrushEx,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 4, 0, 0)
        });
    }

    // ── 2. 兼容性判定 ─────────────────────────────
    private void RenderCompatibility()
    {
        CompatPanel.Children.Clear();

        var plan = _plan;
        if (plan == null)
        {
            CompatPanel.Children.Add(new TextBlock
            {
                Text = LocalizationService.L("请先在第 1 步完成硬件检测与分析。"),
                Foreground = SecondaryTextBrushEx
            });
            return;
        }

        // 结论
        CompatPanel.Children.Add(new TextBlock
        {
            Text = plan.HasBlockingDevice ? LocalizationService.L("✖ 存在不受支持的设备") : LocalizationService.L("✔ 本机可运行 macOS"),
            FontSize = 16,
            FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
            Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(
                plan.HasBlockingDevice ? Microsoft.UI.Colors.OrangeRed : Microsoft.UI.Colors.SeaGreen)
        });

        void Line(string label, string value)
        {
            var grid = new Grid { ColumnSpacing = 12, Margin = new Thickness(0, 2, 0, 2) };
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(110) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

            var lbl = new TextBlock
            {
                Text = label,
                Foreground = SecondaryTextBrushEx
            };
            var val = new TextBlock { Text = value, TextWrapping = TextWrapping.Wrap, IsTextSelectionEnabled = true };

            Grid.SetColumn(lbl, 0);
            Grid.SetColumn(val, 1);
            grid.Children.Add(lbl);
            grid.Children.Add(val);
            CompatPanel.Children.Add(grid);
        }

        Line("目标系统", plan.MacOsDisplay);
        Line("SMBIOS", plan.Smbios);
        Line("原生支持", plan.NativeRangeText);
        Line("OCLP 区间", plan.OclpRangeText);
        Line("需要 OCLP", plan.NeedsOclp ? "是" : "否");
        Line("摘要", plan.Summary);


        // 版本选择
        CompatPanel.Children.Add(new TextBlock
        {
            Text = LocalizationService.L("目标 macOS 版本（切换后重新判定）"),
            Margin = new Thickness(0, 10, 0, 0),
            FontWeight = Microsoft.UI.Text.FontWeights.SemiBold
        });

        var combo = new ComboBox { MinWidth = 300 };
        foreach (var option in plan.Versions) combo.Items.Add(option);

        var currentMajor = plan.MacOsVersion.Split('.').FirstOrDefault() ?? "";
        var index = plan.Versions.FindIndex(v => v.Darwin == currentMajor);
        _suppressVersionChange = true;
        combo.SelectedIndex = index >= 0 ? index : (plan.Versions.Count > 0 ? plan.Versions.Count - 1 : -1);
        _suppressVersionChange = false;

        combo.SelectionChanged += async (_, _) =>
        {
            if (_suppressVersionChange || _session == null) return;
            if (combo.SelectedItem is not MacOsOption option) return;

            _suppressVersionChange = true;
            combo.IsEnabled = false;
            try
            {
                var version = option.Darwin + ".99.99";
                var log = new Progress<string>(s => DetectStatusText.Text = s);
                _plan = await EngineRunner.AnalyzeAsync(_session, version, log, CancellationToken.None, options: _options);
                RenderCompatibility();
                RenderCustomOptions();
                // 系统内驱动清单随目标系统变化，切换版本后必须同步重建，
                // 否则用户看到的还是上一个 macOS 版本的下载列表。
                RenderSysDriverPage();
            }
            catch (Exception ex)
            {
                DetectStatusText.Text = LocalizationService.L("重新判定失败：") + ex.Message;
                combo.IsEnabled = true;
            }
            finally
            {
                _suppressVersionChange = false;
            }
        };

        CompatPanel.Children.Add(combo);

        // 逐设备判定
        CompatPanel.Children.Add(new TextBlock
        {
            Text = LocalizationService.L("逐设备判定"),
            Margin = new Thickness(0, 12, 0, 2),
            FontWeight = Microsoft.UI.Text.FontWeights.SemiBold
        });

        foreach (var group in plan.Devices.GroupBy(d => d.Group))
        {
            CompatPanel.Children.Add(new TextBlock
            {
                Text = group.Key,
                Margin = new Thickness(0, 8, 0, 2),
                FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
                Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Microsoft.UI.Colors.SteelBlue)
            });

            foreach (var device in group)
            {
                var brush = device.Enabled
                    ? (Microsoft.UI.Xaml.Media.Brush)new Microsoft.UI.Xaml.Media.SolidColorBrush(Microsoft.UI.Colors.Gray)
                    : new Microsoft.UI.Xaml.Media.SolidColorBrush(Microsoft.UI.Colors.DarkGray);

                var line = new TextBlock
                {
                    TextWrapping = TextWrapping.Wrap,
                    Margin = new Thickness(10, 1, 0, 1),
                    Opacity = device.Enabled ? 1.0 : 0.55
                };

                line.Inlines.Add(new Microsoft.UI.Xaml.Documents.Run
                {
                    Text = device.Name + (string.IsNullOrEmpty(device.DeviceId) ? "" : $"（{device.DeviceId}）"),
                    FontWeight = Microsoft.UI.Text.FontWeights.SemiBold
                });
                line.Inlines.Add(new Microsoft.UI.Xaml.Documents.Run { Text = "  —  ", Foreground = brush });
                line.Inlines.Add(new Microsoft.UI.Xaml.Documents.Run { Text = device.Text });
                if (!string.IsNullOrEmpty(device.SupportBadge))
                {
                    line.Inlines.Add(new Microsoft.UI.Xaml.Documents.Run
                    {
                        Text = "  [" + device.SupportBadge + "]",
                        Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Microsoft.UI.Colors.SteelBlue)
                    });
                }
                line.Inlines.Add(new Microsoft.UI.Xaml.Documents.Run
                {
                    Text = "  [" + device.StatusText + "]",
                    Foreground = device.Enabled
                        ? new Microsoft.UI.Xaml.Media.SolidColorBrush(Microsoft.UI.Colors.SeaGreen)
                        : new Microsoft.UI.Xaml.Media.SolidColorBrush(Microsoft.UI.Colors.DarkOrange)
                });

                CompatPanel.Children.Add(line);
            }
        }

        Section("被禁用的设备", plan.DisabledDevices, Microsoft.UI.Colors.DarkOrange);
        Section("载入的 kext", plan.Kexts, Microsoft.UI.Colors.SteelBlue);
        Section("ACPI 补丁", plan.AcpiPatches, Microsoft.UI.Colors.SteelBlue);
    }

    private void Section(string title, IEnumerable<string> items, Windows.UI.Color color)
    {
        var list = items.ToList();
        if (list.Count == 0) return;

        CompatPanel.Children.Add(new TextBlock
        {
            Text = title,
            Margin = new Thickness(0, 10, 0, 2),
            FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
            Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(color)
        });

        foreach (var item in list)
        {
            CompatPanel.Children.Add(new TextBlock
            {
                Text = "• " + item,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(8, 1, 0, 1)
            });
        }
    }
}
