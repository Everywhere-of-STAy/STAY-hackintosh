using System.Collections.ObjectModel;
using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Microsoft.UI.Xaml.Documents;
using Microsoft.UI.Xaml.Media;
using StayHackintosh.Models;
using StayHackintosh.Services;

namespace StayHackintosh;

/// <summary>
/// OC 编辑器的分类导航（仿 OCAT 的两栏式体验）：左侧一列分类，右侧表单式编辑。
/// 每个 dict / array 容器都能「+ 添加」「删除」「重命名」，叶子能改值、删除；
/// 所有改动（值 + 结构）统一暂存，走 oc-edit 一次原子写回。另留「在线驱动」与「原始树」视图。
/// </summary>
public sealed partial class MainWindow
{
    private const string CatKext = "在线驱动";
    private const string CatRaw = "原始树";
    private string _ocActiveCategory = CatKext;
    private bool _ocFormInitializing;

    // 结构操作（add / delete / rename）：与值编辑一起在同一次 oc-edit 调用里落地。
    private sealed class OcStructOp
    {
        public required Dictionary<string, object?> Payload { get; init; }
        public required string Description { get; init; }
    }
    private readonly List<OcStructOp> _ocStructOps = new();

    private static Brush SecondaryBrush
    {
        get
        {
            // TextFillColorSecondaryBrush 是 WinUI 主题画刷（ThemeResource），
            // 直接索引偶尔取不到。用 TryGetValue + 兜底，避免打开分类时崩溃。
            if (Application.Current.Resources.TryGetValue("TextFillColorSecondaryBrush", out var v) && v is Brush b)
                return b;
            return new Microsoft.UI.Xaml.Media.SolidColorBrush(Microsoft.UI.Colors.Gray);
        }
    }

    // ===================== 分类栏 =====================

    private void BuildOcCategoryBar()
    {
        OcCategoryBar.Children.Clear();
        AddOcCategoryButton(CatKext);
        var root = _ocTreeRoot.FirstOrDefault();
        if (root != null)
            foreach (var child in root.Children)
                AddOcCategoryButton(child.Label);
        AddOcCategoryButton(CatRaw);
        SwitchOcCategory(_ocActiveCategory);
    }

    private void AddOcCategoryButton(string name)
    {
        var btn = new ToggleButton
        {
            Content = name,
            Tag = name,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Left,
            Padding = new Thickness(12, 7, 12, 7),
            Margin = new Thickness(0, 0, 0, 2),
        };
        btn.Checked += (_, _) => SwitchOcCategory(name);
        OcCategoryBar.Children.Add(btn);
    }

    private void SwitchOcCategory(string name)
    {
        _ocActiveCategory = name;
        foreach (var el in OcCategoryBar.Children)
            if (el is ToggleButton tb)
                tb.IsChecked = (tb.Tag as string) == name;

        var isKext = name == CatKext;
        var isRaw = name == CatRaw;
        OcKextPanel.Visibility = isKext ? Visibility.Visible : Visibility.Collapsed;
        OcCategoryScroller.Visibility = !isKext && !isRaw ? Visibility.Visible : Visibility.Collapsed;
        OcRawTreePanel.Visibility = isRaw ? Visibility.Visible : Visibility.Collapsed;
        OcCategoryHeader.Visibility = !isKext && !isRaw ? Visibility.Visible : Visibility.Collapsed;
        OcSelectedPath.Visibility = isRaw ? Visibility.Visible : Visibility.Collapsed;

        if (!isKext && !isRaw)
            RenderOcCategoryForm(name);
    }

    private void RenderOcCategoryForm(string name)
    {
        OcCategoryHost.Children.Clear();
        var node = FindTopCategory(name);
        if (node == null)
        {
            OcCategoryHost.Children.Add(new TextBlock
            {
                Text = LocalizationService.Lf("当前配置没有「{0}」这一段（不同 OpenCore 版本段可能不同）。", name),
                TextWrapping = TextWrapping.Wrap,
                Foreground = SecondaryBrush,
            });
            return;
        }

        OcCategoryHeader.Text = name + "  ·  " + node.Path;
        _ocFormInitializing = true;
        try
        {
            // 顶部先显示已暂存的结构操作，让用户清楚「哪些键会被加/删/改名」。
            RenderPendingStructOps(OcCategoryHost.Children);
            RenderOcNodeChildren(node.Children, OcCategoryHost.Children, 0, node.Path);
        }
        finally
        {
            _ocFormInitializing = false;
        }
    }

