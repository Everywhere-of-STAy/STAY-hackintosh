using System.Text.Json.Serialization;

namespace StayHackintosh.Models;

/// <summary>
/// 内置主题编辑器的主题清单（theme.json）。Python 引擎与界面共用同一份格式。
/// </summary>
public sealed class ThemeInfo
{
    [JsonPropertyName("format")]
    public string Format { get; set; } = "hackintosh-tool-theme/1";

    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("variant")]
    public string Variant { get; set; } = "Custom";

    [JsonPropertyName("style")]
    public string Style { get; set; } = "aurora";

    [JsonPropertyName("color")]
    public string Color { get; set; } = "#59D2FE";

    [JsonPropertyName("pickerMode")]
    public string PickerMode { get; set; } = "External";

    [JsonPropertyName("assets")]
    public Dictionary<string, string> Assets { get; set; } = new();

    [JsonPropertyName("icons")]
    public Dictionary<string, string> Icons { get; set; } = new();

    [JsonPropertyName("labels")]
    public Dictionary<string, string> Labels { get; set; } = new();

    [JsonPropertyName("created")]
    public string Created { get; set; } = "";

    [JsonIgnore]
    public string Dir { get; set; } = "";

    [JsonIgnore]
    public string Display => string.IsNullOrWhiteSpace(Name) ? Dir : Name;
}

/// <summary>主题编辑器里的风格下拉项。</summary>
public sealed class ThemeStyleItem
{
    public string Key { get; set; } = "";
    public string Label { get; set; } = "";

    public override string ToString() => Label;
}
