using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using StayHackintosh.Services;

namespace StayHackintosh;

/// <summary>
/// 「编辑 EFI」页：选目录、加载配置，并驱动 OC 编辑器与在线驱动面板。
/// 旧版固定几项的快捷编辑器已移除，改由 OcCategories 的分类表单元数据 + 在线驱动分类承载。
/// </summary>
public sealed partial class MainWindow
{
    private JsonElement _efiEditSnapshot;
    private bool _efiEditLoaded;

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

        BtnEfiEditLoad.IsEnabled = false;
        OcTreeRing.IsActive = true;
        EfiEditLogText.Text = "";
        try
        {
            // inspect 用于在线驱动面板（可选驱动列表 / 安装状态）。
            EfiEditLog(LocalizationService.L("读取 config.plist…"));
            var inspectJson = await EngineRunner.RunEfiEditorAsync("inspect", dir, log: new Progress<string>(EfiEditLog));
            _efiEditSnapshot = JsonDocument.Parse(inspectJson).RootElement.Clone();
            _efiEditLoaded = true;
            EfiEditLog(LocalizationService.L("已加载：") + GetString(_efiEditSnapshot, "config"));

            // 完整树：生成 OCAT 式分类编辑导航 + 在线驱动面板。
            await LoadOcTreeAsync(dir);
            RenderKextPanel(_efiEditSnapshot);
            BtnKextApply.IsEnabled = _efiEditSnapshot.TryGetProperty("optional_drivers", out var od) && od.GetArrayLength() > 0;
        }
        catch (Exception ex)
        {
            _efiEditLoaded = false;
            EfiEditLog(LocalizationService.L("加载失败：") + ex.Message);
        }
        finally
        {
            OcTreeRing.IsActive = false;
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
        RenderKextPanel(_efiEditSnapshot);
    }

    private static string GetString(JsonElement el, string name) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String
            ? v.GetString() ?? "" : "";
}
