# STAY-hackintosh self-developed hardware collector (Windows)
# Uses only built-in CIM/WMI. No third-party Python packages.
# Emits a Report.json-compatible JSON document on stdout.
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads BOM-less
# files as ANSI, which breaks non-ASCII comments at parse time.

$ErrorActionPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

function Get-Cim([string]$class) {
    @(Get-CimInstance -ClassName $class -ErrorAction SilentlyContinue)
}

# Extract VEN-DEV (PCI: 1002-699F) or VID-PID (USB: 8087-0029) from a PNPDeviceID.
function Get-DeviceId([string]$pnp) {
    if (-not $pnp) { return '' }
    $m = [regex]::Match($pnp, 'VEN_([0-9A-Fa-f]{4}).*?DEV_([0-9A-Fa-f]{4})')
    if ($m.Success) {
        return ('{0}-{1}' -f $m.Groups[1].Value.ToUpperInvariant(), $m.Groups[2].Value.ToUpperInvariant())
    }
    # USB PNPDeviceID is USB\VID_8087&PID_0029\... : the VID/PID tokens are separated
    # by underscores, so the generic XXXX&XXXX fallback never matched and every USB
    # Bluetooth / wireless / camera device ended up with an empty Device ID.
    $m = [regex]::Match($pnp, 'VID_([0-9A-Fa-f]{4}).*?PID_([0-9A-Fa-f]{4})')
    if ($m.Success) {
        return ('{0}-{1}' -f $m.Groups[1].Value.ToUpperInvariant(), $m.Groups[2].Value.ToUpperInvariant())
    }
    $m = [regex]::Match($pnp, '([0-9A-Fa-f]{4})[&\-]([0-9A-Fa-f]{4})')
    if ($m.Success) {
        return ('{0}-{1}' -f $m.Groups[1].Value.ToUpperInvariant(), $m.Groups[2].Value.ToUpperInvariant())
    }
    return ''
}

# Extract the 8-digit little-endian PCI SUBSYS value (e.g. SUBSYS_A811144D).
function Get-SubsystemId([string]$pnp) {
    if (-not $pnp) { return '' }
    $m = [regex]::Match($pnp, 'SUBSYS_([0-9A-Fa-f]{8})\b')
    if ($m.Success) { return $m.Groups[1].Value.ToUpperInvariant() }
    return ''
}

# Extract the ACPI HID used by InputIDs / YogaHIDs (7-8 chars: SYN1B7F, INT33D5, ELAN001D).
function Get-AcpiHid([string]$pnp) {
    if ($pnp -notmatch '^ACPI\\') { return '' }
    $m = [regex]::Match($pnp, 'ACPI\\([A-Z0-9]{7,8})\\', 'IgnoreCase')
    if ($m.Success) { return $m.Groups[1].Value.ToUpperInvariant() }
    $m = [regex]::Match($pnp, 'VEN_([A-Z0-9]{3,4})&DEV_([0-9A-Fa-f]{4})', 'IgnoreCase')
    if ($m.Success) { return ($m.Groups[1].Value.ToUpperInvariant() + $m.Groups[2].Value.ToUpperInvariant()) }
    return ''
}

# Best-effort PCI path, e.g. PciRoot(0x0)/Pci(0x2,0x0).
function Get-PciPath([string]$pnp) {
    if (-not $pnp) { return '' }
    try {
        $m = [regex]::Match($pnp, 'PCIROOT\((?<r>[0-9A-Fa-f]+)\).*?PCI\(?(?<b>[0-9A-Fa-f]+)\)?,?(?<d>[0-9A-Fa-f]+)?', 'IgnoreCase')
        if (-not $m.Success) { return '' }
        $root = [Convert]::ToInt32($m.Groups['r'].Value, 16)
        $bus = [Convert]::ToInt32($m.Groups['b'].Value, 16)
        $dev = 0
        if ($m.Groups['d'].Success -and $m.Groups['d'].Value) {
            $dev = [Convert]::ToInt32($m.Groups['d'].Value, 16)
        }
        return ('PciRoot(0x{0:X})/Pci(0x{1:X},0x{2:X})' -f $root, $bus, $dev)
    } catch { return '' }
}

