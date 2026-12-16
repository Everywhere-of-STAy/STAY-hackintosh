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
    // ── 4. 生成 EFI ─────────────────────────────────────────────────────────
    private async void BtnBrowse_Click(object sender, RoutedEventArgs e)
    {
        var path = await PickFolderAsync();
        if (path != null) OutputPathBox.Text = path;
        else AppendLog(LocalizationService.L("未选择目录，或系统文件选择器不可用。可直接把路径粘贴到输入框。"));
    }

    private async void BtnCheckEngine_Click(object sender, RoutedEventArgs e)
    {
        BtnCheckEngine.IsEnabled = false;
        BtnInstallPython.IsEnabled = false;
        try
        {
            // 自动安装进度直接显示在左下角状态区
            var log = new Progress<string>(s => EngineStatusText.Text = s);
            EngineStatusText.Text = await EngineRunner.ProbeAsync(log);
        }
        catch (Exception ex)
        {
            // async void 事件里漏掉异常会直接崩掉整个 App，必须在这里兜住。
            EngineStatusText.Text = LocalizationService.L("检查失败：") + ex.Message;
        }
        finally
        {
            BtnCheckEngine.IsEnabled = true;
            BtnInstallPython.IsEnabled = true;
        }
    }

    /// <summary>手动触发 Python 检查/安装。正常使用时（检测硬件、生成 EFI）会自动调用，不需要点它。</summary>
    private async void BtnInstallPython_Click(object sender, RoutedEventArgs e)
    {
        BtnInstallPython.IsEnabled = false;
        BtnCheckEngine.IsEnabled = false;
        DetectRing.IsActive = true;
        try
        {
            var log = new Progress<string>(s => DetectStatusText.Text = s);
            var python = await PythonInstaller.EnsureAsync(log, CancellationToken.None);
            EngineStatusText.Text = python == null
                ? "内置运行时释放失败，请重试。"
                : $"内置运行时就绪：{python}";
        }
        finally
        {
            DetectRing.IsActive = false;
            BtnInstallPython.IsEnabled = true;
            BtnCheckEngine.IsEnabled = true;
        }
    }

    private async void BtnBuild_Click(object sender, RoutedEventArgs e)
    {
        if (_session == null || _plan == null)
        {
            AppendLog(LocalizationService.L("请先在第 1 步完成「检测硬件并分析」。"));
            return;
        }

        var outDir = OutputPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(outDir))
        {
            AppendLog(LocalizationService.L("请先指定输出目录。"));
            return;
        }

        _buildCts?.Dispose();
        _buildCts = new CancellationTokenSource();
        BtnBuild.IsEnabled = false;
        BtnCancel.IsEnabled = true;
        BuildRing.IsActive = true;
        BuildLogText.Text = "";

        try
        {
            var log = new Progress<string>(AppendLog);

            AppendLog(LocalizationService.L("使用自研 EFI 引擎生成 EFI"));
            AppendLog(LocalizationService.Lf("  报告   : {0}", _session.ReportJson));
            AppendLog($"  ACPI   : {_session.AcpiDir}");
            AppendLog(LocalizationService.Lf("  版本   : {0}", _plan.MacOsDisplay));
            AppendLog($"  SMBIOS : {_plan.Smbios}");
            CollectCustomOptions();
            if (_options.HasAny)
                AppendLog($"  自定义 : SMBIOS={_options.Smbios ?? "（推荐）"} · kext {_options.Kexts.Count} 项 · ACPI {_options.AcpiPatches.Count} 项");
            AppendLog("");

            var plan = await EngineRunner.BuildAsync(_session, outDir, _plan.MacOsVersion, log, _buildCts.Token, options: _options);

            AppendLog("");
            AppendLog(LocalizationService.L("================ 完成 ================"));
            AppendLog(LocalizationService.Lf("EFI 目录：{0}", plan.EfiDir));
            // 各下游页自动使用这次生成的 EFI：USB 定制 / 主题 / 启动盘。
            _lastEfiBuildDir = outDir;
            UsbEfiBox.Text = outDir;
            StickEfiBox.Text = outDir;
            ThemeEfiBox.Text = outDir;
            SelectStickVersion(plan.MacOsVersion);
            AppendLog(LocalizationService.Lf("目标系统：{0}", plan.MacOsDisplay));
            if (!string.IsNullOrWhiteSpace(plan.OpenCoreVersion))
                AppendLog($"OpenCore：{plan.OpenCoreVersion}" +
                          (string.IsNullOrWhiteSpace(plan.OpenCoreBuild) ? "" : $"（构建 {plan.OpenCoreBuild}）"));
            AppendLog($"SMBIOS  ：{plan.Smbios}");
            AppendLog(LocalizationService.Lf("kext    ：{0} 个", plan.Kexts.Count));
            // 已按成品 EFI 关闭 XhciPortLimit（macOS 11.3+ 失效），必须靠 USBMap
            // 映射端口，否则前置/USB3/蓝牙只认前 15 个端口。引导用户进入下一步。
            AppendLog("");
            AppendLog(LocalizationService.L("下一步：进入「USB 定制」探测本机端口并生成 USBMap.kext，"));
            AppendLog(LocalizationService.L("        否则 macOS 11.3+ 会限制为 15 个 USB 端口。EFI 目录已自动填入。"));
            if (AutoOpenOutput && Directory.Exists(outDir))
            {
                try
                {
                    await Windows.System.Launcher.LaunchFolderPathAsync(outDir);
                }
                catch { /* 无关联程序时忽略 */ }
            }
        }
        catch (OperationCanceledException)
        {
            AppendLog(LocalizationService.L("已取消。"));
        }
        catch (Exception ex)
        {
            AppendLog("");
            AppendLog(LocalizationService.L("生成失败：") + ex.Message);
        }
        finally
        {
            BtnBuild.IsEnabled = true;
            BtnCancel.IsEnabled = false;
            BuildRing.IsActive = false;
            _buildCts?.Dispose();
            _buildCts = null;
        }
    }

    private void BtnCancel_Click(object sender, RoutedEventArgs e) => _buildCts?.Cancel();

    /// <summary>
    /// 对已有 EFI 做卡 EB / EXITBS 修复：SecureBootModel=Disabled、DmgLoading=Signed、
    /// 去掉 -igfxvesa、显示安装项，必要时移除 AMD 的 WhateverGreen。只改 config.plist。
    /// </summary>
    private async void BtnEfiRepair_Click(object sender, RoutedEventArgs e)
    {
        var dir = OutputPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir)) dir = await PickFolderAsync();
        if (string.IsNullOrWhiteSpace(dir))
        {
            AppendLog(LocalizationService.L("请先在上方选择或输入要修复的 EFI 输出目录。"));
            return;
        }

        BtnEfiRepair.IsEnabled = false;
        BuildRing.IsActive = true;
        try
        {
            var macos = _plan?.MacOsVersion ?? "";
            var args = $"repair --efi \"{dir}\"";
            if (!string.IsNullOrWhiteSpace(macos)) args += $" --macos {macos}";
            if (HasAmdGpu()) args += " --amd";

            AppendLog(LocalizationService.Lf("修复已有 EFI（只改 config.plist，自动备份）：{0}", dir));
            var code = await EngineRunner.RunEfiRepairAsync(args, new Progress<string>(AppendLog));
            AppendLog(code == 0
                ? "修复完成。把修复后的 EFI 重新写进 U 盘再启动；原 config 已备份为 config.plist.pre-ebfix。"
                : $"修复失败（退出码 {code}），请查看上方日志。");
        }
        catch (Exception ex)
        {
            AppendLog(LocalizationService.L("修复失败：") + ex.Message);
        }
        finally
        {
            BtnEfiRepair.IsEnabled = true;
            BuildRing.IsActive = false;
        }
    }

    private bool HasAmdGpu()
    {
        try
        {
            if (_session == null || !File.Exists(_session.ReportJson)) return false;
            using var doc = JsonDocument.Parse(File.ReadAllText(_session.ReportJson));
            if (!doc.RootElement.TryGetProperty("GPU", out var gpus) || gpus.ValueKind != JsonValueKind.Object)
                return false;
            foreach (var item in gpus.EnumerateObject())
            {
                if (item.Value.TryGetProperty("Manufacturer", out var maker) &&
                    string.Equals(maker.GetString(), "AMD", StringComparison.OrdinalIgnoreCase))
                    return true;
            }
        }
        catch { /* 读不到报告就按 Intel 处理，不误删 WhateverGreen */ }
        return false;
    }
}
