using System.Collections.Generic;

namespace StayHackintosh.Services;

/// <summary>
/// OpenCore config.plist 字段元数据目录。
/// 说明文字来自 OpenCore 官方参考手册（Configuration.pdf / oc.skk.moe 中文手册），
/// 推荐值来自 Dortania OpenCore Install Guide（现代 Intel 平台 / Ryzen 17h+）。
/// 用途：让 OC 编辑器像 OCAT 一样，为每个字段显示说明、类型化下拉、Intel/AMD 推荐值。
/// key 为未转义的逻辑路径，如 "Booter/Quirks/SetupVirtualMap"。
/// </summary>
public sealed class OcFieldMeta
{
    public string Label { get; init; } = "";
    public string Description { get; init; } = "";
    public string[] Options { get; init; } = System.Array.Empty<string>();
    public string IntelRec { get; init; } = "";
    public string AmdRec { get; init; } = "";
    public bool HasRec => !string.IsNullOrEmpty(IntelRec) || !string.IsNullOrEmpty(AmdRec);
}

public static class OcFieldCatalog
{
    private static readonly Dictionary<string, OcFieldMeta> Fields = Build();

    public static OcFieldMeta? Find(string logicalPath)
    {
        if (string.IsNullOrEmpty(logicalPath)) return null;
        return Fields.TryGetValue(logicalPath, out var m) ? m : null;
    }

    /// <summary>按字段说明兜底：即使目录里没有，也给一个类型说明，保证"每个选项都有说明"。</summary>
    public static string TypeHint(string type) => type switch
    {
        "bool" => "布尔值：勾选为 true，取消为 false。",
        "int" => "整数：填写十进制数值；部分字段用 -1 表示自动/禁用。",
        "real" => "小数：填写浮点数。",
        "string" => "文本：按 OpenCore 手册填写字符串。",
        "data" => "十六进制数据：填写 Base64 或 HEX（依字段而定）。",
        "date" => "日期：ISO 8601 格式，如 2026-01-01T12:00:00。",
        "dict" => "对象：展开后编辑里面的键。",
        "array" => "列表：可添加、删除、调整顺序。",
        _ => "",
    };