# CPU microarchitecture codename from the marketed model name.
function Get-CpuCodename([string]$name) {
    if ($name -match 'Ryzen|Threadripper|EPYC') {
        # 7035 / 7535 系（7735HS、7535HS、7730U 等）是 Rembrandt-R 刷新版，
        # 型号数字落在 7xxx 段但微架构仍是 Zen 3+，不能按数字误判成 Zen 4。
        if ($name -match 'Ryzen\s*[3579]\s*7[57]3[05]|Rembrandt') { return 'Zen 3' }
        if ($name -match 'Ryzen\s*AI\b|Strix|Krackan') { return 'Zen 5' }
        if ($name -match 'Ryzen\s*[3579]\s*9\d{3}|Granite Ridge') { return 'Zen 5' }
        if ($name -match 'Ryzen\s*[3579]\s*(?:8\d{3}|7[6-9]\d{2})|Hawk Point|Phoenix|Raphael') { return 'Zen 4' }
        if ($name -match 'Ryzen\s*[3579]\s*(?:[56]\d{3}|7[0-5]\d{2})|Rembrandt|Cezanne|Lucienne|Van Gogh|Vermeer') { return 'Zen 3' }
        if ($name -match 'Ryzen\s*[3579]\s*[34]\d{3}|Renoir|Picasso|Matisse') { return 'Zen 2' }
        return 'Zen'
    }
    # Windows 的 CPU 名常写成 "Core(TM) Ultra 7 258V"，不是 "Core Ultra ..."。
    # Core Ultra 200V = Lunar Lake，不是 Arrow Lake；桌面 265K/225F 与移动 255HX
    # 的 marketed name 里 "Core Ultra 2" 也不相邻，必须按型号数字段匹配。
    $ultra = 'Core(?:\(TM\))?\s*Ultra'
    if ($name -match "Lunar Lake|$ultra [3579] 2\d\dV\b") { return 'Lunar Lake' }
    if ($name -match "Arrow Lake|$ultra [3579] 2\d\d(?:K|KF|F|T|H|HX|U)?(?: Plus)?\b(?!V)") { return 'Arrow Lake' }
    if ($name -match "Meteor Lake|$ultra [3579] 1\d\d") { return 'Meteor Lake' }
    if ($name -match "Panther Lake|$ultra [3579] 3\d\d") { return 'Panther Lake' }
    if ($name -match '\bi[3579]-1[34]\d{3}') { return 'Raptor Lake' }
    if ($name -match '\bi[3579]-12\d{3}') { return 'Alder Lake' }
    if ($name -match '\bi[3579]-11\d{3}') { return 'Rocket Lake' }
    if ($name -match '\bi[3579]-10\d{3}') { return 'Comet Lake' }
    if ($name -match '\bi[3579]-9\d{3}') { return 'Coffee Lake' }
    if ($name -match '\bi[3579]-8\d{3}') { return 'Coffee Lake' }
    if ($name -match '\bi[3579]-7\d{3}') { return 'Kaby Lake' }
    if ($name -match '\bi[3579]-6\d{3}') { return 'Skylake' }
    if ($name -match '\bi[3579]-5\d{3}') { return 'Broadwell' }
    if ($name -match '\bi[3579]-4\d{3}') { return 'Haswell' }
    if ($name -match '\bi[3579]-3\d{3}') { return 'Ivy Bridge' }
    if ($name -match '\bi[3579]-2\d{3}') { return 'Sandy Bridge' }
    return ''
}

