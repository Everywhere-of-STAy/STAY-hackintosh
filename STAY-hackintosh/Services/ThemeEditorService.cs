using System.Text.Json;
using StayHackintosh.Models;

namespace StayHackintosh.Services;

/// <summary>
/// 主题库与主题编辑器的数据层。主题统存在 %LOCALAPPDATA%\STAY-hackintosh\Themes，
/// 每个主题是一个带 theme.json 的文件夹；真正的资源生成与打包由 engine/STAY_tools/theme_studio.py 做。
/// </summary>
public static class ThemeEditorService
{
    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNameCaseInsensitive = true,
        WriteIndented = true,
        DefaultIgnoreCondition = System.Text.Json.Serialization.JsonIgnoreCondition.Never
    };

    public static readonly (string Key, string Label)[] Styles =
    {
        ("aurora", "极光"), ("cyber", "赛博霓虹"), ("ocean", "深海"),
        ("forest", "森林"), ("sunset", "落日"), ("minimal", "极简"), ("imported", "从 EFI 导入")
    };

    public static string ThemesRoot => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "STAY-hackintosh", "Themes");

    public static List<ThemeInfo> List()
    {
        Directory.CreateDirectory(ThemesRoot);
        var result = new List<ThemeInfo>();
        foreach (var dir in Directory.EnumerateDirectories(ThemesRoot))
        {
            try
            {
                var info = Load(dir);
                if (info != null) result.Add(info);
            }
            catch { /* 跳过损坏的主题目录 */ }
        }
        return result.OrderBy(t => t.Name, StringComparer.OrdinalIgnoreCase).ToList();
    }

    public static ThemeInfo? Load(string dir)
    {
        var manifest = Path.Combine(dir, "theme.json");
        if (!File.Exists(manifest)) return null;
        var info = JsonSerializer.Deserialize<ThemeInfo>(File.ReadAllText(manifest), JsonOptions);
        if (info == null) return null;
        info.Dir = dir;
        return info;
    }

    public static string ImageDir(ThemeInfo info) =>
        Path.Combine(info.Dir, "Resources", "Image", info.Variant);

    public static string? AssetPath(ThemeInfo info, string kind)
    {
        if (!info.Assets.TryGetValue(kind, out var name) || string.IsNullOrWhiteSpace(name)) return null;
        var path = Path.Combine(ImageDir(info), name);
        return File.Exists(path) ? path : null;
    }

    public static async Task<ThemeInfo> CreateAsync(string name, string variant, string style,
        string color, IProgress<string>? log = null, CancellationToken ct = default)
    {
        Directory.CreateDirectory(ThemesRoot);
        var safe = string.Concat((name).Where(c => !Path.GetInvalidFileNameChars().Contains(c))).Trim();
        if (string.IsNullOrWhiteSpace(safe)) safe = "theme";
        var dir = Path.Combine(ThemesRoot, safe + "-" + DateTime.Now.ToString("yyyyMMdd-HHmmss"));
        var args = $"create \"{dir}\" --name \"{Q(name)}\" --variant \"{Q(variant)}\" " +
                   $"--style {Q(style)} --color \"{Q(color)}\" --force";
        var code = await EngineRunner.RunThemeStudioAsync(args, log, ct);
        if (code != 0) throw new InvalidOperationException("新建主题失败（退出码 " + code + "）。");
        return Load(dir) ?? throw new InvalidOperationException("新建主题后没有找到 theme.json。");
    }

    public static async Task<ThemeInfo> ImportFromEfiAsync(string efiDir,
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        Directory.CreateDirectory(ThemesRoot);
        var dir = Path.Combine(ThemesRoot, "efi-import-" + DateTime.Now.ToString("yyyyMMdd-HHmmss"));
        var code = await EngineRunner.RunThemeStudioAsync(
            $"import-efi \"{Q(efiDir)}\" \"{Q(dir)}\"", log, ct);
        if (code != 0) throw new InvalidOperationException("从 EFI 导入主题失败（退出码 " + code + "）。");
        return Load(dir) ?? throw new InvalidOperationException("导入后没有找到 theme.json。");
    }

    /// <summary>把用户选的背景 PNG / 启动项图标写进主题；PNG 图标自动转成 ICNS。</summary>
    public static async Task SetAssetsAsync(ThemeInfo info, string? background,
        IReadOnlyDictionary<string, string>? icons,
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        var args = $"set-assets \"{Q(info.Dir)}\"";
        if (!string.IsNullOrWhiteSpace(background)) args += $" --background \"{Q(background)}\"";
        if (icons != null)
            foreach (var kv in icons)
                args += $" --icon \"{Q(kv.Key)}={Q(kv.Value)}\"";
        var code = await EngineRunner.RunThemeStudioAsync(args, log, ct);
        if (code != 0) throw new InvalidOperationException("替换主题资源失败（退出码 " + code + "）。");
        var updated = Load(info.Dir);
        if (updated != null)
        {
            info.Assets = updated.Assets;
            info.Icons = updated.Icons;
        }
    }

    public static string? PreviewIconPath(ThemeInfo info, string kind)
    {
        var path = Path.Combine(info.Dir, "Preview", kind + ".png");
        return File.Exists(path) ? path : null;
    }

    private static string Q(string? value) => (value ?? "").Replace("\"", "");
}
