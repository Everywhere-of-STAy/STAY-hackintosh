"""制作 macOS 启动盘：从 Apple 取恢复镜像 + 把本工具生成的 EFI 原样写进 U 盘。

设计要点
--------
* 镜像下载直接使用仓库内的 STAY-hackintosh `pSTAY-hackintosh.apple`：它实现的是 OpenCorePkg
  `Utilities/macrecovery/macrecovery.py` 的 Apple Internet Recovery 协议（本工具里
  所谓的 getmacos）。chunklist 用 Apple EFI ROM 公钥验签，每个块 SHA-256 校验，
  写完再从 U 盘读回逐块复核——上游一行未改。
* 磁盘识别 / 二次校验 / 格式化 / EFI 拷贝复核直接用 `pSTAY-hackintosh.usbwriter` 的原语，
  保留它的"只认 USB、不是系统盘、写前再次核对序列号"等全部安全检查。
* 不调用 `usbwriter.cli_write` / `validate.validate` / `machine_handoff`：那三处只
  接受 STAY-hackintosh 自己构建并登记机器档案的 EFI。本工具的 EFI 由 STAY EFI 引擎生成，
  这里只做文件存在性检查，然后把 `<build>/EFI` 原样拷到 U 盘根目录。

CLI（供 WinUI 调用；cwd = engine 目录）
---------------------------------------
    python stick.py disks
    python stick.py versions
    python stick.py probe <darwin-major>
    python stick.py download <darwin-major> <cache-dir>
    python stick.py write <disk-number> <build-dir> <darwin-major> [选项]

`disks` / `versions` / `probe` 输出 JSON；`write` / `download` 输出
PHASE / STEP / OK / PROGRESS / STOP 行。

`write` 的额外选项：
    --disk-file <path>   界面写好的磁盘信息 JSON（省一次 Get-Disk 的 PowerShell 冷启动）
    --skip-verify        写完后不把整个镜像从 U 盘读回校验（快几分钟）
"""
import argparse
import contextlib
import json
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# sys.path 自举：让本脚本无论从哪个工作目录直接执行都能找到 STAY_usbboot 包。
# 之前只靠 C# 调用方设 cwd=engine，直接跑 python STAY_usbboot/stick.py 会 ModuleNotFoundError。
HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_ROOT = os.path.dirname(HERE)
for _path in (ENGINE_ROOT, HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from STAY_usbboot.stayboot import apple, usbwriter  # noqa: E402

GiB = 1 << 30
RECOVERY_DIR = usbwriter.RECOVERY_DIR


def _json(value):
    print(json.dumps(value, ensure_ascii=False, indent=1))


def _stop(message, code=1):
    print("STOP " + str(message), flush=True)
    return code


# OpenCore 引导 NVRAM 的标准 GUID，config.plist 里 Add/Delete 都用它。
_BOOT_GUID = "7C436110-AB2A-4BB8-A880-FE41995C9F82"


def _reveal_installer(usb_root):
    """修好 U 盘那份 config.plist：显示安装项 + 兜底修复卡 EB / EXITBS。

    STAY EFI 引擎原样生成的 config 里 Misc>Boot>HideAuxiliary=True，恢复镜像
    （com.apple.recovery.boot）在 OpenCore 里被当作辅助项，默认菜单看不到。

    更关键的是卡 EB 这一串错误（启动日志）：
        RT.GV wake-failure / EB.WL.PWLFNV Err(0xE)
        EB.LD.OFS OPEN Err(0xE) "usr\\standalone\\OS.dmg.root_hash"
        EB.RH.LRH Err(0xE) → LOG:EXITBS:START
    这是 SBM/DmgLoading 与恢复镜像 root_hash 校验冲突。生成阶段已在源头设对，
    这里对已构建的 EFI 再做一次兜底校正（例如用户拿来的是旧版 EFI），只改 U 盘这份。

    只改写到 U 盘上的这一份，不动 <build> 里的 EFI，也不碰序列号 / Kext / Driver。
    """
    import plistlib  # noqa: PLC0415

    plist = os.path.join(usb_root, "EFI", "OC", "config.plist")
    if not os.path.isfile(plist):
        return
    with open(plist, "rb") as fh:
        cfg = plistlib.load(fh)
    changed = []

    # ── 启动菜单：显示恢复镜像安装项 ──────────────────────────────────────
    boot = cfg.setdefault("Misc", {}).setdefault("Boot", {})
    if boot.get("HideAuxiliary") is not False:
        boot["HideAuxiliary"] = False
        changed.append("HideAuxiliary=False")
    if boot.get("ShowPicker") is not True:
        boot["ShowPicker"] = True
        changed.append("ShowPicker=True")

    # ── 卡 EB 根因：安全启动 root_hash 校验 ────────────────────────────────
    # OpenCore 只认精确的 "Disabled"；小写/空串会被回落成 Default，继续去找
    # OS.dmg.root_hash 并停在 EXITBS:START。
    sec = cfg.setdefault("Misc", {}).setdefault("Security", {})
    if sec.get("SecureBootModel") != "Disabled":
        sec["SecureBootModel"] = "Disabled"
        changed.append("SecureBootModel=Disabled")
    # SBM=Disabled 时 DmgLoading 必须是 Any：Signed 会让 OpenCore 仍去校验
    # usr\standalone\OS.dmg.root_hash，恢复镜像校验失败 → Err(0xE) → 卡 EXITBS:START。
    # 装机阶段从恢复镜像启动，必须允许加载未经签名校验的 DMG。
    if sec.get("DmgLoading") != "Any":
        sec["DmgLoading"] = "Any"
        changed.append("DmgLoading=Any")

    # 关键：固件 NVRAM 里若残留过 secure-boot-model=Default（以前用别的 EFI 启过），
    # boot.efi 会读它并覆盖 config 里的 Disabled —— 这是「config 明明改对了，
    # 新盘照样卡 EB」的真正原因。必须在 Delete 里显式清掉。
    nvram = cfg.setdefault("NVRAM", {}).setdefault("Delete", {})
    nvram_del = nvram.get(_BOOT_GUID, [])
    if isinstance(nvram_del, dict):  # 兼容被旧版脚本写坏成 dict 的配置
        nvram_del = [k for k, v in nvram_del.items() if v]
        nvram[_BOOT_GUID] = nvram_del
    if "secure-boot-model" not in nvram_del:
        nvram_del.append("secure-boot-model")
        changed.append("NVRAM 清理 secure-boot-model")

    # ── 官方针对 Err(0xE) / EXITBS 的 UEFI 侧修复 ─────────────────────────
    apfs = cfg.setdefault("UEFI", {}).setdefault("APFS", {})
    if apfs.get("JumpstartHotPlug") is not True:
        apfs["JumpstartHotPlug"] = True
        changed.append("JumpstartHotPlug=True")
    output = cfg.setdefault("UEFI", {}).setdefault("Output", {})
    if output.get("ProvideConsoleGop") is not True:
        output["ProvideConsoleGop"] = True
        changed.append("ProvideConsoleGop=True")

    # 注意：不要在 Tahoe 上移除 WhateverGreen。早期说法「Tahoe + AMD 必须删 WG」
    # 已被新版 WEG 修复（Acidanthera 最新版允许其它 kext 包裹 getProperty，
    # 解决了与 iBridged 等的 AMD 冲突）。删掉 WEG 反而会导致 AMD 黑屏、
    # agdpmod=pikera 失效、睡眠唤醒异常。这里只做启动/安全启动相关修复，
    # 不碰任何 kext。darwin 参数保留给将来确实需要的版本相关修复。

    if not changed:
        return
    with open(plist, "wb") as fh:
        plistlib.dump(cfg, fh)
    print("OK 启动盘配置已修正（" + "、".join(changed) + "）", flush=True)


# ── 磁盘列表 ────────────────────────────────────────────────────────────────
def cmd_disks(_args):
    # list_disks() 在回退路径上会往 stdout 打 OK 行；JSON 命令把它挪到 stderr，
    # 保证界面拿到的第一行就是 '['。
    with contextlib.redirect_stdout(sys.stderr):
        disks = usbwriter.list_disks()

    out = []
    for d in disks:
        ok, why = usbwriter.eligible(d, allow_large=True)
        out.append({
            "number": int(d.get("Number", -1)),
            "name": str(d.get("FriendlyName") or "?"),
            "size": int(d.get("Size") or 0),
            "size_text": f"{int(d.get('Size') or 0) / GiB:.1f} GB",
            "bus": str(d.get("BusType") or ""),
            "serial": str(d.get("SerialNumber") or "").strip(),
            "unique_id": str(d.get("UniqueId") or "").strip(),
            # 固态移动硬盘走 UASP 时 BusType 报 SCSI，旧版这里是 == "USB" 把它
            # 从界面隐藏，用户就"选不了本地盘"。改用统一的可移动盘判定。
            "is_usb": usbwriter.is_removable_bus(d.get("BusType")),
            "eligible": bool(ok),
            "reasons": list(why),
            "via": str(d.get("Via") or ""),
            # 下面几项是写盘前的安全判定（是不是系统盘 / 启动盘），写盘时会用；
            # 一起传给界面，界面挑好的 U 盘就能直接回传给引擎，省一次 Get-Disk。
            "is_boot": bool(d.get("IsBoot")),
            "is_system": bool(d.get("IsSystem")),
            "is_offline": bool(d.get("IsOffline")),
            "is_read_only": bool(d.get("IsReadOnly")),
            "partition_style": str(d.get("PartitionStyle") or ""),
        })
    _json(out)
    return 0


# ── 可下载的 macOS 版本（直接取自 STAY-hackintosh 的 board-id 表） ──────────────────────
def cmd_versions(_args):
    out = []
    for major, (name, board) in sorted(apple.TARGETS.items(), reverse=True):
        out.append({
            "major": major,
            "name": name,
            "board": board,
            "marketing": apple.MAJOR.get(major, ""),
        })
    _json(out)
    return 0


# ── 写盘前探测：确认 Apple 真的会给出镜像（此时 U 盘还没被碰） ────────────────
def cmd_probe(args):
    try:
        info = apple.image_info(int(args.major))
        ready = apple.preflight(info)
    except Exception as e:  # noqa: BLE001 - 把原因交给界面，不把栈打给用户
        return _stop(f"STAY-hackintosh-APPLE-REFUSED: {e}")
    _json({
        "major": int(args.major),
        "name": info.get("name", ""),
        "product": info.get("product", ""),
        "bytes": ready["bytes"],
        "chunks": ready["chunks"],
        "sampled": ready["sampled"],
        "size_text": f"{ready['bytes'] / GiB:.2f} GB",
    })
    return 0


# ── EFI 前置检查（只查文件，不跑 STAY-hackintosh 的发布版绑定校验） ──────────────────────
def _check_efi(build):
    root = os.path.abspath(build)
    efi = os.path.join(root, "EFI")
    problems = []
    for rel in ("EFI/BOOT/BOOTx64.efi", "EFI/OC/config.plist", "EFI/OC/Drivers", "EFI/OC/Kexts"):
        if not os.path.exists(os.path.join(root, *rel.split("/"))):
            problems.append(rel + " 不存在")
    if problems:
        raise usbwriter.UsbError("EFI 不完整：缺少 " + "、".join(problems) + "。请先在「生成 EFI」页重新生成。")
    # STAY-hackintosh 的 invariants() 只检查 config 引用的文件是否真在盘上、Lilu 顺序等，
    # 不绑定它自己的 OpenCore 发布版，可以安全用于 STAY EFI 引擎的 EFI。
    from STAY_usbboot.stayboot import validate  # noqa: PLC0415
    # 写盘前先把 config 引用但盘上缺失的驱动从内置包补回去（HfsPlus / apfs_aligned
    # 等来自 OcBinaryData，不在 OpenCore 本体包里，第三方 EFI 常缺）。补不回来的
    # 仍由 invariants() 报错，不让坏 EFI 静默写进 U 盘。
    restored = validate.restore_missing_drivers(root)
    for name in restored:
        print("  [补齐驱动] " + name, flush=True)
    fails = validate.invariants(root)
    if fails:
        raise usbwriter.UsbError("EFI 未通过文件校验：" + "；".join(fails[:6]))
    return root, efi


def _phase(key, text):
    """阶段行：PHASE <阶段> <说明>。界面据此切换进度条标题与阶段文案。"""
    print(f"PHASE {key} {text}", flush=True)


def _disk_from_file(path):
    """读界面在「刷新磁盘」时已经拿到的磁盘信息，还原成 usbwriter 用的字段名。

    写盘时原本还要再跑一次 Get-Disk（一次 PowerShell 冷启动，约 1~3 s）。界面挑
    U 盘时已经读过一遍，直接回传即可；写盘前的身份核对（序列号 + 容量 + 型号 +
    是不是系统盘）仍然在 PowerShell 里做，安全性没有降低。
    """
    with open(path, "r", encoding="utf-8") as fh:
        d = json.load(fh)
    if not isinstance(d, dict):
        raise ValueError("磁盘信息格式不对")
    size = int(d.get("size") or 0)
    if size <= 0:
        raise ValueError("磁盘信息里没有容量")
    return {
        "Number": int(d.get("number", -1)),
        "FriendlyName": str(d.get("name") or ""),
        "Size": size,
        "SerialNumber": str(d.get("serial") or ""),
        "UniqueId": str(d.get("unique_id") or ""),
        "BusType": str(d.get("bus") or ""),
        "IsBoot": bool(d.get("is_boot")),
        "IsSystem": bool(d.get("is_system")),
        "IsOffline": bool(d.get("is_offline")),
        "IsReadOnly": bool(d.get("is_read_only")),
        "PartitionStyle": str(d.get("partition_style") or "unknown"),
        "Via": str(d.get("via") or ""),
    }


def _check_then_format_script(disk, erase_os):
    """一次 PowerShell 调用做完「写前核对 + 清空格式化」。

    原来分两次调用，每次都要付一次 PowerShell 冷启动（约 1~3 s）。合并后：
    核对在前，一旦不符就 throw，被 catch 住写上 FAIL_CHECK 并以退出码 2 结束，
    格式化那半段根本不会执行（磁盘一点没动）；核对通过才打印 PHASE=format
    继续往下走。失败标记写进 stderr，_ps 抛异常时不会丢。
    """
    check = usbwriter.check_script(disk, erase_os)
    fmt = usbwriter.format_script(disk)
    return (
        "$ErrorActionPreference = 'Stop'\n"
        "try {\n" + check + "\n"
        "} catch {\n"
        "  [Console]::Error.WriteLine('FAIL_CHECK ' + $_.Exception.Message)\n"
        "  exit 2\n"
        "}\n"
        "Write-Output 'PHASE=format'\n"
        "try {\n" + fmt + "\n"
        "} catch {\n"
        "  [Console]::Error.WriteLine('FAIL_FORMAT ' + $_.Exception.Message)\n"
        "  exit 3\n"
        "}\n"
    )


def _progress_maker(last, label):
    """进度行：PROGRESS <百分比> <已写字节> <总字节> <说明>

    带上字节数，界面才能算速度和剩余时间（原来只有百分比，15 GB 的镜像
    每 1% 要等好几十秒，进度条几乎不动）。"""
    def progress(done, total):
        pct = int(done * 100 / total) if total else 0
        # 百分比变了，或者又写了 256 MB，都报一次——后者保证慢速链路下
        # 进度条也在动。
        if pct != last[0] or done - last[1] >= (256 << 20) or done >= total:
            last[0] = pct
            last[1] = done
            print(f"PROGRESS {pct} {done} {total} {label}", flush=True)
    return progress


def _verify_image(info, got, progress=None):
    """写完从 U 盘读回，逐块和 Apple 签名过的 chunklist 比对；坏块最多重写一次。

    读回 15 GB 是整个流程里最慢的一步，所以边读边报进度，界面上能看出它在动。
    """
    with open(got["chunklist"], "rb") as fh:
        chunks = apple.parse_chunklist(fh.read())
    total = sum(s for s, _ in chunks)
    state = {"done": 0}

    def counting_read(path):
        # 用引擎自己的「绕过文件缓存」读法：读到的必须是 U 盘里的真实内容，
        # 不能是内存里的缓存副本，否则这块校验等于没做。
        for block in apple._read_uncached(path):
            state["done"] += len(block)
            if progress:
                progress(state["done"], total)
            yield block

    bad = apple.verify_written(got["image"], chunks, read=counting_read)
    if bad and len(bad) <= 16:
        print(f"({len(bad)} 个数据块读回不一致，重写一次)", flush=True)
        try:
            # repair_written(info, img, chunks, bad, fetch=None, read=None)
            # 只传前四个参数；它内部按 chunklist 自己从 Apple 或本地镜像取回坏块。
            # 之前错把 chunklist 当第 5 个 fetch 传入，调用时 'list' object is not callable，
            # 异常被吞掉，坏块重写功能等于完全失效。
            bad = apple.repair_written(info, got["image"], chunks, bad)
        except (apple.AppleError, OSError, apple.http.client.HTTPException) as e:
            print(f"(重写失败：{type(e).__name__}: {str(e)[-160:]})", flush=True)
    if bad:
        raise usbwriter.UsbError(
            f"U 盘没能保住 macOS 镜像：{len(bad)}/{got['chunks']} 个数据块读回不同。"
            "这种 U 盘通常是虚标容量或已经损坏，换一个正规品牌 U 盘再试。")


# ── 写盘 ────────────────────────────────────────────────────────────────────
def cmd_write(args):
    build, efi = _check_efi(args.build_dir)

    # 磁盘信息：优先用界面回传的那份（--disk-file），省掉一次 Get-Disk
    # （一次 PowerShell 冷启动约 1~3 s）。写盘前的身份核对仍在 PowerShell 里做。
    disks = None
    disk = None
    if args.disk_file:
        try:
            disk = _disk_from_file(args.disk_file)
        except Exception as e:  # noqa: BLE001
            return _stop(f"读取磁盘信息失败：{e}")
    else:
        with contextlib.redirect_stdout(sys.stderr):
            disks = usbwriter.list_disks()

    if disk is None:
        disk = next((d for d in disks if int(d.get("Number", -1)) == args.disk), None)

    # 和 STAY-hackintosh 一样，用"身份"而不是易变的磁盘号认 U 盘：Windows 会在重插后换号。
    if disks is not None and (args.stick_id or args.stick_size or args.stick_name):
        found = usbwriter.refind(disks, args.stick_id or "", args.stick_size or "", args.stick_name or "")
        if found is not None and int(found.get("Number", -1)) != args.disk:
            print(f"OK U 盘现在是磁盘 {found.get('Number')}（选择时是 {args.disk}）", flush=True)
            disk = found
            args.disk = int(found["Number"])

    if disk is None:
        usb = [f"{d.get('Number')}: {d.get('FriendlyName')} {int(d.get('Size') or 0) / GiB:.1f} GB"
               for d in disks if str(d.get("BusType") or "") == "USB"]
        return _stop("STAY-hackintosh-DISK-RENUMBERED: 选择的 U 盘已不在该磁盘号上（当前 USB：" +
                     (", ".join(usb) or "无") + "）。请刷新列表重新选择，没有清空任何磁盘。")

    ok, why = usbwriter.eligible(disk, allow_large=args.allow_large)
    if not ok:
        return _stop("; ".join(why))

    # ── 镜像：先确认 Apple 会给，再动磁盘 ──────────────────────────────────
    # 顺序很关键：Apple 拒绝服务时 U 盘还没被碰过。
    # 镜像：优先用本地恢复镜像（其他电脑用 macrecovery 下好的 BaseSystem.dmg
    # + BaseSystem.chunklist），否则走 OpenCorePkg 协议直接向 Apple 要。
    rec = args.recovery_dir or RECOVERY_DIR
    info = apple.local_image(rec)
    if info:
        print(f"OK 使用本地恢复镜像：{info['name']}（按 Apple 签名校验）", flush=True)
        # 关键：本地镜像也必须像在线镜像一样「先证明可用，再动磁盘」。
        # 以前本地路径跳过 preflight，直接在格式化后由 copy_local 逐块校验；
        # 一份损坏的 dmg 会把 U 盘清空后写到 89% 才报「chunk 83/92 fails hash」。
        # 现在先在碰磁盘前完整校验（含 Apple 签名），坏了就原样退出、U 盘不受影响。
        print("STEP 在清空 U 盘之前完整校验本地恢复镜像", flush=True)
        try:
            verified = apple.verify_local_image(info)
        except Exception as e:  # noqa: BLE001
            return _stop(f"本地恢复镜像不可用：{e}。U 盘未被触碰；请重新下载镜像或清空该文件夹改用内置下载。")
        print(f"OK 本地镜像完整：{verified['bytes'] / GiB:.2f} GB / {verified['chunks']} 块，Apple 签名已验证", flush=True)
    else:
        try:
            info = apple.image_info(args.darwin)
        except Exception as e:  # noqa: BLE001
            return _stop(f"向 Apple 查询镜像失败：{e}")
        print(f"OK {info['name']}（{info.get('product', '')}）", flush=True)
        print("STEP 在清空 U 盘之前确认 Apple 会提供镜像", flush=True)
        try:
            ready = apple.preflight(info)
        except Exception as e:  # noqa: BLE001
            return _stop(f"STAY-hackintosh-APPLE-REFUSED: {e}。U 盘未被触碰。")
        print(f"OK Apple 镜像可用：{ready['bytes'] / GiB:.2f} GB / {ready['chunks']} 个数据块，签名已验证", flush=True)

    # ── 核对 + 清空格式化（合并成一次 PowerShell 调用） ─────────────────────
    _phase("prepare", "核对 U 盘并格式化")
    print(f"STEP 再次核对磁盘 {args.disk}（{disk.get('FriendlyName')}），尚未清空", flush=True)
    try:
        out = usbwriter._ps(_check_then_format_script(disk, args.erase_os))
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if "FAIL_FORMAT" in msg:
            return _stop("格式化 U 盘失败：" + msg)
        return _stop(f"写前核对未通过：{msg}。没有清空任何磁盘。")

    letters = [ln.strip().strip(":") for ln in (out or "").splitlines()
               if ln.strip().strip(":")[:1].isalpha() and len(ln.strip().strip(":")) == 1]
    letter = letters[-1].upper() if letters else ""
    if not letter:
        return _stop("U 盘已格式化，但 Windows 没有给出盘符。重新插拔后重试。")
    root = letter + ":\\"
    for _ in range(60):
        if os.path.isdir(root):
            break
        time.sleep(0.5)
    if not os.path.isdir(root):
        return _stop(f"U 盘已格式化，但 {root} 没有出现。重新插拔后重试。")
    _phase("format", "U 盘已格式化")
    print(f"OK U 盘已格式化：{root}", flush=True)

    # ── 写入镜像 ─────────────────────────────────────────────────────────
    last = [-1, 0]
    if info.get("local"):
        _phase("download", "把本地恢复镜像写入 U 盘")
        progress = _progress_maker(last, "写入 macOS 恢复镜像")
        get = lambda: apple.copy_local(info, root, progress)
    else:
        _phase("download", "从 Apple 下载 macOS 恢复镜像")
        progress = _progress_maker(last, "下载 macOS 恢复镜像")
        get = lambda: apple.download(info, root, progress)
    try:
        got = get()
        print(f"OK 恢复镜像已下载：{got['chunks']} 个数据块", flush=True)

        if args.skip_verify:
            _phase("verify", "已跳过写后读回校验（快速模式）")
            print("OK 已跳过读回校验（快速模式）", flush=True)
        else:
            _phase("verify", "从 U 盘读回并逐块校验镜像")
            print("STEP 从 U 盘读回并逐块校验镜像", flush=True)
            _verify_image(info, got, _progress_maker(last, "读回校验 macOS 恢复镜像"))
            print("OK 镜像校验通过", flush=True)

        _phase("STAY_efi", "写入 OpenCore EFI")
        print(f"STEP 写入 EFI（来自 {build}）", flush=True)
        usbwriter._copy_settled(efi, os.path.join(root, "EFI"), root)
        usbwriter.verify_efi_copy(efi, os.path.join(root, "EFI"))
        print("OK EFI 已写入并逐文件校验", flush=True)
        # STAY 引擎原样 config 里 HideAuxiliary=True：恢复镜像安装项属于辅助项，
        # 引导菜单默认不显示（要按空格才出现）。和 STAY-hackintosh 一样在 U 盘这份 config 上
        # 关掉它，让 "Install macOS ..." 直接出现在菜单里。构建目录的 EFI 不动。
        _reveal_installer(root)
    except Exception as e:  # noqa: BLE001
        return _stop(f"{type(e).__name__}: {e}")

    _phase("done", "启动盘制作完成")
    print(f"OK 启动盘制作完成：{root}", flush=True)
    print(f"OK 卷标：{usbwriter.LABEL}", flush=True)
    print(f"OK 目录：{root}EFI（STAY EFI 引擎原样）+ {root}com.apple.recovery.boot（Apple 恢复镜像）", flush=True)
    return 0


# ── 下载恢复镜像到本地缓存（供写盘直接复用，不必再向 Apple 要一次） ──────────
def cmd_download(args):
    major = int(args.major)
    cache = os.path.abspath(args.cache_dir)
    os.makedirs(cache, exist_ok=True)
    try:
        info = apple.image_info(major)
        print(f"OK {info['name']}（{info.get('product', '')}）", flush=True)
        print("STEP 校验 Apple 签名与镜像可用性", flush=True)
        apple.preflight(info)   # 签名验过，且 Apple 确认会给镜像
        print("OK Apple 签名已验证，镜像可下载", flush=True)
    except Exception as e:  # noqa: BLE001
        return _stop(f"STAY-hackintosh-APPLE-REFUSED: {e}")

    last = [-1, 0]
    progress = _progress_maker(last, "下载 macOS 恢复镜像")

    try:
        got = apple.download(info, cache, progress)
    except Exception as e:  # noqa: BLE001
        return _stop(f"下载失败：{e}")
    # apple.download 固定写到 <cache>/com.apple.recovery.boot/；写盘时把这个子目录传给 --recovery-dir。
    boot = os.path.join(cache, "com.apple.recovery.boot")
    print(f"OK 镜像已下载并逐块验签：{got['bytes'] / GiB:.2f} GB / {got['chunks']} 块", flush=True)
    print(f"PATH {boot}", flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="制作 macOS 启动盘")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("disks")
    sub.add_parser("versions")

    p = sub.add_parser("probe")
    p.add_argument("major", type=int)

    d = sub.add_parser("download")
    d.add_argument("major", type=int)
    d.add_argument("cache_dir")
    d.set_defaults(func=cmd_download)

    w = sub.add_parser("write")
    w.add_argument("disk", type=int)
    w.add_argument("build_dir")
    w.add_argument("darwin", type=int)
    w.add_argument("--recovery-dir")
    w.add_argument("--allow-large", action="store_true")
    w.add_argument("--erase-os", action="store_true")
    w.add_argument("--stick-id", default="")
    w.add_argument("--stick-size", default="")
    w.add_argument("--stick-name", default="")
    # 界面把选中的 U 盘信息（cmd_disks 的那份 JSON）写成文件传进来，
    # 引擎就不必再跑一次 Get-Disk，省掉一次 PowerShell 冷启动。
    w.add_argument("--disk-file", default="")
    # 写完后从 U 盘读回 15 GB 逐块校验是整个流程里最慢的一步。默认开启；
    # 勾选「快速模式」后才跳过（代价是发现不了虚标容量的 U 盘）。
    w.add_argument("--skip-verify", action="store_true")
    w.set_defaults(func=cmd_write)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "disks":
            return cmd_disks(args)
        if args.cmd == "versions":
            return cmd_versions(args)
        if args.cmd == "probe":
            return cmd_probe(args)
        if args.cmd == "download":
            return cmd_download(args)
        return args.func(args)
    except usbwriter.UsbError as e:
        return _stop(e)
    except Exception as e:  # noqa: BLE001 - 界面只认 STOP 行，不把栈打给用户
        return _stop(f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    sys.exit(main())
