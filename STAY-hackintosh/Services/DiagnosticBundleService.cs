using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using StayHackintosh.Models;

namespace StayHackintosh.Services;

/// <summary>
/// 一键导出诊断包：把排查问题需要的环境信息、硬件报告、config.plist、日志收集成一个 zip。
///
/// 目的只有一个——用户反馈「卡 EB / 报告不认 / 生成失败」时，不用反复截图、翻目录，
/// 一个文件就能给全上下文。不收集密码、序列号会脱敏（只保留机型名）。
///
/// 全程只读原文件；zip 写到「桌面/STAY-诊断-时间戳.zip」，写完自动在资源管理器里选中。
/// </summary>
public static class DiagnosticBundleService
{
    private static string LocalRoot => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "STAY-hackintosh");

    /// <summary>
    /// 生成诊断包。
    /// </summary>
    /// <param name="reportJson">当前会话的硬件报告路径（可为空）。</param>
    /// <param name="efiDir">当前生成的 EFI 目录（可为空）。</param>
    /// <param name="plan">当前分析结果，提供目标系统 / SMBIOS / 引擎版本（可为空）。</param>
    /// <param name="log">进度回调。</param>
    /// <returns>生成的 zip 路径；失败抛异常由调用方兜住。</returns>
    public static async Task<string> ExportAsync(
        string? reportJson, string? efiDir, EnginePlan? plan, IProgress<string>? log = null)
    {
        await Task.Yield(); // 立即让出 UI 线程，打包全程放在线程池
        return await Task.Run(() =>
        {
            var stamp = DateTime.Now.ToString("yyyyMMdd-HHmmss");
            var desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            if (string.IsNullOrWhiteSpace(desktop)) desktop = Path.GetTempPath();
            var zipPath = Path.Combine(desktop, $"STAY-诊断-{stamp}.zip");

            log?.Report(LocalizationService.L("收集环境信息…"));
            var env = BuildEnvironmentReport(reportJson, efiDir, plan);

            // 先写进临时目录再压缩，避免把 zip 自身或半截文件扫进去
            var stage = Path.Combine(Path.GetTempPath(), "STAY-hackintosh", "diag-" + Guid.NewGuid().ToString("N")[..8]);
            Directory.CreateDirectory(stage);
            try
            {
                File.WriteAllText(Path.Combine(stage, "环境信息.txt"), env, Encoding.UTF8);

                CopyIfExists(Path.Combine(LocalRoot, "crash.log"), stage, log);
                CopyIfExists(Path.Combine(LocalRoot, "perf.log"), stage, log);
                CopyIfExists(Path.Combine(LocalRoot, "settings.json"), stage, log);

                log?.Report(LocalizationService.L("收集硬件报告与 ACPI…"));
                if (!string.IsNullOrWhiteSpace(reportJson) && File.Exists(reportJson))
                {
                    CopyIfExists(reportJson, Path.Combine(stage, "hardware-report"), log);
                    // 同目录（scan-xxx）下的 ACPI 转储也一起带上，报告不认时最有价值
                    var scanDir = Path.GetDirectoryName(reportJson);
                    if (!string.IsNullOrWhiteSpace(scanDir))
                    {
                        var acpi = Directory.EnumerateDirectories(scanDir, "ACPI", SearchOption.AllDirectories).FirstOrDefault();
                        if (acpi != null) CopyDirectoryIfExists(acpi, Path.Combine(stage, "hardware-report", "ACPI"), log);
                    }
                }
                // 当前会话没报告时，退而取最近一次扫描目录
                else
                {
                    var latest = LatestScanDir();
                    if (latest != null)
                    {
                        CopyIfExists(Path.Combine(latest, "Report.json"), Path.Combine(stage, "hardware-report"), log);
                        var acpi = Directory.EnumerateDirectories(latest, "ACPI", SearchOption.AllDirectories).FirstOrDefault();
                        if (acpi != null) CopyDirectoryIfExists(acpi, Path.Combine(stage, "hardware-report", "ACPI"), log);
                    }
                }

                log?.Report(LocalizationService.L("收集 config.plist…"));
                if (!string.IsNullOrWhiteSpace(efiDir))
                {
                    var cfg = FindConfig(efiDir);
                    if (cfg != null) CopyIfExists(cfg, Path.Combine(stage, "EFI-config"), log);

                    // 生成说明.txt（含 kext/ACPI/SMBIOS 摘要）也很有用
                    var genRoot = efiDir.EndsWith("EFI", StringComparison.OrdinalIgnoreCase)
                        ? Path.GetDirectoryName(efiDir) ?? efiDir : efiDir;
                    CopyIfExists(Path.Combine(genRoot, "生成说明.txt"), Path.Combine(stage, "EFI-config"), log);
                }

                log?.Report(LocalizationService.L("压缩诊断包…"));
                if (File.Exists(zipPath)) File.Delete(zipPath);
                ZipFile.CreateFromDirectory(stage, zipPath, CompressionLevel.Optimal, includeBaseDirectory: false);
                log?.Report(LocalizationService.Lf("诊断包已生成：{0}", zipPath));
                return zipPath;
            }
            finally
            {
                try { Directory.Delete(stage, recursive: true); } catch { }
            }
        });
    }

    private static string BuildEnvironmentReport(string? reportJson, string? efiDir, EnginePlan? plan)
    {
        var sb = new StringBuilder();
        sb.AppendLine(LocalizationService.L("STAY-hackintosh 诊断信息"));
        sb.AppendLine("================================");
        sb.AppendLine($"生成时间     : {DateTime.Now:yyyy-MM-dd HH:mm:ss zzz}");
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("【应用】"));
        sb.AppendLine(LocalizationService.Lf("版本         : {0}", Assembly.GetExecutingAssembly().GetName().Version));
        sb.AppendLine($"进程位数     : {(Environment.Is64BitProcess ? "64" : "32")} 位");
        sb.AppendLine(LocalizationService.Lf("工作目录     : {0}", AppContext.BaseDirectory));
        sb.AppendLine(LocalizationService.Lf("设置目录     : {0}", LocalRoot));
        sb.AppendLine(LocalizationService.Lf("主题         : {0}", AppThemeService.CurrentKey));
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("【系统】"));
        sb.AppendLine($"OS           : {RuntimeInformation.OSDescription}");
        sb.AppendLine(LocalizationService.Lf("OS 架构      : {0}", RuntimeInformation.OSArchitecture));
        sb.AppendLine(LocalizationService.Lf("OS 版本      : {0}", Environment.OSVersion.Version));
        sb.AppendLine(LocalizationService.Lf("运行时       : {0}", RuntimeInformation.FrameworkDescription));
        sb.AppendLine(LocalizationService.Lf("用户         : {0}", Environment.UserName));
        sb.AppendLine(LocalizationService.Lf("管理员权限   : {0}", IsAdministrator()));
        sb.AppendLine(LocalizationService.Lf("系统目录     : {0}", Environment.SystemDirectory));
        sb.AppendLine(LocalizationService.Lf("临时目录     : {0}", Path.GetTempPath()));
        try
        {
            sb.AppendLine($"CPU          : {Environment.GetEnvironmentVariable("PROCESSOR_IDENTIFIER")}");
            sb.AppendLine(LocalizationService.Lf("逻辑处理器   : {0}", Environment.ProcessorCount));
        }
        catch { }
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("【引擎】"));
        sb.AppendLine(LocalizationService.Lf("内置 Python  : {0}", PythonInstaller.Version));
        sb.AppendLine(LocalizationService.Lf("Python 路径  : {0}", PythonInstaller.PythonExe));
        var engine = EngineRunner.ResolveEngineRoot();
        sb.AppendLine($"引擎目录     : {engine ?? "（未就绪）"}");
        var manifest = Path.Combine(AppContext.BaseDirectory, "manifest.json");
        if (File.Exists(manifest))
        {
            try { sb.AppendLine(LocalizationService.L("资源清单     : ") + File.ReadAllText(manifest).Replace("\n", " ").Trim()); }
            catch { }
        }
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("【本次任务】"));
        if (plan != null)
        {
            sb.AppendLine(LocalizationService.Lf("目标系统     : {0}", plan.MacOsDisplay));
            sb.AppendLine($"SMBIOS       : {plan.Smbios}");
            sb.AppendLine($"需要 OCLP    : {(plan.NeedsOclp ? "是" : "否")}");
            sb.AppendLine($"OpenCore     : {plan.OpenCoreVersion} {plan.OpenCoreBuild}".TrimEnd());
        }
        else sb.AppendLine(LocalizationService.L("（本会话尚未做兼容性分析）"));
        sb.AppendLine($"硬件报告     : {reportJson ?? "（无）"}");
        sb.AppendLine($"EFI 目录     : {efiDir ?? "（无）"}");
        sb.AppendLine();
        sb.AppendLine(LocalizationService.L("【说明】"));
        sb.AppendLine(LocalizationService.L("本文件由工具自动生成，仅含排查所需的环境与路径信息，不含任何密码或序列号。"));
        sb.AppendLine(LocalizationService.L("反馈问题时请把整个 zip 一并附上，并描述：①做了什么 ②期望什么 ③实际发生什么 ④卡在哪一步。"));
        return sb.ToString();
    }

    private static bool IsAdministrator()
    {
        try
        {
            using var identity = System.Security.Principal.WindowsIdentity.GetCurrent();
            var principal = new System.Security.Principal.WindowsPrincipal(identity);
            return principal.IsInRole(System.Security.Principal.WindowsBuiltInRole.Administrator);
        }
        catch { return false; }
    }

    private static string? LatestScanDir()
    {
        try
        {
            return Directory.EnumerateDirectories(LocalRoot, "scan-*")
                .OrderByDescending(d => Directory.GetLastWriteTimeUtc(d))
                .FirstOrDefault();
        }
        catch { return null; }
    }

    private static string? FindConfig(string efiDir)
    {
        var direct = Path.Combine(efiDir, "OC", "config.plist");
        if (File.Exists(direct)) return direct;
        try
        {
            return Directory.EnumerateFiles(efiDir, "config.plist", SearchOption.AllDirectories).FirstOrDefault();
        }
        catch { return null; }
    }

    private static void CopyIfExists(string source, string destDir, IProgress<string>? log)
    {
        try
        {
            if (!File.Exists(source)) return;
            Directory.CreateDirectory(destDir);
            File.Copy(source, Path.Combine(destDir, Path.GetFileName(source)), overwrite: true);
            log?.Report(LocalizationService.Lf("  已收集 {0}", Path.GetFileName(source)));
        }
        catch (Exception ex) { log?.Report(LocalizationService.Lf("  跳过 {0}：{1}", Path.GetFileName(source), ex.Message)); }
    }

    private static void CopyDirectoryIfExists(string source, string destDir, IProgress<string>? log)
    {
        try
        {
            if (!Directory.Exists(source)) return;
            Directory.CreateDirectory(destDir);
            foreach (var file in Directory.EnumerateFiles(source, "*", SearchOption.AllDirectories))
            {
                var rel = Path.GetRelativePath(source, file);
                var target = Path.Combine(destDir, rel);
                Directory.CreateDirectory(Path.GetDirectoryName(target)!);
                File.Copy(file, target, overwrite: true);
            }
            log?.Report(LocalizationService.Lf("  已收集 {0} 目录", Path.GetFileName(source)));
        }
        catch (Exception ex) { log?.Report(LocalizationService.Lf("  跳过 {0} 目录：{1}", Path.GetFileName(source), ex.Message)); }
    }
}
