using System.Management;
using System.Text.RegularExpressions;
using StayHackintosh.Models;
using Microsoft.Win32;

namespace StayHackintosh.Services;

/// <summary>
/// 通过 WMI / 注册表采集硬件信息。
/// 检测思路参考 STAY EFI 引擎的硬件报告采集（BSD-3-Clause, lzhoang2801）。
///
/// 优化要点（2026-12-15）：
///   1. 7 项探测并行执行，WMI 串行等待改为并发，显著缩短检测耗时。
///   2. 每项探测独立 try/catch：单点 WMI 失败不再让整份硬件报告作废。
///   3. 修正识别缺陷：Intel Arc 独显不再被误判为核显、AMD 代际按数字推断、
///      网卡/声卡型号表扩充、UEFI 判定更可靠、大显存读取 64 位注册表值。
/// </summary>
public static class HardwareDetector
{
    private static readonly Regex PciIdPattern =
        new(@"VEN_([0-9A-Fa-f]{4}).*?DEV_([0-9A-Fa-f]{4})", RegexOptions.Compiled);

    // 每项探测的兜底超时：WMI 在个别机器上会永久卡住，不能让它拖垮整个界面。
    private static readonly TimeSpan ProbeTimeout = TimeSpan.FromSeconds(12);

    public static HardwareInfo Detect()
    {
        var info = new HardwareInfo();

        // 并行探测。各方法只写自己负责的字段，彼此无共享写冲突（Gpus/Audio/Network 各写一个列表）。
        var probes = new (string Name, Action<HardwareInfo> Run)[]
        {
            ("处理器", DetectCpu),
            ("显卡", DetectGpu),
            ("主板", DetectMotherboard),
            ("内存", DetectMemory),
            ("声卡", DetectAudio),
            ("网卡", DetectNetwork),
            ("固件", DetectFirmware),
        };

        var tasks = probes.Select(p => Task.Run(() =>
        {
            // 单项失败只记录，不抛出：保证其余硬件信息仍能出报告。
            try { p.Run(info); }
            catch (Exception ex) { System.Diagnostics.Debug.WriteLine(LocalizationService.Lf("[硬件检测] {0}失败：{1}", p.Name, ex.Message)); }
        })).ToArray();

        // 等待全部完成；即使某项内部卡住，也不无限期阻塞（后台任务继续，但不影响返回）。
        try { Task.WaitAll(tasks, ProbeTimeout); }
        catch (AggregateException) { /* 各任务内部已兜底，理论上不会到这里 */ }

        // 芯片组兜底依赖 CPU 代际，必须在并行探测全部完成后再做，否则会读到初始值。
        if (info.Chipset == "未知")
            info.Chipset = GuessChipsetFromCpu(info.CpuGeneration);

        return info;
    }

    private static IEnumerable<ManagementObject> Query(string wql, string scope = @"root\CIMV2")
    {
        using var searcher = new ManagementObjectSearcher(scope, wql);
        foreach (ManagementBaseObject o in searcher.Get())
        {
            // WMI 对象是 COM 句柄，调用方 foreach 完必须释放，不能等 GC。
            using (o)
                yield return (ManagementObject)o;
        }
    }

    private static string Str(ManagementObject o, string prop)
    {
        try { return o[prop]?.ToString()?.Trim() ?? ""; }
        catch { return ""; }
    }

    private static void DetectCpu(HardwareInfo info)
    {
        foreach (var cpu in Query("SELECT Name, Manufacturer, NumberOfCores, NumberOfLogicalProcessors FROM Win32_Processor"))
        {
            info.CpuName = Regex.Replace(Str(cpu, "Name"), @"\s+", " ");
            info.CpuVendor = Str(cpu, "Manufacturer");
            info.PhysicalCores = int.TryParse(Str(cpu, "NumberOfCores"), out var c) ? c : 0;
            info.LogicalCores = int.TryParse(Str(cpu, "NumberOfLogicalProcessors"), out var t) ? t : 0;
            break; // 单路机器，取第一颗
        }

        (info.CpuGeneration, info.CpuCodename) = IdentifyIntel(info.CpuName);

        // 混合架构（P+E core）：12 代以后 i5 及以上且逻辑核 > 物理核 * 1.5 不可靠，
        // 这里按型号段位判断，供 CpuTopologyRebuild 决策使用。
        info.HasHybridCores = info.CpuVendor.Contains("Intel", StringComparison.OrdinalIgnoreCase)
                              && info.CpuGeneration >= 12
                              && (info.CpuName.Contains("i5") || info.CpuName.Contains("i7")
                                  || info.CpuName.Contains("i9") || info.CpuName.Contains("Ultra"));
    }

