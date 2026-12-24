using System.Text.Json;
using System.Text.Json.Serialization;
using StayHackintosh.Services;

namespace StayHackintosh.Models;

/// <summary>
/// STAY 独立 EFI 引擎的判定结果，对应 <c>python engine/STAY_efi/cli.py analyze|build --json</c> 的输出。
///
/// 所有兼容性、SMBIOS、kext、ACPI 补丁结论都由独立引擎给出；
/// 本程序只负责把结论读出来展示，保证「界面看到的」与「实际生成的 EFI」是同一份结论。
/// </summary>
public sealed class EnginePlan
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    /// <summary>analyzed 或 built。</summary>
    [JsonPropertyName("stage")]
    public string Stage { get; set; } = "";

    /// <summary>本次 EFI 实际使用的 OpenCore 版本（生成后回填）。</summary>
    [JsonPropertyName("opencore_version")]
    public string OpenCoreVersion { get; set; } = "";

    [JsonPropertyName("opencore_build")]
    public string OpenCoreBuild { get; set; } = "";

    /// <summary>Darwin 版本号，例如 "21.99.99" 表示 macOS 12 Monterey。</summary>
    [JsonPropertyName("macos_version")]
    public string MacOsVersion { get; set; } = "";

    [JsonPropertyName("macos_name")]
    public string MacOsName { get; set; } = "";

    /// <summary>CPU/设备共同支持的 Darwin 区间 [最高, 最低]。</summary>
    [JsonPropertyName("native_range")]
    public List<string> NativeRange { get; set; } = new();

    /// <summary>需要 OpenCore Legacy Patcher 才能达到的区间，空表示不需要。</summary>
    [JsonPropertyName("oclp_range")]
    public List<string> OclpRange { get; set; } = new();

    [JsonPropertyName("suggested_version")]
    public string SuggestedVersion { get; set; } = "";

    /// <summary>STAY EFI 引擎菜单里可选的版本清单（含是否需要 OCLP）。</summary>
    [JsonPropertyName("versions")]
    public List<MacOsOption> Versions { get; set; } = new();

    [JsonPropertyName("smbios")]
    public string Smbios { get; set; } = "";

    [JsonPropertyName("needs_oclp")]
    public bool NeedsOclp { get; set; }

    /// <summary>被 STAY 引擎关掉的设备（例如与所选 GPU 冲突的核显）。</summary>
    [JsonPropertyName("disabled_devices")]
    public List<string> DisabledDevices { get; set; } = new();

    [JsonPropertyName("devices")]
    public List<DeviceVerdict> Devices { get; set; } = new();

    [JsonPropertyName("kexts")]
    public List<string> Kexts { get; set; } = new();

    [JsonPropertyName("acpi_patches")]
    public List<string> AcpiPatches { get; set; } = new();

    [JsonPropertyName("report")]
    public string Report { get; set; } = "";

    /// <summary>必须进入 macOS 安装的驱动下载清单，来自引擎Scripts/extra_drivers/gpu.py。</summary>
    [JsonPropertyName("system_drivers")]
    public List<SystemDriverInfo> SystemDrivers { get; set; } = new();

    [JsonPropertyName("acpi")]
    public string Acpi { get; set; } = "";

    [JsonPropertyName("result_dir")]
    public string ResultDir { get; set; } = "";

    [JsonPropertyName("efi_dir")]
    public string EfiDir { get; set; } = "";

    // ── STAY 引擎主菜单的自定义选项 ──────────────────────────────────────────
    // 清单里的 checked/status 全部来自 STAY 引擎，本程序不自己判断该选什么。

    [JsonPropertyName("kext_options")]
    public List<KextOption> KextOptions { get; set; } = new();

    [JsonPropertyName("acpi_options")]
    public List<AcpiOption> AcpiOptions { get; set; } = new();

    [JsonPropertyName("smbios_options")]
    public List<SmbiosOption> SmbiosOptions { get; set; } = new();

    [JsonPropertyName("custom_smbios")]
    public string CustomSmbios { get; set; } = "";

    /// <summary>引擎施加用户自定义之前的推荐基线，供界面区分「引擎推荐」与「用户改动」。</summary>
    [JsonPropertyName("custom_baseline")]
    public CustomBaseline CustomBaseline { get; set; } = new();

    [JsonPropertyName("custom_applied")]
    public CustomApplied CustomApplied { get; set; } = new();

    [JsonPropertyName("device_choices")]
    public Dictionary<string, string> DeviceChoices { get; set; } = new();

    /// <summary>STAY 引擎主动问过的问题和当前回答，用于让界面复现它弹出的设备组合选择。</summary>
    [JsonPropertyName("answers")]
    public List<PromptAnswer> Answers { get; set; } = new();

    /// <summary>STAY 引擎自己打印出来的选择项（设备组合、网卡/显卡驱动、音频方案等）。</summary>
    [JsonPropertyName("choice_options")]
    public List<ChoiceOptionGroup> ChoiceOptions { get; set; } = new();

    [JsonPropertyName("error")]
    public string Error { get; set; } = "";

    // ── 展示用的派生属性 ────────────────────────────────────────────────────

    [JsonIgnore]
    public string MacOsDisplay => string.IsNullOrWhiteSpace(MacOsName)
        ? (MacOsVersion == "" ? "（未选择）" : $"Darwin {MacOsVersion}")
        : $"{MacOsName}（Darwin {MacOsVersion}）";

    [JsonIgnore]
    public string NativeRangeText => NativeRange.Count >= 2
        ? $"{NameOf(NativeRange[0])} ~ {NameOf(NativeRange[1])}"
        : "由 STAY EFI 引擎判定";

    [JsonIgnore]
    public string OclpRangeText => OclpRange.Count >= 2
        ? $"{NameOf(OclpRange[0])} ~ {NameOf(OclpRange[1])}"
        : "不需要";

    [JsonIgnore]
    // 已禁用的设备不再参与安装，不能因为它"不支持"就把整台机器判成不可安装。
    // 截图里 MuMu 虚拟显卡 / RX 9060 XT 都已 [已禁用]，却仍顶着红色"存在不受支持的设备"。
    public bool HasBlockingDevice => Devices.Any(d => d.Enabled && d.Unsupported);

    [JsonIgnore]
    public string Summary => Devices.Count == 0
        ? "未取得判定结果"
        : $"启用 {Devices.Count(d => d.Enabled)} 个设备 · 禁用 {Devices.Count(d => !d.Enabled)} 个 · {Kexts.Count} 个 kext";

    /// <summary>把 Darwin 主版本号换成菜单里的名字。</summary>
    public string NameOf(string darwin)
    {
        var major = darwin.Split('.').FirstOrDefault() ?? darwin;
        var hit = Versions.FirstOrDefault(v => v.Darwin == major || v.Darwin == darwin);
        return hit?.Name ?? $"Darwin {darwin}";
    }
}

