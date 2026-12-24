"""Writes the STAY-hackintosh installer USB on Windows: GPT, one FAT32 partition, EFI/ and com.apple.recovery.boot/.

This is the only part of the tool that erases anything, so all the safety checks live here and not in the UI:
  - USB only. Never the boot disk, the system disk, an offline or read-only disk, or anything under 2 GiB.
  - Over 256 GiB needs allow_large (a USB drive that big is usually somebody's backup drive).
  - The PowerShell checks the disk again (number, serial, size, model) right before Clear-Disk, in the same
    run. If the stick gets pulled and another one plugged in, the new one can get the same disk number.

Layout follows Dortania's Windows guide (diskpart clean / convert gpt / create partition primary / format fs=fat32).
The partition is capped at 16 GiB since Windows won't format FAT32 over 32 GiB. EFI + recovery need about 1 GiB.

NOT TESTED ON WINDOWS YET. So far the script and its checks have only been tested on macOS against fake disks.
"""
import json
import os
import platform
import shutil
import subprocess
import time
import sys

GiB = 1 << 30
MIN_DISK = 2 * GiB
MAX_DISK = 256 * GiB
PART_CAP = 16 * GiB
# 可移动盘的总线类型。USB 盒装的固态移动硬盘走 UASP 协议时，Windows 的 Get-Disk
# 常把 BusType 报成 SCSI 而不是 USB（机械移动硬盘多报 USB）。旧版只认 USB，
# 导致固态移动硬盘在界面被隐藏、写盘时被拒。这里把 SCSI 一并按可移动盘处理；
# 真正的安全线是 IsSystem/IsBoot（内置系统盘/启动盘）与界面二次确认，见 eligible()。
REMOVABLE_BUSES = frozenset(("USB", "SCSI"))
# PowerShell 里对应的判定表达式（Get-Disk 的 BusType 是文本，大小写不敏感）。
PS_REMOVABLE_BUS = "@('USB','SCSI')"


def is_removable_bus(bus):
    """这块盘的总线看起来是不是可移动盘（U 盘 / 移动硬盘 / SSD+USB 盒）。"""
    return str(bus or "").strip().upper() in REMOVABLE_BUSES
BASIC_DATA = "{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}"
# U 盘卷标：显示为 installmacos，而不是 STAY-hackintosh。
LABEL = "installmacos"
# GPT types only an installed OS has: Apple APFS, Apple HFS+, Windows recovery.
# WAS also EFI system and Microsoft reserved: every Rufus, Ventoy or STAY-hackintosh stick has an EFI partition, and Windows adds a
# Microsoft reserved one when it initializes a GPT disk, so 116 users' plain USB sticks were refused (1.0.24 and 1.1.0)
# and a second try on the stick STAY-hackintosh had just written could never pass.
OS_TYPES = "'{7c3457ef-0000-11aa-aa11-00306543ecac}','{48465300-0000-11aa-aa11-00306543ecac}','{de94bba4-06d1-4d40-a16a-bfd50179d6ac}'"
TIMEOUT = 300  # seconds, so a hung format fails instead of waiting forever
# Recovery beside STAY-hackintosh.exe: a recovery image the user brings (see cli_write)
RECOVERY_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "Recovery"))
FIELDS = "Number,FriendlyName,SerialNumber,UniqueId,BusType,Size,IsBoot,IsSystem,IsOffline,OfflineReason,IsReadOnly,PartitionStyle"
# MSFT_Disk.OfflineReason, as Microsoft documents the values
OFFLINE_REASONS = {1: "Windows' SAN policy keeps new disks offline", 2: "a redundant path to another disk",
                   3: "a snapshot disk", 4: "its disk signature collides with another disk's",
                   5: "Windows ran out of resources for it", 6: "it had critical write failures",
                   7: "Windows wants a data integrity scan"}


# Windows errors a raw sector write ends with on sticks that diskpart still erases: 5 access denied, 1117 I/O device error
RAW_REFUSED = (5, 1117)


class UsbError(RuntimeError):
    pass


def _system_tool(*parts):
    """A Windows tool by its full path under System32. 1.7 log 10-10: "FileNotFoundError: [WinError 2]" starting plain
    "powershell" on a PC whose PATH no longer listed it; the tool was there, the lookup was not."""
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    # A 32-bit STAY-hackintosh on 64-bit Windows is redirected from System32 to the 32-bit tools, where the storage WMI provider
    # (Get-Disk, MSFT_Disk) can be missing while the 64-bit one the window reads works: the writer then saw "0 disks"
    # right after the window had listed the stick. Sysnative is the 64-bit System32 for such a process.
    if os.environ.get("PROCESSOR_ARCHITEW6432"):
        native = os.path.join(root, "Sysnative", *parts)
        if os.path.isfile(native):
            return native
    path = os.path.join(root, "System32", *parts)
    return path if os.path.isfile(path) else parts[-1]


def powershell():
    """Windows PowerShell where Windows keeps it, else any on PATH, else PowerShell 7 (pwsh), which has the same Get-Disk
    and Format-Volume. 2.5.5 write logs (10-26, five runs on one PC): stripped-down Windows builds remove
    powershell.exe from System32 and the write stopped before it listed a single disk."""
    found = _system_tool("WindowsPowerShell", "v1.0", "powershell.exe")
    if os.path.isfile(found):
        return found
    for name in ("powershell.exe", "pwsh.exe"):
        on_path = shutil.which(name)
        if on_path:
            return on_path
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), r"C:\Program Files"):
        pwsh = os.path.join(base or "", "PowerShell", "7", "pwsh.exe")
        if base and os.path.isfile(pwsh):
            return pwsh
    return found


# diskpart prints in the OEM code page; "oem" is that codec on Windows (absent elsewhere, where diskpart never runs)
_OEM = "oem" if os.name == "nt" else "utf-8"


