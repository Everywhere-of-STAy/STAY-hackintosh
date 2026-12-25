using System.Xml.Linq;

namespace StayHackintosh.Services;

/// <summary>健康自检的严重程度。Ok=已符合推荐值，Info=需按场景判断，Warning=大概率导致启动失败，Error=无法检查。</summary>
public enum HealthSeverity { Ok, Info, Warning, Error }

/// <summary>一条自检结论。</summary>
public sealed record HealthIssue(HealthSeverity Severity, string Title, string Detail, string? FixHint = null);

/// <summary>
/// 对已生成的 OpenCore config.plist 做只读健康自检。
///
/// 检查项严格对齐 engine/STAY_efi/config.py 的 harden_config()：只核对「卡 EB / EXITBS / 恢复镜像 root_hash」
/// 这几个反复出问题的关键点，不重复 STAY 引擎的全部兼容性判定，也不给「AMD 必须禁用 WhateverGreen」
/// 这类已被证明错误的建议（NootRX 与 WEG 同时启用属于客观冲突，仍会提示）。
///
/// 只读：不修改 EFI 的任何文件，仅给出检查建议。
/// </summary>
public static class EfiHealthCheckService
{
    private const string BootGuid = "7C436110-AB2A-4BBB-A880-FE41995C9F82";

