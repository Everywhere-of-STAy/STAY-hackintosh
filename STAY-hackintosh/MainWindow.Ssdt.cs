using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using StayHackintosh.Services;

namespace StayHackintosh;

/// <summary>
/// 「定制 SSDT」页：官方现成 AML + 内置 DSL 模板，本地 iasl 编译，一键注入 EFI。
/// 借鉴 RapidSSDT 的分类展示，但不依赖它的整套 Dart 工程。
/// </summary>
public sealed partial class MainWindow
{
    private void SsdtLog(string message) =>
        AppendProgress(SsdtProgressBar, SsdtProgressText, SsdtLogText, message);

    private async void BtnSsdtLoadList_Click(object sender, RoutedEventArgs e)
    {
        SsdtRing.IsActive = true;
        SsdtLogText.Text = "";
        try
        {
            SsdtLog(LocalizationService.L("加载 SSDT 清单…"));
            var json = await EngineRunner.RunSsdtAsync("list", new Progress<string>(SsdtLog));
            using var doc = JsonDocument.Parse(json);
            SsdtListHost.Children.Clear();
            var items = doc.RootElement.GetProperty("items");
            foreach (var item in items.EnumerateArray())
            {
                var name = item.GetProperty("name").GetString() ?? "";
                var note = item.TryGetProperty("note", out var n) ? n.GetString() ?? "" : "";
                var platform = item.TryGetProperty("platform", out var p) ? p.GetString() ?? "" : "";
                var available = !item.TryGetProperty("available", out var a) || a.GetBoolean();
                var cb = new CheckBox
                {
                    Content = $"{name} — {note}（{platform}）",
                    Tag = name,
                    FontSize = 12,
                    IsEnabled = available
                };
                SsdtListHost.Children.Add(cb);
            }
            SsdtListPlaceholder.Visibility = Visibility.Collapsed;
            BtnSsdtSelectAll.IsEnabled = true;
            BtnSsdtClearSel.IsEnabled = true;
            BtnSsdtApply.IsEnabled = true;
            SsdtLog(LocalizationService.Lf("已加载 {0} 项（.dsl 模板需先编译成 AML 才能注入）。", items.GetArrayLength()));
        }
        catch (Exception ex)
        {
            SsdtLog(LocalizationService.L("加载失败：") + ex.Message);
        }
        finally
        {
            SsdtRing.IsActive = false;
        }
    }

    private void BtnSsdtSelectAll_Click(object sender, RoutedEventArgs e)
    {
        foreach (var child in SsdtListHost.Children)
            if (child is CheckBox cb && cb.IsEnabled) cb.IsChecked = true;
    }

    private void BtnSsdtClearSel_Click(object sender, RoutedEventArgs e)
    {
        foreach (var child in SsdtListHost.Children)
            if (child is CheckBox cb) cb.IsChecked = false;
    }