    private OcNode? FindTopCategory(string name)
    {
        var root = _ocTreeRoot.FirstOrDefault();
        return root?.Children.FirstOrDefault(n =>
            string.Equals(n.Label, name, StringComparison.OrdinalIgnoreCase));
    }

    private void RenderPendingStructOps(UIElementCollection host)
    {
        if (_ocStructOps.Count == 0) return;
        var panel = new StackPanel { Spacing = 4, Margin = new Thickness(0, 0, 0, 8) };
        panel.Children.Add(new TextBlock
        {
            Text = LocalizationService.Lf("待保存的结构改动（{0}）：", _ocStructOps.Count),
            FontSize = 12, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
            Foreground = SecondaryBrush,
        });
        foreach (var op in _ocStructOps)
        {
            var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
            row.Children.Add(new TextBlock { Text = "• " + op.Description, FontSize = 12, TextWrapping = TextWrapping.Wrap });
            var undo = new Button { Content = LocalizationService.L("撤销"), FontSize = 11, Padding = new Thickness(6, 2, 6, 2) };
            var cap = op;
            undo.Click += (_, _) => { _ocStructOps.Remove(cap); RenderOcCategoryForm(_ocActiveCategory); SyncPendingUi(); };
            row.Children.Add(undo);
            panel.Children.Add(row);
        }
        host.Add(panel);
    }

