using System.Text.Json;

namespace StayHackintosh.Services;

/// <summary>
/// 未打包（单文件）WinUI 3 应用里 ApplicationData.Current 不可用，
/// 这里改用 %LOCALAPPDATA%\STAY-hackintosh\settings.json 持久化设置。
/// </summary>
public static class AppSettingsService
{
    private static readonly object Gate = new();
    private static Dictionary<string, string>? _cache;

    private static string Dir => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "STAY-hackintosh");
    private static string File => Path.Combine(Dir, "settings.json");

    private static Dictionary<string, string> Load()
    {
        if (_cache != null) return _cache;
        var data = new Dictionary<string, string>();
        try
        {
            if (System.IO.File.Exists(File))
            {
                var json = System.IO.File.ReadAllText(File);
                using var doc = JsonDocument.Parse(json);
                foreach (var p in doc.RootElement.EnumerateObject())
                {
                    if (p.Value.ValueKind == JsonValueKind.String)
                        data[p.Name] = p.Value.GetString() ?? "";
                    else
                        data[p.Name] = p.Value.ToString();
                }
            }
        }
        catch { }
        _cache = data;
        return data;
    }

    private static void Save()
    {
        try
        {
            Directory.CreateDirectory(Dir);
            var tmp = File + ".tmp";
            System.IO.File.WriteAllText(tmp, JsonSerializer.Serialize(
                Load(), new JsonSerializerOptions { WriteIndented = true }));
            // 原子替换：先 Delete 再 Move 在杀软/同步盘占用 settings.json 时会
            // 抛异常并被吞掉，导致「设置改了但没保存」。overwrite 版本在 NTFS 上
            // 是一次原子改名，既不会被占用打断，也不会留下半截文件。
            System.IO.File.Move(tmp, File, overwrite: true);
        }
        catch { }
    }

    public static string? Get(string key)
    {
        lock (Gate)
            return Load().TryGetValue(key, out var v) ? v : null;
    }

    public static T? Get<T>(string key, T? fallback = default)
    {
        var raw = Get(key);
        if (raw == null) return fallback;
        try
        {
            if (typeof(T) == typeof(string)) return (T)(object)raw;
            if (typeof(T) == typeof(bool)) return (T)(object)(raw == "1" || raw.Equals("true", StringComparison.OrdinalIgnoreCase));
            if (typeof(T) == typeof(int)) return (T)(object)int.Parse(raw);
            var converted = Convert.ChangeType(raw, typeof(T));
            return converted is T t ? t : fallback;
        }
        catch { return fallback; }
    }

    public static void Set<T>(string key, T value)
    {
        lock (Gate)
        {
            var raw = value is bool b ? (b ? "1" : "0") : value?.ToString() ?? "";
            var data = Load();
            // 值没变就不落盘：启动时 Apply 主题、写页面都会命中这里。
            // 一次 settings.json 的「删旧 + 写临时 + 改名」在机械硬盘/杀软扫描下
            // 实测要 30~100 ms，直接省掉能明显缩短启动时间。
            if (data.TryGetValue(key, out var old) && old == raw) return;
            data[key] = raw;
            Save();
        }
    }
}