    private static void DetectGpu(HardwareInfo info)
    {
        foreach (var gpu in Query("SELECT Name, PNPDeviceID, AdapterRAM FROM Win32_VideoController"))
        {
            var name = Str(gpu, "Name");
            if (string.IsNullOrWhiteSpace(name)) continue;
            if (name.Contains("Microsoft Basic", StringComparison.OrdinalIgnoreCase)) continue;

            var g = new GpuInfo { Name = name };

            var m = PciIdPattern.Match(Str(gpu, "PNPDeviceID"));
            if (m.Success)
            {
                g.VendorId = Convert.ToUInt16(m.Groups[1].Value, 16);
                g.DeviceId = Convert.ToUInt16(m.Groups[2].Value, 16);
            }

            // Win32_VideoController.AdapterRAM 是 32 位字段，>4GB 显存会溢出成错误值
            // （常见读到 4GB 或 128MB）。先从注册表读 64 位真实值，失败再回退 WMI。
            var vram = ReadVramBytes(g.VendorId, g.DeviceId);
            if (vram <= 0 && long.TryParse(Str(gpu, "AdapterRAM"), out var ram) && ram > 0)
                vram = ram;
            if (vram > 0) g.AdapterRamBytes = vram;

            g.IsIntegrated = IsIntegratedGpu(g.VendorId, name);

            info.Gpus.Add(g);
        }
    }

    /// <summary>
    /// 读取注册表中 64 位显存值 HardwareInformation.qwMemorySize。
    /// 显卡键位于 HKLM\SYSTEM\CurrentControlSet\Control\Video\{GUID}\0000，
    /// 通过 MatchingDeviceId 里的 VEN_xxxx&DEV_xxxx 精确定位，避免多显卡串台。
    /// </summary>
    private static long ReadVramBytes(ushort vendorId, ushort deviceId)
    {
        if (vendorId == 0) return 0;
        var venDev = $"VEN_{vendorId:X4}&DEV_{deviceId:X4}";
        try
        {
            using var video = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Control\Video");
            if (video == null) return 0;
            foreach (var guid in video.GetSubKeyNames())
            {
                using var node = video.OpenSubKey(guid);
                if (node == null) continue;
                foreach (var instance in node.GetSubKeyNames())
                {
                    using var key = node.OpenSubKey(instance);
                    if (key == null) continue;
                    var matchId = key.GetValue("MatchingDeviceId") as string ?? "";
                    if (!matchId.Contains(venDev, StringComparison.OrdinalIgnoreCase)) continue;

                    // qwMemorySize 是 REG_QWORD：.NET 通常返回 long，个别环境返回 byte[]。
                    var raw = key.GetValue("HardwareInformation.qwMemorySize");
                    long bytes = raw switch
                    {
                        long l => l,
                        byte[] b when b.Length >= 8 => BitConverter.ToInt64(b, 0),
                        int i => i & 0xFFFFFFFFL,
                        _ => 0
                    };
                    if (bytes > 0) return bytes;
                }
            }
        }
        catch { /* 读不到就回退 WMI 的 32 位值 */ }
        return 0;
    }

    /// <summary>
    /// 判断独显/核显。原实现用 VendorId==0x8086 一刀切，把 Intel Arc 独显误判为核显；
    /// 这里以厂商 ID + 名称特征综合判断，避免影响 DiscreetGpu/IntegratedGpu 的兼容性逻辑。
    /// </summary>
    private static bool IsIntegratedGpu(ushort vendorId, string name)
    {
        var n = name ?? "";
        bool has(string s) => n.Contains(s, StringComparison.OrdinalIgnoreCase);

        switch (vendorId)
        {
            case 0x8086: // Intel：Arc 是独显；UHD/Iris/HD Graphics 才是核显
                if (has("Arc")) return false;
                return has("UHD Graphics") || has("Iris") || has("HD Graphics");
            case 0x1002: // AMD：RX 系列是独显；Radeon Graphics / Vega(APU) 是核显
                if (Regex.IsMatch(n, @"\bRX\s?\d{3,4}", RegexOptions.IgnoreCase)) return false;
                if (has("Radeon Pro") || has("FirePro")) return false;
                return has("Radeon Graphics") || has("Vega") || has("Radeon(TM)");
            case 0x10DE: // NVIDIA 全是独显
                return false;
            default:
                return has("UHD Graphics") || has("HD Graphics") || has("Radeon Graphics");
        }
    }