    /// <summary>递归渲染：容器显示标题 + 「+ 添加」，叶子显示编辑框；每项都能删除/重命名。</summary>
    private void RenderOcNodeChildren(IEnumerable<OcNode> nodes, UIElementCollection host, int depth, string parentPath)
    {
        foreach (var node in nodes)
        {
            var indent = new Thickness(depth * 14, 0, 0, 0);

            if (!node.IsLeaf)
            {
                // 容器标题行 + 操作按钮
                var head = new Grid { Margin = new Thickness(indent.Left, 10 - Math.Min(depth, 3) * 2, 0, 3), ColumnSpacing = 8 };
                head.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                head.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                head.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                head.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                head.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

                var title = new TextBlock
                {
                    Text = (node.Type == "array" ? "▤ " : "▣ ") + node.Label,
                    FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
                    FontSize = 12 + (depth == 0 ? 1 : 0),
                    VerticalAlignment = VerticalAlignment.Center,
                };
                Grid.SetColumn(title, 0);
                head.Children.Add(title);

                var count = new TextBlock
                {
                    Text = LocalizationService.Lf("{0} 项", node.Children.Count),
                    FontSize = 11, Foreground = SecondaryBrush, VerticalAlignment = VerticalAlignment.Center,
                };
                Grid.SetColumn(count, 1);
                head.Children.Add(count);

                var addBtn = SmallButton("＋ " + LocalizationService.L("添加"), 2);
                addBtn.Click += (_, _) => ShowAddRow(host, head, node, depth);
                head.Children.Add(addBtn);

                // 顶层分类容器不允许删除/重命名（它们是 config 的固定段）
                if (depth > 0)
                {
                    var renBtn = SmallButton(LocalizationService.L("重命名"), 3);
                    renBtn.Click += (_, _) => ShowRenameRow(host, head, node, depth);
                    head.Children.Add(renBtn);

                    var delBtn = SmallButton(LocalizationService.L("删除"), 4);
                    delBtn.Click += (_, _) => StageDelete(node);
                    head.Children.Add(delBtn);
                }
                host.Add(head);

                RenderOcNodeChildren(node.Children, host, depth + 1, node.Path);
                continue;
            }

            // ---- OCAT 式叶子字段：字段名 + 类型化控件 + 官方说明 + 推荐值标注 ----
            var card = new StackPanel { Spacing = 3, Margin = new Thickness(indent.Left, 4, 0, 8) };

            var row = new Grid { ColumnSpacing = 8 };
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(180) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

            var label = new TextBlock
            {
                Text = node.Label, FontSize = 12, VerticalAlignment = VerticalAlignment.Center,
                TextTrimming = Microsoft.UI.Xaml.TextTrimming.CharacterEllipsis,
            };
            if (node.HasRec) label.FontWeight = Microsoft.UI.Text.FontWeights.SemiBold;
            ToolTipService.SetToolTip(label, node.Description);
            Grid.SetColumn(label, 0);
            row.Children.Add(label);

            var type = new TextBlock
            {
                Text = "[" + node.Type + "]", FontSize = 11, VerticalAlignment = VerticalAlignment.Center,
                Foreground = SecondaryBrush, MinWidth = 48,
            };
            Grid.SetColumn(type, 1);
            row.Children.Add(type);

            // 有下拉选项的（枚举字段）→ ComboBox；bool → CheckBox；其余 → TextBox。
            if (node.Type == "bool")
            {
                var cb = new CheckBox
                {
                    IsChecked = string.Equals(node.Value, "true", StringComparison.OrdinalIgnoreCase),
                    FontSize = 12, Margin = new Thickness(0), MinWidth = 0,
                    VerticalAlignment = VerticalAlignment.Center,
                };
                // 渲染时设置 IsChecked 也会触发 Checked/Unchecked，必须用初始化标志挡掉，
                // 否则打开页面什么都不改就暂存一堆字段。
                cb.Checked += (_, _) => { if (!_ocFormInitializing) StageOcEdit(node.Path, "bool", "true"); };
                cb.Unchecked += (_, _) => { if (!_ocFormInitializing) StageOcEdit(node.Path, "bool", "false"); };
                Grid.SetColumn(cb, 2);
                row.Children.Add(cb);
            }
            else if (node.Options.Length > 0)
            {
                var combo = new ComboBox
                {
                    FontSize = 12, HorizontalAlignment = HorizontalAlignment.Stretch,
                    VerticalAlignment = VerticalAlignment.Center,
                };
                var current = node.Value ?? "";
                var items = node.Options.ToList();
                if (!items.Any(x => string.Equals(x, current, StringComparison.OrdinalIgnoreCase)) && !string.IsNullOrEmpty(current))
                    items.Insert(0, current); // 保留非标准当前值，避免下拉吞掉用户已有配置
                foreach (var opt in items)
                    combo.Items.Add(new ComboBoxItem { Content = opt });
                combo.SelectedItem = combo.Items.FirstOrDefault(x =>
                    string.Equals((x as ComboBoxItem)?.Content as string, current, StringComparison.OrdinalIgnoreCase));
                combo.SelectionChanged += (_, _) =>
                {
                    if (_ocFormInitializing) return;
                    var v = (combo.SelectedItem as ComboBoxItem)?.Content as string ?? "";
                    StageOcEdit(node.Path, node.Type, v);
                };
                Grid.SetColumn(combo, 2);
                row.Children.Add(combo);
            }
            else
            {
                var box = new TextBox
                {
                    Text = node.Value, FontSize = 12,
                    PlaceholderText = node.Type == "data" ? "Base64" : node.Type,
                    VerticalAlignment = VerticalAlignment.Center,
                };
                box.TextChanged += (_, _) =>
                {
                    if (!_ocFormInitializing) StageOcEdit(node.Path, node.Type, box.Text ?? "");
                };
                Grid.SetColumn(box, 2);
                row.Children.Add(box);
            }

            var ren = SmallButton(LocalizationService.L("改名"), 3);
            ren.Click += (_, _) => ShowRenameRow(card.Children, row, node, depth);
            row.Children.Add(ren);

            var del = SmallButton(LocalizationService.L("删除"), 4);
            del.Click += (_, _) => StageDelete(node);
            row.Children.Add(del);
            card.Children.Add(row);

            // 官方说明：像 OCAT 一样显示在每个字段下方，鼠标悬停字段名也有 tooltip。
            if (!string.IsNullOrEmpty(node.Description))
            {
                var desc = new TextBlock
                {
                    Text = node.Description, FontSize = 11, TextWrapping = TextWrapping.Wrap,
                    Foreground = SecondaryBrush, Margin = new Thickness(188, 0, 60, 0),
                };
                card.Children.Add(desc);
            }
            // 推荐值：粗斜体标注（OCAT 的 Preselection 风格），Intel/AMD 两平台。
            if (node.HasRec)
            {
                var rec = new TextBlock
                {
                    Text = LocalizationService.Lf("推荐：Intel {0} · AMD {1}",
                        string.IsNullOrEmpty(node.IntelRec) ? "—" : node.IntelRec,
                        string.IsNullOrEmpty(node.AmdRec) ? "—" : node.AmdRec),
                    FontSize = 11, FontStyle = Windows.UI.Text.FontStyle.Italic,
                    Foreground = (Brush)Application.Current.Resources["AccentFillColorDefaultBrush"],
                    Margin = new Thickness(188, 0, 60, 0),
                };
                card.Children.Add(rec);
            }

            host.Add(card);
        }
    }