public sealed class MacOsOption
{
    [JsonPropertyName("darwin")]
    public string Darwin { get; set; } = "";

    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("requires_oclp")]
    public bool RequiresOclp { get; set; }

    public override string ToString() => RequiresOclp ? $"{Name}（需 OCLP）" : Name;
}

public sealed class GpuDriverPackage
{
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("url")] public string Url { get; set; } = "";
    [JsonPropertyName("sha256")] public string? Sha256 { get; set; }
}

/// <summary>进系统才能装的驱动：包不能注入 EFI，下载后拷到目标 Mac 安装。</summary>
public sealed class SystemDriverInfo
{
    [JsonPropertyName("key")] public string Key { get; set; } = "";
    [JsonPropertyName("title")] public string Title { get; set; } = "";
    [JsonPropertyName("project")] public string Project { get; set; } = "";

    /// <summary>为什么这个驱动不能只靠 EFI。</summary>
    [JsonPropertyName("why")] public string Why { get; set; } = "";

    [JsonPropertyName("package")] public GpuDriverPackage Package { get; set; } = new();

    /// <summary>一个驱动可能需要多个文件（如 NullMoth 主包 + GPU 固件 .run）。</summary>
    [JsonPropertyName("packages")] public List<GpuDriverPackage> Packages { get; set; } = new();
    [JsonPropertyName("install")] public List<string> Install { get; set; } = new();
    [JsonPropertyName("note")] public string Note { get; set; } = "";

    /// <summary>当前硬件是否命中该驱动；仅作提示，所有包都可下载。</summary>
    [JsonPropertyName("matched")] public bool Matched { get; set; }

    /// <summary>同类驱动里的最优方案（推荐安装这一个）。</summary>
    [JsonPropertyName("recommended")] public bool Recommended { get; set; }

    /// <summary>已被更优同类驱动替代，无需重复安装。</summary>
    [JsonPropertyName("superseded")] public bool Superseded { get; set; }

    [JsonIgnore]
    public IReadOnlyList<GpuDriverPackage> AllPackages =>
        Packages.Count > 0 ? Packages : new[] { Package };

    [JsonIgnore]
    public string MatchText => Matched ? LocalizationService.L("当前硬件命中") : LocalizationService.L("通用下载");
}

