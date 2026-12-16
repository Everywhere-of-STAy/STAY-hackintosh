using System.Collections.ObjectModel;
using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using StayHackintosh.Models;
using StayHackintosh.Services;

namespace StayHackintosh;

/// <summary>
/// 「编辑 EFI」页的 OC 编辑器部分：
/// ① 快捷功能——扫描 / 挂载 EFI 分区并打开 config.plist。
/// ② 完整编辑器——树形展示任意 config.plist 的全部键，按原类型编辑、暂存、写回。
/// 与上方「快捷项」共存：快捷项调常用参数，完整编辑器改任意字段。
/// </summary>
public sealed partial class MainWindow
{
    // ---- 分区快捷 ----
    private readonly List<EfiMountService.PartitionInfo> _efiPartitions = new();

    // ---- 完整 OC 编辑器 ----
    private sealed class OcPendingEdit
    {
        public string Path { get; set; } = "";
        public string Type { get; set; } = "";
        public string Value { get; set; } = "";
    }

    // path -> 暂存修改（同一键多次改以最后一次为准）
    private readonly Dictionary<string, OcPendingEdit> _ocPending = new(StringComparer.Ordinal);
    private OcNode? _ocSelected;
    private ObservableCollection<OcNode> _ocTreeRoot = new();

    // ===================== 分区快捷 =====================

    private async void BtnEfiScan_Click(object sender, RoutedEventArgs e)
    {
        BtnEfiScan.IsEnabled = false;
        EfiMountInfo.Text = LocalizationService.L("正在扫描磁盘分区…");
        try
        {
            var all = await EfiMountService.ListPartitionsAsync();
            _efiPartitions.Clear();
            // EFI 分区排前面，其余分区也列出（含 U 盘），让用户自己选。
            var ordered = all.OrderByDescending(p => p.IsEsp).ThenBy(p => p.Disk).ThenBy(p => p.Partition).ToList();
            _efiPartitions.AddRange(ordered);
            EfiPartitionCombo.ItemsSource = ordered;
            var espCount = ordered.Count(p => p.IsEsp);
            if (ordered.Count > 0)
            {
                EfiPartitionCombo.SelectedIndex = 0;
                EfiMountInfo.Text = LocalizationService.Lf(
                    "列出 {0} 个分区，其中 {1} 个疑似 EFI。选一个点「挂载并打开」即可编辑它的 config.plist。",
                    ordered.Count, espCount);
            }
            else
            {
                EfiPartitionCombo.SelectedItem = null;
                EfiMountInfo.Text = LocalizationService.L(
                    "没有枚举到任何磁盘分区。请确认磁盘已插入，或在下方手动选择 EFI 目录。");
            }
        }
        catch (Exception ex)
        {
            EfiMountInfo.Text = LocalizationService.L("扫描失败：") + ex.Message;
        }
        finally
        {
            BtnEfiScan.IsEnabled = true;
        }
    }

    private void EfiPartitionCombo_SelectionChanged(object sender, SelectionChangedEventArgs e) => RefreshPartitionButtons();

    private void RefreshPartitionButtons()
    {
        var p = EfiPartitionCombo.SelectedItem as EfiMountService.PartitionInfo;
        var has = p != null;
        BtnEfiMount.IsEnabled = has;
        BtnEfiUnmount.IsEnabled = has && !string.IsNullOrWhiteSpace(p!.DriveLetter);
        BtnEfiOpenFolder.IsEnabled = has && !string.IsNullOrWhiteSpace(p!.DriveLetter);
        if (p != null)
            EfiMountInfo.Text = p.DisplayText;
    }