    private static Button SmallButton(string text, int column)
    {
        var b = new Button
        {
            Content = text, FontSize = 11, Padding = new Thickness(8, 3, 8, 3),
            VerticalAlignment = VerticalAlignment.Center,
        };
        Grid.SetColumn(b, column);
        return b;
    }

    // ===================== 内联「添加 / 重命名」行 =====================

    private void ShowAddRow(UIElementCollection host, UIElement after, OcNode container, int depth)
    {
        // 已展开则先收起
        RemoveInlineRow(host, "oc-inline-add");
        var panel = new StackPanel
        {
            Name = "oc-inline-add", Orientation = Orientation.Horizontal, Spacing = 6,
            Margin = new Thickness((depth + 1) * 14, 2, 0, 6),
        };
        panel.Children.Add(new TextBlock { Text = LocalizationService.L("新键名："), FontSize = 12, VerticalAlignment = VerticalAlignment.Center });
        var nameBox = new TextBox { Width = 180, PlaceholderText = container.Type == "array" ? LocalizationService.L("数组自动追加") : LocalizationService.L("键名") };
        if (container.Type == "array") nameBox.IsEnabled = false;
        panel.Children.Add(nameBox);

        var typeCombo = new ComboBox { Width = 110, SelectedIndex = 0 };
        foreach (var t in new[] { "string", "bool", "int", "real", "data", "dict", "array" })
            typeCombo.Items.Add(new ComboBoxItem { Content = t });
        panel.Children.Add(typeCombo);

        var valueBox = new TextBox { Width = 200, PlaceholderText = LocalizationService.L("值（dict/array 留空）") };
        panel.Children.Add(valueBox);

        var ok = new Button { Content = LocalizationService.L("确定"), Style = (Style)Application.Current.Resources["AccentButtonStyle"] };
        ok.Click += (_, _) =>
        {
            var type = (typeCombo.SelectedItem as ComboBoxItem)?.Content as string ?? "string";
            var raw = valueBox.Text ?? "";
            object? value = type switch
            {
                "bool" => string.Equals(raw, "true", StringComparison.OrdinalIgnoreCase),
                "int" => int.TryParse(raw, out var i) ? i : 0,
                "real" => double.TryParse(raw, out var d) ? d : 0.0,
                "dict" => new Dictionary<string, object?>(),
                "array" => new List<object?>(),
                _ => raw, // string / data(base64)
            };
            if (type == "data" && raw.Length > 0 && !IsBase64(raw))
            {
                OcSelectedPath.Text = LocalizationService.L("不是合法 Base64，未添加。");
                return;
            }
            StageOcAdd(container, type, nameBox.Text?.Trim() ?? "", value);
        };
        panel.Children.Add(ok);
        var cancel = new Button { Content = LocalizationService.L("取消") };
        cancel.Click += (_, _) => RemoveInlineRow(host, "oc-inline-add");
        panel.Children.Add(cancel);

        InsertAfter(host, after, panel);
    }

