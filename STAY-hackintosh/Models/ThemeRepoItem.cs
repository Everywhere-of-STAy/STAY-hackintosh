using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Text.Json.Serialization;
using Microsoft.UI.Xaml.Media.Imaging;

namespace StayHackintosh.Models;

/// <summary>主题仓库中的一个主题（来自 chris1111/My-Simple-OC-Themes 的 index.html）。</summary>
public sealed class ThemeRepoItem : INotifyPropertyChanged
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("tag")]
    public string Tag { get; set; } = "";

    [JsonPropertyName("url")]
    public string Url { get; set; } = "";

    [JsonPropertyName("img")]
    public string Img { get; set; } = "";

    [JsonPropertyName("preview")]
    public string Preview { get; set; } = "";

    [JsonPropertyName("date")]
    public string Date { get; set; } = "";

    /// <summary>缩略图。下载完成后在界面线程赋值，绑定会自动刷新。</summary>
    public BitmapImage? PreviewImage
    {
        get => _previewImage;
        set { if (!ReferenceEquals(_previewImage, value)) { _previewImage = value; OnPropertyChanged(); } }
    }
    private BitmapImage? _previewImage;

    public event PropertyChangedEventHandler? PropertyChanged;

    private void OnPropertyChanged([CallerMemberName] string? name = null)
        => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));

    public override string ToString() => Name;
}

public sealed class ThemeRepoCatalog
{
    [JsonPropertyName("source")]
    public string Source { get; set; } = "";

    [JsonPropertyName("repo")]
    public string Repo { get; set; } = "";

    [JsonPropertyName("updated")]
    public string Updated { get; set; } = "";

    [JsonPropertyName("count")]
    public int Count { get; set; }

    [JsonPropertyName("themes")]
    public List<ThemeRepoItem> Themes { get; set; } = new();
}
