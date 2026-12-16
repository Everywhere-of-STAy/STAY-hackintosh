using System.Text.Json;
using System.Text.RegularExpressions;
using StayHackintosh.Models;

namespace StayHackintosh.Services;

/// <summary>
/// chris1111/My-Simple-OC-Themes 主题仓库接入：目录读取/刷新、加速下载预览与主题包、
/// 把仓库主题导入成本地可编辑主题。下载统一走 HttpDownloader 的加速节点。
/// </summary>
public static class ThemeRepositoryService
{
    private const string IndexUrl =
        "https://raw.githubusercontent.com/chris1111/My-Simple-OC-Themes/master/index.html";
    private const string DownloadBase =
        "https://github.com/chris1111/My-Simple-OC-Themes/releases/download/Archive_New-Themes/";
    private const string ImageBase =
        "https://raw.githubusercontent.com/chris1111/My-Simple-OC-Themes/master/View%20Boot%200.7/";

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNameCaseInsensitive = true,
        WriteIndented = true
    };

    public static string CatalogPath
    {
        get
        {
            var engine = EngineRunner.ResolveEngineRoot();
            return engine == null
                ? Path.Combine(AppContext.BaseDirectory, "engine", "STAY_tools", "theme_catalog.json")
                : Path.Combine(engine, "STAY_tools", "theme_catalog.json");
        }
    }

    public static string DownloadDir => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "STAY-hackintosh", "ThemeDownloads");

    public static ThemeRepoCatalog Load()
    {
        try
        {
            var path = CatalogPath;
            if (!File.Exists(path)) return new ThemeRepoCatalog();
            var catalog = JsonSerializer.Deserialize<ThemeRepoCatalog>(File.ReadAllText(path), JsonOptions)
                          ?? new ThemeRepoCatalog();
            catalog.Themes = catalog.Themes.Where(t => !string.IsNullOrWhiteSpace(t.Url)).ToList();
            return catalog;
        }
        catch { return new ThemeRepoCatalog(); }
    }

    /// <summary>从仓库最新 index.html 重建目录；解析失败时保留旧目录。</summary>
    public static async Task<ThemeRepoCatalog> RefreshAsync(
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        log?.Report(LocalizationService.L("读取主题仓库目录…"));
        using var dl = new HttpDownloader();
        var html = await dl.GetStringAsync(IndexUrl, ct).ConfigureAwait(false);
        var themes = Parse(html);
        if (themes.Count == 0) throw new InvalidOperationException("仓库目录为空或格式变化。");
        var catalog = new ThemeRepoCatalog
        {
            Source = "https://chris1111.github.io/My-Simple-OC-Themes/",
            Repo = "https://github.com/chris1111/My-Simple-OC-Themes",
            Updated = DateTime.Now.ToString("yyyy-MM-dd"),
            Count = themes.Count,
            Themes = themes
        };
        var path = CatalogPath;
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        await File.WriteAllTextAsync(path, JsonSerializer.Serialize(catalog, JsonOptions), ct).ConfigureAwait(false);
        log?.Report(LocalizationService.Lf("目录已更新：{0} 个主题。", themes.Count));
        return catalog;
    }

    /// <summary>下载主题包，返回本地 zip 路径。已下载过的直接复用。</summary>
    public static async Task<string> DownloadAsync(ThemeRepoItem item,
        IProgress<DownloadProgress>? progress = null, IProgress<string>? log = null,
        CancellationToken ct = default)
    {
        Directory.CreateDirectory(DownloadDir);
        var path = Path.Combine(DownloadDir, SafeFileName(Path.GetFileName(new Uri(item.Url).LocalPath)));
        // 只按文件大小判断会把加速节点返回的 HTML 错误页当成有效 zip 缓存，
        // 之后每次导入都失败且用户清不掉。必须验 zip 魔数。
        if (File.Exists(path) && new FileInfo(path).Length > 10240)
        {
            try
            {
                using var fs = File.OpenRead(path);
                if (fs.ReadByte() == 'P' && fs.ReadByte() == 'K') return path;
            }
            catch { /* 读不出来就删掉重下 */ }
            try { File.Delete(path); } catch { }
        }

        log?.Report(LocalizationService.L("下载主题：") + item.Name);
        using var dl = new HttpDownloader();
        await dl.DownloadAsync(item.Url, path, progress, log, ct).ConfigureAwait(false);
        return path;
    }

    /// <summary>把仓库 zip 转成可编辑的本地主题。</summary>
    public static async Task<ThemeInfo> ImportAsync(string zipPath, string name,
        IProgress<string>? log = null, CancellationToken ct = default)
    {
        var root = ThemeEditorService.ThemesRoot;
        Directory.CreateDirectory(root);
        var dir = Path.Combine(root, "repo-" + SafeFileName(name) + "-" +
                                     DateTime.Now.ToString("yyyyMMdd-HHmmss"));
        var args = $"import-theme \"{Q(zipPath)}\" \"{Q(dir)}\" --name \"{Q(name)}\"";
        var code = await EngineRunner.RunThemeStudioAsync(args, log, ct).ConfigureAwait(false);
        if (code != 0) throw new InvalidOperationException("导入仓库主题失败（退出码 " + code + "）。");
        return ThemeEditorService.Load(dir)
               ?? throw new InvalidOperationException("导入后没有找到 theme.json。");
    }

    public static string SafeFileName(string name)
    {
        var invalid = Path.GetInvalidFileNameChars();
        var safe = string.Concat((name ?? "").Where(c => !invalid.Contains(c) && c != ' '))
            .Replace("/", "-").Replace("\\", "-");
        return string.IsNullOrWhiteSpace(safe) ? "theme" : safe;
    }

    private static string Q(string? value) => (value ?? "").Replace("\"", "");

    private static List<ThemeRepoItem> Parse(string html)
    {
        var result = new List<ThemeRepoItem>();
        var match = Regex.Match(html, @"const\s+themes\s*=\s*\[(.*?)\n\];", RegexOptions.Singleline);
        if (!match.Success) return result;

        foreach (var line in match.Groups[1].Value.Split('\n'))
        {
            if (!line.TrimStart().StartsWith("{", StringComparison.Ordinal)) continue;
            var fields = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (Match f in Regex.Matches(line,
                         "([A-Za-z]+)\\s*:\\s*(?:\"([^\"]*)\"|(true|false))"))
            {
                fields[f.Groups[1].Value] = f.Groups[2].Success ? f.Groups[2].Value : f.Groups[3].Value;
            }
            fields.TryGetValue("name", out var name);
            fields.TryGetValue("url", out var file);
            if (string.IsNullOrWhiteSpace(name) || string.IsNullOrWhiteSpace(file)) continue;
            fields.TryGetValue("tag", out var tag);
            fields.TryGetValue("img", out var img);
            fields.TryGetValue("date", out var date);
            var external = fields.TryGetValue("external", out var ex) &&
                           ex.Equals("true", StringComparison.OrdinalIgnoreCase);
            result.Add(new ThemeRepoItem
            {
                Name = name.Trim(),
                Tag = string.IsNullOrWhiteSpace(tag) ? "Other" : tag.Trim(),
                Url = DownloadBase + file.Trim(),
                Img = img ?? "",
                Preview = external ? img ?? "" : ImageBase + (img ?? "").Replace(" ", "%20"),
                Date = date ?? ""
            });
        }

        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        return result.Where(t => seen.Add(t.Url)).ToList();
    }
}