    private void ShowRenameRow(UIElementCollection host, UIElement after, OcNode node, int depth)
    {
        RemoveInlineRow(host, "oc-inline-rename");
        var panel = new StackPanel
        {
            Name = "oc-inline-rename", Orientation = Orientation.Horizontal, Spacing = 6,
            Margin = new Thickness(depth * 14, 2, 0, 6),
        };
        panel.Children.Add(new TextBlock { Text = LocalizationService.L("新键名："), FontSize = 12, VerticalAlignment = VerticalAlignment.Center });
        var nameBox = new TextBox { Text = node.Label, Width = 240 };
        panel.Children.Add(nameBox);
        var ok = new Button { Content = LocalizationService.L("确定"), Style = (Style)Application.Current.Resources["AccentButtonStyle"] };
        ok.Click += (_, _) =>
        {
            var newName = nameBox.Text?.Trim() ?? "";
            if (string.IsNullOrWhiteSpace(newName) || string.Equals(newName, node.Label, StringComparison.Ordinal))
            { RemoveInlineRow(host, "oc-inline-rename"); return; }
            // 数组元素没有「键名」可改：只改 dict 键。
            if (node.Path.Contains("]") && node.Label.StartsWith("["))
            {
                OcSelectedPath.Text = LocalizationService.L("数组元素不能重命名，只能删除后重建。");
                return;
            }
            StageRename(node, newName);
        };
        panel.Children.Add(ok);
        var cancel = new Button { Content = LocalizationService.L("取消") };
        cancel.Click += (_, _) => RemoveInlineRow(host, "oc-inline-rename");
        panel.Children.Add(cancel);
        InsertAfter(host, after, panel);
    }

    private static void InsertAfter(UIElementCollection host, UIElement anchor, UIElement element)
    {
        var index = 0;
        for (int i = 0; i < host.Count; i++)
            if (ReferenceEquals(host[i], anchor)) { index = i + 1; break; }
        host.Insert(Math.Min(index, host.Count), element);
    }

    private static void RemoveInlineRow(UIElementCollection host, string name)
    {
        for (int i = host.Count - 1; i >= 0; i--)
            if (host[i] is FrameworkElement fe && fe.Name == name) { host.RemoveAt(i); break; }
    }

    // ===================== 暂存结构操作 =====================

    private static string EscSeg(string s) => s.Replace("\\", "\\\\").Replace("/", "\\/").Replace("[", "\\[");

    private void StageOcAdd(OcNode container, string type, string key, object? value)
    {
        var payload = new Dictionary<string, object?>
        {
            ["op"] = "add",
            ["parent"] = container.Path,
            ["type"] = type,
            ["value"] = value,
        };
        if (container.Type != "array")
        {
            if (string.IsNullOrWhiteSpace(key))
            { OcSelectedPath.Text = LocalizationService.L("请填写键名。"); return; }
            payload["key"] = key;
        }

        // 内存树同步：让用户立刻看到新增项（保存后还会从磁盘重载规范化结果）。
        var child = new OcNode { Label = container.Type == "array" ? "[" + container.Children.Count + "]" : key, Type = type };
        if (type is "dict" or "array")
        {
            child.IsLeaf = false;
            child.Glyph = type == "array" ? "\uE8FD" : "\uE8B7";
            child.Path = container.Type == "array"
                ? container.Path + "[" + container.Children.Count + "]"
                : JoinPath(container.Path, key);
        }
        else
        {
            child.IsLeaf = true;
            var text = value?.ToString() ?? "";
            child.Value = text;
            child.ValuePreview = text.Length > 80 ? text[..80] + "…" : text;
            child.Path = container.Type == "array"
                ? container.Path + "[" + container.Children.Count + "]"
                : JoinPath(container.Path, key);
        }
        container.Children.Add(child);

        var desc = container.Type == "array"
            ? LocalizationService.Lf("向 {0} 追加 {1}", container.Path, type)
            : LocalizationService.Lf("在 {0} 新增键 {1}（{2}）", container.Path, key, type);
        _ocStructOps.Add(new OcStructOp { Payload = payload, Description = desc });
        RenderOcCategoryForm(_ocActiveCategory);
        SyncPendingUi();
        OcSelectedPath.Text = "● " + desc;
    }