    private async void BtnEfiMount_Click(object sender, RoutedEventArgs e)
    {
        if (EfiPartitionCombo.SelectedItem is not EfiMountService.PartitionInfo p) return;
        BtnEfiMount.IsEnabled = false;
        EfiMountInfo.Text = LocalizationService.L("正在挂载 EFI 分区…");
        try
        {
            var result = await EfiMountService.MountAsync(p);
            if (!result.Ok)
            {
                EfiMountInfo.Text = result.Message;
                return;
            }
            p.DriveLetter = result.DriveLetter;
            RefreshPartitionButtons();
            var efiRoot = EfiMountService.FindEfiRoot(result.DriveLetter);
            EfiMountInfo.Text = result.Message + (efiRoot != null
                ? "  " + LocalizationService.L("已定位：") + efiRoot
                : "  " + LocalizationService.L("该分区未找到 EFI/OC/config.plist。"));
            EfiEditLog(LocalizationService.L("EFI 分区挂载：") + result.Message);
            if (efiRoot != null)
            {
                EfiEditPathBox.Text = efiRoot;
                // 挂载后直接把完整配置读出来，串成一条工作流。
                await LoadOcTreeAsync(efiRoot);
                await EfiMountService.OpenFolderAsync(efiRoot);
            }
            else
            {
                // 没有 config.plist 也要打开分区根目录，让用户看到里面到底有什么。
                await EfiMountService.OpenFolderAsync(result.DriveLetter.TrimEnd(':', '\\') + @":\");
            }
        }
        catch (Exception ex)
        {
            EfiMountInfo.Text = LocalizationService.L("挂载失败：") + ex.Message;
        }
        finally
        {
            BtnEfiMount.IsEnabled = true;
        }
    }

    private async void BtnEfiOpenFolder_Click(object sender, RoutedEventArgs e)
    {
        if (EfiPartitionCombo.SelectedItem is not EfiMountService.PartitionInfo p) return;
        var efiRoot = EfiMountService.FindEfiRoot(p.DriveLetter) ?? (p.DriveLetter.TrimEnd(':', '\\') + @":\");
        await EfiMountService.OpenFolderAsync(efiRoot);
    }

    private async void BtnEfiUnmount_Click(object sender, RoutedEventArgs e)
    {
        if (EfiPartitionCombo.SelectedItem is not EfiMountService.PartitionInfo p) return;
        BtnEfiUnmount.IsEnabled = false;
        try
        {
            var result = await EfiMountService.UnmountAsync(p);
            if (result.Ok) p.DriveLetter = "";
            EfiMountInfo.Text = result.Message;
            RefreshPartitionButtons();
        }
        catch (Exception ex)
        {
            EfiMountInfo.Text = LocalizationService.L("取消挂载失败：") + ex.Message;
        }
    }

    // ===================== 完整 OC 编辑器 =====================

    private async Task LoadOcTreeAsync(string dir)
    {
        OcTreeRing.IsActive = true;
        OcTreeStatus.Text = LocalizationService.L("正在读取完整 config.plist…");
        try
        {
            var json = await EngineRunner.RunEfiEditorAsync("oc-tree", dir, log: new Progress<string>(EfiEditLog));
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement.GetProperty("root");
            _ocTreeRoot = new ObservableCollection<OcNode> { BuildNode(root, "") };
            OcTreeView.ItemsSource = _ocTreeRoot;
            _ocPending.Clear();
            _ocStructOps.Clear();
            SyncPendingUi();
            BuildOcCategoryBar(); // 按顶层分类生成 OCAT 式导航
            var count = doc.RootElement.TryGetProperty("node_count", out var nc) ? nc.GetInt32() : 0;
            OcTreeStatus.Text = LocalizationService.Lf("已读取 {0} 个节点，可在上方分类里逐项编辑。", count);
            OcSelectedPath.Text = LocalizationService.L("点开分类，勾选或填写要改的项，再点「保存全部修改」。");
            OcEditRow.Visibility = Visibility.Collapsed;
            _ocSelected = null;
        }
        catch (Exception ex)
        {
            OcTreeStatus.Text = LocalizationService.L("读取失败：") + ex.Message;
        }
        finally
        {
            OcTreeRing.IsActive = false;
        }
    }

    private OcNode BuildNode(JsonElement el, string logicalPath)
    {
        var key = el.TryGetProperty("key", out var k) && k.ValueKind == JsonValueKind.String ? k.GetString() ?? "" : "";
        var path = el.TryGetProperty("path", out var p) && p.ValueKind == JsonValueKind.String ? p.GetString() ?? "" : "";
        var type = el.TryGetProperty("type", out var t) && t.ValueKind == JsonValueKind.String ? t.GetString() ?? "" : "";
        // 逻辑路径用原始 key 拼接（未转义、保留 config 的真实层级），用于匹配字段元数据。
        // 根节点（logicalPath 为空）用自身 key 作为起点；但根 key 是 "config.plist"，不是真实层级，
        // 故根节点的 lp 仍保持空串，好让第一层（Booter/Kernel/...）从裸 key 开始，匹配 catalog。
        var lp = string.IsNullOrEmpty(logicalPath)
            ? (key == "config.plist" ? "" : key)
            : logicalPath + "/" + key;
        var node = new OcNode
        {
            Label = string.IsNullOrEmpty(key) ? "(root)" : key,
            Path = path,
            Type = type,
            TypeTag = "[" + type + "]",
            LogicalPath = lp,
        };
        var meta = OcFieldCatalog.Find(lp);
        if (meta != null)
        {
            node.Description = meta.Description;
            node.Options = meta.Options;
            node.IntelRec = meta.IntelRec;
            node.AmdRec = meta.AmdRec;
        }
        var hasChildren = el.TryGetProperty("children", out var ch) && ch.ValueKind == JsonValueKind.Array;
        if (hasChildren)
        {
            node.IsLeaf = false;
            node.Glyph = type == "array" ? "\uE8FD" : "\uE8B7"; // 列表 / 文件夹
            node.ValuePreview = "";
            foreach (var child in ch.EnumerateArray())
                node.Children.Add(BuildNode(child, lp));
        }
        else
        {
            node.IsLeaf = true;
            var value = el.TryGetProperty("value", out var v) ? v.ToString() : "";
            if (v.ValueKind == JsonValueKind.True || v.ValueKind == JsonValueKind.False)
                value = v.GetBoolean() ? "true" : "false";
            node.Value = value;
            node.ValuePreview = value.Length > 80 ? value.Substring(0, 80) + "…" : value;
            node.Glyph = type switch
            {
                "bool" => "\uE7E7",   // 开关
                "int" or "real" => "\uE9A3", // 数字
                "data" => "\uE8A5",   // 附件
                _ => "\uE8B7",
            };
            // 目录里没有的字段，至少给一条类型说明，保证"每个选项都有说明"。
            if (string.IsNullOrEmpty(node.Description) && type != "bool")
                node.Description = OcFieldCatalog.TypeHint(type);
        }
        return node;
    }

    private void OcTreeView_SelectionChanged(Microsoft.UI.Xaml.Controls.TreeView sender,
        Microsoft.UI.Xaml.Controls.TreeViewSelectionChangedEventArgs e)
    {
        _ocSelected = OcTreeView.SelectedItem as OcNode;
        if (_ocSelected == null || !_ocSelected.IsLeaf)
        {
            OcEditRow.Visibility = Visibility.Collapsed;
            OcSelectedPath.Text = _ocSelected == null
                ? LocalizationService.L("选中一个叶子节点后可编辑其值。")
                : LocalizationService.L("这是容器节点，请展开并选择里面的具体项。");
            return;
        }
        OcSelectedPath.Text = (_ocPending.ContainsKey(_ocSelected.Path) ? "● " : "") + _ocSelected.Path;
        OcEditType.Text = _ocSelected.Type;
        var isBool = _ocSelected.Type == "bool";
        OcEditValue.Visibility = isBool ? Visibility.Collapsed : Visibility.Visible;
        OcEditBool.Visibility = isBool ? Visibility.Visible : Visibility.Collapsed;
        if (isBool)
            OcEditBool.SelectedIndex = string.Equals(_ocSelected.Value, "true", StringComparison.OrdinalIgnoreCase) ? 0 : 1;
        else
            OcEditValue.Text = _ocSelected.Value;
        OcEditRow.Visibility = Visibility.Visible;
        OcEditHint.Text = _ocSelected.Type switch
        {
            "data" => LocalizationService.L("二进制数据用 Base64 显示，请填写合法 Base64。"),
            "date" => LocalizationService.L("日期格式：ISO 8601，如 2026-01-01T12:00:00"),
            "int" => LocalizationService.L("请填写整数。"),
            "real" => LocalizationService.L("请填写小数。"),
            _ => "",
        };
    }

    private void BtnOcApplyEdit_Click(object sender, RoutedEventArgs e)
    {
        if (_ocSelected == null || !_ocSelected.IsLeaf) return;
        string newValue;
        if (_ocSelected.Type == "bool")
            newValue = OcEditBool.SelectedIndex == 0 ? "true" : "false";
        else
            newValue = OcEditValue.Text ?? "";
        // 基本校验，避免写坏 plist。
        if (_ocSelected.Type == "int" && !int.TryParse(newValue, out _))
        { OcEditHint.Text = LocalizationService.L("整数格式不对，未暂存。"); return; }
        if (_ocSelected.Type == "real" && !double.TryParse(newValue, out _))
        { OcEditHint.Text = LocalizationService.L("数字格式不对，未暂存。"); return; }

        _ocPending[_ocSelected.Path] = new OcPendingEdit
        {
            Path = _ocSelected.Path,
            Type = _ocSelected.Type,
            Value = newValue,
        };
        _ocSelected.Value = newValue;
        _ocSelected.ValuePreview = newValue.Length > 80 ? newValue.Substring(0, 80) + "…" : newValue;
        // 刷新树节点的显示文本
        RefreshNodePreview(_ocTreeRoot, _ocSelected.Path, newValue);
        SyncPendingUi();
        OcSelectedPath.Text = "● " + _ocSelected.Path + "  " + LocalizationService.L("（已暂存，点「保存全部修改」写回）");
        OcEditHint.Text = "";
    }

    private static void RefreshNodePreview(ObservableCollection<OcNode> nodes, string path, string value)
    {
        foreach (var n in nodes)
        {
            if (n.Path == path)
            {
                n.Value = value;
                n.ValuePreview = value.Length > 80 ? value.Substring(0, 80) + "…" : value;
                return;
            }
            if (n.Children.Count > 0) RefreshNodePreview(n.Children, path, value);
        }
    }

    private void BtnOcDiscard_Click(object sender, RoutedEventArgs e)
    {
        _ocPending.Clear();
        _ocStructOps.Clear();
        SyncPendingUi();
        OcTreeStatus.Text = LocalizationService.L("已丢弃暂存的修改（磁盘文件未改动）。");
        // 重新读取恢复显示原值
        var dir = EfiEditPathBox.Text?.Trim();
        if (!string.IsNullOrWhiteSpace(dir)) _ = LoadOcTreeAsync(dir);
    }

    private async void BtnOcSave_Click(object sender, RoutedEventArgs e)
    {
        if (_ocPending.Count == 0 && _ocStructOps.Count == 0) return;
        var dir = EfiEditPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir)) return;
        // 保存前统一校验类型，避免非法输入被静默写成 0 / 空而损坏 config。
        foreach (var edit in _ocPending.Values)
        {
            if (edit.Type == "int" && !int.TryParse(edit.Value, out _))
            { OcTreeStatus.Text = LocalizationService.Lf("「{0}」不是合法整数，未保存。", edit.Path); return; }
            if (edit.Type == "real" && !double.TryParse(edit.Value, out _))
            { OcTreeStatus.Text = LocalizationService.Lf("「{0}」不是合法数字，未保存。", edit.Path); return; }
            if (edit.Type == "data" && !IsBase64(edit.Value))
            { OcTreeStatus.Text = LocalizationService.Lf("「{0}」不是合法 Base64，未保存。", edit.Path); return; }
        }
        OcTreeRing.IsActive = true;
        BtnOcSave.IsEnabled = false;
        try
        {
            // 结构操作 + 值编辑合成一次 oc-edit 调用，原子写回。
            var ops = new List<object>();
            foreach (var s in _ocStructOps) ops.Add(s.Payload);
            foreach (var edit in _ocPending.Values)
                ops.Add(new Dictionary<string, object?>
                {
                    ["op"] = "set", ["path"] = edit.Path,
                    ["type"] = edit.Type, ["value"] = ParseValue(edit),
                });
            var patch = JsonSerializer.Serialize(new { ops });
            var json = await EngineRunner.RunEfiEditorAsync("oc-edit", dir, patch, log: new Progress<string>(EfiEditLog));
            using var doc = JsonDocument.Parse(json);
            var changes = doc.RootElement.TryGetProperty("changes", out var ch) && ch.ValueKind == JsonValueKind.Array
                ? ch.EnumerateArray().Select(x => x.GetString()).Where(s => s != null).Select(s => s!).ToList()
                : new List<string>();
            if (changes.Count > 0)
            {
                OcTreeStatus.Text = LocalizationService.L("已写入 config.plist（已自动备份）：") + string.Join("；", changes);
                EfiEditLog(OcTreeStatus.Text);
                _ocPending.Clear();
                _ocStructOps.Clear();
                SyncPendingUi();
                await ReloadEfiEditAsync();          // 同步 inspect 快照（在线驱动列表）
                await LoadOcTreeAsync(dir);           // 重载完整树，反映引擎规范化后的值
            }
            else
            {
                OcTreeStatus.Text = LocalizationService.L("没有实际变化（值与原文件相同）。");
            }
        }
        catch (Exception ex)
        {
            OcTreeStatus.Text = LocalizationService.L("保存失败：") + ex.Message;
        }
        finally
        {
            OcTreeRing.IsActive = false;
            BtnOcSave.IsEnabled = true;
        }
    }

