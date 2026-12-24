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
    // ── 3. 自定义选项 ──────────────────────────────
    private static void Heading(StackPanel panel, string text) => panel.Children.Add(new TextBlock
    {
        Text = text,
        Margin = new Thickness(0, 8, 0, 2),
        FontWeight = Microsoft.UI.Text.FontWeights.SemiBold
    });

    // 改为实例方法：次要文字画刷要从 XAML 主题源借，static 里取不到（unpackaged 主题在窗口根）。
    private void Note(StackPanel panel, string text) => panel.Children.Add(new TextBlock
    {
        Text = text,
        TextWrapping = TextWrapping.Wrap,
        FontSize = 12,
        Margin = new Thickness(0, 0, 0, 4),
        Foreground = SecondaryTextBrushEx
    });

    private void RenderCustomOptions()
    {
        _kextChecks.Clear();
        _patchChecks.Clear();
        _deviceCombos.Clear();
        // 重新分析后候选集合可能变化，旧 key 不能继续随 --options 传给引擎，
        // 否则会把已经不存在的设备选择写进新一轮分析。
        var validChoiceKeys = new HashSet<string>(
            _plan?.ChoiceOptions.Select(g => g.Key) ?? Enumerable.Empty<string>(),
            StringComparer.Ordinal);
        foreach (var stale in _options.DeviceChoices.Keys.Where(k => !validChoiceKeys.Contains(k)).ToList())
            _options.DeviceChoices.Remove(stale);
        _smbiosCombo = null;
        DevicesPanel.Children.Clear();
        SmbiosPanel.Children.Clear();
        KextPanel.Children.Clear();
        AcpiPanel.Children.Clear();

        var plan = _plan;
        if (plan == null)
        {
            DevicesPanel.Children.Add(new TextBlock
            {
                Text = LocalizationService.L("请先在第 1 步完成硬件检测与分析。"),
                Foreground = SecondaryTextBrushEx
            });
            return;
        }

        // ── 子页 1：设备与驱动 ──────────────
        // 引擎自主匹配：每组默认高亮引擎按当前硬件判定的推荐值，用户可直接采用；
        // 也保留选择权——改动后把新值传回引擎，引擎按用户改后的值生成 EFI。
        // 固件、显卡搭配、网卡/蓝牙设备及其驱动都走这里；Codec Layout 与音频方案
        // 由引擎自动决定；macOS 26 音频固定走 HDA，不出现 OCLP 声卡选项。
        Heading(DevicesPanel, "设备与驱动选择");
        Note(DevicesPanel, "下列项目已由引擎按当前硬件自动匹配好推荐值，可直接采用；如需更换，在这里选好后引擎会按你的选择生成 EFI。"
                           + "固件类型、显卡搭配、网卡与蓝牙设备/驱动均可修改；Codec Layout 与音频方案由引擎自动判定。");

        foreach (var group in plan.ChoiceOptions)
        {
            Heading(DevicesPanel, group.Title);
            var combo = new ComboBox { MinWidth = 300, MaxWidth = 560 };
            ChoiceOption? selected = null;
            foreach (var option in group.Options)
            {
                combo.Items.Add(option);
                if (option.Value == group.Answer) selected = option;
            }
            _suppressCustomEvents = true;
            combo.SelectedItem = selected ?? combo.Items.FirstOrDefault();
            _suppressCustomEvents = false;

            var capturedKey = group.Key;
            var baseline = group.Answer;
            combo.SelectionChanged += (_, _) =>
            {
                if (_suppressCustomEvents || combo.SelectedItem is not ChoiceOption item) return;
                if (item.Value == baseline) _options.DeviceChoices.Remove(capturedKey);
                else _options.DeviceChoices[capturedKey] = item.Value;
            };
            _deviceCombos[group.Key] = combo;
            DevicesPanel.Children.Add(combo);
            Note(DevicesPanel, group.Prompt);
        }

        if (plan.ChoiceOptions.Count == 0)
            Note(DevicesPanel, "（本次只检测到一套显卡组合，已自动处理。）");

        if (plan.CustomApplied.Count > 0)
            Note(DevicesPanel, $"当前已生效的自定义选择：{plan.CustomApplied.Count} 项（SMBIOS {plan.Smbios}）。");

        // ── 子页 2：SMBIOS ────────────────────────────────
        Heading(SmbiosPanel, "SMBIOS 机型");
        Note(SmbiosPanel, "灰色机型当前 macOS 不支持；仍可手动选。");
        _smbiosCombo = new ComboBox { MinWidth = 420 };
        foreach (var item in plan.SmbiosOptions) _smbiosCombo.Items.Add(item);
        var smbiosIndex = plan.SmbiosOptions.FindIndex(s => s.Name == plan.Smbios);
        // 基线统一取引擎施加自定义前的推荐值（custom_baseline），不能取应用后的结果：
        // 否则下一次 CollectCustomOptions 会把用户改动从 --options 里抹掉，重算时
        // 引擎按硬件重推，SMBIOS / Kext / ACPI 补丁全被悄悄改回去。
        _baselineSmbios = string.IsNullOrWhiteSpace(plan.CustomBaseline.Smbios)
            ? plan.Smbios : plan.CustomBaseline.Smbios;
        _smbiosSelected = plan.Smbios;
        _suppressCustomEvents = true;
        _smbiosCombo.SelectedIndex = smbiosIndex;
        _suppressCustomEvents = false;
        _smbiosCombo.SelectionChanged += (_, _) =>
        {
            if (_suppressCustomEvents || _smbiosCombo.SelectedItem is not SmbiosOption item) return;
            _smbiosSelected = item.Name;
        };
        SmbiosPanel.Children.Add(_smbiosCombo);

        // ── 子页 3：Kext ──────────────────────────────────
        Heading(KextPanel, $"Kext（共 {plan.KextOptions.Count} 项）");
        Note(KextPanel, "必需项不可取消；依赖补全与互斥规则自动生效。");
        string? category = null;
        foreach (var kext in plan.KextOptions)
        {
            if (kext.Category != category)
            {
                category = kext.Category;
                KextPanel.Children.Add(new TextBlock
                {
                    Text = string.IsNullOrWhiteSpace(category) ? LocalizationService.L("未分类") : category,
                    Margin = new Thickness(0, 6, 0, 0),
                    Foreground = SecondaryTextBrushEx
                });
            }

            var box = new CheckBox
            {
                Content = $"{kext.Name}  [{kext.StatusText}]",
                IsChecked = kext.Checked,
                IsEnabled = !kext.Required,
                Margin = new Thickness(10, 0, 0, 0)
            };
            ToolTipService.SetToolTip(box, kext.Description);
            var kextInitial = plan.CustomBaseline.Kexts.TryGetValue(kext.Name, out var baseChecked)
                ? baseChecked : kext.Checked;
            _kextChecks.Add((box, kext.Name, kextInitial));
            KextPanel.Children.Add(box);
        }

        // ── 子页 4：ACPI 补丁 ────────────────────────────
        Heading(AcpiPanel, $"ACPI 补丁（共 {plan.AcpiOptions.Count} 项）");
        foreach (var patch in plan.AcpiOptions)
        {
            var box = new CheckBox
            {
                Content = string.IsNullOrWhiteSpace(patch.Description) ? patch.Name : $"{patch.Name} — {patch.Description}",
                IsChecked = patch.Checked,
                Margin = new Thickness(10, 0, 0, 0)
            };
            var patchInitial = plan.CustomBaseline.AcpiPatches.TryGetValue(patch.Name, out var baseChecked)
                ? baseChecked : patch.Checked;
            _patchChecks.Add((box, patch.Name, patchInitial));
            AcpiPanel.Children.Add(box);
        }
    }


    /// <summary>切换四个子页：用按钮的样式表示当前页，避免所有控件堆在一列。</summary>
    private void CustomTab_Click(object sender, RoutedEventArgs e)
    {
        if (sender is not Button clicked || clicked.Tag is not string tag) return;
        foreach (var button in new[] { TabDevices, TabSmbios, TabKexts, TabAcpi })
        {
            if (ReferenceEquals(button, clicked))
                button.Style = (Microsoft.UI.Xaml.Style)Application.Current.Resources["AccentButtonStyle"];
            else
                button.ClearValue(Button.StyleProperty);
        }

        ScrollerDevices.Visibility = tag == "devices" ? Visibility.Visible : Visibility.Collapsed;
        ScrollerSmbios.Visibility = tag == "smbios" ? Visibility.Visible : Visibility.Collapsed;
        ScrollerKexts.Visibility = tag == "kexts" ? Visibility.Visible : Visibility.Collapsed;
        ScrollerAcpi.Visibility = tag == "acpi" ? Visibility.Visible : Visibility.Collapsed;
    }

    /// <summary>只把与引擎推荐不同的项写进 options，其余留空让 STAY 引擎自己决定。</summary>
    private void CollectCustomOptions()
    {
        foreach (var (box, name, initial) in _kextChecks)
        {
            var now = box.IsChecked == true;
            if (now != initial) _options.Kexts[name] = now;
            else _options.Kexts.Remove(name);
        }

        foreach (var (box, name, initial) in _patchChecks)
        {
            var now = box.IsChecked == true;
            if (now != initial) _options.AcpiPatches[name] = now;
            else _options.AcpiPatches.Remove(name);
        }

        _options.Smbios = _smbiosSelected != _baselineSmbios ? _smbiosSelected : null;
    }

    private async void BtnApplyOptions_Click(object sender, RoutedEventArgs e)
    {
        if (_session == null || _plan == null)
        {
            OptionsStatusText.Text = LocalizationService.L("请先在第 1 步完成硬件检测与分析。");
            return;
        }

        CollectCustomOptions();
        BtnApplyOptions.IsEnabled = false;
        BtnResetOptions.IsEnabled = false;
        OptionsRing.IsActive = true;

        try
        {
            var log = new Progress<string>(s => OptionsStatusText.Text = s);
            _plan = await EngineRunner.AnalyzeAsync(_session, _plan.MacOsVersion, log, CancellationToken.None, options: _options);
            RenderCompatibility();
            RenderCustomOptions();
            RenderSysDriverPage();
            OptionsStatusText.Text = LocalizationService.Lf("已应用 {0} 项自定义选择 · SMBIOS {1} · kext {2} 个。", _plan.CustomApplied.Count, _plan.Smbios, _plan.Kexts.Count);
        }
        catch (Exception ex)
        {
            OptionsStatusText.Text = LocalizationService.L("应用失败：") + ex.Message;
        }
        finally
        {
            BtnApplyOptions.IsEnabled = true;
            BtnResetOptions.IsEnabled = true;
            OptionsRing.IsActive = false;
        }
    }

    private async void BtnResetOptions_Click(object sender, RoutedEventArgs e)
    {
        if (_session == null || _plan == null) return;

        _options = new EngineOptions();
        BtnApplyOptions.IsEnabled = false;
        BtnResetOptions.IsEnabled = false;
        OptionsRing.IsActive = true;

        try
        {
            var log = new Progress<string>(s => OptionsStatusText.Text = s);
            _plan = await EngineRunner.AnalyzeAsync(_session, _plan.MacOsVersion, log, CancellationToken.None);
            RenderCompatibility();
            RenderCustomOptions();
            RenderSysDriverPage();
            OptionsStatusText.Text = LocalizationService.L("已恢复 STAY EFI 引擎的推荐选择。");
        }
        catch (Exception ex)
        {
            OptionsStatusText.Text = LocalizationService.L("恢复失败：") + ex.Message;
        }
        finally
        {
            BtnApplyOptions.IsEnabled = true;
            BtnResetOptions.IsEnabled = true;
            OptionsRing.IsActive = false;
        }
    }

}
