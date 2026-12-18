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

# Extract VEN-DEV (e.g. 1002-699F) from a PNPDeviceID.
function Get-DeviceId([string]$pnp) {
    if (-not $pnp) { return '' }
    $m = [regex]::Match($pnp, 'VEN_([0-9A-Fa-f]{4}).*?DEV_([0-9A-Fa-f]{4})')
    if ($m.Success) {
        return ('{0}-{1}' -f $m.Groups[1].Value.ToUpperInvariant(), $m.Groups[2].Value.ToUpperInvariant())
    }
    $m = [regex]::Match($pnp, '([0-9A-Fa-f]{4})[&\-]([0-9A-Fa-f]{4})')
    if ($m.Success) {
        return ('{0}-{1}' -f $m.Groups[1].Value.ToUpperInvariant(), $m.Groups[2].Value.ToUpperInvariant())
    }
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
        if ($name -match 'Ryzen\s*AI\s*3\d{2}|Strix') { return 'Zen 5' }
        if ($name -match 'Ryzen\s*9\s*9\d{3}|Granite Ridge') { return 'Zen 5' }
        if ($name -match 'Ryzen\s*(7|5|3)\s*8\d{3}|Hawk Point|Phoenix') { return 'Zen 4' }
        if ($name -match 'Ryzen\s*7\s*7\d{3}|Raphael') { return 'Zen 4' }
        if ($name -match 'Cezanne|Lucienne') { return 'Zen 3' }
        return 'Zen'
    }
    if ($name -match 'Core Ultra 2|Lunar Lake|Arrow Lake') { return 'Arrow Lake' }
    if ($name -match 'Core Ultra|Meteor Lake') { return 'Meteor Lake' }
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
    if ($name -match 'Arc|Alchemist|Xe') { return 'Xe' }
    if ($name -match 'Iris Xe|UHD 7\d{2}|HD 7\d{2}') { return 'UHD 7xx' }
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
    elseif ($name -match 'Core Ultra') { $gen = 14 }
    # ARM 芯片没有 x86 SSE 指令集；给它填 SSE4 会让兼容性判定误放行。
    if ($cpuInfo['Architecture'] -eq 'ARM') {
        $cpuInfo['SIMD Features'] = ''
    } elseif ($gen -ge 3 -or $manufacturer -eq 'AMD') {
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
    # Only real hardware gets a valid bus. HDAUDIO is a genuine sound card class
    # (VEN/DEV embedded in the ID) - do NOT drop it. ROOT/SWD are Windows
    # software endpoints (speakers, streaming) and must never become fake PCI IDs.
    $isRealHardware = $pnp -match '^(PCI|USB|HDAUDIO)\\'
    $b['Bus Type'] = if ($isRealHardware) { 'PCI' } else { '' }
    $b['Device ID'] = if ($isRealHardware) { Get-DeviceId $pnp } else { '' }
    $b['Subsystem ID'] = ''
    $b['PCI Path'] = if ($isRealHardware) { Get-PciPath $pnp } else { '' }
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
    elseif ($name -match 'Lisuan|Moore|Biren|MetaX|Phytium|砺算|摩尔线程|壁仞|沐曦') { $vendor = 'Other' }
    $b['Manufacturer'] = $vendor
    $b['Codename'] = Get-GpuCodename $name
    $b['Device Type'] = if ($vendor -eq 'Intel') { 'Integrated GPU' } else { 'Discrete GPU' }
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
foreach ($d in @($sysDevices | Where-Object { $_.PNPClass -eq 'HIDClass' })) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $b = New-DeviceBlob $d
    $b['Bus Type'] = 'USB'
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
    $monitor[$name] = [ordered]@{ 'Connected GPU' = '' }
}
$result['Monitor'] = $monitor

$sysdev = [ordered]@{}
foreach ($d in @($sysDevices | Where-Object { $_.PNPClass -in @('System', 'Machine') -and $_.Name -match 'PCI Express Root Port|LPC Controller|Chipset|System Timer|ACPI' })) {
    $name = [string]$d.Name
    if (-not $name) { continue }
    $sysdev[$name] = New-DeviceBlob $d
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