    private void StageDelete(OcNode node)
    {
        var payload = new Dictionary<string, object?> { ["op"] = "delete", ["path"] = node.Path };
        _ocStructOps.Add(new OcStructOp
        {
            Payload = payload,
            Description = LocalizationService.Lf("删除 {0}", node.Path),
        });
        RemoveNode(_ocTreeRoot, node.Path);
        RenderOcCategoryForm(_ocActiveCategory);
        SyncPendingUi();
        OcSelectedPath.Text = "● " + LocalizationService.Lf("已标记删除 {0}", node.Path);
    }

    private void StageRename(OcNode node, string newName)
    {
        var payload = new Dictionary<string, object?>
        {
            ["op"] = "rename", ["path"] = node.Path, ["new_key"] = newName,
        };
        _ocStructOps.Add(new OcStructOp
        {
            Payload = payload,
            Description = LocalizationService.Lf("重命名 {0} → {1}", node.Label, newName),
        });
        node.Label = newName;
        node.Path = ReparentLast(node.Path, newName);
        RenderOcCategoryForm(_ocActiveCategory);
        SyncPendingUi();
        OcSelectedPath.Text = "● " + LocalizationService.Lf("已标记重命名 → {0}", newName);
    }

    private static string JoinPath(string parent, string key) =>
        string.IsNullOrEmpty(parent) ? EscSeg(key) : parent + "/" + EscSeg(key);

    private static string ReparentLast(string path, string newKey)
    {
        var idx = path.LastIndexOf('/');
        var parent = idx >= 0 ? path[..idx] : "";
        return JoinPath(parent, newKey);
    }

    private static bool RemoveNode(ObservableCollection<OcNode> nodes, string path)
    {
        for (int i = 0; i < nodes.Count; i++)
        {
            if (nodes[i].Path == path) { nodes.RemoveAt(i); return true; }
            if (nodes[i].Children.Count > 0 && RemoveNode(nodes[i].Children, path)) return true;
        }
        return false;
    }

    // ===================== 值编辑暂存 =====================

    private void StageOcEdit(string path, string type, string value)
    {
        _ocPending[path] = new OcPendingEdit { Path = path, Type = type, Value = value };
        RefreshNodePreview(_ocTreeRoot, path, value);
        SyncPendingUi();
        OcSelectedPath.Text = "● " + path;
    }

    private void OcFormBool_Changed(object sender, RoutedEventArgs e) { } // 保留以兼容旧 XAML 钩子

    // ===================== Intel / AMD 一键推荐（OCAT Preselection 风格）=====================

    private void BtnOcPreset_Click(object sender, RoutedEventArgs e)
    {
        var node = FindTopCategory(_ocActiveCategory);
        if (node == null) return;
        var isIntel = (sender as Button)?.Tag as string == "intel";
        var applied = 0;
        foreach (var leaf in EnumerateLeaves(node))
        {
            var rec = isIntel ? leaf.IntelRec : leaf.AmdRec;
            if (string.IsNullOrEmpty(rec)) continue;
            // 按类型规范化：bool 用 true/false，其余按文本（引擎按 type 解码）。
            StageOcEdit(leaf.Path, leaf.Type, rec.Trim());
            applied++;
        }
        OcSelectedPath.Text = LocalizationService.Lf(
            isIntel ? "已套用 Intel 推荐值到 {0} 个字段（暂未保存，点「保存全部修改」写回）。"
                    : "已套用 AMD 推荐值到 {0} 个字段（暂未保存，点「保存全部修改」写回）。", applied);
        RenderOcCategoryForm(_ocActiveCategory);
        SyncPendingUi();
    }

    private static IEnumerable<OcNode> EnumerateLeaves(OcNode root)
    {
        if (root.IsLeaf) { yield return root; yield break; }
        foreach (var c in root.Children)
            foreach (var leaf in EnumerateLeaves(c))
                yield return leaf;
    }