    private static void DetectMotherboard(HardwareInfo info)
    {
        foreach (var bb in Query("SELECT Manufacturer, Product FROM Win32_BaseBoard"))
        {
            info.Motherboard = $"{Str(bb, "Manufacturer")} {Str(bb, "Product")}".Trim();
            break;
        }

        foreach (var pnp in Query("SELECT Name FROM Win32_PnPEntity WHERE PNPClass='System'"))
        {
            var n = Str(pnp, "Name");
            if (n.Contains("Chipset", StringComparison.OrdinalIgnoreCase)
                || n.Contains("LPC", StringComparison.OrdinalIgnoreCase))
            {
                info.Chipset = n;
                break;
            }
        }

        if (info.Chipset == "未知")
            info.Chipset = GuessChipsetFromCpu(info.CpuGeneration);
    }

    private static void DetectMemory(HardwareInfo info)
    {
        foreach (var cs in Query("SELECT TotalPhysicalMemory FROM Win32_ComputerSystem"))
        {
            if (ulong.TryParse(Str(cs, "TotalPhysicalMemory"), out var bytes))
                info.TotalMemoryBytes = bytes;
            break;
        }
    }

    private static void DetectAudio(HardwareInfo info)
    {
        foreach (var dev in Query("SELECT Name, Manufacturer FROM Win32_SoundDevice"))
        {
            var name = Str(dev, "Name");
            if (string.IsNullOrWhiteSpace(name)) continue;

            info.Audio.Add(new AudioInfo
            {
                Name = name,
                Codec = GuessAudioCodec(name)
            });
        }
    }

    private static void DetectNetwork(HardwareInfo info)
    {
        foreach (var nic in Query("SELECT Name, Manufacturer FROM Win32_NetworkAdapter WHERE PhysicalAdapter=True"))
        {
            var name = Str(nic, "Name");
            if (string.IsNullOrWhiteSpace(name)) continue;
            if (name.Contains("Wi-Fi Direct", StringComparison.OrdinalIgnoreCase)) continue;
            if (name.Contains("Virtual", StringComparison.OrdinalIgnoreCase)) continue;

            var entry = new NetworkInfo { Name = name, Vendor = Str(nic, "Manufacturer") };
            entry.Keystring = GuessNetworkKeystring(name);
            info.Network.Add(entry);
        }
    }

    /// <summary>按网卡型号给出已知可驱动的 kext 关键串，供报告展示与人工核对。</summary>
    private static string? GuessNetworkKeystring(string name)
    {
        bool has(string s) => name.Contains(s, StringComparison.OrdinalIgnoreCase);

        if (has("Realtek"))
        {
            if (has("8125")) return "RealtekRTL8125";
            if (has("8111") || has("8168") || has("RTL8111")) return "RealtekRTL8111";
            return "RealtekRTL8111";
        }
        if (has("Intel") && (has("Ethernet") || has("I211") || has("I225") || has("I226")))
            return "IntelMausi";
        if (has("Broadcom")) return "AirportBrcmFixup";
        return null;
    }