# GPU microarchitecture codename, consumed by the EFI planner.
function Get-GpuCodename([string]$name) {
    if ($name -match 'RTX\s*50|GB20|Blackwell') { return 'Blackwell' }
    if ($name -match 'RTX\s*40|AD10|Ada') { return 'Ada Lovelace' }
    if ($name -match 'RTX\s*30|GA10|Ampere') { return 'Ampere' }
    if ($name -match 'RTX\s*20|GTX\s*16|TU10|Turing') { return 'Turing' }
    if ($name -match 'GTX\s*10|GP10|Pascal') { return 'Pascal' }
    if ($name -match 'GTX\s*9|GM20|Maxwell') { return 'Maxwell' }
    if ($name -match 'GTX\s*7|GK20|Kepler') { return 'Kepler' }
    if ($name -match 'Radeon\s*RX\s*9\d{3}|9070|9060|RDNA4') { return 'RDNA4' }
    if ($name -match 'Radeon\s*78\dM|76\dM|74\dM|RDNA3|Phoenix') { return 'RDNA3' }
    if ($name -match 'Radeon\s*RX\s*6\d{3}|RDNA2') { return 'RDNA2' }
    # Radeon VII（俗称"镭7"）= Vega 20 / 1002:66A0，Apple 原生免驱。
    # 必须给出 codename，否则判定层只按空 codename 处理会把它误判为不支持。
    if ($name -match 'Radeon\s*VII|Vega\s*20') { return 'Vega 20' }
    if ($name -match 'Radeon\s*RX\s*5\d{3}|RDNA') { return 'RDNA' }
    if ($name -match 'Polaris|RX\s*[45]\d{2}') { return 'Polaris' }
    if ($name -match 'Lisuan|7G100') { return 'Lisuan' }
    if ($name -match 'Moore\s*Threads|MTT\s*S80|MTT\s*S70') { return 'MooreThreads' }
    if ($name -match 'Biren|BR100') { return 'Biren' }
    if ($name -match 'MetaX|MXC500') { return 'MetaX' }
    if ($name -match 'Iris Xe|UHD 7\d{2}|HD 7\d{2}') { return 'UHD 7xx' }
    if ($name -match 'Arc|Alchemist|Xe') { return 'Xe' }
    if ($name -match 'UHD 6\d{2}|HD 6\d{2}') { return 'UHD 6xx' }
    if ($name -match 'HD 5\d{2}') { return 'HD 5xx Skylake' }
    return ''
}

$result = [ordered]@{}

# ---- CPU ------------------------------------------------------------------
$cpuInfo = [ordered]@{}
$allCpu = @(Get-Cim Win32_Processor)
$cpu = $allCpu | Select-Object -First 1
if ($cpu) {
    $name = [string]$cpu.Name
    $manufacturer = 'Unknown'
    if ($cpu.Manufacturer -match 'AMD') { $manufacturer = 'AMD' }
    elseif ($cpu.Manufacturer -match 'Intel') { $manufacturer = 'Intel' }

    $cpuInfo['Manufacturer'] = $manufacturer
    $cpuInfo['Processor Name'] = $name
    # Architecture: x86 macOS 只能在 x86_64 上安装。ARM64（骁龙 SQ1/Snapdragon、
    # Windows on ARM）必须标记出来，否则下面会误给它填 x86 的 SSE4 字符串，
    # 让高通机器被错判成"可安装 macOS 26"。
    $archCode = $null
    try { $archCode = [int]$cpu.Architecture } catch {}
    $envArch = [string]$env:PROCESSOR_ARCHITECTURE
    if ($archCode -eq 12 -or $archCode -eq 5 -or $envArch -match 'ARM') {
        $cpuInfo['Architecture'] = 'ARM'
    } elseif ($archCode -eq 9 -or $envArch -match 'AMD64|x86') {
        $cpuInfo['Architecture'] = 'x86_64'
    } else {
        $cpuInfo['Architecture'] = 'Unknown'
    }
    $cpuInfo['Codename'] = Get-CpuCodename $name
    $cpuInfo['Core Count'] = ('{0:D2}' -f [int]$cpu.NumberOfCores)
    $cpuInfo['CPU Count'] = ('{0:D2}' -f $allCpu.Count)

    # No direct SIMD field in CIM. Derive a conservative value from the
    # model number so the planner can tell pre-AVX2 machines apart.
    $gen = 0
    if ($name -match '\bi[3579]-(1[0-4]|[2-9])\d{3}') { $gen = [int]$Matches[1] }
    elseif ($name -match 'Core(?:\(TM\))?\s*Ultra') { $gen = 14 }
    # ARM 芯片没有 x86 SSE 指令集；给它填 SSE4 会让兼容性判定误放行。
    # AVX2 从 Haswell（第 4 代）开始，3 代 Ivy Bridge 只有 AVX；写成 -ge 3
    # 会给老机器错填 AVX2，放过低端 CPU 的兼容区间并漏装 CryptexFixup。
    if ($cpuInfo['Architecture'] -eq 'ARM') {
        $cpuInfo['SIMD Features'] = ''
    } elseif ($gen -ge 4 -or $manufacturer -eq 'AMD') {
        $cpuInfo['SIMD Features'] = 'SSE, SSE2, SSE3, SSSE3, SSE4.1, SSE4.2, AVX, AVX2'
    } else {
        $cpuInfo['SIMD Features'] = 'SSE, SSE2, SSE3, SSSE3, SSE4.1, SSE4.2'
    }
}
$result['CPU'] = $cpuInfo