    // ===================== 在线驱动（整合原「可选驱动」下载能力）=====================

    private void RenderKextPanel(JsonElement snapshot)
    {
        OcKextHost.Children.Clear();
        if (!snapshot.TryGetProperty("optional_drivers", out var drivers) ||
            drivers.ValueKind != JsonValueKind.Array || drivers.GetArrayLength() == 0)
        {
            OcKextStatus.Text = LocalizationService.L("当前配置没有可在线安装的驱动列表。");
            return;
        }
        foreach (var item in drivers.EnumerateArray())
        {
            var key = item.TryGetProperty("key", out var k) && k.ValueKind == JsonValueKind.String ? k.GetString() ?? "" : "";
            if (string.IsNullOrWhiteSpace(key)) continue;
            var note = item.TryGetProperty("note", out var n) && n.ValueKind == JsonValueKind.String ? n.GetString() ?? "" : "";
            var installed = item.TryGetProperty("installed", out var ins) && ins.ValueKind == JsonValueKind.True;
            var enabled = item.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True;
            var label = (installed ? key + "  ✓" + LocalizationService.L("已安装") : key + "  [" + LocalizationService.L("未安装") + "]")
                        + (string.IsNullOrWhiteSpace(note) ? "" : " — " + note);
            OcKextHost.Children.Add(new CheckBox
            {
                Content = label, Tag = key, IsChecked = enabled, FontSize = 12,
                HorizontalAlignment = HorizontalAlignment.Left,
            });
        }
        OcKextStatus.Text = LocalizationService.Lf("共 {0} 个可选驱动，勾选后点「下载并安装选中驱动」。", drivers.GetArrayLength());
    }

    private async void BtnKextApply_Click(object sender, RoutedEventArgs e)
    {
        var dir = EfiEditPathBox.Text?.Trim();
        if (string.IsNullOrWhiteSpace(dir) || !_efiEditLoaded)
        {
            OcKextStatus.Text = LocalizationService.L("请先加载 EFI 配置。");
            return;
        }
        var chosen = new Dictionary<string, bool>();
        foreach (var el in OcKextHost.Children)
            if (el is CheckBox cb && cb.Tag is string key)
                chosen[key] = cb.IsChecked == true;
        if (chosen.Count == 0)
        {
            OcKextStatus.Text = LocalizationService.L("没有可安装的驱动。");
            return;
        }

        BtnKextApply.IsEnabled = false;
        OcTreeRing.IsActive = true;
        OcKextStatus.Text = LocalizationService.L("正在下载并安装所选驱动…");
        try
        {
            var patch = JsonSerializer.Serialize(new { optional_drivers = chosen });
            var json = await EngineRunner.RunEfiEditorAsync("save", dir, patch, log: new Progress<string>(EfiEditLog));
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            string List(string name) => root.TryGetProperty(name, out var a) && a.ValueKind == JsonValueKind.Array
                ? string.Join("、", a.EnumerateArray().Select(x => x.GetString())) : "";
            var installed = List("installed_optional_drivers");
            var failed = List("failed_optional_drivers");
            var missing = List("missing_optional_drivers");
            OcKextStatus.Text = LocalizationService.Lf("已安装：{0}", installed)
                + (string.IsNullOrWhiteSpace(failed) ? "" : "\n" + LocalizationService.Lf("失败：{0}", failed))
                + (string.IsNullOrWhiteSpace(missing) ? "" : "\n" + LocalizationService.Lf("需手动放入：{0}", missing));
            EfiEditLog(OcKextStatus.Text);
            await ReloadEfiEditAsync();
            await LoadOcTreeAsync(dir);
        }
        catch (Exception ex)
        {
            OcKextStatus.Text = LocalizationService.L("安装失败：") + ex.Message;
            EfiEditLog(OcKextStatus.Text);
        }
        finally
        {
            OcTreeRing.IsActive = false;
            BtnKextApply.IsEnabled = true;
        }
    }
}
