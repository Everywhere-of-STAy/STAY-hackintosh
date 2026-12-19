namespace StayHackintosh.Models;

/// <summary>整机硬件快照，用于兼容性判定与 EFI 生成。</summary>
public sealed class HardwareInfo
{
    public string CpuName { get; set; } = "未知";
    public string CpuVendor { get; set; } = "";
    /// <summary>Intel 为 Gen 编号（1-15），AMD 为 0。</summary>
    public int CpuGeneration { get; set; }
    public string CpuCodename { get; set; } = "";
    public int PhysicalCores { get; set; }
    public int LogicalCores { get; set; }
    public bool HasHybridCores { get; set; }

    public List<GpuInfo> Gpus { get; set; } = new();
    public string Motherboard { get; set; } = "未知";
    public string Chipset { get; set; } = "未知";
    public ulong TotalMemoryBytes { get; set; }
    public List<string> StorageControllers { get; set; } = new();
    public List<AudioInfo> Audio { get; set; } = new();
    public List<NetworkInfo> Network { get; set; } = new();

    public bool UefiBoot { get; set; }
    public bool SecureBoot { get; set; }

    // ── BIOS 关键设置检测（卡 EXITBS:START / EB.MM.AKM 的主要成因）──────────
    // null = 无法从 Windows 运行时读取，需在 BIOS 里手动确认。
    public bool? VtxEnabled { get; set; }        // Intel VT-x / AMD-V
    public bool? VtdEnabled { get; set; }        // Intel VT-d / AMD IOMMU
    public bool? HyperVEnabled { get; set; }     // Hyper-V / VBS 会占用虚拟化，装 macOS 需关
    public bool? Above4GEnabled { get; set; }    // Above 4G Decoding（大内存/独显机型需开）
    public bool? CsmEnabled { get; set; }        // CSM（需关，纯 UEFI）

    /// <summary>
    /// 每项 BIOS 检查的结论：(名称, 是否合格, 是否可自动读到, 说明)。
    /// 可自动读到且不合格的项是硬阻断；读不到的只提示去 BIOS 确认。
    /// </summary>
    public List<BiosCheck> BiosChecks { get; set; } = new();

    /// <summary>是否存在 BIOS 设置不合格（UEFI 关闭 / Secure Boot 开启 / Hyper-V 占用 / VT-x 关闭）。</summary>
    public bool BiosHasBlocking => BiosChecks.Any(c => c.Known && !c.Ok && c.Blocking);

    public GpuInfo? DiscreetGpu => Gpus.FirstOrDefault(g => !g.IsIntegrated);
    public GpuInfo? IntegratedGpu => Gpus.FirstOrDefault(g => g.IsIntegrated);

    public string MemoryGB => (TotalMemoryBytes / 1024d / 1024d / 1024d).ToString("0.#");
}

public sealed class GpuInfo
{
    public string Name { get; set; } = "未知";
    public ushort VendorId { get; set; }
    public ushort DeviceId { get; set; }
    public long AdapterRamBytes { get; set; }
    public bool IsIntegrated { get; set; }

    public string Vendor => VendorId switch
    {
        0x8086 => "Intel",
        0x1002 => "AMD",
        0x10DE => "NVIDIA",
        _ => "未知"
    };

    public string PciId => $"{(VendorId == 0 ? "?" : VendorId.ToString("X4"))}:{(DeviceId == 0 ? "????" : DeviceId.ToString("X4"))}";

    public string VramText => AdapterRamBytes <= 0
        ? "共享"
        : $"{AdapterRamBytes / 1024d / 1024d / 1024d:0.#} GB";
}

public sealed class AudioInfo
{
    public string Name { get; set; } = "";
    public string Codec { get; set; } = "";
}

public sealed class NetworkInfo
{
    public string Name { get; set; } = "";
    public string Vendor { get; set; } = "";
    /// <summary>已知可驱动的网卡型号（如 RTL8111、IntelMausi、BCM94360）。</summary>
    public string? Keystring { get; set; }
}

/// <summary>一项 BIOS 设置的检测结论。</summary>
public sealed class BiosCheck
{
    public string Name { get; set; } = "";
    /// <summary>是否合格。仅当 Known=true 时有效。</summary>
    public bool Ok { get; set; }
    /// <summary>是否从 Windows 运行时读到了真实值（false = 需在 BIOS 里手动确认）。</summary>
    public bool Known { get; set; }
    /// <summary>不合格且 Known 时是否阻断安装（真会卡 EB 的项）。</summary>
    public bool Blocking { get; set; }
    /// <summary>当前值描述（如「已开启」「未检测到」「需手动确认」）。</summary>
    public string Current { get; set; } = "";
    /// <summary>期望值 / 操作建议。</summary>
    public string Expected { get; set; } = "";
}