    /// <summary>入口：从 EFI 根目录（或 OC 目录）里找 config.plist 并逐项检查。</summary>
    public static List<HealthIssue> Check(string efiDir)
    {
        var issues = new List<HealthIssue>();
        var config = FindConfig(efiDir);
        if (config == null)
        {
            issues.Add(new HealthIssue(HealthSeverity.Error, "找不到 config.plist",
                $"在 {efiDir} 及其 OC 子目录下没有找到 config.plist。",
                "请确认选择的是 EFI 根目录，或先完成一次 EFI 生成。"));
            return issues;
        }

        Dictionary<string, object?> root;
        try
        {
            var doc = XDocument.Load(config);
            var dict = doc.Root?.Elements().FirstOrDefault(e => e.Name.LocalName == "dict");
            if (dict == null) throw new InvalidDataException("plist 根节点没有 dict");
            root = ParseDict(dict);
        }
        catch (Exception ex)
        {
            issues.Add(new HealthIssue(HealthSeverity.Error, "config.plist 解析失败",
                $"{config}：{ex.Message}",
                "文件可能已损坏或被截断，建议重新生成 EFI。"));
            return issues;
        }

        issues.Add(new HealthIssue(HealthSeverity.Ok, "配置文件已读取", $"{config}"));

        // 1) 安全启动：STAY 引擎有时会把 SecureBootModel 设成 Default，装机阶段会校验恢复镜像 root_hash → 卡 EB。
        var sbm = Get(root, "Misc", "Security", "SecureBootModel") as string;
        issues.Add(string.Equals(sbm, "Disabled", StringComparison.OrdinalIgnoreCase)
            ? new HealthIssue(HealthSeverity.Ok, "SecureBootModel", $"当前值：{sbm}（装机阶段推荐）")
            : new HealthIssue(HealthSeverity.Warning, "SecureBootModel 可能卡 EB",
                $"当前值：{sbm ?? "（未设置）"}，装机阶段应为 Disabled。",
                "请手动把 Misc>Security>SecureBootModel 改为 Disabled（改前先备份 config.plist）。"));

        // 2) DmgLoading 必须与 SBM 联动：这才是引擎 config_prodigy.py / stick.py 的实际规则。
        //    旧标准（无脑要求 Signed）与引擎冲突——引擎在 SBM=Disabled 时生成 Any，
        //    是为了避免 OpenCore 校验恢复镜像 OS.dmg.root_hash 卡 EXITBS:START / Err(0xE)
        //    （用户实机修复，守卫 _regression_boot.py 明令不可改回 Signed）。
        //    因此按组合判定：Disabled↔Any、Default↔Signed 都为通过，错配才警告。
        var dmg = Get(root, "Misc", "Security", "DmgLoading") as string;
        bool sbmDisabled = string.Equals(sbm, "Disabled", StringComparison.OrdinalIgnoreCase);
        bool dmgAny = string.Equals(dmg, "Any", StringComparison.OrdinalIgnoreCase);
        bool dmgSigned = string.Equals(dmg, "Signed", StringComparison.OrdinalIgnoreCase);
        bool dmgCompatible = (sbmDisabled && dmgAny) || (!sbmDisabled && dmgSigned);
        issues.Add(dmgCompatible
            ? new HealthIssue(HealthSeverity.Ok, "DmgLoading 与 SBM 联动",
                $"当前值：SBM={sbm ?? "（未设置）"}，DmgLoading={dmg}（组合正确）。")
            : new HealthIssue(HealthSeverity.Warning, "DmgLoading 与 SecureBootModel 不匹配",
                $"当前值：SBM={sbm ?? "（未设置）"}，DmgLoading={dmg ?? "（未设置）"}；" +
                "SBM=Disabled 时应为 Any，SBM=Default 时应为 Signed，否则恢复镜像校验会卡 EXITBS。",
                "请按 SBM 联动修正：Disabled→Any、Default→Signed（改前先备份 config.plist）。"));

        // 3) 固件 NVRAM 里曾残留过 Default 时，boot.efi 会覆盖 config 的 Disabled。
        //    STAY 引擎只清 csr-active-config，从不清 secure-boot-model，所以必须显式检查。
        var deleteList = Get(root, "NVRAM", "Delete", BootGuid) as List<object?>;
        var clearsSbm = deleteList?.Any(x => string.Equals(x as string, "secure-boot-model", StringComparison.OrdinalIgnoreCase)) == true;
        issues.Add(clearsSbm
            ? new HealthIssue(HealthSeverity.Ok, "NVRAM 清理 secure-boot-model", "已在 NVRAM>Delete 中声明，可覆盖固件残留。")
            : new HealthIssue(HealthSeverity.Warning, "固件可能覆盖安全启动设置",
                "NVRAM>Delete 未包含 secure-boot-model；若之前用其他 EFI 启过机，固件残留会重新开启 root_hash 校验。",
                "请在 NVRAM>Delete 的 7C436110-AB2A-4BBB-A880-FE41995C9F82 节点补上 secure-boot-model；仍卡 EB 时到 BIOS 里重置一次 NVRAM。"));

        // 4) 官方文档针对 EB|LD:OFS Err(0xE) 的明确修复项。
        issues.Add(IsTrue(Get(root, "UEFI", "APFS", "JumpstartHotPlug"))
            ? new HealthIssue(HealthSeverity.Ok, "JumpstartHotPlug", "已开启（Err(0xE) 官方修复项）。")
            : new HealthIssue(HealthSeverity.Warning, "JumpstartHotPlug 未开启",
                "UEFI>APFS>JumpstartHotPlug 关闭时可能出现 EB|LD:OFS Err(0xE)。",
                "请手动把该项改为 True。"));

        // 5) 官方针对 EXITBS 的启动输出修复项。
        issues.Add(IsTrue(Get(root, "UEFI", "Output", "ProvideConsoleGop"))
            ? new HealthIssue(HealthSeverity.Ok, "ProvideConsoleGop", "已开启（EXITBS 官方修复项）。")
            : new HealthIssue(HealthSeverity.Warning, "ProvideConsoleGop 未开启",
                "UEFI>Output>ProvideConsoleGop 关闭时部分固件会卡在 EXITBS。",
                "请手动把该项改为 True。"));

        // 6) STAY 引擎对「台式机 Intel 核显 + DVI/HDMI」会自动加 -igfxvesa，强制 VESA 丢失加速。
        //    安装期有人临时加它绕过花屏，所以只提示、不判为失败。
        var bootArgs = Get(root, "NVRAM", "Add", BootGuid, "boot-args") as string ?? "";
        if (bootArgs.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries)
            .Any(a => string.Equals(a, "-igfxvesa", StringComparison.OrdinalIgnoreCase)))
            issues.Add(new HealthIssue(HealthSeverity.Info, "boot-args 含 -igfxvesa",
                "当前 boot-args：" + bootArgs,
                "它会强制 VESA 帧缓冲、丢失核显加速。若只为临时绕过安装期花屏可保留，进系统前建议移除。"));
        else
            issues.Add(new HealthIssue(HealthSeverity.Ok, "boot-args 无 -igfxvesa", "未发现残留的 VESA 强制参数。"));