    private static void DetectFirmware(HardwareInfo info)
    {
        // 判断 UEFI 的可靠信号：SecureBoot 状态键存在即 UEFI（Legacy 下该键不存在）。
        try
        {
            using var key = Registry.LocalMachine.OpenSubKey(
                @"SYSTEM\CurrentControlSet\Control\SecureBoot\State");
            info.UefiBoot = key != null;
            if (key?.GetValue("UEFISecureBootEnabled") is int sb)
                info.SecureBoot = sb == 1;
        }
        catch
        {
            info.UefiBoot = false;
        }

        // VT-x / AMD-V：Windows 运行时可从 CPUID 或 Hypervisor 状态推断。
        // 这里用「Hypervisor 是否占用」反推：Hyper-V/VBS 开启时 VT-x 被 Windows 独占，
        // 此时 macOS 里 VT-x 不可用 → 必须关。
        try
        {
            using var hv = Registry.LocalMachine.OpenSubKey(
                @"SYSTEM\CurrentControlSet\Control\Hypervisor");
            info.HyperVEnabled = hv != null &&
                (hv.GetValue("HypervisorEnabled") is int he && he == 1 ||
                 hv.GetValue("HypervisorEnabled") is bool hb && hb);
        }
        catch { info.HyperVEnabled = null; }

        // VBS（基于虚拟化的安全 / Core Isolation / HVCI）：占用 VT-x，装 macOS 需关。
        try
        {
            using var vbs = Registry.LocalMachine.OpenSubKey(
                @"SYSTEM\CurrentControlSet\Control\DeviceGuard");
            info.VtdEnabled = null; // VT-d 无法在 Windows 运行时可靠读取，交给 BIOS 清单
            var enableVbs = vbs?.GetValue("EnableVirtualizationBasedSecurity");
            info.HyperVEnabled |= enableVbs is int ev && ev == 1;
        }
        catch { /* 读不到就保持上面的推断 */ }

        // 组装 BIOS 检查清单。只有能读到且明确不合格的项才阻断，
        // 读不到的项一律 Known=false，仅提示去 BIOS 确认，绝不误判为不合格。
        var checks = new List<BiosCheck>();

        checks.Add(new BiosCheck
        {
            Name = "UEFI 启动",
            Known = true,
            Ok = info.UefiBoot,
            Blocking = true,
            Current = info.UefiBoot ? "UEFI" : "Legacy BIOS",
            Expected = "UEFI（Legacy 无法安装 macOS）",
        });
        checks.Add(new BiosCheck
        {
            Name = "Secure Boot",
            Known = true,
            Ok = !info.SecureBoot,
            Blocking = true,
            Current = info.SecureBoot ? "开启" : "关闭",
            Expected = "关闭（OpenCore 驱动需加载）",
        });
        checks.Add(new BiosCheck
        {
            Name = info.CpuVendor == "AMD" ? "IOMMU / SVM" : "VT-x / VT-d",
            Known = info.HyperVEnabled == true,
            Ok = info.HyperVEnabled != true,
            Blocking = true,
            Current = info.HyperVEnabled == true ? "被 Hyper-V/VBS 占用"
                    : info.HyperVEnabled == false ? "未被占用" : "需手动确认",
            Expected = "BIOS 开启 VT-x/VT-d，Windows 关闭 Hyper-V 与内核隔离",
        });
        checks.Add(new BiosCheck
        {
            Name = "Hyper-V / 内核隔离",
            Known = info.HyperVEnabled.HasValue,
            Ok = info.HyperVEnabled != true,
            Blocking = true,
            Current = info.HyperVEnabled == true ? "开启（占用虚拟化）"
                    : info.HyperVEnabled == false ? "关闭" : "需手动确认",
            Expected = "关闭 Hyper-V、Windows Hypervisor Platform、内存完整性",
        });
        // 以下 Windows 运行时读不到，只给 BIOS 清单，不判不合格。
        checks.Add(new BiosCheck
        {
            Name = "Above 4G Decoding",
            Known = false,
            Ok = true,
            Blocking = false,
            Current = "需手动确认",
            Expected = info.DiscreetGpu != null ? "开启（独显机型必须）" : "建议开启",
        });
        checks.Add(new BiosCheck
        {
            Name = "CSM（兼容支持模块）",
            Known = false,
            Ok = true,
            Blocking = false,
            Current = "需手动确认",
            Expected = "关闭（纯 UEFI）",
        });
        checks.Add(new BiosCheck
        {
            Name = "DVMT / iGPU 显存",
            Known = false,
            Ok = true,
            Blocking = false,
            Current = "需手动确认",
            Expected = "核显机型若卡 EB.MM.AKM，调小 DVMT 显存",
        });

        info.BiosChecks = checks;
    }

