using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using StayHackintosh.Services;

namespace StayHackintosh;

/// <summary>
/// 「编辑 EFI」页：直接读写任意 OpenCore config.plist。
/// 借鉴 RapidEFI-Tool 的「加工 EFI」思路，但面向 OpCore-Simplify 生成的原生配置，
/// 用 inspect/save 两个引擎命令完成，UI 按类别动态渲染可编辑项。
/// </summary>
public sealed partial class MainWindow
{
    private JsonElement _efiEditSnapshot;
    private bool _efiEditLoaded;

    private static readonly string[] SecurityChoices = { "Disabled", "Default", "j137", "j140k" };
    private static readonly string[] DmgChoices = { "Signed", "Any", "Disabled" };
    private static readonly string[] VaultChoices = { "Optional", "Secure", "Basic" };

    private void EfiEditLog(string message) =>
        EfiEditLogText.Text = (EfiEditLogText.Text == "等待操作…" ? "" : EfiEditLogText.Text + "\n") + message;

    private async void BtnBrowseEfiEdit_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFolderAsync();
        if (!string.IsNullOrWhiteSpace(path))
        {
            EfiEditPathBox.Text = path;
            EfiEditLog(LocalizationService.L("已选择：") + path);
        }
    }

    private void BtnEfiEditUseGenerated_Click(object sender, RoutedEventArgs e)
    {
        if (string.IsNullOrWhiteSpace(_lastEfiBuildDir))
        {
            EfiEditLog(LocalizationService.L("还没有刚生成的 EFI。请先在第 5 步生成，或手动选择目录。"));
            return;
        }
        EfiEditPathBox.Text = _lastEfiBuildDir;
        EfiEditLog(LocalizationService.L("已填入本次生成的 EFI 目录：") + _lastEfiBuildDir);
    }

    private async void BtnEfiEditLoad_Click(object sender, RoutedEventArgs e)
    {
        var dir = EfiEditPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir))
        {
            EfiEditLog(LocalizationService.L("请先选择或输入 EFI 根目录。"));
            return;
        }

        EfiEditRing.IsActive = true;
        BtnEfiEditLoad.IsEnabled = false;
        EfiEditLogText.Text = "";
        try
        {
            EfiEditLog(LocalizationService.L("读取 config.plist…"));
            var json = await EngineRunner.RunEfiEditorAsync("inspect", dir, log: new Progress<string>(EfiEditLog));
            using var doc = JsonDocument.Parse(json);
            _efiEditSnapshot = doc.RootElement.Clone();
            _efiEditLoaded = true;
            RenderEfiEditPage();
            EfiEditPlaceholder.Visibility = Visibility.Collapsed;
            EfiEditScroller.Visibility = Visibility.Visible;
            BtnEfiEditSave.IsEnabled = true;
            BtnEfiEditReload.IsEnabled = true;
            EfiEditLog($"已加载：{GetString(_efiEditSnapshot, "config")}");
        }
        catch (Exception ex)
        {
            _efiEditLoaded = false;
            EfiEditLog(LocalizationService.L("加载失败：") + ex.Message);
        }
        finally
        {
            EfiEditRing.IsActive = false;
            BtnEfiEditLoad.IsEnabled = true;
        }
    }

    private async Task ReloadEfiEditAsync()
    {
        var dir = EfiEditPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir)) return;
        var json = await EngineRunner.RunEfiEditorAsync("inspect", dir, log: new Progress<string>(EfiEditLog));
        _efiEditSnapshot = JsonDocument.Parse(json).RootElement.Clone();
        _efiEditLoaded = true;
        RenderEfiEditPage();
    }

    private void RenderEfiEditPage()
    {
        EfiEditHost.Children.Clear();
        if (!_efiEditLoaded) return;

        // ① 启动参数：常用项做成勾选，完整字符串可手改。
        var argsCard = EfiEditCard("启动参数 boot-args", out var argsPanel);
        var argsBox = new TextBox
        {
            Text = GetString(_efiEditSnapshot, "boot_args"),
            PlaceholderText = LocalizationService.L("如 -v debug=0x100"),
            Tag = "boot_args"
        };
        argsPanel.Children.Add(argsBox);
        argsPanel.Children.Add(new TextBlock
        {
            Text = LocalizationService.L("勾选常用参数会追加到上方字符串（已存在的不重复添加）；要删除某项请直接在上方文本框里改。"),
            FontSize = 12, TextWrapping = TextWrapping.Wrap,
            Foreground = SecondaryTextBrushEx
        });
        // 标签文字较长，用单列纵向排布，避免两列时左右互相挤压导致文字重叠。
        var grid = new StackPanel { Orientation = Orientation.Vertical, Spacing = 2 };
        if (_efiEditSnapshot.TryGetProperty("boot_arg_options", out var options))
        {
            foreach (var opt in options.EnumerateArray())
            {
                var flag = GetString(opt, "flag");
                if (flag == "csr-active-config") continue; // 这是 NVRAM 二进制，不是 boot-arg
                var cb = new CheckBox
                {
                    Content = $"{flag} — {GetString(opt, "note")}",
                    IsChecked = opt.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True,
                    Tag = $"arg:{flag}",
                    FontSize = 12,
                    HorizontalAlignment = HorizontalAlignment.Left
                };
                grid.Children.Add(cb);
            }
        }
        argsPanel.Children.Add(grid);
        EfiEditHost.Children.Add(argsCard);

        // ② Booter quirks：卡 EXITBS 时最常调的一组。
        var quirksCard = EfiEditCard("Booter quirks（卡 EXITBS 时重点调这里）", out var quirksPanel);
        if (_efiEditSnapshot.TryGetProperty("booter_quirks", out var quirks) && quirks.GetArrayLength() > 0)
        {
            foreach (var q in quirks.EnumerateArray())
            {
                var key = GetString(q, "key");
                quirksPanel.Children.Add(new CheckBox
                {
                    Content = $"{key} — {GetString(q, "note")}",
                    IsChecked = q.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True,
                    Tag = $"quirk:{key}",
                    FontSize = 12
                });
            }
        }
        else
        {
            quirksPanel.Children.Add(new TextBlock { Text = LocalizationService.L("当前 config 没有 Booter>Quirks 段。"), FontSize = 12 });
        }
        EfiEditHost.Children.Add(quirksCard);

        // ③ 安全与恢复镜像。
        var secCard = EfiEditCard("安全启动与恢复镜像", out var secPanel);
        AddChoice(secPanel, "security:SecureBootModel", "SecureBootModel（非 Apple 硬件装机用 Disabled）",
            SecurityChoices, GetNestedValue(_efiEditSnapshot, "security", "SecureBootModel", "value"));
        AddChoice(secPanel, "security:DmgLoading", "DmgLoading（配合 SBM Disabled 用 Signed）",
            DmgChoices, GetNestedValue(_efiEditSnapshot, "security", "DmgLoading", "value"));
        AddChoice(secPanel, "security:Vault", "Vault", VaultChoices, GetNestedValue(_efiEditSnapshot, "security", "Vault", "value"));
        if (_efiEditSnapshot.TryGetProperty("apfs", out var apfs))
        {
            foreach (var key in new[] { "EnableJumpstart", "JumpstartHotPlug", "GlobalConnect" })
            {
                if (!apfs.TryGetProperty(key, out var item)) continue;
                secPanel.Children.Add(new CheckBox
                {
                    Content = $"APFS/{key} — {GetString(item, "note")}",
                    IsChecked = item.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True,
                    Tag = $"apfs:{key}",
                    FontSize = 12
                });
            }
        }
        EfiEditHost.Children.Add(secCard);

        // ④ Kext / ACPI / 驱动开关。
        var kextCard = EfiEditCard("Kext / ACPI / 驱动开关", out var kextPanel);
        AddToggleList(kextPanel, "kext", _efiEditSnapshot, "kexts", "name", "note");
        AddToggleList(kextPanel, "acpi", _efiEditSnapshot, "acpi", "name", null);
        AddToggleList(kextPanel, "driver", _efiEditSnapshot, "drivers", "name", null);
        EfiEditHost.Children.Add(kextCard);

        // ⑤ 可选驱动：常用第三方 kext 的启用开关。
        var optCard = EfiEditCard("可选驱动（勾选自动下载并安装官方 kext）", out var optPanel);
        if (_efiEditSnapshot.TryGetProperty("optional_drivers", out var optDrivers))
        {
            foreach (var item in optDrivers.EnumerateArray())
            {
                var key = GetString(item, "key");
                var installed = item.TryGetProperty("installed", out var ins) && ins.ValueKind == JsonValueKind.True;
                var label = installed
                    ? string.Empty
                    : " [未安装]";
                optPanel.Children.Add(new CheckBox
                {
                    Content = $"{key}{label} — {GetString(item, "note")}",
                    IsChecked = item.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True,
                    Tag = $"optional:{key}",
                    FontSize = 12,
                    HorizontalAlignment = HorizontalAlignment.Left
                });
            }
        }
        optPanel.Children.Add(new TextBlock
        {
            Text = LocalizationService.L("提示：勾选未安装的驱动会自动从官方发布源下载，解压到 EFI/OC/Kexts 并写入 Kernel>Add；Lilu 等依赖会自动补装。NootRX 与 WhateverGreen 二选一，同时勾选保留 NootRX。USBMap 需先用「USB 定制」页生成。"),
            FontSize = 12, TextWrapping = TextWrapping.Wrap,
            Foreground = SecondaryTextBrushEx
        });
        EfiEditHost.Children.Add(optCard);

        // ⑥ SMBIOS 机型。
        var smbiosCard = EfiEditCard("SMBIOS 机型", out var smbiosPanel);
        var modelBox = new TextBox { Text = GetNestedValue(_efiEditSnapshot, "smbios", "Model"), Tag = "smbios:Model", PlaceholderText = LocalizationService.L("如 MacPro7,1") };
        smbiosPanel.Children.Add(new TextBlock { Text = LocalizationService.L("SystemProductName（机型标识）"), FontSize = 12 });
        smbiosPanel.Children.Add(modelBox);
        var boardBox = new TextBox { Text = GetNestedValue(_efiEditSnapshot, "smbios", "BoardID"), Tag = "smbios:BoardID", PlaceholderText = LocalizationService.L("如 MacPro7,1") };
        smbiosPanel.Children.Add(new TextBlock { Text = LocalizationService.L("SystemBoardProduct（主板型号）"), FontSize = 12 });
        smbiosPanel.Children.Add(boardBox);
        smbiosPanel.Children.Add(new TextBlock
        {
            Text = LocalizationService.L("机型会影响驱动匹配和 macOS 版本支持，改机型后建议重新生成序列号或在 OpenCore 里检查 PlatformInfo。"),
            FontSize = 12, TextWrapping = TextWrapping.Wrap,
            Foreground = SecondaryTextBrushEx
        });
        EfiEditHost.Children.Add(smbiosCard);
    }

    private Border EfiEditCard(string title, out StackPanel panel)
    {
        panel = new StackPanel { Spacing = 8 };
        panel.Children.Add(new TextBlock { Text = title, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, FontSize = 15 });
        return new Border
        {
            Background = CardBackgroundBrush,
            BorderBrush = CardStrokeBrush,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(12),
            Padding = new Thickness(14),
            Child = panel
        };
    }

    private void AddChoice(StackPanel panel, string tag, string label, string[] choices, string current)
    {
        panel.Children.Add(new TextBlock { Text = label, FontSize = 12 });
        // OpenCore 支持的 SecureBootModel 不止 Disabled/Default/j137/j140k（还有 j152f、
        // x86LEGACY 等）。旧代码把未知值显示成 choices[0]，一保存就把合法值改成 Disabled。
        var items = choices.ToList();
        if (!string.IsNullOrWhiteSpace(current) && !items.Contains(current))
            items.Insert(0, current);
        var combo = new ComboBox
        {
            Tag = tag,
            ItemsSource = items,
            SelectedItem = items.Contains(current) ? current : items[0]
        };
        panel.Children.Add(combo);
    }

    private void AddToggleList(StackPanel panel, string prefix, JsonElement snapshot,
        string arrayName, string nameKey, string? noteKey)
    {
        if (!snapshot.TryGetProperty(arrayName, out var items) || items.GetArrayLength() == 0) return;
        panel.Children.Add(new TextBlock
        {
            Text = arrayName switch
            {
                "kexts" => "Kext（关掉有问题的驱动，不用删文件）",
                "acpi" => "ACPI 补丁",
                _ => "UEFI 驱动"
            },
            FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, FontSize = 13,
            Margin = new Thickness(0, 6, 0, 0)
        });
        foreach (var item in items.EnumerateArray())
        {
            var name = GetString(item, nameKey);
            var note = noteKey == null ? "" : GetString(item, noteKey);
            panel.Children.Add(new CheckBox
            {
                Content = string.IsNullOrWhiteSpace(note) ? name : $"{name} — {note}",
                IsChecked = item.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True,
                Tag = $"{prefix}:{name}",
                FontSize = 12
            });
        }
    }

    private async void BtnEfiEditSave_Click(object sender, RoutedEventArgs e)
    {
        if (!_efiEditLoaded) { EfiEditLog(LocalizationService.L("请先加载配置。")); return; }
        var dir = EfiEditPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir)) { EfiEditLog(LocalizationService.L("EFI 目录为空。")); return; }

        EfiEditRing.IsActive = true;
        BtnEfiEditSave.IsEnabled = false;
        try
        {
            var patch = CollectEfiEditPatch();
            EfiEditLog(LocalizationService.L("保存改动到 config.plist…"));
            var json = await EngineRunner.RunEfiEditorAsync("save", dir, patch,
                log: new Progress<string>(EfiEditLog));
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            var changes = root.TryGetProperty("changes", out var ch) ? ch : default;
            if (changes.ValueKind == JsonValueKind.Array && changes.GetArrayLength() > 0)
            {
                EfiEditLog(LocalizationService.L("已修改：") + string.Join("；", changes.EnumerateArray().Select(x => x.GetString())));
            }
            else
            {
                EfiEditLog(LocalizationService.L("没有需要保存的改动。"));
            }
            if (root.TryGetProperty("installed_optional_drivers", out var installed) &&
                installed.ValueKind == JsonValueKind.Array && installed.GetArrayLength() > 0)
            {
                EfiEditLog(LocalizationService.L("已自动下载安装：") + string.Join("、", installed.EnumerateArray().Select(x => x.GetString())));
            }
            if (root.TryGetProperty("failed_optional_drivers", out var failed) &&
                failed.ValueKind == JsonValueKind.Array && failed.GetArrayLength() > 0)
            {
                EfiEditLog(LocalizationService.L("以下驱动自动安装失败，未写入 config：") +
                    string.Join("；", failed.EnumerateArray().Select(x => x.GetString())));
            }
            if (root.TryGetProperty("missing_optional_drivers", out var missing) &&
                missing.ValueKind == JsonValueKind.Array && missing.GetArrayLength() > 0)
            {
                EfiEditLog(LocalizationService.L("以下驱动需要手动放入 EFI/OC/Kexts，未写入 config：")
                    + string.Join("、", missing.EnumerateArray().Select(x => x.GetString())));
            }
            EfiEditLog(LocalizationService.L("原配置已备份为 config.plist.pre-edit。把 EFI 重新写进 U 盘后再测试。"));
            // 保存后重新加载；刷新失败不能把已经成功的保存说成失败。
            try { await ReloadEfiEditAsync(); }
            catch (Exception ex) { EfiEditLog(LocalizationService.L("已保存，但刷新界面失败：") + ex.Message); }
        }
        catch (Exception ex)
        {
            EfiEditLog(LocalizationService.L("保存失败：") + ex.Message);
        }
        finally
        {
            EfiEditRing.IsActive = false;
            BtnEfiEditSave.IsEnabled = true;
        }
    }

    private string CollectEfiEditPatch()
    {
        var patch = new Dictionary<string, object?>();

        // 启动参数：文本框为准，勾选新增的追加进去。
        var argsText = "";
        var toggled = new List<string>();
        void Walk(DependencyObject node)
        {
            if (node is TextBox tb && Equals(tb.Tag, "boot_args")) argsText = tb.Text?.Trim() ?? "";
            if (node is CheckBox cb && cb.Tag is string tag && tag.StartsWith("arg:") && cb.IsChecked == true)
                toggled.Add(tag.Substring(4));
            if (node is ComboBox combo && combo.Tag is string comboTag && comboTag.StartsWith("security:") && combo.SelectedItem is string val)
            {
                var parts = comboTag.Split(':', 2);
                // 没改过的值不写回：未知但合法的 OpenCore 值必须原样保留。
                var initial = GetNestedValue(_efiEditSnapshot, "security", parts[1], "value");
                if (val != initial)
                {
                    if (!patch.TryGetValue("security", out var secObj) || secObj is not Dictionary<string, object?> secDict)
                    {
                        secDict = new Dictionary<string, object?>();
                        patch["security"] = secDict;
                    }
                    secDict[parts[1]] = val;
                }
            }
            var count = VisualTreeHelper.GetChildrenCount(node);
            for (int i = 0; i < count; i++) Walk(VisualTreeHelper.GetChild(node, i));
        }
        Walk(EfiEditHost);

        var tokens = argsText.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries).ToList();
        foreach (var flag in toggled)
            if (!tokens.Contains(flag)) tokens.Add(flag);
        patch["boot_args"] = string.Join(" ", tokens);

        var quirks = new Dictionary<string, object?>();
        var apfs = new Dictionary<string, object?>();
        var kexts = new Dictionary<string, object?>();
        var acpi = new Dictionary<string, object?>();
        var drivers = new Dictionary<string, object?>();
        var optional = new Dictionary<string, object?>();
        var smbios = new Dictionary<string, object?>();
        WalkTagged(EfiEditHost, (tag, value) =>
        {
            var parts = tag.Split(':', 2);
            if (parts.Length != 2) return;
            switch (parts[0])
            {
                case "quirk": quirks[parts[1]] = value; break;
                case "apfs": apfs[parts[1]] = value; break;
                case "kext": kexts[parts[1]] = value; break;
                case "acpi": acpi[parts[1]] = value; break;
                case "driver": drivers[parts[1]] = value; break;
                case "optional": optional[parts[1]] = value; break;
                case "smbios": smbios[parts[1]] = value; break;
            }
        });
        if (quirks.Count > 0) patch["booter_quirks"] = quirks;
        if (apfs.Count > 0) patch["apfs"] = apfs;
        if (kexts.Count > 0) patch["kexts"] = kexts;
        if (acpi.Count > 0) patch["acpi"] = acpi;
        if (drivers.Count > 0) patch["drivers"] = drivers;
        if (optional.Count > 0) patch["optional_drivers"] = optional;
        if (smbios.Count > 0) patch["smbios"] = smbios;

        return JsonSerializer.Serialize(patch);
    }

    private void WalkTagged(DependencyObject node, Action<string, object?> visit)
    {
        if (node is CheckBox cb && cb.Tag is string cbTag) visit(cbTag, cb.IsChecked == true);
        if (node is TextBox tb && tb.Tag is string tbTag) visit(tbTag, tb.Text);
        var count = VisualTreeHelper.GetChildrenCount(node);
        for (int i = 0; i < count; i++) WalkTagged(VisualTreeHelper.GetChild(node, i), visit);
    }

    private static string GetString(JsonElement el, string name) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String
            ? v.GetString() ?? "" : "";

    private static string GetNestedValue(JsonElement root, string section, string key, string? field = null)
    {
        if (!root.TryGetProperty(section, out var sec) || sec.ValueKind != JsonValueKind.Object ||
            !sec.TryGetProperty(key, out var item)) return "";
        if (field != null && item.ValueKind == JsonValueKind.Object && item.TryGetProperty(field, out var f))
            return f.ValueKind == JsonValueKind.String ? f.GetString() ?? "" : f.ToString();
        return item.ValueKind == JsonValueKind.String ? item.GetString() ?? "" : "";
    }
}