        // 7) kext 层面的客观冲突与依赖（不是「AMD 一律禁 WEG」）。
        var kexts = Get(root, "Kernel", "Add") as List<object?>;
        var enabled = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var missingFiles = new List<string>();
        foreach (var item in kexts ?? new List<object?>())
        {
            if (item is not Dictionary<string, object?> kext) continue;
            var path = kext.TryGetValue("BundlePath", out var bp) ? bp as string ?? "" : "";
            if (!IsTrue(kext.TryGetValue("Enabled", out var en) ? en : null)) continue;
            var name = Path.GetFileName(path.TrimEnd('/'));
            if (name.Length > 0) enabled.Add(name);

            // BundlePath 相对 config.plist 所在的 OC 目录（通常相对 OC/Kexts，如 "Lilu.kext"）。
            // 关键：必须以 config 的实际父目录为基准，而不是用户传入的 efiDir——
            // 引擎产出结构是「输出目录/EFI/OC/config.plist」，用户选的是「输出目录」，
            // 若按 efiDir\OC\Kexts 拼会少一层 EFI，导致所有 kext 误报缺失。
            var rel = path.Replace('/', Path.DirectorySeparatorChar).TrimStart(Path.DirectorySeparatorChar);
            var ocDir = Path.GetDirectoryName(config) ?? efiDir;
            var kextsDir = Path.Combine(ocDir, "Kexts");
            var full = Path.Combine(kextsDir, rel);
            // 兼容 BundlePath 已自带 Kexts/ 前缀的写法（此时 full 会变成 Kexts/Kexts/...）。
            var alt = Path.Combine(ocDir, rel);
            var found = Directory.Exists(full) || File.Exists(full) || Directory.Exists(alt) || File.Exists(alt);
            if (path.Length > 0 && !found)
                missingFiles.Add(path);
        }

        var hasNootRx = enabled.Any(n => n.StartsWith("NootRX", StringComparison.OrdinalIgnoreCase));
        var hasTurboApu = enabled.Any(n => n.StartsWith("TurboAPU", StringComparison.OrdinalIgnoreCase));
        var hasWeg = enabled.Any(n => n.StartsWith("WhateverGreen", StringComparison.OrdinalIgnoreCase));
        if (hasNootRx && hasWeg)
            issues.Add(new HealthIssue(HealthSeverity.Warning, "显卡驱动冲突：NootRX 与 WhateverGreen 同时启用",
                "两者都是显卡加速 kext，同时启用会冲突；AMD RDNA2（RX 6000 系）用 NootRX，Intel 核显/NVIDIA 用 WhateverGreen。",
                "到「EFI 编辑」页按需禁用其中一个。注意：AMD 跑 macOS 26 新版并不需要一律禁用 WhateverGreen，只在这两者同时出现时才需处理。"));
        else if (hasTurboApu && hasWeg)
            issues.Add(new HealthIssue(HealthSeverity.Warning, "显卡驱动冲突：TurboAPU 与 WhateverGreen 同时启用",
                "TurboAPU 官方要求移除 WhateverGreen 等冲突驱动，两者同时加载会导致 AMD Vega APU 图形异常。",
                "到「EFI 编辑」页禁用 WhateverGreen，保留 Lilu → TurboAPU → AppleALC 的加载顺序。"));
        else
            issues.Add(new HealthIssue(HealthSeverity.Ok, "显卡驱动无冲突",
                hasNootRx ? "启用 NootRX。" : hasTurboApu ? "启用 TurboAPU。" : hasWeg ? "启用 WhateverGreen。" : "未启用 NootRX / TurboAPU / WhateverGreen。"));

