using System.Text;
using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using StayHackintosh.Services;

namespace StayHackintosh;

/// <summary>
/// 独立的「USB 定制」页面：全部在本机工具内完成。
/// 探测（内嵌 usbdump.exe）→ 勾选端口/选类型 → 生成标准 USBMap.kext → 注入 EFI。
/// 不依赖任何外部工具，与 EFI 生成引擎解耦。
/// </summary>
public sealed partial class MainWindow
{
    // 探测到的端口方案（渲染后由用户勾选/改类型，生成时回写引擎）
    private JsonElement _usbPlan;
    private bool _usbProbed;

    private sealed class UsbProbeResult
    {
        public bool Ok { get; set; }
        public string Error { get; set; } = "";
        public string Hint { get; set; } = "";
        public JsonElement Controllers { get; set; }
    }

    // 进入页面时无需预加载：端口由用户点「探测」按需获取（探测会读取本机硬件状态）。
    private void RenderUsbMapPage() { }

    // ── ① 探测 ────────────────────────────────────────────────────────────

    private async void BtnUsbProbe_Click(object sender, RoutedEventArgs e)
    {
        BtnUsbProbe.IsEnabled = false;
        BtnUsbProbeAgain.IsEnabled = false;
        BtnUsbGenerate.IsEnabled = false;
        UnlockProgress(UsbProgressBar);
        UsbProgressBar.Visibility = Visibility.Visible;
        UsbLog(LocalizationService.L("探测本机 USB 端口（内置引擎）…"));
        var jsonOut = Path.Combine(Path.GetTempPath(), "STAY-hackintosh",
            $"usb-probe-{Guid.NewGuid():N}.json");
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(jsonOut)!);
            var progress = new Progress<string>(s => UsbLog("  " + s));
            var code = await EngineRunner.RunUsbMapAsync($"probe --json \"{jsonOut}\"", progress);

            if (code != 0 || !File.Exists(jsonOut))
            {
                var err = ReadUsbError(jsonOut);
                UsbLog(LocalizationService.L("✗ 探测失败：") + err);
                UsbProbeSummary.Text = LocalizationService.L("探测失败：") + err;
                return;
            }

            var doc = JsonDocument.Parse(File.ReadAllText(jsonOut));
            var root = doc.RootElement.Clone();
            if (!root.GetProperty("ok").GetBoolean())
            {
                var err = root.TryGetProperty("error", out var ev) ? ev.GetString() ?? "未知错误" : "未知错误";
                UsbLog(LocalizationService.L("✗ 探测失败：") + err);
                UsbProbeSummary.Text = LocalizationService.L("探测失败：") + err;
                return;
            }

