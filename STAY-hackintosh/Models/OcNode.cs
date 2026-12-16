using System.Collections.ObjectModel;

namespace StayHackintosh.Models;

/// <summary>OC 编辑器里的一个 plist 节点（容器或叶子）。</summary>
public sealed class OcNode
{
    public string Label { get; set; } = "";
    public string TypeTag { get; set; } = "";
    public string ValuePreview { get; set; } = "";
    public string Glyph { get; set; } = "\uE8B7";
    public string Path { get; set; } = "";
    public string Type { get; set; } = "";
    public string Value { get; set; } = "";
    public bool IsLeaf { get; set; }
    public ObservableCollection<OcNode> Children { get; set; } = new();

    // ---- OCAT 式元数据：逻辑路径（未转义）+ 官方说明 + 类型化选项 + 推荐值 ----
    public string LogicalPath { get; set; } = "";
    public string Description { get; set; } = "";
    public string[] Options { get; set; } = System.Array.Empty<string>();
    public string IntelRec { get; set; } = "";
    public string AmdRec { get; set; } = "";
    public bool HasRec => !string.IsNullOrEmpty(IntelRec) || !string.IsNullOrEmpty(AmdRec);
}