        var needsLilu = new[] { "WhateverGreen", "TurboAPU", "AppleALC", "VirtualSMC", "RestrictEvents", "NVMeFix", "AirportBrcmFixup" }
            .Any(prefix => enabled.Any(n => n.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)));
        if (needsLilu && !enabled.Any(n => n.StartsWith("Lilu", StringComparison.OrdinalIgnoreCase)))
            issues.Add(new HealthIssue(HealthSeverity.Warning, "Lilu 依赖缺失",
                "已启用依赖 Lilu 的 kext，但 Lilu.kext 未启用；这些驱动不会工作。",
                "到「EFI 编辑」页启用 Lilu.kext；若 EFI 里没有该文件，需重新生成 EFI。"));
        else
            issues.Add(new HealthIssue(HealthSeverity.Ok, "Lilu 依赖检查", "已启用的 kext 依赖满足。"));

        if (missingFiles.Count > 0)
            issues.Add(new HealthIssue(HealthSeverity.Info, "部分 kext 文件未在 EFI 中找到",
                string.Join("、", missingFiles.Take(8)) + (missingFiles.Count > 8 ? $" 等 {missingFiles.Count} 项" : ""),
                "若这些 kext 确实不需要可忽略；否则重新生成 EFI 以补齐文件。"));
        else
            issues.Add(new HealthIssue(HealthSeverity.Ok, "kext 文件完整性", "已启用的 kext 文件都能在 EFI 中找到。"));

        return issues;
    }

    /// <summary>支持传入输出根目录、EFI 目录或 OC 目录。</summary>
    private static string? FindConfig(string dir)
    {
        if (string.IsNullOrWhiteSpace(dir) || !Directory.Exists(dir)) return null;
        // 按引擎实际产出结构优先查找，避免递归时误命中「备份」目录里的旧 config。
        string[] candidates =
        {
            Path.Combine(dir, "EFI", "OC", "config.plist"), // 输出根目录（默认场景）
            Path.Combine(dir, "OC", "config.plist"),        // EFI 目录
            Path.Combine(dir, "config.plist")               // OC 目录
        };
        foreach (var c in candidates)
            if (File.Exists(c)) return c;
        return Directory.EnumerateFiles(dir, "config.plist", SearchOption.AllDirectories)
            .FirstOrDefault(p => !p.Contains("-备份-", StringComparison.OrdinalIgnoreCase));
    }

    // OpenCore 的 Enabled 标准是 <true/>，但有的 config 写成整数 1 或字符串 "true"，一并兼容。
    private static bool IsTrue(object? value) => value switch
    {
        bool b => b,
        int n => n != 0,
        string s => string.Equals(s, "true", StringComparison.OrdinalIgnoreCase) || s == "1",
        _ => false
    };

    /// <summary>按 plist 的 key/dict 交替结构解析成字典；array 解析成列表，其余按标量解析。</summary>
    private static Dictionary<string, object?> ParseDict(XElement dict)
    {
        // 键名大小写不敏感：NVRAM 的 GUID 键有人写成小写，Ordinal 会导致找不到而误报。
        var result = new Dictionary<string, object?>(StringComparer.OrdinalIgnoreCase);
        var children = dict.Elements().ToList();
        for (var i = 0; i + 1 < children.Count; i += 2)
        {
            if (children[i].Name.LocalName != "key") continue;
            result[children[i].Value] = ParseValue(children[i + 1]);
        }
        return result;
    }

    private static object? ParseValue(XElement e) => e.Name.LocalName switch
    {
        "dict" => ParseDict(e),
        "array" => e.Elements().Select(ParseValue).ToList(),
        "true" => true,
        "false" => false,
        "integer" => int.TryParse(e.Value, out var n) ? n : e.Value,
        "real" => double.TryParse(e.Value, out var r) ? r : e.Value,
        _ => e.Value // string / data / date 都以文本参与比较，本项目只用到 string
    };

    private static object? Get(Dictionary<string, object?> dict, params string[] path)
    {
        object? current = dict;
        foreach (var key in path)
        {
            if (current is not Dictionary<string, object?> level) return null;
            if (!level.TryGetValue(key, out current)) return null;
        }
        return current;
    }
}