            _usbPlan = root;
            _usbProbed = true;
            RenderUsbControllers(root);
            BtnUsbProbeAgain.IsEnabled = true;
            BtnUsbGenerate.IsEnabled = true;
            UsbLog(LocalizationService.L("✓ 探测完成，已列出端口。逐个插拔设备后点「重新探测」补全类型。"));
        }
        catch (Exception ex)
        {
            UsbLog(LocalizationService.L("探测异常：") + ex.Message);
            UsbProbeSummary.Text = LocalizationService.L("探测异常：") + ex.Message;
        }
        finally
        {
            BtnUsbProbe.IsEnabled = true;
            UsbProgressBar.Visibility = Visibility.Collapsed;
            try { File.Delete(jsonOut); } catch { }
        }
    }

    private void RenderUsbControllers(JsonElement root)
    {
        UsbControllerHost.Children.Clear();
        int totalPorts = 0, connected = 0, controllers = 0;
        if (root.TryGetProperty("controllers", out var list))
        {
            foreach (var c in list.EnumerateArray())
            {
                controllers++;
                var name = GetStr(c, "name");
                var desc = GetStr(c, "description");
                var cc = GetStr(c, "class");
                var bdf = GetStr(c, "bdf");
                var body = new StackPanel { Spacing = 8 };

                body.Children.Add(new TextBlock
                {
                    Text = $"{name}  ·  {desc}  ·  {cc}",
                    FontSize = 13,
                    FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
                    TextWrapping = TextWrapping.Wrap
                });
                body.Children.Add(new TextBlock
                {
                    Text = " pci " + bdf,
                    FontSize = 11,
                    Foreground = SecondaryTextBrushEx
                });

                if (c.TryGetProperty("ports", out var ports))
                {
                    foreach (var p in ports.EnumerateArray())
                    {
                        totalPorts++;
                        var conn = GetBool(p, "connected");
                        if (conn) connected++;
                        body.Children.Add(BuildUsbPortRow(p, conn));
                    }
                }

                UsbControllerHost.Children.Add(new Border
                {
                    Background = CardBackgroundBrush,
                    BorderBrush = CardStrokeBrush,
                    BorderThickness = new Thickness(1),
                    CornerRadius = new CornerRadius(10),
                    Padding = new Thickness(12),
                    Child = body
                });
            }
        }
        UsbProbeSummary.Text = LocalizationService.Lf("共 {0} 个控制器 · {1} 个端口 · {2} 个已连接设备", controllers, totalPorts, connected)
            + (root.TryGetProperty("hint", out var h) ? "\n" + GetStr(root, "hint") : "");
    }

    /// <summary>单个端口行：勾选框 + 端口信息 + 类型下拉。Tag 携带 JsonElement 供生成时回写。</summary>
    private Border BuildUsbPortRow(JsonElement p, bool connected)
    {
        var index = GetInt(p, "index");
        var dev = GetStr(p, "device");
        var cls = GetStr(p, "class_name");
        var typeC = GetBool(p, "type_c");
        var guessed = GetInt(p, "guessed");
        var selected = GetBool(p, "selected");

        var grid = new Grid { ColumnSpacing = 8 };
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(190) });

        var check = new CheckBox { IsChecked = selected, VerticalAlignment = VerticalAlignment.Center, MinWidth = 0 };
        Grid.SetColumn(check, 0);

        var infoText = LocalizationService.Lf("端口 {0}   ·   {1}", index, cls)
            + (connected && !string.IsNullOrEmpty(dev) ? $"   ·   {dev}" : "")
            + (typeC ? "   ·   Type-C" : "")
            + (GetBool(p, "user_connectable") ? "" : "   ·   内部");
        var info = new TextBlock
        {
            Text = infoText,
            FontSize = 12,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center
        };
        Grid.SetColumn(info, 1);

        var combo = new ComboBox
        {
            Width = 185,
            SelectedIndex = TypeCodeToIndex(guessed),
            Tag = index,
            HorizontalAlignment = HorizontalAlignment.Right
        };
        foreach (var label in UsbTypeLabels)
            combo.Items.Add(label);
        Grid.SetColumn(combo, 2);

        grid.Children.Add(check);
        grid.Children.Add(info);
        grid.Children.Add(combo);

        // 用 Grid 的 Tag 带上原端口对象（端口索引 -> 回写方案用）
        grid.Tag = new UsbPortRowTag(index, check, combo);

        return new Border
        {
            Background = SubtleBackgroundBrush,
            CornerRadius = new CornerRadius(6),
            Padding = new Thickness(8, 4, 8, 4),
            Margin = new Thickness(0, 0, 0, 2),
            Child = grid
        };
    }

    private sealed record UsbPortRowTag(int Index, CheckBox Check, ComboBox Combo);

    private static readonly string[] UsbTypeLabels =
    {
        "自动 / 未指定",
        "USB 2.0 Type-A",
        "USB 3.0 Type-A",
        "Type-C（仅 USB2）",
        "Type-C（带切换）",
        "Type-C（无切换）",
        "内部端口（蓝牙/摄像头）"
    };

    private static readonly int[] UsbTypeCodes = { 0, 0, 3, 8, 9, 10, 255 };

    private static int TypeCodeToIndex(int code) => code switch
    {
        3 => 2, 8 => 3, 9 => 4, 10 => 5, 255 => 6, _ => 1
    };

    // ── ①' 一键自动 ───────────────────────────────────────────────────────

    /// <summary>一键自动：探测→推断类型→生成→注入，全程引擎内完成，不再回传方案 JSON。</summary>
    private async void BtnUsbAuto_Click(object sender, RoutedEventArgs e)
    {
        var efi = UsbEfiBox.Text?.Trim() ?? "";
        if (string.IsNullOrWhiteSpace(efi) || !Directory.Exists(efi))
        {
            UsbLog(LocalizationService.L("请先选择有效的 EFI 目录（内含 EFI/OC/config.plist）。"));
            return;
        }
        var model = string.IsNullOrWhiteSpace(UsbModelBox.Text) ? "MacPro7,1" : UsbModelBox.Text.Trim();

        BtnUsbAuto.IsEnabled = false;
        UnlockProgress(UsbProgressBar);
        UsbProgressBar.Visibility = Visibility.Visible;
        UsbLog(LocalizationService.L("⚡ 一键自动定制：探测 → 推断类型 → 生成 → 注入…"));
        var jsonOut = Path.Combine(Path.GetTempPath(), "STAY-hackintosh",
            $"usb-auto-{Guid.NewGuid():N}.json");
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(jsonOut)!);
            var progress = new Progress<string>(s => UsbLog("  " + s));
            var code = await EngineRunner.RunUsbMapAsync(
                $"auto --efi \"{efi}\" --model \"{model}\" --json \"{jsonOut}\"", progress);
            if (code != 0)
            {
                UsbLog(LocalizationService.L("✗ 自动定制失败：") + ReadUsbError(jsonOut));
                return;
            }
            using var doc = JsonDocument.Parse(File.ReadAllText(jsonOut));
            var root = doc.RootElement;
            if (root.TryGetProperty("ok", out var ok) && ok.GetBoolean())
            {
                var ctrl = root.TryGetProperty("controllers", out var c) ? c.GetInt32() : 0;
                var ports = root.TryGetProperty("ports", out var p) ? p.GetInt32() : 0;
                UsbLog(LocalizationService.Lf("✓ 完成：{0} 个控制器 / {1} 个端口已自动映射并注入。", ctrl, ports));
                if (root.TryGetProperty("kexts_removed", out var rm) && rm.GetArrayLength() > 0)
                    UsbLog(LocalizationService.L("  已移除冲突 kext：") + string.Join("、", rm.EnumerateArray().Select(x => x.GetString())));
                if (root.TryGetProperty("backup", out var bak))
                    UsbLog(LocalizationService.L("  原配置已备份：") + Path.GetFileName(bak.GetString()));
                UsbLog(LocalizationService.L("下一步：把 EFI 拷到 U 盘，进系统逐个验证 USB 口。如需微调，可用下方手动模式。"));
            }
            else
            {
                UsbLog(LocalizationService.L("✗ 自动定制失败：") +
                    (root.TryGetProperty("error", out var ev) ? ev.GetString() : "未知错误"));
            }
        }
        catch (Exception ex)
        {
            UsbLog(LocalizationService.L("自动定制异常：") + ex.Message);
        }
        finally
        {
            BtnUsbAuto.IsEnabled = true;
            UsbProgressBar.Visibility = Visibility.Collapsed;
            try { File.Delete(jsonOut); } catch { }
        }
    }

    // ── ② 生成 + 注入 ─────────────────────────────────────────────────────

    private async void BtnUsbGenerate_Click(object sender, RoutedEventArgs e)
    {
        if (!_usbProbed)
        {
            UsbLog(LocalizationService.L("请先探测端口。"));
            return;
        }
        var efi = UsbEfiBox.Text?.Trim() ?? "";
        if (string.IsNullOrWhiteSpace(efi) || !Directory.Exists(efi))
        {
            UsbLog(LocalizationService.L("请先选择有效的 EFI 目录（内含 EFI/OC/config.plist）。"));
            return;
        }
        var model = string.IsNullOrWhiteSpace(UsbModelBox.Text) ? "MacPro7,1" : UsbModelBox.Text.Trim();

        // 收集勾选与类型，组装方案 JSON，回写引擎
        var plan = BuildUsbPlan(model, out var selectedCount, out var perController);
        if (selectedCount == 0)
        {
            UsbLog(LocalizationService.L("没有勾选任何端口，请先勾选要保留的 USB 口。"));
            return;
        }
        foreach (var kv in perController)
            if (kv.Value > 15)
                UsbLog(LocalizationService.Lf("⚠ 控制器 {0} 勾选了 {1} 个端口，超过 macOS 每控制器 15 个的限制，请精简。", kv.Key, kv.Value));

        BtnUsbGenerate.IsEnabled = false;
        UnlockProgress(UsbProgressBar);
        UsbProgressBar.Visibility = Visibility.Visible;
        UsbLog(LocalizationService.Lf("开始生成 USBMap.kext（{0} 个端口）并注入 EFI…", selectedCount));
        string? temp = null;
        try
        {
            temp = Path.Combine(Path.GetTempPath(), "STAY-hackintosh", "usbmap-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(temp);
            var planPath = Path.Combine(temp, "plan.json");
            // Encoding.UTF8 会写 BOM，部分 Python/JSON 解析器不接受；统一输出无 BOM UTF-8
            File.WriteAllText(planPath, plan, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));

            var genJson = Path.Combine(temp, "gen.json");
            var progress = new Progress<string>(s => UsbLog("  " + s));
            var genCode = await EngineRunner.RunUsbMapAsync(
                $"generate --plan \"{planPath}\" --out \"{temp}\" --json \"{genJson}\"", progress);
            if (genCode != 0 || !File.Exists(genJson))
            {
                UsbLog(LocalizationService.L("✗ 生成 kext 失败：") + ReadUsbError(genJson));
                return;
            }
            using (var genDoc = JsonDocument.Parse(File.ReadAllText(genJson)))
            {
                if (!genDoc.RootElement.GetProperty("ok").GetBoolean())
                {
                    UsbLog(LocalizationService.L("✗ 生成失败：") + GetStr(genDoc.RootElement, "error"));
                    return;
                }
            }

            // 注入 EFI
            var kext = Path.Combine(temp, "USBMap.kext");
            var applyJson = Path.Combine(temp, "apply.json");
            var applyCode = await EngineRunner.RunUsbMapAsync(
                $"apply --efi \"{efi}\" --kext \"{kext}\" --json \"{applyJson}\"", progress);
            PrintUsbResult(applyJson, applyCode == 0);
        }
        catch (Exception ex)
        {
            UsbLog(LocalizationService.L("生成/注入异常：") + ex.Message);
        }
        finally
        {
            // 每次生成都会留下完整 USBMap.kext 副本，必须从临时目录清掉。
            if (!string.IsNullOrWhiteSpace(temp))
            {
                try { Directory.Delete(temp, recursive: true); } catch { /* 文件被占用时留给系统清理 */ }
            }
            BtnUsbGenerate.IsEnabled = true;
            UsbProgressBar.Visibility = Visibility.Collapsed;
        }
    }

    /// <summary>从渲染的 UI 收集勾选与类型，生成方案 JSON。</summary>
    private string BuildUsbPlan(string model, out int selectedCount, out Dictionary<string, int> perController)
    {
        selectedCount = 0;
        perController = new Dictionary<string, int>();
        using var ms = new MemoryStream();
        using var w = new Utf8JsonWriter(ms, new JsonWriterOptions { Indented = true });
        w.WriteStartObject();
        w.WriteString("model", model);
        w.WritePropertyName("controllers");
        w.WriteStartArray();

        int ci = 0;
        foreach (var controllerBorder in UsbControllerHost.Children)
        {
            if (controllerBorder is not Border border || border.Child is not StackPanel body) continue;
            // 控制器名从首个 TextBlock 的 "name  ·  desc  ·  class" 中取
            var header = body.Children.OfType<TextBlock>().FirstOrDefault();
            var cName = header?.Text?.Split('·')[0]?.Trim() ?? ("controller" + ci);
            // 从原始探测结果按序取控制器（顺序与渲染一致）
            JsonElement orig = default;
            if (_usbPlan.TryGetProperty("controllers", out var clist))
            {
                int idx = 0;
                foreach (var c in clist.EnumerateArray())
                {
                    if (idx == ci) { orig = c; break; }
                    idx++;
                }
            }
            ci++;

            w.WriteStartObject();
            w.WriteString("name", cName);
            if (orig.ValueKind != JsonValueKind.Undefined)
            {
                w.WritePropertyName("bdf");
                w.WriteStartArray();
                if (orig.TryGetProperty("bdf", out var bdf))
                    foreach (var b in bdf.EnumerateArray()) w.WriteNumberValue(b.GetInt32());
                w.WriteEndArray();
                w.WriteString("class", GetStr(orig, "class"));
            }

            w.WritePropertyName("ports");
            w.WriteStartArray();
            int ct = 0;
            foreach (var row in body.Children)
            {
                if (row is not Border rowBorder || rowBorder.Child is not Grid grid) continue;
                if (grid.Tag is not UsbPortRowTag tag) continue;
                var on = tag.Check.IsChecked == true;
                var typeIdx = tag.Combo.SelectedIndex;
                var typeCode = typeIdx >= 0 && typeIdx < UsbTypeCodes.Length ? UsbTypeCodes[typeIdx] : 0;

                w.WriteStartObject();
                w.WriteNumber("index", tag.Index);
                w.WriteBoolean("selected", on);
                w.WriteNumber("type", typeCode);
                // 端口速度类别：优先取探测原值
                var pcls = 9999;
                if (orig.ValueKind != JsonValueKind.Undefined && orig.TryGetProperty("ports", out var plist))
                {
                    foreach (var pp in plist.EnumerateArray())
                        if (pp.ValueKind == JsonValueKind.Object && pp.TryGetProperty("index", out var ix) && ix.GetInt32() == tag.Index)
                        { pcls = GetInt(pp, "class"); break; }
                }
                w.WriteNumber("class", pcls);
                w.WriteEndObject();

                if (on) { selectedCount++; ct++; }
            }
            w.WriteEndArray();
            w.WriteEndObject();
            perController[cName] = ct;
        }
        w.WriteEndArray();
        w.WriteEndObject();
        w.Flush();
        return Encoding.UTF8.GetString(ms.ToArray());
    }

    // ── 其它 ──────────────────────────────────────────────────────────────

    private async void BtnUsbInspect_Click(object sender, RoutedEventArgs e)
    {
        var efi = UsbEfiBox.Text?.Trim() ?? "";
        if (string.IsNullOrWhiteSpace(efi) || !Directory.Exists(efi))
        {
            UsbLog(LocalizationService.L("请先选择有效的 EFI 目录。"));
            return;
        }
        BtnUsbInspect.IsEnabled = false;
        UnlockProgress(UsbProgressBar);
        UsbLog(LocalizationService.L("检查 EFI 的 USB 映射状态…"));
        try
        {
            var jsonOut = Path.Combine(Path.GetTempPath(), "STAY-hackintosh",
                $"usbmap-inspect-{Guid.NewGuid():N}.json");
            Directory.CreateDirectory(Path.GetDirectoryName(jsonOut)!);
            var progress = new Progress<string>(s => UsbLog(s));
            var code = await EngineRunner.RunUsbMapAsync($"inspect --efi \"{efi}\" --json \"{jsonOut}\"", progress);
            PrintUsbResult(jsonOut, code == 0);
        }
        catch (Exception ex)
        {
            UsbLog(LocalizationService.L("检查失败：") + ex.Message);
        }
        finally
        {
            BtnUsbInspect.IsEnabled = true;
        }
    }

    private void BtnUsbUseGenerated_Click(object sender, RoutedEventArgs e)
    {
        if (!string.IsNullOrWhiteSpace(_lastEfiBuildDir) && Directory.Exists(_lastEfiBuildDir))
        {
            UsbEfiBox.Text = _lastEfiBuildDir;
            UsbLog(LocalizationService.L("已填入刚生成的 EFI 目录：") + _lastEfiBuildDir);
        }
        else
        {
            UsbLog(LocalizationService.L("尚未找到已生成的 EFI。请先到「生成 EFI」生成，或点「浏览…」选择目录。"));
        }
    }

    private async void BtnBrowseUsbEfi_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFolderAsync();
        if (path != null) UsbEfiBox.Text = path;
        else UsbLog(LocalizationService.L("未选择目录。可直接把 EFI 目录路径粘贴到输入框。"));
    }

    private void PrintUsbResult(string jsonOut, bool exitOk)
    {
        try
        {
            if (!File.Exists(jsonOut))
            {
                UsbLog(exitOk ? LocalizationService.L("操作完成，但没有结果文件。") : LocalizationService.L("操作失败，请看上方日志。"));
                return;
            }
            using var doc = JsonDocument.Parse(File.ReadAllText(jsonOut));
            var root = doc.RootElement;
            if (root.TryGetProperty("ok", out var ok) && ok.GetBoolean())
            {
                if (root.TryGetProperty("kexts_copied", out var copied))
                    UsbLog(LocalizationService.L("✓ 成功。已写入：") + string.Join("、", copied.EnumerateArray().Select(x => x.GetString())));
                else
                    UsbLog(LocalizationService.L("✓ 成功。"));
                if (root.TryGetProperty("kexts_removed", out var removed) && removed.GetArrayLength() > 0)
                    UsbLog(LocalizationService.L("  已移除冲突 kext：") + string.Join("、", removed.EnumerateArray().Select(x => x.GetString())));
                if (root.TryGetProperty("kexts_added", out var added) && added.GetArrayLength() > 0)
                    UsbLog("  Kernel > Add：" + string.Join("、", added.EnumerateArray().Select(x => x.GetString())));
                if (root.TryGetProperty("maps_loaded", out var maps) && maps.GetArrayLength() > 0)
                    UsbLog(LocalizationService.L("  当前映射：") + string.Join("、", maps.EnumerateArray().Select(x => x.GetString())));
                if (root.TryGetProperty("backup", out var bak))
                    UsbLog(LocalizationService.L("  原配置已备份：") + Path.GetFileName(bak.GetString()));
                UsbLog(LocalizationService.L("下一步：把 EFI 拷到 U 盘，进系统逐个验证 USB 口的速度与功能。"));
            }
            else
            {
                var err = root.TryGetProperty("error", out var ev) ? ev.GetString() : "未知错误";
                UsbLog(LocalizationService.L("✗ 失败：") + err);
            }
        }
        catch (Exception ex)
        {
            UsbLog(LocalizationService.L("读取结果失败：") + ex.Message);
        }
        finally
        {
            try { File.Delete(jsonOut); } catch { }
        }
    }

    private static string ReadUsbError(string jsonPath)
    {
        try
        {
            if (File.Exists(jsonPath))
                using (var d = JsonDocument.Parse(File.ReadAllText(jsonPath)))
                    if (d.RootElement.TryGetProperty("error", out var e)) return e.GetString() ?? "未知错误";
        }
        catch { }
        return "引擎无输出，请检查磁盘空间后重试。";
    }

    private void UsbLog(string line)
    {
        AppendProgress(UsbProgressBar, UsbProgressText, UsbLogText, line);
    }

    // ── JsonElement 便捷读取 ──────────────────────────────────────────────
    private static string GetStr(JsonElement e, string name) =>
        e.ValueKind == JsonValueKind.Object && e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String
            ? v.GetString() ?? "" : "";

    private static int GetInt(JsonElement e, string name) =>
        e.ValueKind == JsonValueKind.Object && e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number
            ? v.GetInt32() : 0;

    private static bool GetBool(JsonElement e, string name) =>
        e.ValueKind == JsonValueKind.Object && e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.True;
}