def _ps(script):
    if platform.system() != "Windows":
        raise UsbError("the USB writer runs on Windows only")
    # PowerShell writes in the console's code page (GBK, cp866, ...), not UTF-8: on a Chinese Windows reading its output
    # as UTF-8 raised UnicodeDecodeError and the write stopped with an empty "UsbError:" (1.14.1 write logs). It is told
    # to write UTF-8, and anything that still is not is replaced instead of stopping the write.
    cmd = [powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
           "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + script]
    try:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
        except PermissionError:
            # 2.0.4 write logs (10-16, nine runs on one PC, same stick): PowerShell had just erased the stick, and Windows
            # then refused to START it again ("[WinError 5] Access is denied" in CreateProcess) - security software
            # blocking a script host it had let run a moment before. One retry after a pause, then a STOP that says so
            # instead of a raw PermissionError.
            time.sleep(3)
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
            except PermissionError:
                raise UsbError("Windows refused to start PowerShell (access denied) while preparing the stick. Security "
                               "software is blocking it: allow STAY-hackintosh (and PowerShell) in your antivirus or Windows Security "
                               "> Controlled folder access, then try again") from None
        except FileNotFoundError:
            # 2.5.3 write logs (one PC, two runs): the write stopped at once on a bare "[WinError 2] The user cannot find
            # the file specified" - Windows PowerShell was not where Windows keeps it, and the writer reads every disk
            # through it.
            raise UsbError(f"Windows PowerShell is missing ({cmd[0]} was not found), and STAY-hackintosh reads and prepares the "
                           "stick through it. Run 'sfc /scannow' in a Command Prompt opened as administrator to restore "
                           "it, restart, then write again") from None
    except subprocess.TimeoutExpired:
        # 1.15 write log (10-13, a 500 GB hard disk in a USB case): Format-Volume ran past the limit and the raw
        # TimeoutExpired, PowerShell command line and all, was the STOP. It is a UsbError the format step can recover from.
        raise UsbError(f"Windows did not finish preparing the stick within {TIMEOUT} s") from None
    if p.returncode != 0:
        # 1.15 write log (10-14, a "General UDisk"): PowerShell exited non-zero and printed nothing, and the STOP read
        # just "UsbError:". The exit code is the only trace left, so it is named.
        raise UsbError((p.stderr or p.stdout).strip()[-1500:]
                       or f"Windows PowerShell stopped with exit code {p.returncode} (0x{p.returncode & 0xFFFFFFFF:08X}) "
                          "and printed no reason while preparing the stick")
    if p.stderr.strip():
        # a non-terminating PowerShell error ("Get-Disk : Invalid class") exits 0 with no output; without this line the
        # log said only "Windows lists 0 disk(s)" and the cause was lost
        print("WARN PowerShell: " + " ".join(p.stderr.split())[-400:])
    return p.stdout


def _repair_storage_wmi():
    """Re-registers Windows' storage WMI provider (what Get-Disk and MSFT_Disk read): users whose STAY-hackintosh listed no disks
    at all fixed it by running exactly this as administrator (mofcomp storagewmi.mof in System32\\wbem). The writer runs
    elevated, so it does it once itself. Returns whether mofcomp ran and succeeded."""
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    sysdir = "Sysnative" if os.environ.get("PROCESSOR_ARCHITEW6432") else "System32"
    wbem = os.path.join(root, sysdir, "wbem")
    mof, tool = os.path.join(wbem, "storagewmi.mof"), os.path.join(wbem, "mofcomp.exe")
    if not (os.path.isfile(mof) and os.path.isfile(tool)):
        print("WARN storage WMI repair not possible: storagewmi.mof or mofcomp.exe is missing")
        return False
    try:
        p = subprocess.run([tool, mof], cwd=wbem, capture_output=True, text=True, encoding=_OEM, errors="replace", timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"WARN storage WMI repair did not run: {e}")
        return False
    print(f"OK storage WMI repair (mofcomp storagewmi.mof) exit {p.returncode}")
    return p.returncode == 0


# MSFT_Disk's numeric codes, as Get-Disk names them (BusType and PartitionStyle are compared as text below)
BUS_NAMES = {1: "SCSI", 3: "ATA", 7: "USB", 8: "RAID", 10: "SAS", 11: "SATA", 12: "SD", 13: "MMC", 17: "NVMe"}
STYLE_NAMES = {0: "RAW", 1: "MBR", 2: "GPT"}


def _as_list(out):
    d = json.loads(out or "[]")
    return d if isinstance(d, list) else [d]


# Win32_DiskDrive reports a CHS-rounded size, up to one cylinder (255 x 63 x 512 = 8,225,280 bytes) short of the disk.
WMI_SIZE_SLACK = 16 * (1 << 20)


# The disk holding the EFI system partition this Windows started from, for the WMI route (no storage cmdlets).
# Win32_DiskPartition.BootPartition marks every disk's active/EFI partition, a bootable stick's too, so it cannot say
# which one the PC booted from; the volume Windows reports as its system volume can. It is found by its drive letter
# when it has one, else mounted for a moment with `mountvol <letter> /s` (removed again at once); then classic WMI maps
# the letter to a disk. $espKnown stays $false when neither works (legacy BIOS start, no free letter), and the callers
# then refuse every disk with a boot partition, as before 2.6.4.
_BOOT_ESP_PS = r"""$espDisk = -1; $espKnown = $false
try {
  $sv = @(Get-WmiObject -Class Win32_Volume -Filter "SystemVolume=True" -ErrorAction SilentlyContinue | Where-Object { $_.DriveLetter })
  $tmp = $null
  if ($sv.Count -eq 1) { $l = $sv[0].DriveLetter } else {
    $used = @(Get-WmiObject -Class Win32_LogicalDisk | ForEach-Object { $_.DeviceID.Substring(0, 1).ToUpper() })
    $free = @('R','S','T','U','V','W','X','Y','Z') | Where-Object { $used -notcontains $_ } | Select-Object -First 1
    $l = $null
    if ($free) { & mountvol.exe "$($free):" /s 2>&1 | Out-Null; if ($LASTEXITCODE -eq 0) { $l = "$($free):"; $tmp = $l } }
  }
  if ($l) {
    for ($i = 0; $i -lt 10 -and -not $espKnown; $i++) {
      $d = @(Get-WmiObject -Query "ASSOCIATORS OF {Win32_LogicalDisk.DeviceID='$l'} WHERE AssocClass=Win32_LogicalDiskToPartition" -ErrorAction SilentlyContinue | ForEach-Object { $_.DiskIndex })
      if ($d.Count) { $espDisk = [int]$d[0]; $espKnown = $true } else { Start-Sleep -Milliseconds 300 }
    }
  }
} catch { } finally { if ($tmp) { & mountvol.exe $tmp /d 2>&1 | Out-Null } }
"""


def _wmi_disks():
    """Every disk through classic WMI (Win32_DiskDrive), in list_disks' fields, marked Via=Win32_DiskDrive. 2.5.4 logs
    (22 PCs): Get-Disk and MSFT_Disk listed 0 disks while Win32_DiskDrive listed 2-4; on 8 of them the Storage Management
    Provider service (smphost) did not exist at all, which no repair brings back. Index is the PhysicalDrive number the
    storage cmdlets and diskpart use. The boot and system disks are found through the partitions Windows boots from and
    runs from, so eligible() refuses them exactly as it does a Get-Disk listing.
    Win32_DiskPartition.BootPartition marks a disk's active (MBR) or EFI system (GPT) partition, which every bootable
    stick has, a stick STAY-hackintosh wrote before included. Counted on USB disks it refused the picked stick as "the disk the
    computer booted from": 2.6.3 uploads, 28 of the 29 writes that took this route. It is counted on the other disks
    only; a USB disk Windows runs from is still refused through the system drive ($sys)."""
    out = _ps("""$ErrorActionPreference = 'SilentlyContinue'
""" + _BOOT_ESP_PS + """$sysd = $env:SystemDrive
$sys = @(Get-WmiObject -Query "ASSOCIATORS OF {Win32_LogicalDisk.DeviceID='$sysd'} WHERE AssocClass=Win32_LogicalDiskToPartition" | ForEach-Object { $_.DiskIndex })
$usbd = @(Get-WmiObject -Class Win32_DiskDrive | Where-Object { $_.InterfaceType -eq 'USB' -or ($_.PNPDeviceID + '') -like 'USBSTOR\\*' } | ForEach-Object { $_.Index })
$boot = @(Get-WmiObject -Class Win32_DiskPartition | Where-Object { $_.BootPartition -and (-not $espKnown -or $usbd -notcontains $_.DiskIndex) } | ForEach-Object { $_.DiskIndex })
if ($espKnown) { $boot += $espDisk }
@(Get-WmiObject -Class Win32_DiskDrive | ForEach-Object {
  [pscustomobject]@{ Index = $_.Index; Model = $_.Model; SerialNumber = $_.SerialNumber; PNPDeviceID = $_.PNPDeviceID;
    InterfaceType = $_.InterfaceType; MediaType = $_.MediaType; Size = [int64]$_.Size;
    IsSystem = ($sys -contains $_.Index); IsBoot = ($boot -contains $_.Index) } }) | ConvertTo-Json -Compress""")
    disks = []
    for w in _as_list(out):
        if not isinstance(w, dict) or w.get("Index") is None:
            continue
        pnp = (w.get("PNPDeviceID") or "").strip()
        itype = (w.get("InterfaceType") or "").upper()
        # UASP 固态移动硬盘 InterfaceType 可能是 SCSI，但 PNPDeviceID 仍是 USBSTOR\ 或 USB\ 开头。
        usb = itype == "USB" or pnp.upper().startswith("USBSTOR\\") or pnp.upper().startswith("USB\\")
        # 归入可移动盘总线：报 USB 的保持 USB；报 SCSI 但物理是 USB 的也当可移动盘。
        bus = "USB" if usb else (itype or "unknown")
        disks.append({"Number": int(w["Index"]), "FriendlyName": (w.get("Model") or "").strip(),
                      "SerialNumber": (w.get("SerialNumber") or "").strip(), "UniqueId": pnp,
                      "BusType": bus, "Size": int(w.get("Size") or 0),
                      "IsBoot": bool(w.get("IsBoot")), "IsSystem": bool(w.get("IsSystem")), "IsOffline": False,
                      "IsReadOnly": False, "PartitionStyle": "unknown", "Via": "Win32_DiskDrive"})
    return disks


def list_disks(_repaired=False):
    """Every disk, with the fields eligible() and the write read. Get-Disk first; when it lists nothing at all (2.2.0
    write logs, two PCs: "Windows lists 0 disk(s)" right after the window had listed the stick through WMI, so every
    write stopped as DISK-RENUMBERED), the same MSFT_Disk class the window reads, with its numeric bus and partition
    codes named the way Get-Disk names them."""
    disks = _as_list(_ps(f"Get-Disk | Select-Object {FIELDS} | ConvertTo-Json -Compress"))
    if disks:
        return disks
    raw = _as_list(_ps(f"Get-CimInstance -Namespace root/Microsoft/Windows/Storage -ClassName MSFT_Disk | "
                       f"Select-Object {FIELDS} | ConvertTo-Json -Compress"))
    for d in raw:
        if isinstance(d.get("BusType"), int):
            d["BusType"] = BUS_NAMES.get(d["BusType"], f"bus {d['BusType']}")
        if isinstance(d.get("PartitionStyle"), int):
            d["PartitionStyle"] = STYLE_NAMES.get(d["PartitionStyle"], "RAW")
    if raw:
        print(f"OK Get-Disk listed nothing; {len(raw)} disk(s) read from MSFT_Disk instead")
    elif not _repaired and _repair_storage_wmi():
        # every PC has at least the disk Windows runs from: an empty list means the storage provider is broken
        return list_disks(_repaired=True)
    if not raw:
        raw = _wmi_disks()
        if raw:
            print(f"OK the storage service listed no disks; {len(raw)} disk(s) read from Win32_DiskDrive instead "
                  "(the stick is checked there and erased with diskpart)")
    return raw


def _log_powershell_context():
    """One line on the PowerShell the writer starts, for a disk list that came back empty: its version, language mode
    (Constrained Language Mode blocks parts of the Storage module), whether it is 64-bit, the Storage module it loads,
    and the two services Get-Disk depends on. Never raises: this is a diagnostic, not a step."""
    try:
        out = _ps("$m = Get-Module -ListAvailable Storage | Select-Object -First 1; "
                  "$s = Get-Service smphost, winmgmt -ErrorAction SilentlyContinue | ForEach-Object { \"$($_.Name)=$($_.Status)\" }; "
                  # 2.5.3 (32 PCs): Get-Disk and Get-CimInstance MSFT_Disk empty with both services running and the
                  # provider re-registered, while the window read MSFT_Disk through .NET's WMI. These counts say which
                  # other route still sees the disks: the classic WMI API, Win32_DiskDrive, the storage subsystem.
                  "$wm = @(Get-WmiObject -Namespace root/Microsoft/Windows/Storage -Class MSFT_Disk -ErrorAction SilentlyContinue).Count; "
                  "$dd = @(Get-WmiObject -Class Win32_DiskDrive -ErrorAction SilentlyContinue).Count; "
                  "$ss = @(Get-StorageSubSystem -ErrorAction SilentlyContinue).Count; "
                  "$ad = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole("
                  "[Security.Principal.WindowsBuiltInRole]::Administrator); "
                  "\"PowerShell $($PSVersionTable.PSVersion) mode=$($ExecutionContext.SessionState.LanguageMode) "
                  "x64=$([Environment]::Is64BitProcess) Storage=$($m.Version) services=$($s -join ',') "
                  "wmi-MSFT_Disk=$wm Win32_DiskDrive=$dd subsystems=$ss admin=$ad\"")
        print("OK disk list context: " + " ".join(out.split())[:300]
              + f"; writer x64={sys.maxsize > 2**32}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"WARN disk list context unavailable: {type(e).__name__}: {str(e)[:200]}", flush=True)


def eligible(disk, allow_large=False):
    """Returns (ok, reasons): every reason this disk can't be erased, worded for the user."""
    why = []
    # 只认 USB 会把走 UASP 的固态移动硬盘（BusType=SCSI）判成"不是 USB 盘"而拒绝。
    # 放宽到 USB/SCSI；内置系统盘/启动盘仍由下面的 IsBoot/IsSystem 硬拦。
    if not is_removable_bus(disk.get("BusType")):
        why.append(f"not a removable disk (bus: {disk.get('BusType')})")
    if disk.get("IsBoot"):
        why.append("this is the disk the computer booted from")
    if disk.get("IsSystem"):
        why.append("this disk holds the system partition")
    if disk.get("IsOffline"):
        # 2.6.5 write logs (6, two sticks, 10-31): the bare "the disk is offline" said neither why nor what to do.
        # Windows keeps the reason in MSFT_Disk.OfflineReason.
        reason = OFFLINE_REASONS.get(disk.get("OfflineReason"), "")
        why.append("Windows has this stick offline" + (f" ({reason})" if reason else "") + ". Open Disk Management "
                   "(right-click Start), right-click the stick's disk and choose Online, or unplug it and plug it into "
                   "another USB port, then press Write again")
    if disk.get("IsReadOnly"):
        # 2.6.5/2.6.6 write logs (22, 10-31..11-02): the bare "the disk is read-only (a lock switch, or a
        # failing stick)" named the two causes and no action, and 15 of the 22 reported it together with
        # "offline" - which is the pair Windows shows for a stick whose controller has gone read-only to
        # protect its remaining cells. That stick will not come back; the lock switch will.
        why.append("Windows cannot write to this stick (it is marked read-only). If the stick has a small lock "
                   "switch on its side, slide it the other way and press Write again. Sticks with no switch report "
                   "this when their controller has turned read-only because the memory is worn out, and that cannot "
                   "be undone - use a different USB stick")
    size = int(disk.get("Size") or 0)
    if size < MIN_DISK:
        why.append(f"too small ({size / GiB:.1f} GiB; the installer needs 2)")
    if size > MAX_DISK and not allow_large:
        why.append(f"{size / GiB:.0f} GiB is larger than any USB stick STAY-hackintosh expects - confirm it is not a backup drive")
    return not why, why


def _q(s):
    return "'" + str(s or "").replace("'", "''") + "'"


def same_stick_ps(disk):
    """PowerShell that sets $same when disk $d is still the stick the user picked. The serial decides, except for USB
    controllers that report a new serial on every read (10-10: one SMI stick, 7 writes, 7 different serials, every write
    refused "not the USB stick you picked"). Then the stick still counts as the same one only when it is the ONLY USB disk
    with that exact size and model, it sits at the picked disk number, and no disk carries the picked serial."""
    n, size = int(disk["Number"]), int(disk["Size"])
    return f"""$sn = {_q((disk.get('SerialNumber') or '').strip())}
$same = (($d.SerialNumber + '').Trim() -eq $sn)
if (-not $same) {{
  $twins = @(Get-Disk -ErrorAction SilentlyContinue | Where-Object {{ $_.BusType -in {PS_REMOVABLE_BUS} -and $_.Size -eq {size} -and $_.FriendlyName -eq {_q(disk.get('FriendlyName'))} }})
  $named = @(Get-Disk -ErrorAction SilentlyContinue | Where-Object {{ $sn -and (($_.SerialNumber + '').Trim() -eq $sn) }})
  $same = ($twins.Count -eq 1 -and $twins[0].Number -eq {n} -and $named.Count -eq 0)
}}
"""


def format_script(disk):
    """Builds the PowerShell that re-checks the disk, erases it, and prints the new drive letter. Doesn't run it."""
    ok, why = eligible(disk, allow_large=True)
    if not ok:
        raise UsbError("refusing: " + "; ".join(why))
    n, size = int(disk["Number"]), int(disk["Size"])
    psize = min(size - 64 * (1 << 20), PART_CAP)
    # 标称容量 != Clear-Disk 之后实际可分配空间（控制器保留扇区、残留 GPT/MSR
    # 元数据、虚标盘）。旧代码硬指定 -Size (size-64MB)，实际空间略小就会让
    # New-Partition 报 StorageWMI 40000 "Not enough available capacity"。
    # 未触及 16 GiB 上限时让 Windows 按实际可用空间建分区；超过上限的大盘仍
    # 限死在 PART_CAP（FAT32 上限 32 GB，留足余量）。
    size_arg = "-UseMaximumSize" if psize == size - 64 * (1 << 20) else f"-Size {psize}"
    return f"""$ErrorActionPreference = 'Stop'
$d = Get-Disk -Number {n}
{same_stick_ps(disk)}if (-not $same -or $d.Size -ne {size} -or
    $d.FriendlyName -ne {_q(disk.get('FriendlyName'))} -or $d.BusType -notin {PS_REMOVABLE_BUS} -or $d.IsBoot -or $d.IsSystem) {{
  throw 'STAY-hackintosh: disk {n} is not the removable stick you picked any more. Nothing was erased.'
}}
if ($d.PartitionStyle -ne 'RAW') {{ Clear-Disk -Number {n} -RemoveData -RemoveOEM -Confirm:$false }}
# Some USB controllers (e.g. SMI) ignore Clear-Disk's table reset: the partition table is empty but the
# disk stays GPT/MBR and is still flagged "initialized", so Initialize-Disk refuses it with 41001. Only
# a genuinely RAW disk can be initialized; otherwise keep whatever style the controller left us with.
$d = Get-Disk -Number {n}
if ($d.PartitionStyle -eq 'RAW') {{
try {{
Initialize-Disk -Number {n} -PartitionStyle GPT -ErrorAction Stop
}} catch {{
if ($_.Exception.Message -notmatch 'already been initialized') {{ throw }}
}}
}}
$d = Get-Disk -Number {n}
$gpt = ($d.PartitionStyle -ne 'MBR')
if ($gpt) {{
$p = New-Partition -DiskNumber {n} {size_arg} -AssignDriveLetter -GptType '{BASIC_DATA}'
}} else {{
# MBR disk: -GptType is invalid here (StorageWMI 41006). A plain primary FAT32 partition is what
# STAY-hackintosh's diskpart path writes and boots macOS recovery over UEFI just as well.
$p = New-Partition -DiskNumber {n} {size_arg} -AssignDriveLetter
}}
Format-Volume -Partition $p -FileSystem FAT32 -NewFileSystemLabel '{LABEL}' -Confirm:$false | Out-Null
(Get-Partition -DiskNumber {n} -PartitionNumber $p.PartitionNumber).DriveLetter
"""


def check_script(disk, erase_os=False):
    """PowerShell that only READS: throws unless disk N is still the exact stick the user picked. Unless erase_os (the
    user confirmed a second time), it also throws when the stick holds a Mac or Windows system/installer partition and
    names each one, so the app can ask. WAS a hard stop: a stick made by createinstallmedia (HFS+) or an earlier macOS
    install could never be reused (1.2.0 logs), and the message told people to delete volumes by hand."""
    ok, why = eligible(disk, allow_large=True)
    if not ok:
        raise UsbError("refusing: " + "; ".join(why))
    n, size = int(disk["Number"]), int(disk["Size"])
    return f"""$ErrorActionPreference = 'Stop'
$d = Get-Disk -Number {n} -ErrorAction SilentlyContinue
if (-not $d) {{ throw 'STAY-hackintosh: disk {n} is not attached any more (Windows renumbered the stick). Nothing was erased. Press Refresh, pick the stick again and write.' }}
{same_stick_ps(disk)}if (-not $same -or $d.Size -ne {size} -or
    $d.FriendlyName -ne {_q(disk.get('FriendlyName'))} -or $d.BusType -notin {PS_REMOVABLE_BUS} -or $d.IsBoot -or $d.IsSystem) {{
  throw 'STAY-hackintosh: disk {n} is not the removable stick you picked any more. Nothing was erased.'
}}
""" + ("" if erase_os else f"""$os = @(Get-Partition -DiskNumber {n} -ErrorAction SilentlyContinue | Where-Object {{ $_.GptType -in {OS_TYPES} }})
if ($os.Count) {{
  $kinds = @{{'{{7c3457ef-0000-11aa-aa11-00306543ecac}}'='Mac APFS'; '{{48465300-0000-11aa-aa11-00306543ecac}}'='Mac HFS+'; '{{de94bba4-06d1-4d40-a16a-bfd50179d6ac}}'='Windows recovery'}}
  $list = ($os | ForEach-Object {{ $kinds[$_.GptType] + ' ' + [math]::Round($_.Size / 1GB, 1) + ' GB' }}) -join ', '
  throw ('STAY-hackintosh-OS-PARTITIONS: disk {n} holds ' + $list + '. Nothing was erased.')
}}
""")


def wmi_check_script(disk, erase_os=False):
    """check_script for a disk listed through Win32_DiskDrive (no storage cmdlets on this PC): disk N must still be the
    same model, serial and size, on USB, and not the disk Windows boots or runs from. Unless erase_os, a partition
    Windows cannot name (an Apple or Linux one shows as "GPT: Unknown") stops the write so the app can ask."""
    ok, why = eligible(disk, allow_large=True)
    if not ok:
        raise UsbError("refusing: " + "; ".join(why))
    n, size = int(disk["Number"]), int(disk["Size"])
    return _BOOT_ESP_PS + f"""$ErrorActionPreference = 'Stop'
$d = @(Get-WmiObject -Class Win32_DiskDrive -ErrorAction SilentlyContinue | Where-Object {{ $_.Index -eq {n} }})
if (-not $d.Count) {{ throw 'STAY-hackintosh: disk {n} is not attached any more (Windows renumbered the stick). Nothing was erased. Press Refresh, pick the stick again and write.' }}
$d = $d[0]
$sysd = $env:SystemDrive
$sys = @(Get-WmiObject -Query "ASSOCIATORS OF {{Win32_LogicalDisk.DeviceID='$sysd'}} WHERE AssocClass=Win32_LogicalDiskToPartition" | ForEach-Object {{ $_.DiskIndex }})
$usb = ($d.InterfaceType -in @('USB','SCSI')) -or (($d.PNPDeviceID + '') -like 'USBSTOR\\*') -or (($d.PNPDeviceID + '') -like 'USB\\*')
$bootHere = if ($espKnown) {{ $espDisk -eq {n} }} else {{ @(Get-WmiObject -Class Win32_DiskPartition | Where-Object {{ $_.BootPartition -and $_.DiskIndex -eq {n} }}).Count -gt 0 }}
if ([int64]$d.Size -ne {size} -or ($d.Model + '').Trim() -ne {_q(disk.get('FriendlyName'))} -or
    ($d.SerialNumber + '').Trim() -ne {_q((disk.get('SerialNumber') or '').strip())} -or -not $usb -or
    ($sys -contains {n}) -or $bootHere) {{
  throw 'STAY-hackintosh: disk {n} is not the USB stick you picked any more. Nothing was erased.'
}}
""" + ("" if erase_os else f"""$odd = @(Get-WmiObject -Class Win32_DiskPartition | Where-Object {{ $_.DiskIndex -eq {n} -and ($_.Type + '') -like '*Unknown*' }})
if ($odd.Count) {{
  $list = ($odd | ForEach-Object {{ 'a partition Windows cannot read ' + [math]::Round($_.Size / 1GB, 1) + ' GB' }}) -join ', '
  throw ('STAY-hackintosh-OS-PARTITIONS: disk {n} holds ' + $list + ' (it may be a Mac or Linux system). Nothing was erased.')
}}
""")


def diskpart_script(disk, letter):
    """The standard Windows erase: diskpart clean, MBR, one FAT32 partition. Windows' FAT32 formatter stops at 32 GB, so 16 GB."""
    n, size = int(disk["Number"]), int(disk["Size"])
    mb = min(size - 64 * (1 << 20), PART_CAP) // (1 << 20)
    # "convert gpt" refused this SanDisk after clean ("select an empty MBR disk") ; MBR is the STAY-hackintosh Probe's proven
    # sequence and UEFI/OpenCore boot a FAT32 MBR stick the same. "rescan" lets Windows see the cleaned disk before convert.
    # "clean" -> "Access is denied" once the stick had a mounted letter (Z:) from an earlier run. Dismount every
    # volume on it first (remove all dismount), clear a read-only flag, then clean.
    # "select volume Z" failed ("volume you selected is not valid") in the app's session: release() frees letters instead.
    return "\r\n".join([f"select disk {n}", "attributes disk clear readonly noerr",
                         "clean", "rescan", f"select disk {n}", "convert mbr",
                         f"create partition primary size={mb}", f"format fs=fat32 quick label={LABEL}", "active",
                         f"assign letter={letter}", "exit"]) + "\r\n"


def letters_on(n):
    """Drive letters of every volume on disk n (empty off Windows, so the script stays testable)."""
    if platform.system() != "Windows":
        return []
    out = _ps(f"(Get-Partition -DiskNumber {int(n)} -ErrorAction SilentlyContinue | Where-Object DriveLetter).DriveLetter")
    return [c.strip() for c in out.split() if len(c.strip()) == 1 and c.strip().isalpha()]


def current_number(disk):
    """The stick's disk number now. Taking a stick offline and online (the write's own retry, release()) can give it a
    new number: a 1.15 write log (10-13, ADATA USB Flash Drive) then sent diskpart "select disk 3" and got "The disk
    you specified is not valid". Found again by serial; by size and model when the serial does not identify exactly one
    disk (some controllers report a new serial on every read); the number the user picked when neither does."""
    n = int(disk["Number"])
    if platform.system() != "Windows":
        return n
    out = _ps(f"""$sn = {_q((disk.get('SerialNumber') or '').strip())}; $sz = {int(disk['Size'])}; $fn = {_q(disk.get('FriendlyName'))}
$all = @(Get-Disk -ErrorAction SilentlyContinue)
$hit = @($all | Where-Object {{ $sn -and (($_.SerialNumber + '').Trim() -eq $sn) }})
if ($hit.Count -ne 1) {{ $hit = @($all | Where-Object {{ $_.Size -eq $sz -and $_.FriendlyName -eq $fn -and $_.BusType -in {PS_REMOVABLE_BUS} }}) }}
if ($hit.Count -eq 1) {{ Write-Output "NUMBER=$($hit[0].Number)" }}
""")
    got = next((ln.split("=", 1)[1].strip() for ln in (out or "").splitlines() if ln.startswith("NUMBER=")), "")
    return int(got) if got.isdigit() else n


def release(n):
    """Frees the stick before diskpart clean: drops its drive letters and cycles it offline/online so no process holds a
    handle (diskpart's "Access is denied" on clean, ). Every step may fail harmlessly; clean reports the real error."""
    _ps(f"""$ErrorActionPreference = 'SilentlyContinue'
foreach ($p in @(Get-Partition -DiskNumber {n} | Where-Object DriveLetter)) {{
  Remove-PartitionAccessPath -DiskNumber {n} -PartitionNumber $p.PartitionNumber -AccessPath ($p.DriveLetter + ':\\') }}
Set-Disk -Number {n} -IsReadOnly $false
# an offline/online cycle here made the next clean fail "The device is not ready" (): only wait until it reads Online
for ($i = 0; $i -lt 30 -and (Get-Disk -Number {n}).OperationalStatus -ne 'Online'; $i++) {{ Start-Sleep -Seconds 1 }}
exit 0
""")


def _copy_settled(src, dst, root, tries=6, sleep=time.sleep):
    """copytree that survives the stick's volume blinking out for a moment: "device not ready" (WinError 21) and
    access denied mid-copy on 1.2.0 sticks, while Windows or an antivirus re-read the fresh FAT32 volume."""
    for attempt in range(tries):
        try:
            shutil.copytree(src, dst, dirs_exist_ok=True)
            return
        except (shutil.Error, OSError) as error:
            if attempt == tries - 1:
                # 2.6.5 write logs NM-A7T6904A, NM-667B19WZ: the image was written and read back, then the stick's drive
                # disappeared for the whole retry window and the stop was a bare "FileNotFoundError: ... 'E:\\'".
                if getattr(error, "filename", None) == root and not os.path.isdir(root):
                    raise UsbError(f"the stick's drive {root} went away while the EFI was copied, after the macOS image "
                                   "was written and checked: the stick dropped off USB. Plug it into a USB port on the "
                                   "back of the PC (not a hub or front panel) and write again; if it happens again, use "
                                   "another stick") from error
                # shutil.Error carries one (source, destination, reason) per file: the STOP was that whole list with
                # the user's paths in it (1.15 write log 10-14, WinError 433 on every BlueToolFixup file). One line.
                if isinstance(error, shutil.Error) and error.args and isinstance(error.args[0], list) and error.args[0]:
                    bad = error.args[0]
                    first = bad[0][2] if isinstance(bad[0], tuple) and len(bad[0]) == 3 else str(bad[0])
                    raise UsbError(f"copying the EFI to the stick failed for {len(bad)} file(s): {first}") from error
                raise
            print(f"(the stick was busy: {type(error).__name__}; trying the copy again)", flush=True)
            for _ in range(20):
                if os.path.isdir(root):
                    break
                sleep(1)
            sleep(2)


def _free_letter():
    """A drive letter for the stick: Z: down to G: first, then F:, E: and D:. 2.6.5 write logs (one PC, 7 writes,
    10-31) stopped "no free drive letter between G: and Z:" with nothing saying which letters were taken or by what,
    and D: to F: were never tried. The stop now lists the letters Windows reports in use."""
    import string  # noqa: PLC0415
    used = {d[0].upper() for d in (os.listdrives() if hasattr(os, "listdrives") else [])}
    for c in list(reversed(string.ascii_uppercase[6:])) + ["F", "E", "D"]:
        if c not in used and not os.path.exists(c + ":\\"):
            return c
    raise UsbError("no free drive letter between D: and Z: (in use: " + (" ".join(sorted(used)) or "none listed") + "). "
                   "Disconnect network drives and card readers you do not need, or remove a letter in Disk Management, "
                   "and press Write again")


# diskpart exits with the HRESULT of the command that failed. 0x80070005 is "access denied": seen on 1.13 (two
# reports, 10-11) after all retries, where the bare number told the user nothing.
E_ACCESSDENIED = 0x80070005


def _diskpart_failure(code, output):
    """The stop shown when diskpart could not erase the stick, naming the cause when the exit code identifies one."""
    if code & 0xFFFFFFFF == E_ACCESSDENIED:
        return ("Windows refused access to the stick (access denied, diskpart 0x80070005) - nothing was erased. The stick "
                "is write-protected (check for a lock switch on it or its card adapter), or another program has it open: "
                "close Explorer windows showing it, other USB tools (Rufus, balenaEtcher, Ventoy) and any antivirus scan "
                "of it, unplug it and plug it back in, then try again. If it still refuses, use another stick. "
                f"diskpart said: {output}")
    return f"Windows could not erase the stick (diskpart exit {code}): {output}"


def _diskpart(script):
    """diskpart /s from a fresh private temp file: /s mode stops at the first failed command with a non-zero exit."""
    import tempfile  # noqa: PLC0415
    fd, sp = tempfile.mkstemp(prefix="STAY-hackintosh-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="ascii", newline="") as fh:
            fh.write(script)
        p = subprocess.run([_system_tool("diskpart.exe"), "/s", sp], capture_output=True, text=True,
                           encoding=_OEM, errors="replace", timeout=TIMEOUT)
        for _ in range(3):  # a just-released stick can refuse clean ("not ready"/"access denied") for a few seconds
            if p.returncode == 0:
                break
            time.sleep(5)
            p = subprocess.run([_system_tool("diskpart.exe"), "/s", sp], capture_output=True, text=True,
                           encoding=_OEM, errors="replace", timeout=TIMEOUT)
        if p.returncode != 0:
            raise UsbError(_diskpart_failure(p.returncode, (p.stdout or p.stderr).strip()[-1200:]))
    finally:
        os.remove(sp)


def stick_name(disk):
    """How to call this stick back to its owner: its model and the size it claims, never its serial. The write
    log already carries --stick-name; the readback stop did not, so a user whose PC has three USB devices in
    it was told "use another USB stick" without being told which one had failed."""
    name = (disk.get("FriendlyName") or "").strip()
    try:
        size = int(disk.get("Size") or 0)
    except (TypeError, ValueError):
        size = 0
    both = " ".join(x for x in [name, f"{size / GiB:.0f} GiB" if size else ""] if x)
    return both or "the USB stick"


FINISH_SETUP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "finish-setup.sh")


def verify_efi_copy(source, destination, copy=None):
    """Read the written EFI files back before reporting a ready installer. A file that differs is copied once more and
    checked again: a 1.15 write (10-13) stopped on OC/Kexts/itlwm.kext alone, the shape of an antivirus scan holding or
    changing one file, or one bad write. Still different after that, the write stops and says which files."""
    import hashlib

    def digest(path):
        hasher = hashlib.sha256()
        with open(path, 'rb') as stream:
            for block in iter(lambda: stream.read(1 << 20), b''):
                hasher.update(block)
        return hasher.digest()

    def differing():
        bad = []
        for folder, _, files in os.walk(source):
            for name in files:
                original = os.path.join(folder, name)
                relative = os.path.relpath(original, source)
                target = os.path.join(destination, relative)
                if not os.path.isfile(target) or digest(original) != digest(target):
                    bad.append(relative)
        return bad

    bad = differing()
    if bad:
        copy = copy or shutil.copy2
        print(f"(the stick kept {len(bad)} EFI file(s) different from the build; copying them again)", flush=True)
        for relative in bad:
            target = os.path.join(destination, relative)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            try:
                copy(os.path.join(source, relative), target)
            except OSError as error:
                print(f"(copying {relative} again failed: {type(error).__name__})", flush=True)
        bad = differing()
    if bad:
        raise UsbError('The written EFI did not match the build: ' + ', '.join(bad[:4]) + (' ...' if len(bad) > 4 else '')
                       + '. The stick is not ready. If an antivirus is running, let it allow the STAY-hackintosh folder and write again.')

STICK_ADVICE = (" - the USB stick stopped accepting writes. That is the stick or its port, not the build: plug it into a "
                "rear USB port on the motherboard (not a hub or the front panel), or use another stick (16 GB or more, a "
                "known brand), and press Next again.")


ACCESS_ADVICE = (" - Windows refused STAY-hackintosh permission to write to the USB stick (Access is denied). That is Windows security, "
                 "not the stick: Controlled folder access (Windows Security > Virus & threat protection > Ransomware "
                 "protection > Allow an app through Controlled folder access: add STAY-hackintosh), a company policy that blocks "
                 "writing to removable drives, or antivirus software. Allow STAY-hackintosh there, or pause it for the write, and "
                 "press Next again.")


GONE_ADVICE = (" - STAY-hackintosh wrote these files itself a moment earlier, so something removed them since: almost always antivirus "
               "quarantining a kext or EFI driver it does not recognise (26 uploads stopped here). Open your antivirus' "
               "quarantine or protection history, restore the files STAY-hackintosh wrote, add STAY-hackintosh's folder as an exclusion, then "
               "press Build again. The stick was not erased.")


def gone_hint(reasons):
    """Advice when the validator found built files missing (F42): the build wrote them, so their absence means removal."""
    return GONE_ADVICE if any(" missing on disk" in r or "executable missing" in r or "Info.plist missing" in r
                              for r in reasons) else ""


def stick_hint(e):
    """Advice for a write that died because the stick did. 1.9.0 logs (10-10): format.com "Invalid media or Track 0 bad",
    EINVAL copying the driver package after a full download, PermissionError/OSError mid-image ("the stick's file could
    not be reopened"), and the disk vanishing all reached users as bare errors with nothing to do about them."""
    s = str(e)
    # WinError 5 "Access is denied" (errno 13 in Python, so the errno test below never saw it): 15 uploads stopped here bare,
    # writing com.apple.recovery.boot on the stick. The stick takes other writes; something refused this program.
    if getattr(e, "winerror", None) == 5 or "[WinError 5]" in s:
        return ACCESS_ADVICE
    # WinError 433 "a device which does not exist" / 1167 "the device is not connected": the stick dropped off the bus
    # mid-copy (1.15 write logs 10-14). "read back different" = the bytes on the stick are not the bytes written.
    if isinstance(e, OSError) and getattr(e, "errno", None) in (5, 22) or "could not be reopened" in s \
            or "Track 0 bad" in s or "Invalid media" in s or "not attached any more" in s \
            or "WinError 433" in s or "WinError 1167" in s or "read back different from the stick" in s:
        return STICK_ADVICE
    return ""


def refind(disks, uid, size, name):
    """The stick the user picked, by what it is rather than its number: Windows renumbers USB disks (an offline/online
    cycle, a re-plug, another drive), and 26 PCs on 2.1.0 stopped with STAY-hackintosh-DISK-RENUMBERED. Its UniqueId first; size and
    model when the id does not name exactly one USB disk (some controllers report a new id on every read). None when
    neither names exactly one, so a different disk is never taken for it."""
    uid = (uid or "").strip()
    if uid:
        hit = [d for d in disks if (d.get("UniqueId") or "").strip() == uid]
        if len(hit) == 1:
            return hit[0]
    def same_size(d):
        have, want = int(d.get("Size") or 0), int(size or -1)
        if d.get("Via") == "Win32_DiskDrive":
            return 0 <= want - have < WMI_SIZE_SLACK
        return have == want
    hit = [d for d in disks if is_removable_bus(d.get("BusType")) and same_size(d)
           and (d.get("FriendlyName") or "").strip() == (name or "").strip()]
    return hit[0] if len(hit) == 1 else None
