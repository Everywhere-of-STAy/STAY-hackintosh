namespace StayHackintosh.Services;

/// <summary>
/// Python 运行时入口。
///
/// 运行时（Python 3.11.9 + wmi/pywin32/certifi）已经完整内嵌在 exe 里，
/// 首次运行由 <see cref="BundledRuntime"/> 释放到本地，用户机器不需要 Python，
/// 也不需要联网下载任何东西。这里保留原有方法名，供界面各处调用。
/// </summary>
public static class PythonInstaller
{
    public const string Version = BundledRuntimeVersion;
    private const string BundledRuntimeVersion = "3.11.9";

    public static string InstallDir => BundledRuntime.PythonDir;
    public static string PythonExe => BundledRuntime.PythonExe;

    /// <summary>确保内置运行时可用，返回 python.exe 路径。</summary>
    public static Task<string?> EnsureAsync(IProgress<string>? log = null, CancellationToken ct = default)
        => EnsureCoreAsync(log, ct);

    /// <summary>界面上的「检查 / 安装运行时」按钮。</summary>
    public static Task<string?> InstallAsync(IProgress<string>? log = null, CancellationToken ct = default)
        => EnsureCoreAsync(log, ct);

    private static async Task<string?> EnsureCoreAsync(IProgress<string>? log, CancellationToken ct)
    {
        try
        {
            var python = await BundledRuntime.EnsureAsync(log, ct);
            EngineRunner.ResetPythonCache();
            return python;
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            log?.Report(LocalizationService.L("[环境] 内置运行时释放失败：") + ex.Message);
            return null;
        }
    }
}