# ---- Motherboard ----------------------------------------------------------
$boardInfo = [ordered]@{}
$board = Get-Cim Win32_BaseBoard | Select-Object -First 1
if ($board) {
    $boardInfo['Name'] = ('{0} {1}' -f $board.Manufacturer, $board.Product).Trim()
} else {
    $boardInfo['Name'] = 'Unknown'
}

$sysDevices = @(Get-Cim Win32_PnPEntity)
$chipsetPattern = 'H110|B150|Z170|H170|Z270|B250|H270|Z390|B360|H310|Z490|B460|H410|Z590|B560|H510|Z690|B660|H610|Z790|B760|H710|A320|B450|X470|B550|X570|A620|B650|X670|TRX40|WRX80'
$chipset = ''
foreach ($d in $sysDevices) {
    if ($d.Name -match 'Chipset' -and $d.Name -match $chipsetPattern) { $chipset = $Matches[0]; break }
}
if (-not $chipset -and [string]$boardInfo['Name'] -match $chipsetPattern) { $chipset = $Matches[0] }
$boardInfo['Chipset'] = $chipset

$platform = 'Desktop'
$computerSystem = Get-Cim Win32_ComputerSystem | Select-Object -First 1
if ($computerSystem -and [int]$computerSystem.PCSystemType -eq 2) { $platform = 'Laptop' }
$boardInfo['Platform'] = $platform
$result['Motherboard'] = $boardInfo

# ---- BIOS -----------------------------------------------------------------
$biosInfo = [ordered]@{}
$bios = Get-Cim Win32_BIOS | Select-Object -First 1
if ($bios) {
    $biosInfo['Version'] = [string]$bios.SMBIOSBIOSVersion
    $biosInfo['Release Date'] = [string]$bios.ReleaseDate
} else {
    $biosInfo['Version'] = 'Unknown'
    $biosInfo['Release Date'] = 'Unknown'
}
if ($computerSystem) {
    $biosInfo['System Type'] = (($computerSystem.SystemType -split ' ')[0])
} else {
    $biosInfo['System Type'] = 'Unknown'
}
$biosInfo['Firmware Type'] = 'UEFI'
$secure = 'Disabled'
try {
    $sb = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\SecureBoot' -ErrorAction Stop
    if ($sb.UEFISecureBootEnabled -eq 1) { $secure = 'Enabled' }
} catch { }
$biosInfo['Secure Boot'] = $secure
$result['BIOS'] = $biosInfo

# ---- PNP devices ----------------------------------------------------------
function New-DeviceBlob([object]$device) {
    $pnp = [string]$device.PNPDeviceID
    $b = [ordered]@{}
    # Keep the bus type truthful: the planner checks Bus Type == "USB" for
    # NullEthernet / RMNE, and "ACPI" for YogaHIDs. Labelling every USB device
    # as PCI hid those branches and made unknown USB NICs show Unsupported.
    # HDAUDIO is a genuine sound card class (VEN/DEV embedded in the ID).
    $bus = ''
    if ($pnp -match '^PCI\\') { $bus = 'PCI' }
    elseif ($pnp -match '^USB\\') { $bus = 'USB' }
    elseif ($pnp -match '^HDAUDIO\\') { $bus = 'PCI' }
    elseif ($pnp -match '^ACPI\\') { $bus = 'ACPI' }
    elseif ($pnp) { $bus = 'ROOT' }
    $b['Bus Type'] = $bus
    $b['Device ID'] = if ($bus -eq 'PCI' -or $bus -eq 'USB') { Get-DeviceId $pnp } else { '' }
    $b['Subsystem ID'] = if ($bus -eq 'PCI') { Get-SubsystemId $pnp } else { '' }
    $b['PCI Path'] = if ($bus -eq 'PCI') { Get-PciPath $pnp } else { '' }
    $b['ACPI Path'] = ''
    return $b
}