    private async void BtnBrowseSsdtEfi_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFolderAsync();
        if (!string.IsNullOrWhiteSpace(path)) SsdtEfiBox.Text = path;
    }

    private void BtnSsdtUseGenerated_Click(object sender, RoutedEventArgs e)
    {
        if (string.IsNullOrWhiteSpace(_lastEfiBuildDir))
        {
            SsdtLog(LocalizationService.L("还没有刚生成的 EFI。请先生成，或手动选择目录。"));
            return;
        }
        SsdtEfiBox.Text = _lastEfiBuildDir;
    }

    private async void BtnSsdtApply_Click(object sender, RoutedEventArgs e)
    {
        var efi = SsdtEfiBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(efi)) { SsdtLog(LocalizationService.L("请先选择 EFI 根目录。")); return; }
        var selected = SsdtListHost.Children
            .OfType<CheckBox>()
            .Where(cb => cb.IsChecked == true && cb.Tag is string)
            .Select(cb => (string)cb.Tag)
            .Where(name => name.EndsWith(".aml", StringComparison.OrdinalIgnoreCase))
            .ToList();
        if (selected.Count == 0)
        {
            SsdtLog(LocalizationService.L("请至少勾选一个 .aml（.dsl 模板需先用下方「编译 DSL」生成 AML，再选编译后的文件）。"));
            return;
        }

        SsdtRing.IsActive = true;
        BtnSsdtApply.IsEnabled = false;
        SsdtLogText.Text = "";
        UnlockProgress(SsdtProgressBar);
        bool ok = false;
        try
        {
            SsdtLog(LocalizationService.L("注入 SSDT 到 EFI…"));
            var json = await EngineRunner.RunSsdtAsync(
                $"apply --efi \"{efi}\" --files \"{string.Join(",", selected)}\"",
                new Progress<string>(SsdtLog));
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            var added = root.TryGetProperty("added", out var a) ? a : default;
            var copied = root.TryGetProperty("copied", out var c) ? c : default;
            SsdtLog(LocalizationService.L("已复制：") + (copied.ValueKind == JsonValueKind.Array
                ? string.Join("、", copied.EnumerateArray().Select(x => x.GetString())) : "无"));
            SsdtLog(LocalizationService.L("已加入 config：") + (added.ValueKind == JsonValueKind.Array
                ? string.Join("、", added.EnumerateArray().Select(x => x.GetString())) : "无"));
            var skipped = root.TryGetProperty("skipped", out var s) ? s : default;
            if (skipped.ValueKind == JsonValueKind.Array && skipped.GetArrayLength() > 0)
                SsdtLog(LocalizationService.L("跳过：") + string.Join("、", skipped.EnumerateArray().Select(x => x.GetString())));
            SsdtLog(LocalizationService.L("原 config 已备份为 config.plist.pre-ssdt。把 EFI 重新写进 U 盘后再测试。"));
            ok = true;
        }
        catch (Exception ex)
        {
            SsdtLog(LocalizationService.L("注入失败：") + ex.Message);
        }
        finally
        {
            FinishProgress(SsdtProgressBar, SsdtProgressText, ok);
            SsdtRing.IsActive = false;
            BtnSsdtApply.IsEnabled = true;
        }
    }

    private async void BtnSsdtExtract_Click(object sender, RoutedEventArgs e)
    {
        var dir = SsdtAcpiOutBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir)) { SsdtLog(LocalizationService.L("请先填写 ACPI 输出目录。")); return; }
        SsdtRing.IsActive = true;
        UnlockProgress(SsdtProgressBar);
        bool ok = false;
        try
        {
            SsdtLog(LocalizationService.L("提取本机 ACPI 表（请用原生 UEFI Windows 启动）…"));
            var json = await EngineRunner.RunSsdtAsync($"extract --out \"{dir}\"", new Progress<string>(SsdtLog));
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            var tables = root.TryGetProperty("tables", out var t) ? t : default;
            if (tables.ValueKind == JsonValueKind.Array)
                SsdtLog(LocalizationService.L("提取到表：") + string.Join("、", tables.EnumerateArray().Select(x => x.GetString())));
            if (root.TryGetProperty("note", out var note)) SsdtLog(note.GetString() ?? "");
            ok = true;
        }
        catch (Exception ex)
        {
            SsdtLog(LocalizationService.L("提取失败：") + ex.Message);
        }
        finally
        {
            FinishProgress(SsdtProgressBar, SsdtProgressText, ok);
            SsdtRing.IsActive = false;
        }
    }

    private async void BtnSsdtCompile_Click(object sender, RoutedEventArgs e)
    {
        var dsl = SsdtDslBox.Text?.Trim();
        var aml = SsdtAmlOutBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dsl) || string.IsNullOrWhiteSpace(aml))
        {
            SsdtLog(LocalizationService.L("请填写 DSL 路径和输出 AML 路径。"));
            return;
        }
        SsdtRing.IsActive = true;
        UnlockProgress(SsdtProgressBar);
        bool ok = false;
        try
        {
            SsdtLog(LocalizationService.L("编译 DSL…"));
            var json = await EngineRunner.RunSsdtAsync(
                $"compile --dsl \"{dsl}\" --out \"{aml}\"", new Progress<string>(SsdtLog));
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            if (root.TryGetProperty("out", out var outPath) && outPath.ValueKind == JsonValueKind.String)
            {
                var path = outPath.GetString() ?? "";
                SsdtLog(LocalizationService.L("已生成：") + path);
                // 关键：编译产物原先不在 list_ssdt 的列表里，用户根本勾不到，
                // 自定义 AML 的注入链路一直是断的。这里直接加进勾选列表。
                if (!string.IsNullOrWhiteSpace(path) &&
                    !SsdtListHost.Children.OfType<CheckBox>().Any(
                        cb => cb.Tag is string tag && string.Equals(tag, path, StringComparison.OrdinalIgnoreCase)))
                {
                    SsdtListHost.Children.Add(new CheckBox
                    {
                        Content = LocalizationService.L("编译产物 · ") + System.IO.Path.GetFileName(path),
                        Tag = path,
                        IsChecked = true,
                        FontSize = 12
                    });
                    SsdtLog(LocalizationService.L("已加入下方勾选列表，直接点「注入 SSDT」即可。"));
                }
            }
            if (root.TryGetProperty("log", out var log) && log.ValueKind == JsonValueKind.String)
                SsdtLog(log.GetString() ?? "");
            ok = true;
        }
        catch (Exception ex)
        {
            SsdtLog(LocalizationService.L("编译失败：") + ex.Message);
        }
        finally
        {
            FinishProgress(SsdtProgressBar, SsdtProgressText, ok);
            SsdtRing.IsActive = false;
        }
    }
}