    /// <summary>校验字符串是否为合法 Base64（空串也算合法，表示空 data）。</summary>
    private static bool IsBase64(string s)
    {
        if (string.IsNullOrEmpty(s)) return true;
        try { Convert.FromBase64String(s); return true; }
        catch (FormatException) { return false; }
    }

    /// <summary>把暂存的字符串值还原成对应类型的 JSON 值，供引擎按类型写回。</summary>
    private static object ParseValue(OcPendingEdit edit) => edit.Type switch
    {
        "bool" => string.Equals(edit.Value, "true", StringComparison.OrdinalIgnoreCase),
        "int" => int.TryParse(edit.Value, out var i) ? i : 0,
        "real" => double.TryParse(edit.Value, out var d) ? d : 0.0,
        _ => edit.Value, // string/data(base64)/date 都以字符串传，引擎按 type 解码
    };

    private void SyncPendingUi()
    {
        var total = _ocPending.Count + _ocStructOps.Count;
        BtnOcSave.IsEnabled = total > 0;
        BtnOcDiscard.IsEnabled = total > 0;
        OcPendingCount.Text = LocalizationService.Lf("暂存 {0} 项（值 {1} · 结构 {2}）",
            total, _ocPending.Count, _ocStructOps.Count);
    }

    private void OcTreeSearch_TextChanged(object sender, TextChangedEventArgs e)
    {
        // 搜索仅作为快速提示：把命中的一级/二级节点展开并给出状态，完整树仍可手动浏览。
        var q = OcTreeSearch.Text?.Trim();
        if (string.IsNullOrWhiteSpace(q)) return;
        var hits = CountMatches(_ocTreeRoot, q);
        OcTreeStatus.Text = LocalizationService.Lf("匹配「{0}」的节点：{1} 个（可展开树查看）", q, hits);
    }

    private static int CountMatches(ObservableCollection<OcNode> nodes, string q)
    {
        var n = 0;
        foreach (var node in nodes)
        {
            if (node.Label.IndexOf(q, StringComparison.OrdinalIgnoreCase) >= 0 ||
                node.Path.IndexOf(q, StringComparison.OrdinalIgnoreCase) >= 0) n++;
            n += CountMatches(node.Children, q);
        }
        return n;
    }
}