$gpus = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object { $_.PNPClass -eq 'Display' })) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $b = New-DeviceBlob $d
    $vendor = 'AMD'
    if ($name -match 'NVIDIA|GeForce|Quadro|RTX|GTX') { $vendor = 'NVIDIA' }
    elseif ($name -match 'Intel|UHD|Iris|HD Graphics') { $vendor = 'Intel' }
    elseif ($name -match 'Lisuan|砺算') { $vendor = 'Lisuan' }
    elseif ($name -match 'Moore|Biren|MetaX|Phytium|摩尔线程|壁仞|沐曦') { $vendor = 'Other' }
    $b['Manufacturer'] = $vendor
    $b['Codename'] = Get-GpuCodename $name
    # AMD APU 核显（Cezanne/Rembrandt/Phoenix 等）在 Windows 里常叫
    # "AMD Radeon(TM) Graphics" / "AMD Radeon 680M"，没有 Intel 前缀；
    # 旧逻辑只按 vendor=Intel 判 Integrated GPU，把这些 APU 全部标成
    # Discrete GPU，下游按 Device Type 找核显的分支（建议系统版本、多显卡
    # 组合、DeviceProperties、ACPI SSDT）随之全部漏判。按核显名称与已知
    # APU Device ID 纠正，R9000P 2021(1638)/2022(1681) 才能正确识别核显。
    $isAmdIgpu = $vendor -eq 'AMD' -and (
        $name -match 'Radeon\s*(?:TM\s*)?Graphics|Radeon\s*[67]\d\dM|Radeon\s*Vega\s*\d' -or
        $b['Device ID'] -match '^(1002-)?(15D8|15DD|15E7|1636|1638|164C|164D|164E|1681)$'
    )
    $b['Device Type'] = if ($vendor -eq 'Intel' -or $isAmdIgpu) { 'Integrated GPU' } else { 'Discrete GPU' }
    $b['Resizable BAR'] = 'Disabled'
    $gpus[$name] = $b
}
$result['GPU'] = $gpus

$net = [ordered]@{}
# Exclude Windows virtual adapters: kernel debug, WAN miniport, Bluetooth,
# Hyper-V / Teredo / tunnel. They are not real NICs and have no macOS driver path.
foreach ($d in @($sysDevices | Where-Object { $_.PNPClass -eq 'Net' -and $_.Name -notmatch 'Virtual|WAN Miniport|Bluetooth|Kernel Debug|Microsoft|Hyper-V|Teredo|Tunnel|DirectFilter' })) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $net[$name] = New-DeviceBlob $d
}
$result['Network'] = $net

$sound = [ordered]@{}
# Only real PCI/USB audio controllers. AudioEndpoint is a Windows software
# renderer (speakers / digital output / streaming), NOT a PCI sound card -
# harvesting it produced fake IDs and drove the compatibility UI crazy.
foreach ($d in @($sysDevices | Where-Object {
    $_.PNPClass -eq 'MEDIA' -and
    [string]$_.PNPDeviceID -match '^(PCI|USB|HDAUDIO)\\' -and
    [string]$_.Name -notmatch 'Streaming|Virtual|Microsoft Kernel'
})) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $b = New-DeviceBlob $d
    if (-not $b['Device ID']) { continue }   # no VEN/DEV = not a real sound card
    $sound[$name] = $b
}
$result['Sound'] = $sound

# Bluetooth adapters are USB/PCI devices with a VID-PID (e.g. 8087-0029).
# The planner selects IntelBluetoothFirmware / BrcmPatchRAM / Ath3kBT from
# this section; without it every Bluetooth kext was silently skipped.
$bluetooth = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object {
    $_.PNPClass -eq 'Bluetooth' -or $_.Name -match 'Bluetooth|蓝牙'
})) {
    $pnp = [string]$d.PNPDeviceID
    if ($pnp -notmatch '^(USB|PCI)\\') { continue }
    $name = [string]$d.Name
    if (-not $name -or $name -match 'Virtual|Enumerator|Microsoft') { continue }
    $b = New-DeviceBlob $d
    if (-not $b['Device ID']) { continue }
    $bluetooth[$name] = $b
}
$result['Bluetooth'] = $bluetooth