    /// <summary>从型号名推断 Intel 代号 / 代际；AMD 返回 (0, 代号)。</summary>
    public static (int Gen, string Codename) IdentifyIntel(string cpuName)
    {
        var name = cpuName ?? "";

        if (name.Contains("Ryzen", StringComparison.OrdinalIgnoreCase)
            || name.Contains("Threadripper", StringComparison.OrdinalIgnoreCase)
            || name.Contains("EPYC", StringComparison.OrdinalIgnoreCase))
        {
            // Ryzen AI 300（HX 370 / 365 等 3 位型号）是 Zen 5，但没有 4 位数字，
            // 单独识别，避免落到下面的通用型号判断被误判成 Zen/Zen+。
            if (name.Contains("Ryzen AI", StringComparison.OrdinalIgnoreCase))
            {
                // "Ryzen AI 9 HX 370" has an HX token between the series digit and model.
                var ai = Regex.Match(name, @"Ryzen\s*AI\s*(?:\d\s*)?(?:HX\s*)?(\d{3})\b", RegexOptions.IgnoreCase);
                var aiModel = ai.Success ? int.Parse(ai.Groups[1].Value) : 0;
                var aiZen = aiModel >= 300 ? "Zen 5" : "Zen 4";
                return (0, "Ryzen AI (" + aiZen + ")");
            }

            // 用型号数字判断 Zen 代际，比字符串包含 "7000"/"9000" 精确：
            // 型号如 7600/7800X3D 并不含连续的 "7000"。同时兼容 3 位的新命名
            // （如 9700X→4 位、Z1 Extreme→无数字则回退）。
            var m = Regex.Match(name, @"\b(\d{4})\b");
            int model = m.Success ? int.Parse(m.Groups[1].Value) : 0;
            if (model == 0)
            {
                var m3 = Regex.Match(name, @"\b(\d{3})[A-Z]?[X3D]*\b", RegexOptions.IgnoreCase);
                if (m3.Success) model = int.Parse(m3.Groups[1].Value) * 10;
            }
            // 7035 / 7535 系（7735HS、7535HS、7730U）是 Rembrandt-R 刷新版，
            // 型号数字落在 7xxx 段但微架构仍是 Zen 3+，不能按数字误判成 Zen 4。
            var zen = Regex.IsMatch(name, @"Ryzen\s*[3579]\s*7[57]3[05]", RegexOptions.IgnoreCase)
                ? "Zen 3"
                : model switch
                {
                    >= 9000 => "Zen 5",
                    >= 7000 => "Zen 4",
                    >= 5000 => "Zen 3",
                    >= 3000 => "Zen 2",
                    >= 2000 => "Zen+",
                    _ => "Zen/Zen+"
                };
            return (0, "Ryzen (" + zen + ")");
        }

        // Windows CPU 名常写成 "Core(TM) Ultra 7 258V"，Contains("Core Ultra")
        // 会漏掉它，导致所有 Core Ultra 在界面上显示「未知」。
        if (Regex.IsMatch(name, @"Core(?:\(TM\))?\s*Ultra", RegexOptions.IgnoreCase))
        {
            // Core Ultra 200V = Lunar Lake；200S/200HX = Arrow Lake（Gen 15）；
            // Core Ultra 100 系列 = Meteor Lake（Gen 14）。
            var m = Regex.Match(name, @"Ultra\s+\d\s+(\d{3,4})([A-Z]*)", RegexOptions.IgnoreCase);
            var model = m.Success ? int.Parse(m.Groups[1].Value) : 0;
            var suffix = m.Success ? m.Groups[2].Value.ToUpperInvariant() : "";
            if (model >= 200) return (15, suffix.Contains("V") ? "Lunar Lake" : "Arrow Lake");
            return (14, "Meteor Lake");
        }

        var im = Regex.Match(name, @"i[3579][- ]?(\d{4,5})");
        if (!im.Success) return (0, "未知");

        var digits = im.Groups[1].Value;
        var gen = digits.Length >= 5
            ? int.Parse(digits[..2])   // 10400 -> 10
            : int.Parse(digits[..1]);  // 6400  -> 6

        var codename = gen switch
        {
            1 => "Nehalem", 2 => "Sandy Bridge", 3 => "Ivy Bridge", 4 => "Haswell",
            5 => "Broadwell", 6 => "Skylake", 7 => "Kaby Lake", 8 => "Coffee Lake",
            9 => "Coffee Lake Refresh", 10 => "Comet Lake", 11 => "Rocket Lake",
            12 => "Alder Lake", 13 => "Raptor Lake", 14 => "Raptor Lake Refresh",
            15 => "Arrow Lake", _ => "未知"
        };

        return (gen, codename);
    }

    private static string GuessChipsetFromCpu(int gen) => gen switch
    {
        6 or 7 => "Intel 100/200 系列",
        8 or 9 => "Intel 300 系列",
        10 or 11 => "Intel 400/500 系列",
        12 or 13 => "Intel 600/700 系列",
        14 or 15 => "Intel 800 系列",
        _ => "未知"
    };

    private static string GuessAudioCodec(string deviceName)
    {
        if (deviceName.Contains("Realtek", StringComparison.OrdinalIgnoreCase))
        {
            foreach (var codec in new[]
                     { "ALC1220", "ALC1200", "ALC1150", "ALC892", "ALC887", "ALC888", "ALC662" })
                if (deviceName.Contains(codec, StringComparison.OrdinalIgnoreCase)) return codec;
            return "Realtek";
        }
        return "未知";
    }
}