/// <summary>单个设备的兼容性结论，来自 STAY EFI 引擎写进硬件报告的 Compatibility 字段。</summary>
public sealed class DeviceVerdict
{
    [JsonPropertyName("group")]
    public string Group { get; set; } = "";

    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("device_type")]
    public string DeviceType { get; set; } = "";

    [JsonPropertyName("device_id")]
    public string DeviceId { get; set; } = "";

    /// <summary>[最高, 最低] Darwin 版本。</summary>
    [JsonPropertyName("compat")]
    public List<string> Compat { get; set; } = new();

    [JsonPropertyName("oclp")]
    public List<string> Oclp { get; set; } = new();

    /// <summary>STAY EFI 引擎自己打印的措辞，例如 "Up to macOS Tahoe 26"。</summary>
    [JsonPropertyName("text")]
    public string Text { get; set; } = "";

    /// <summary>enabled / disabled。</summary>
    [JsonPropertyName("status")]
    public string Status { get; set; } = "";

    /// <summary>引擎判定是否存在可用路径（原生/第三方驱动/OCLP/仿冒）。旧版 JSON 缺省视为 true。</summary>
    [JsonPropertyName("supported")]
    public bool Supported { get; set; } = true;

    /// <summary>native / driver / oclp / spoof / unsupported。</summary>
    [JsonPropertyName("support_kind")]
    public string SupportKind { get; set; } = "";

    /// <summary>设备是否通过 DeviceProperties 仿冒（Skylake 核显 / AMD Lexa 等）获得支持。</summary>
    [JsonPropertyName("spoof")]
    public bool Spoof { get; set; }

    [JsonIgnore]
    public bool Enabled => !string.Equals(Status, "disabled", StringComparison.OrdinalIgnoreCase);

    [JsonIgnore]
    public bool HasOclp => Oclp.Count >= 2;

    /// <summary>OCLP 可修补或仿冒可驱动的设备算受支持，不能计入「不受支持设备」。</summary>
    [JsonIgnore]
    public bool HasSupportPath =>
        Spoof ||
        string.Equals(SupportKind, "spoof", StringComparison.OrdinalIgnoreCase) ||
        string.Equals(SupportKind, "oclp", StringComparison.OrdinalIgnoreCase) ||
        string.Equals(SupportKind, "driver", StringComparison.OrdinalIgnoreCase) ||
        (!string.Equals(SupportKind, "unsupported", StringComparison.OrdinalIgnoreCase) &&
         (HasOclp ||
          Text.Contains("仿冒", StringComparison.Ordinal) ||
          Text.Contains("spoof", StringComparison.OrdinalIgnoreCase) ||
          Text.Contains("OCLP", StringComparison.OrdinalIgnoreCase)));

    [JsonIgnore]
    public bool Unsupported =>
        !HasSupportPath && (
            !Supported ||
            string.Equals(SupportKind, "unsupported", StringComparison.OrdinalIgnoreCase) ||
            Text.Contains("Unsupported", StringComparison.OrdinalIgnoreCase) ||
            Text.Contains("Unchecked", StringComparison.OrdinalIgnoreCase) ||
            Text.Contains("不受支持", StringComparison.Ordinal));

    /// <summary>逐设备判定里显示的支持路径徽标；原生支持不显示。</summary>
    [JsonIgnore]
    public string SupportBadge =>
        string.Equals(SupportKind, "spoof", StringComparison.OrdinalIgnoreCase) ? LocalizationService.L("仿冒") :
        string.Equals(SupportKind, "oclp", StringComparison.OrdinalIgnoreCase) ? LocalizationService.L("OCLP") :
        string.Equals(SupportKind, "driver", StringComparison.OrdinalIgnoreCase) ? LocalizationService.L("第三方驱动") :
        string.Equals(SupportKind, "unsupported", StringComparison.OrdinalIgnoreCase) ? LocalizationService.L("不受支持") : "";

    public string StatusText => Enabled ? LocalizationService.L("启用") : LocalizationService.L("已禁用");
}

public sealed class PromptAnswer
{
    [JsonPropertyName("prompt")] public string Prompt { get; set; } = "";
    [JsonPropertyName("answer")] public string Answer { get; set; } = "";
}