$usb = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object { $_.PNPClass -eq 'USB' -and $_.Name -match 'Controller|xHCI|USB 3|USB 2' })) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $usb[$name] = New-DeviceBlob $d
}
$result['USB Controllers'] = $usb

$storage = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object { $_.PNPClass -in @('SCSIAdapter', 'hdc') -or $_.Name -match 'SATA AHCI|NVMe|RAID Controller' })) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $storage[$name] = New-DeviceBlob $d
}
$result['Storage Controllers'] = $storage

$inputDevices = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object { $_.PNPClass -eq 'HIDClass' -or $_.PNPClass -eq 'Mouse' })) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $pnp = [string]$d.PNPDeviceID
    $b = New-DeviceBlob $d
    $hid = Get-AcpiHid $pnp
    # kext_maestro / acpi_guru key PS2 & I2C touchpad drivers off Input[*].Device
    # and Input[*].Device Type; leaving them absent made VoodooPS2Controller,
    # VoodooI2CHID, AlpsHID and VoodooRMI unreachable on real hardware.
    if ($hid) {
        $b['Device'] = $hid
        $b['Device Type'] = if ($hid -match '^PNP0F' -or $name -match 'PS/2') { 'PS/2' } else { 'I2C' }
    } elseif ($name -match 'PS/2') {
        $b['Device'] = 'PNP0F13'
        $b['Device Type'] = 'PS/2'
    } else {
        $b['Device Type'] = 'USB'
    }
    $inputDevices[$name] = $b
}
$result['Input'] = $inputDevices

# Built-in camera (Image / Camera class) and fingerprint (Biometric class).
# 1401 collects a "biometric" section; macOS has no working fingerprint driver
# on Hackintosh, but identifying these helps the compatibility notice and keeps
# the report complete. Only real hardware devices with a VEN/DEV id are kept.
$cameras = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object {
    $_.PNPClass -in @('Image', 'Camera') -or $_.Name -match 'Webcam|Integrated Camera|USB Camera|Camera'
})) {
    $name = [string]$d.Name
    if (-not $name -or $name -match 'Virtual|Microsoft|Screen capture') { continue }
    $b = New-DeviceBlob $d
    if (-not $b['Device ID']) { continue }
    $cameras[$name] = $b
}
$result['Camera'] = $cameras

$biometric = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object {
    $_.PNPClass -eq 'Biometric' -or $_.Name -match 'Fingerprint|Touch ID|Biometric'
})) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $b = New-DeviceBlob $d
    $biometric[$name] = $b
}
$result['Biometric'] = $biometric

$monitor = [ordered]@{}
foreach ($d in @(Get-Cim Win32_DesktopMonitor)) {
    $name = [string]$d.Name
    if (-not $name -or $name -match 'Default|Generic') { continue }
    $w = 0
    $h = 0
    try { $w = [int]$d.ScreenWidth } catch { }
    try { $h = [int]$d.ScreenHeight } catch { }
    if ($w -le 0 -or $h -le 0) { $w = 0; $h = 0 }
    # WMI has no EDID connector mapping; Uninitialized means unknown (non-VGA,
    # non-DVI/HDMI) so config_prodigy neither forces headless nor -igfxvesa.
    $monitor[$name] = [ordered]@{
        'Connector Type' = 'Uninitialized'
        'Resolution'     = ('{0}x{1}' -f $w, $h)
        'Connected GPU'  = ''
    }
}
$result['Monitor'] = $monitor

$sysdev = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object { $_.PNPClass -in @('System', 'Machine') -and $_.Name -match 'PCI Express Root Port|LPC Controller|Chipset|System Timer|ACPI' })) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $b = New-DeviceBlob $d
    $hid = Get-AcpiHid ([string]$d.PNPDeviceID)
    if ($hid) { $b['Device'] = $hid }
    $sysdev[$name] = $b
}
$result['System Devices'] = $sysdev

$json = $result | ConvertTo-Json -Depth 8 -Compress

# Prefer a UTF-8 file over console redirection: Windows PowerShell 5.1 uses
# the OEM code page for redirected stdout, which corrupts Chinese device names.
$rawPath = $env:STAY_REPORT_RAW
if ($rawPath) {
    [System.IO.File]::WriteAllText($rawPath, $json, (New-Object System.Text.UTF8Encoding($false)))
} else {
    [Console]::Out.Write($json)
}
