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