    private static Dictionary<string, OcFieldMeta> Build()
    {
        var d = new Dictionary<string, OcFieldMeta>(System.StringComparer.OrdinalIgnoreCase);
        void Add(string path, string desc, string[]? opts = null, string intel = "", string amd = "")
            => d[path] = new OcFieldMeta
            {
                Label = path[(path.LastIndexOf('/') + 1)..],
                Description = desc, Options = opts ?? System.Array.Empty<string>(),
                IntelRec = intel, AmdRec = amd,
            };
        string[] yn = { "true", "false" };

        // ---------------- Booter / Quirks ----------------
        const string B = "Booter/Quirks/";
        Add(B + "AvoidRuntimeDefrag", "修复 UEFI 运行时服务（日期、时间、NVRAM、电源控制等）的内存映射，几乎所有机器都需要。", yn, "true", "true");
        Add(B + "DevirtualiseMmio", "去除 MMIO 区域的虚拟映射，缩小被占用内存（Stolen Memory），扩大可用 KASLR slide 范围。Z390 / Ice Lake 需配合 ProtectUefiServices。", yn, "true", "false");
        Add(B + "EnableSafeModeSlide", "允许在安全模式（slide=）下使用自定义 slide 值。", yn, "true", "true");
        Add(B + "EnableWriteUnprotector", "从 CR0 寄存器移除写保护。与 RebuildAppleMemoryMap 通常二选一；新平台推荐用 RebuildAppleMemoryMap。", yn, "false", "false");
        Add(B + "ProtectMemoryRegions", "修正被错误映射为 MMIO 的内存区域类型；使用 coreboot 的 Chromebook 必需。", yn, "false", "false");
        Add(B + "ProtectUefiServices", "保护 UEFI 服务指针不被固件覆盖，避免破坏 DevirtualiseMmio / RebuildAppleMemoryMap。VMware、Z390、Ice Lake 常需开启。", yn, "true", "false");
        Add(B + "ProvideCustomSlide", "为低内存设备计算可用的 KASLR slide。若调试日志出现 “OCABC: Only N/256 slide values are usable!” 需开启。", yn, "true", "true");
        Add(B + "ProvideMaxSlide", "当更大的 KASLR slide 不可用时，手动提供最大值。", null, "0", "0");
        Add(B + "RebuildAppleMemoryMap", "生成与 macOS 兼容的内存映射表，替代 EnableWriteUnprotector。个别 OEM 笔记本固件会导致早期启动失败时需关闭。", yn, "true", "true");
        Add(B + "ResizeAppleGpuBars", "macOS 下缩小 GPU PCI BAR 的大小。0 表示启用缩放，-1 表示禁用；仅固件开启 Resizable BAR 时才需设 0。", new[] { "-1", "0" }, "-1", "-1");
        Add(B + "SetupVirtualMap", "修复 SetVirtualAddresses 对虚拟地址的调用。Skylake 及更新多数不需要；X570/B550/A520/TRx40 需关闭。", yn, "true", "false");
        Add(B + "SyncRuntimePermissions", "使内存属性表（MAT）与运行时权限对齐，配合 RebuildAppleMemoryMap 使用；Windows/Linux 双系统也需要。", yn, "true", "true");

        // ---------------- Kernel / Quirks ----------------
        const string K = "Kernel/Quirks/";
        Add(K + "AppleCpuPmCfgLock", "仅当 BIOS 无法关闭 CFG-Lock 时需要，且只适用于 Ivy Bridge 及更早平台。", yn, "false", "false");
        Add(K + "AppleXcpmCfgLock", "仅当 BIOS 无法关闭 CFG-Lock 时需要，适用于 Haswell 及更新平台。", yn, "true", "false");
        Add(K + "AppleXcpmExtraMsrs", "屏蔽 Pentium 及部分 Xeon 不支持的 MSR 访问。", yn, "false", "false");
        Add(K + "CustomSMBIOSGuid", "为 UpdateSMBIOSMode = Custom 做 GUID 补丁，通常仅戴尔笔记本需要。", yn, "false", "false");
        Add(K + "DisableIoMapper", "绕过 VT-d（IOMMU），比 dart=0 更优雅且可保持 SIP 开启；BIOS 无法关闭 VT-d 时使用。", yn, "true", "false");
        Add(K + "DisableIoMapperMapping", "禁用 IOMMU 中 PCI 桥设备内存的映射，解决 AppleVTD + 大内存时的网卡/雷雳问题；AMD 不需要。", yn, "false", "false");
        Add(K + "DisableLinkeditJettison", "让 Lilu 等插件无需 keepsyms=1 也能稳定工作。", yn, "true", "true");
        Add(K + "DisableRtcChecksum", "阻止 AppleRTC 写入主校验和；关机/重启后 BIOS 设置丢失或自动进安全模式时需要。", yn, "false", "false");
        Add(K + "ExtendBTFeatureFlags", "增强蓝牙连续互通（Continuity）支持，对非 Apple / 非 Fenvi 网卡有帮助。", yn, "false", "false");
        Add(K + "LapicKernelPanic", "禁用 LAPIC 中断导致的内核崩溃，惠普机器常需开启。", yn, "false", "false");
        Add(K + "LegacyCommpage", "为不支持 SSSE3 的老平台替换 64 位 commpage 的 bcopy 实现。", yn, "false", "false");
        Add(K + "PanicNoKextDump", "内核崩溃时阻止输出 kext 列表，便于阅读崩溃日志（10.13+）。", yn, "true", "true");
        Add(K + "PowerTimeoutKernelPanic", "修复 Catalina 及更新因设备电源状态变化超时导致的内核崩溃，典型如数字音频。", yn, "true", "true");
        Add(K + "ProvideCurrentCpuInfo", "向内核提供当前 CPU 信息：Intel 用于 Alder Lake 等非对称 SMP，AMD 提供 CPU 频率（Ryzen 必需）。", yn, "false", "true");
        Add(K + "SetApfsTrimTimeout", "设置 SSD 上 APFS 的 trim 超时（微秒），-1 表示默认。仅个别有问题的 SSD 需要调整。", null, "-1", "-1");
        Add(K + "XhciPortLimit", "解除 15 端口限制。不是 USB 修复的替代方案，应做 USB 映射；macOS 11.3+ 可能失效，升级前应关闭。", yn, "false", "false");

        // ---------------- Kernel / Emulate ----------------
        const string KE = "Kernel/Emulate/";
        Add(KE + "DummyPowerManagement", "虚拟电源管理，替代 NullCPUPowerManagement；AMD 全系必需（无原生电源管理）。", yn, "false", "true");
        Add(KE + "Cpuid1Data", "用于伪装 CPUID 的 16 字节数据（HEX），老平台跑新版 macOS 时使用。");
        Add(KE + "Cpuid1Mask", "与 Cpuid1Data 配合的掩码（HEX）。");

        // ---------------- Misc / Security ----------------
        const string S = "Misc/Security/";
        Add(S + "AllowNvramReset", "在选择器中显示“重置 NVRAM”选项。", yn, "true", "true");
        Add(S + "AllowSetDefault", "允许在选择器中用 Ctrl+Enter / Ctrl+Index 设置默认启动项。", yn, "true", "true");
        Add(S + "ApECID", "用于个性化安全启动的标识；当前安装器存在 bug，建议保留默认 0。", null, "0", "0");
        Add(S + "AuthRestart", "为 FileVault 2 启用认证重启（重启不再输密码），有安全风险，可选。", yn, "false", "false");
        Add(S + "BlacklistAppleUpdate", "阻止 Apple 固件更新包安装，避免破坏启动项顺序；Big Sur 起作为额外保护。", yn, "true", "true");
        Add(S + "DmgLoading", "DMG 镜像加载策略：Signed 只加载签名有效的镜像。", new[] { "Signed", "Any", "Disabled" }, "Signed", "Signed");
        Add(S + "EnablePassword", "启用启动选择器密码。", yn, "false", "false");
        Add(S + "ExposeSensitiveData", "显示更多调试信息（需 DEBUG 版 OpenCore）。", null, "6", "6");
        Add(S + "HaltLevel", "发生 halt 时使用的 CPU 停机级别。", null, "1073741824", "1073741824");
        Add(S + "ScanPolicy", "扫描策略：0 表示可见所有设备；非 0 会按位过滤（默认可能导致看不到 U 盘）。", null, "0", "0");
        Add(S + "SecureBootModel", "Apple 安全启动模型。安装阶段常用 Disabled；完成后可用 Default 让 OpenCore 按 SMBIOS 自动匹配。", new[] { "Disabled", "Default", "j137", "j680", "j132", "j174", "j140k", "j780", "j213", "j140a", "j152f", "j160", "j230k", "j214k", "j223", "j185", "j185f", "x86legacy" }, "Disabled", "Disabled");
        Add(S + "Vault", "配置保险库签名。必须显式写 Optional（区分大小写）；设为 Secure 且签名不匹配将无法引导。", new[] { "Optional", "Secure", "Disabled" }, "Optional", "Optional");

        // ---------------- Misc / Boot ----------------
        const string MB = "Misc/Boot/";
        Add(MB + "ShowPicker", "是否显示启动选择器。U 盘安装阶段需为 true。", yn, "true", "true");
        Add(MB + "PickerVariant", "启动选择器外观风格（需 Resources 里存在对应主题）。", new[] { "Auto", "Default", "GoldenGate", "Acidanthera" }, "Auto", "Auto");
        Add(MB + "Timeout", "选择器自动启动默认项的超时秒数。", null, "5", "5");
        Add(MB + "PickerAttributes", "选择器显示的功能位掩码（如关于、重启、关机、UEFI  shell 等）。");
        Add(MB + "TakeoffDelay", "进入启动项前的延迟（毫秒），部分机器需要以避免输入丢失。", null, "0", "0");

        // ---------------- Misc / Debug ----------------
        const string MD = "Misc/Debug/";
        Add(MD + "DisplayLevel", "调试信息显示级别（需 DEBUG 版 OpenCore）。", new[] { "0x0", "0x1", "0x2", "0x3", "0x40000002", "0x40000003" });
        Add(MD + "DisableAppleDebugLog", "禁用 Apple 的调试日志输出。", yn, "false", "false");
        Add(MD + "Target", "调试输出目标。", null, "0", "0");

        // ---------------- UEFI / Quirks ----------------
        const string U = "UEFI/Quirks/";
        Add(U + "DisableSecurityPolicy", "禁用固件平台安全策略；关闭 Secure Boot 后仍不允许第三方驱动加载的缺陷固件需要，Surface 建议开启。", yn, "false", "false");
        Add(U + "RequestBootVarRouting", "把启动变量重定向到 OC 厂商 GUID，避免固件删除启动项；推荐所有系统开启。", yn, "true", "true");
        Add(U + "UnblockFsConnect", "解决某些固件（多见于 HP）以 By Driver 模式打开分区导致看不到磁盘的问题。", yn, "false", "false");

        // ---------------- PlatformInfo / Generic ----------------
        const string P = "PlatformInfo/Generic/";
        Add(P + "SystemProductName", "SMBIOS 机型。影响电源管理和原生功能，需与 CPU 平台匹配（如 iMac20,1 / MacPro7,1）。", new[] { "iMac20,1", "iMac20,2", "iMac19,1", "iMac19,2", "MacBookPro16,1", "MacBookPro16,2", "MacPro7,1", "Macmini8,1", "MacBookAir8,1" });
        Add(P + "SystemSerialNumber", "系统序列号，需符合所选机型的格式；可用 Generate 生成。");
        Add(P + "MLB", "主板序列号（Logic Board Serial），与序列号配套。");
        Add(P + "SystemUUID", "系统 UUID，可用 Generate 生成。");
        Add(P + "ROM", "网卡 MAC 地址（HEX，6 字节），用于 iMessage / FaceTime。");
        Add(P + "SpoofVendor", "是否伪造厂商信息为 Apple。", yn, "true", "true");
        Add(P + "UpdateSMBIOS", "是否更新 SMBIOS 表。", yn, "true", "true");
        Add(P + "UpdateSMBIOSMode", "SMBIOS 更新模式：Create 新建、Overwrite 覆盖、Custom 自定义。", new[] { "Create", "Overwrite", "Custom" }, "Create", "Create");

        return d;
    }
}