/// <summary>STAY 引擎「4. Customize Kexts」里的一个候选项，字段全部来自引擎。</summary>
public sealed class KextOption
{
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("description")] public string Description { get; set; } = "";
    [JsonPropertyName("category")] public string Category { get; set; } = "";
    [JsonPropertyName("checked")] public bool Checked { get; set; }
    [JsonPropertyName("required")] public bool Required { get; set; }
    [JsonPropertyName("status")] public string Status { get; set; } = "";

    [JsonIgnore]
    public string StatusText => Status switch
    {
        "required" => "必需",
        "selected" => "已选",
        "force_loaded" => "强制载入",
        "available" => "可选",
        "force_available" => "可强制载入",
        "not_needed" => "此系统不需要",
        "requires_newer" => "需要更新的系统",
        _ => Status
    };

    public override string ToString() => Name;
}

/// <summary>STAY 引擎「3. Customize ACPI Patch」里的一个候选项。</summary>
public sealed class AcpiOption
{
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("description")] public string Description { get; set; } = "";
    [JsonPropertyName("checked")] public bool Checked { get; set; }

    public override string ToString() => Name;
}

/// <summary>STAY 引擎「5. Customize SMBIOS Model」里的一个机型。</summary>
public sealed class SmbiosOption
{
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("cpu")] public string Cpu { get; set; } = "";
    [JsonPropertyName("generation")] public string Generation { get; set; } = "";
    [JsonPropertyName("discrete_gpu")] public string DiscreteGpu { get; set; } = "";
    [JsonPropertyName("supported")] public bool Supported { get; set; }
    [JsonPropertyName("laptop")] public bool Laptop { get; set; }

    public override string ToString() => string.IsNullOrWhiteSpace(Generation)
        ? $"{Name} · {Cpu}"
        : $"{Name} · {Generation} · {Cpu}";
}

/// <summary>STAY 引擎菜单里的一个"选择"：候选来自它自己打印的文字，界面照着画。</summary>
public sealed class ChoiceOptionGroup
{
    [JsonPropertyName("key")] public string Key { get; set; } = "";
    [JsonPropertyName("title")] public string Title { get; set; } = "";
    [JsonPropertyName("prompt")] public string Prompt { get; set; } = "";
    [JsonPropertyName("answer")] public string Answer { get; set; } = "";
    [JsonPropertyName("options")] public List<ChoiceOption> Options { get; set; } = new();
}

public sealed class ChoiceOption
{
    [JsonPropertyName("value")] public string Value { get; set; } = "";
    [JsonPropertyName("label")] public string Label { get; set; } = "";
    [JsonPropertyName("detail")] public string Detail { get; set; } = "";

    public string Display => string.IsNullOrWhiteSpace(Detail) ? Label : Label + "  ·  " + Detail;

    public override string ToString() => Display;
}

/// <summary>引擎在应用用户自定义之前算出的推荐值；界面的 initial 基线只能取自它。</summary>
public sealed class CustomBaseline
{
    [JsonPropertyName("smbios")] public string Smbios { get; set; } = "";
    [JsonPropertyName("kexts")] public Dictionary<string, bool> Kexts { get; set; } = new();
    [JsonPropertyName("acpi_patches")] public Dictionary<string, bool> AcpiPatches { get; set; } = new();
}

/// <summary>引擎确认已经应用的选择，界面据此显示"实际生效"的提示。</summary>
public sealed class CustomApplied
{
    [JsonPropertyName("kexts")] public List<AppliedToggle> Kexts { get; set; } = new();
    [JsonPropertyName("acpi_patches")] public List<AppliedToggle> AcpiPatches { get; set; } = new();
    [JsonPropertyName("skipped")] public List<string> Skipped { get; set; } = new();

    [JsonIgnore]
    public int Count => Kexts.Count + AcpiPatches.Count;
}

public sealed class AppliedToggle
{
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("checked")] public bool IsChecked { get; set; }
}

/// <summary>
/// 界面 → 引擎的自定义选择。只写用户改过的项；没写的保持 STAY 引擎自己的判定。
/// 字段名与 engine/STAY_efi/cli.py 的 --options 一致。
/// </summary>
public sealed class EngineOptions
{
    [JsonPropertyName("smbios")] public string? Smbios { get; set; }

    [JsonPropertyName("kexts")] public Dictionary<string, bool> Kexts { get; set; } = new();

    [JsonPropertyName("acpi_patches")] public Dictionary<string, bool> AcpiPatches { get; set; } = new();

    [JsonPropertyName("device_choices")] public Dictionary<string, string> DeviceChoices { get; set; } = new();

    [JsonIgnore]
    public bool HasAny => !string.IsNullOrWhiteSpace(Smbios)
                          || Kexts.Count > 0
                          || AcpiPatches.Count > 0
                          || DeviceChoices.Count > 0;
}
