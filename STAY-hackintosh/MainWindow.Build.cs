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
        // 进度条从零开始：解锁 Phase，避免上一次的终态锁定让本次日志被忽略。
        UnlockProgress(BuildProgressBar);
        BuildProgressBar.Value = 0;
        BuildProgressBar.IsIndeterminate = true;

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
            FinishProgress(BuildProgressBar, BuildProgressText, null);
        }
        catch (Exception ex)
        {
            AppendLog("");
            AppendLog(LocalizationService.L("生成失败：") + ex.Message);
            FinishProgress(BuildProgressBar, BuildProgressText, false);
        }
        finally
        {
            // 只在还没锁定终态时补一个「完成」：成功日志通常会自己锁定；
            // 失败/取消已在 catch 里锁定，不能被这里覆盖。
            // 引擎被 kill 或静默退出时没锁过，这里兜底，进度条就不会冻在中间值。
            if ((BuildProgressBar.Tag as Phase)?.Locked != true)
                FinishProgress(BuildProgressBar, BuildProgressText, true);
            BtnBuild.IsEnabled = true;
            BtnCancel.IsEnabled = false;
            BuildRing.IsActive = false;
            _buildCts?.Dispose();
            _buildCts = null;
        }
    }

    private void BtnCancel_Click(object sender, RoutedEventArgs e) => _buildCts?.Cancel();

}
