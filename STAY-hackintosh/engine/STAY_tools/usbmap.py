#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USB 端口定制工具 —— 探测 / 生成 / 注入 / 检查，全部离线完成。

命令：
  python usbmap.py probe [--json <输出json>]
  python usbmap.py generate --plan <方案json> --out <kext输出目录> [--json <输出json>]
  python usbmap.py apply --efi <EFI根目录> --kext <kext目录> [--json <输出json>]
  python usbmap.py inspect --efi <EFI根目录> [--json <输出json>]

设计要点（v2 重写）：
  1. 探测模块 usbdump.exe 多路径自动定位：脚本同级 → ../boot → 引擎根/boot →
     环境变量 STAY_USBDUMP，任一命中即用。彻底修掉旧版写死 tools/ 目录导致
     「引擎文件不存在」、无法探测的问题。
  2. 端口索引统一取 ConnectionInfoV2 / PortConnectorProps 的 ConnectionIndex
     （Windows 里未连接端口的 ConnectionInfo.ConnectionIndex 恒为 0，不可用）。
  3. 端口类型按 USBToolBox / corpnewt 规则推断：Type-C、companion 配对、
     内部端口（蓝牙/摄像头）；全部离线，不下载任何东西。
  4. 生成 Apple 原生 AppleUSBHostMergeProperties 映射（无第三方 kext 依赖），
     用 pcidebug 精确匹配控制器，多控制器机器互不干扰。
  5. 每个命令都输出统一 JSON（含 ok / error），异常不吞、退出码可靠。

端口类型编码与映射格式遵循：
  https://github.com/USBToolBox/tool          (MIT)
  https://github.com/corpnewt/USBMap          (MIT)
"""
import argparse
import json
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

# 端口物理类型（USBToolBox / USBMap 通用编码）
PORT_TYPES = {
    0: "USB 2.0 Type-A",
    3: "USB 3.0 Type-A",
    8: "Type-C（仅 USB2）",
    9: "Type-C（USB2 + USB3，带切换）",
    10: "Type-C（USB2 + USB3，无切换）",
    255: "内部端口（蓝牙 / 摄像头）",
}
SPEED_NAMES = {0: "USB 1.1 低速", 1: "USB 1.1 全速", 2: "USB 2.0 高速",
               3: "USB 3.0 超高速", 4: "USB 3.1 超高速+", 9999: "未知速度"}

MAP_KEYSTS = ("UTBMap.kext", "USBMap.kext", "USBPorts.kext")
CONFLICT_KEYSTS = (
    "USBInjectAll.kext", "UTBDefault.kext", "USBPorts.kext",
    "USBMap.kext", "UTBMap.kext",
)


def log(msg):
    print("[USBMap] " + str(msg), flush=True)


def _finish(result, args):
    """统一收尾：写 JSON、打印 done、返回退出码。"""
    ok = bool(result.get("ok"))
    if args.json:
        try:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False, indent=2)
        except Exception as exc:
            log("写结果文件失败：" + str(exc))
    log("完成" if ok else "失败：" + str(result.get("error", "未知错误")))
    return 0 if ok else 1


# ───────────────────────────── 探测 ─────────────────────────────

def find_usbdump():
    """多路径定位内嵌探测模块 usbdump.exe（修旧版写死 tools/ 的致命 bug）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    engine_root = os.path.dirname(here)
    candidates = [
        os.environ.get("STAY_USBDUMP", ""),
        os.path.join(here, "usbdump.exe"),                       # tools/
        os.path.join(here, "..", "STAY_usbboot", "usbdump.exe"),         # tools/../boot/
        os.path.join(engine_root, "STAY_usbboot", "usbdump.exe"),        # engine/boot/
        os.path.join(engine_root, "usbdump.exe"),                # engine/
        os.path.join(os.getcwd(), "usbdump.exe"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    return None


def _status(port):
    return str((port.get("ConnectionInfo") or {}).get("ConnectionStatus", ""))


def _connected(port):
    return _status(port).endswith("DeviceConnected")


def _port_class(port):
    """端口本身的 USB 协议速度档：0/1=1.1 2=2.0 3=3.0 4=3.1。"""
    v2 = port.get("ConnectionInfoV2") or {}
    flags = v2.get("Flags") or {}
    if flags.get("DeviceIsOperatingAtSuperSpeedPlusOrHigher") or \
       flags.get("DeviceIsSuperSpeedPlusCapableOrHigher"):
        return 4
    p = v2.get("SupportedUsbProtocols") or {}
    if p.get("Usb300"):
        return 3
    if p.get("Usb200"):
        return 2
    if p.get("Usb110"):
        return 1
    # 再退到 ConnectionInfo.Speed：6=SuperSpeed
    sp = (port.get("ConnectionInfo") or {}).get("Speed")
    if sp == 3:
        return 3
    if sp == 2:
        return 2
    return 9999


def _device_name(port):
    """优先从字符串描述符取产品名，其次设备属性。"""
    ci = port.get("ConnectionInfo") or {}
    desc = ci.get("DeviceDescriptor") or {}
    idx = desc.get("iProduct")
    if idx:
        for s in port.get("StringDescs") or []:
            if s.get("DescriptorIndex") == idx:
                for part in s.get("StringDescriptor") or []:
                    b = part.get("bString")
                    if b:
                        return str(b)
    props = port.get("UsbDeviceProperties") or {}
    node = port.get("DeviceInfoNode") or {}
    return props.get("DeviceDesc") or node.get("DeviceDescName") or ""


def _index(port, fallback):
    """端口物理序号：V2 / PCP 的索引可靠；ConnectionInfo 未连接时恒 0。"""
    v2 = (port.get("ConnectionInfoV2") or {}).get("ConnectionIndex")
    pcp = (port.get("PortConnectorProps") or {}).get("ConnectionIndex")
    ci = (port.get("ConnectionInfo") or {}).get("ConnectionIndex")
    for v in (v2, pcp, ci):
        try:
            n = int(v or 0)
            if n > 0:
                return n
        except (ValueError, TypeError):
            pass
    return fallback


def _all_ports(raw):
    """展平所有 hub 的端口，供 companion 关系查找。"""
    result = []

    def walk(hub):
        if not hub:
            return
        name = hub.get("HubName")
        for p in hub.get("HubPorts") or []:
            if not p:
                continue
            result.append((name, _index(p, len(result) + 1), p))
            walk({"HubName": name, "HubPorts": p.get("HubPorts")})

    for c in raw:
        walk(c.get("RootHub"))
    return result


def _guess_type(port, class_map):
    """推断端口类型：Type-C / companion 配对 / 内部端口。"""
    pcp = port.get("PortConnectorProps") or {}
    up = pcp.get("UsbPortProperties") or {}
    type_c = bool(up.get("PortConnectorIsTypeC"))
    user_connectable = bool(up.get("PortIsUserConnectable", True))
    pcls = _port_class(port)
    comp_port = pcp.get("CompanionPortNumber") or 0
    comp_hub = pcp.get("CompanionHubSymbolicLinkName") or ""

    # 未连接端口无法从设备推断，但 Type-C / 内部属性是端口自身物理属性，仍可用
    if type_c:
        # 有 companion 说明该 Type-C 同时有 USB2/USB3 两条物理通道
        if comp_port:
            return 9  # 带切换
        return 10  # 无切换
    if not user_connectable:
        return 255  # 内部端口（蓝牙 / 摄像头）

    if not _connected(port):
        # 空口：有 companion 就按高速 A 口，否则按 USB2
        return 3 if pcls >= 3 else 0
    comp_cls = class_map.get((comp_hub, comp_port)) if comp_port else None
    if ((pcls >= 3 and comp_cls == 2) or (pcls == 2 and comp_cls and comp_cls >= 3)):
        return 3
    if pcls >= 3 and not comp_port:
        # USB3 已连接但没有 companion：极可能是独立 USB3 口
        return 3
    return 0


def probe(args):
    usbdump = find_usbdump()
    if not usbdump:
        raise RuntimeError(
            "找不到内嵌探测模块 usbdump.exe（已查找 tools/、boot/ 等路径）。"
            "请确认引擎完整，或设置环境变量 STAY_USBDUMP 指向该文件。")
    log("读取本机 USB 控制器与端口：" + usbdump)
    try:
        r = subprocess.run([usbdump], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=90)
    except Exception as exc:
        raise RuntimeError("调用探测模块失败：" + str(exc))

    raw_text = r.stdout.decode("utf-8", "replace").strip()
    try:
        raw = json.loads(raw_text)
    except Exception:
        err = r.stderr.decode("utf-8", "replace")[:300]
        raise RuntimeError("解析探测数据失败：" + (err or raw_text[:200] or "探测模块无输出"))
    if not isinstance(raw, list):
        raise RuntimeError("探测数据格式异常（应为控制器数组）。")

    class_map = {}
    for hub, idx, p in _all_ports(raw):
        class_map[(hub, idx)] = _port_class(p)

    controllers = []
    for c in raw:
        if c.get("DeviceInfoType") != "HostControllerInfo":
            continue
        ci = c.get("ControllerInfo") or {}
        props = c.get("UsbDeviceProperties") or {}
        desc = str(props.get("DeviceDesc", ""))
        cclass = "EHCI" if any(k in desc for k in ("EHCI", "OHCI", "UHCI")) else "XHCI"
        bdf = [c.get("BusNumber", 0), c.get("BusDevice", 0), c.get("BusFunction", 0)]
        root = c.get("RootHub") or {}
        ports = []
        seen = set()
        for i, p in enumerate(root.get("HubPorts") or []):
            if not p:
                continue
            idx = _index(p, i + 1)
            if idx in seen:
                continue
            seen.add(idx)
            up = (p.get("PortConnectorProps") or {}).get("UsbPortProperties") or {}
            pcls = _port_class(p)
            guess = _guess_type(p, class_map)
            conn = _connected(p)
            # 默认勾选：已连接端口 + 内部端口（蓝牙/摄像头）+ 用户可连接口。
            # 空的用户口也保留勾选，方便用户插拔后统一配置；不想要的取消即可。
            ports.append({
                "index": idx,
                "name": "Port " + str(idx),
                "class": pcls,
                "class_name": SPEED_NAMES.get(pcls, "未知速度"),
                "connected": conn,
                "device": _device_name(p),
                "type_c": bool(up.get("PortConnectorIsTypeC")),
                "user_connectable": bool(up.get("PortIsUserConnectable", True)),
                "companion_port": (p.get("PortConnectorProps") or {}).get("CompanionPortNumber") or 0,
                "guessed": guess,
                "guessed_name": PORT_TYPES.get(guess, ""),
                "comment": "",
                "selected": conn or not bool(up.get("PortIsUserConnectable", True)),
            })
        controllers.append({
            "name": ":".join(str(v) for v in bdf),
            "bdf": bdf,
            "vendor": "%04X" % int(c.get("VendorID", 0) or 0),
            "device": "%04X" % int(c.get("DeviceID", 0) or 0),
            "description": desc,
            "class": cclass,
            "root_ports": ci.get("NumberOfRootPorts") or len(ports),
            "ports": ports,
        })
        log("  控制器 %s：%d 个端口（已连接 %d）" %
            (controllers[-1]["name"], len(ports),
             sum(1 for x in ports if x["connected"])))

    if not controllers:
        raise RuntimeError(
            "没有探测到 USB 控制器。请确认以管理员身份运行工具，且系统 USB 驱动正常。")
    return {
        "ok": True,
        "controllers": controllers,
        "hint": "把设备逐个插到每个物理USB口后点「重新探测」，工具会记住端口类型；"
                "确认勾选需要保留的端口后点「生成并注入」。",
    }


# ───────────────────────────── 生成 ─────────────────────────────

def _swap32(n):
    """端口号 -> 4 字节小端 data（USBToolBox 的 hexswap）。"""
    return struct.pack("<I", int(n))


def generate(args):
    try:
        # 兼容 UI/记事本等以 UTF-8 BOM 保存的方案文件
        with open(args.plan, "r", encoding="utf-8-sig") as fh:
            plan = json.load(fh)
    except Exception as exc:
        raise RuntimeError("读取方案失败：" + str(exc))

    plist = {
        "CFBundleDevelopmentRegion": "English",
        "CFBundleGetInfoString": "v2.0 STAY-hackintosh USBMap",
        "CFBundleIdentifier": "com.STAY.USBMap",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "USBMap",
        "CFBundlePackageType": "KEXT",
        "CFBundleShortVersionString": "2.0",
        "CFBundleSignature": "????",
        "CFBundleVersion": "2.0",
        "IOKitPersonalities": {},
        "OSBundleRequired": "Root",
    }
    model = str(plan.get("model") or "MacPro7,1")
    total = 0
    for c in plan.get("controllers", []):
        selected = [p for p in c.get("ports", []) if p.get("selected")]
        if not selected:
            continue
        bdf = c.get("bdf") or []
        pcidebug = ":".join(str(v) for v in bdf) or "0:0:0"
        personality = {
            "CFBundleIdentifier": "com.apple.driver.AppleUSBHostMergeProperties",
            "IOClass": "AppleUSBHostMergeProperties",
            "IOProviderClass": "AppleUSBHostController",
            "IOParentMatch": {
                "IOPropertyMatch": {"pcidebug": pcidebug}
            },
            "model": model,
            "IOProviderMergeProperties": {"ports": {}, "port-count": b""},
        }
        prefix_index = {}
        highest = 0
        for p in sorted(selected, key=lambda x: int(x.get("index", 0) or 0)):
            try:
                idx = int(p.get("index", 0) or 0)
            except (ValueError, TypeError):
                continue
            if idx <= 0:
                continue
            highest = max(highest, idx)
            pcls = int(p.get("class", 9999) or 9999)
            try:
                ptype = int(p.get("type", 0))
            except (ValueError, TypeError):
                ptype = 0
            # xHCI：3.0 口用 SS 前缀，2.0 口用 HS；非 xHCI 用 PRT
            if c.get("class") == "XHCI":
                prefix = "SS" if pcls >= 3 else ("HS" if pcls == 2 else "PRT")
            else:
                prefix = "PRT"
            n = prefix_index.get(prefix, 1)
            prefix_index[prefix] = n + 1
            port_name = prefix + str(n).zfill(4 - len(prefix))
            entry = {
                "port": _swap32(idx),
                "UsbConnector": ptype,
                "usb-port-type": ptype,
                "usb-port-number": _swap32(idx),
            }
            if p.get("comment"):
                entry["#comment"] = str(p["comment"])
            personality["IOProviderMergeProperties"]["ports"][port_name] = entry
            total += 1
        personality["IOProviderMergeProperties"]["port-count"] = _swap32(highest)
        key = str(c.get("name") or pcidebug)
        plist["IOKitPersonalities"][key] = personality

    if not plist["IOKitPersonalities"]:
        raise RuntimeError("方案里没有勾选任何端口，无法生成映射。")

    out = os.path.abspath(args.out)
    kext = os.path.join(out, "USBMap.kext", "Contents")
    os.makedirs(kext, exist_ok=True)
    with open(os.path.join(kext, "Info.plist"), "wb") as fh:
        plistlib.dump(plist, fh)

    log("已生成 USBMap.kext：%d 个端口，%d 个控制器" %
        (total, len(plist["IOKitPersonalities"])))
    return {
        "ok": True,
        "kext": os.path.join(out, "USBMap.kext"),
        "ports": total,
        "controllers": list(plist["IOKitPersonalities"].keys()),
        "model": model,
        "format": "native (AppleUSBHostMergeProperties，无第三方依赖)",
    }


# ───────────────────────────── 注入 / 检查 ─────────────────────────────

def find_oc(efi_root):
    efi_root = os.path.abspath(efi_root)
    for candidate in (
        os.path.join(efi_root, "OC"),
        efi_root if os.path.basename(efi_root).lower() == "oc" else None,
        os.path.join(efi_root, "EFI", "OC"),
    ):
        if candidate and os.path.isfile(os.path.join(candidate, "config.plist")):
            return candidate
    raise RuntimeError("在 {} 下找不到 OC/config.plist".format(efi_root))


def collect_kexts(path, workdir):
    found = []

    def scan_dir(base):
        if base.endswith(".kext") and os.path.isdir(base):
            found.append((os.path.basename(base.rstrip("\\/")), base))
            return
        for dirpath, dirnames, _ in os.walk(base):
            keep = []
            for d in dirnames:
                full = os.path.join(dirpath, d)
                if d.endswith(".kext"):
                    found.append((d, full))
                else:
                    keep.append(d)
            dirnames[:] = keep

    path = os.path.abspath(path)
    if os.path.isdir(path):
        scan_dir(path)
    elif os.path.isfile(path) and path.lower().endswith(".zip"):
        dest = os.path.join(workdir, "src-" + str(len(found)))
        os.makedirs(dest, exist_ok=True)
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    continue
                z.extract(info, dest)
        scan_dir(dest)
    else:
        raise RuntimeError("不是有效的 kext 目录或 zip：" + path)

    unique = {}
    for name, src in found:
        unique[name] = src
    return list(unique.items())


def template_entry(entries):
    for e in entries:
        if isinstance(e, dict) and e.get("BundlePath"):
            return dict(e)
    return {"BundlePath": "", "Enabled": True, "ExecutablePath": "",
            "PlistPath": "Contents/Info.plist", "MinKernel": "", "MaxKernel": ""}


def make_entry(template, name, kext_dir):
    e = dict(template)
    e["BundlePath"] = name
    e["Enabled"] = True
    e["PlistPath"] = "Contents/Info.plist"
    e["MinKernel"] = ""
    e["MaxKernel"] = ""
    info = os.path.join(kext_dir, "Contents", "Info.plist")
    exe = ""
    if os.path.isfile(info):
        try:
            with open(info, "rb") as fh:
                exe = plistlib.load(fh).get("CFBundleExecutable", "") or ""
        except Exception as exc:
            log("读取 {} 的 Info.plist 失败：{}".format(name, exc))
    if not exe:
        macos = os.path.join(kext_dir, "Contents", "MacOS")
        if os.path.isdir(macos):
            names = [n for n in os.listdir(macos) if not n.startswith(".")]
            exe = names[0] if names else ""
    e["ExecutablePath"] = "Contents/MacOS/" + exe if exe else ""
    return e


def apply(args):
    oc = find_oc(args.efi)
    cfg_path = os.path.join(oc, "config.plist")
    kexts_dir = os.path.join(oc, "Kexts")
    os.makedirs(kexts_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="stay-usbmap-") as work:
        sources = []
        for path in args.kext or []:
            sources += collect_kexts(path, work)
        if not sources:
            raise RuntimeError("没有从 --kext 里找到任何 .kext。")

        names = [n for n, _ in sources]
        maps = [n for n in names if n in MAP_KEYSTS]
        if not maps:
            raise RuntimeError("没有找到 USB 映射 kext（USBMap.kext / UTBMap.kext）。"
                               "选中的是：" + ", ".join(names))

        if "UTBMap.kext" in maps and "USBToolBox.kext" not in names:
            installed = os.path.isdir(os.path.join(kexts_dir, "USBToolBox.kext"))
            if not installed:
                raise RuntimeError("UTBMap.kext 依赖 USBToolBox.kext，但 EFI 里没有，"
                                   "也没提供依赖包。本项目生成的原生映射不依赖它。")
            log("EFI 里已有 USBToolBox.kext，满足 UTBMap 依赖。")

        with open(cfg_path, "rb") as fh:
            cfg = plistlib.load(fh)

        backup = cfg_path + ".pre-usbmap"
        if not os.path.exists(backup):
            shutil.copyfile(cfg_path, backup)

        kernel = cfg.setdefault("Kernel", {})
        entries = kernel.setdefault("Add", [])
        template = template_entry(entries)
        removed = [e.get("BundlePath") for e in entries
                   if isinstance(e, dict) and e.get("BundlePath") in CONFLICT_KEYSTS]
        entries = [e for e in entries
                   if not (isinstance(e, dict) and e.get("BundlePath") in CONFLICT_KEYSTS)]

        added = []
        copied = []
        for name, src in sources:
            dest = os.path.join(kexts_dir, name)
            if os.path.isdir(dest):
                shutil.rmtree(dest)
            shutil.copytree(src, dest, dirs_exist_ok=True)
            copied.append(name)
            added.append(name)
            entries.append(make_entry(template, name, dest))

        kernel["Add"] = entries
        with open(cfg_path, "wb") as fh:
            plistlib.dump(cfg, fh)

        log("已复制 kext 到 EFI/OC/Kexts：" + ", ".join(copied))
        log("已移除冲突项：" + (", ".join(removed) if removed else "无"))
        log("已写入 Kernel > Add：" + ", ".join(added))
        log("原 config.plist 已备份为 " + os.path.basename(backup))

        return {
            "ok": True, "STAY_efi": os.path.abspath(args.efi), "config": cfg_path,
            "backup": backup, "kexts_copied": copied, "kexts_removed": removed,
            "kexts_added": added, "maps": maps,
        }


def auto(args):
    """一键自动 USB 定制：探测 → 自动推断类型 → 生成 kext → 注入 EFI。

    方案在内存中构造后写入无 BOM 临时文件，UI 不再需要回传方案 JSON，
    从根源上避免 UTF-8 BOM 解析失败；用户无需逐个插拔、勾选、选类型。
    """
    log("① 自动探测本机 USB 端口…")
    probed = probe(args)
    controllers = probed.get("controllers") or []

    plan = {"model": args.model or "MacPro7,1", "controllers": []}
    total = 0
    for c in controllers:
        entries = []
        for p in c.get("ports", []):
            try:
                typ = int(p.get("guessed", 0) or 0)
            except (ValueError, TypeError):
                typ = 0
            # 裁剪到 macOS 每控制器 15 个上限时，优先保留：内部端口 > 已连接 > Type-C
            priority = (3 if typ == 255 else 0) + \
                       (2 if p.get("connected") else 0) + \
                       (1 if typ in (8, 9, 10) else 0)
            entries.append({
                "index": p.get("index"),
                "selected": True,
                "type": typ,
                "class": p.get("class", 9999),
                "_priority": priority,
            })
        trimmed = 0
        if len(entries) > 15:
            entries.sort(key=lambda x: -x["_priority"])
            trimmed = len(entries) - 15
            entries = entries[:15]
        entries.sort(key=lambda x: int(x.get("index", 0) or 0))
        for e in entries:
            e.pop("_priority", None)
        plan["controllers"].append({
            "name": c.get("name"),
            "bdf": c.get("bdf") or [],
            "class": c.get("class"),
            "ports": entries,
        })
        total += len(entries)
        if trimmed:
            log("  控制器 %s 有 %d 个端口，超过 macOS 15 个上限，按优先级保留 15 个（省略 %d 个）。" %
                (c.get("name"), len(c.get("ports", [])), trimmed))
    if not plan["controllers"] or total == 0:
        raise RuntimeError("没有探测到可映射的 USB 端口。")
    log("② 自动方案：%d 个控制器 / %d 个端口，类型按端口物理属性自动推断。" %
        (len(plan["controllers"]), total))

    from types import SimpleNamespace
    work = tempfile.mkdtemp(prefix="usbmap-auto-")
    try:
        plan_path = os.path.join(work, "plan.json")
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, ensure_ascii=False, indent=2)
        gen = generate(SimpleNamespace(plan=plan_path, out=work, json=""))
        log("③ 自动注入 EFI…")
        applied = apply(SimpleNamespace(efi=args.efi, kext=[gen["kext"]], json=""))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    result = dict(applied)
    result.update({
        "ok": True,
        "auto": True,
        "controllers": len(plan["controllers"]),
        "ports": total,
        "model": plan["model"],
        "hint": "自动映射已注入。建议进 macOS 逐个验证端口；如需微调，可在探测列表改类型后手动生成。",
    })
    return result


def inspect(args):
    oc = find_oc(args.efi)
    cfg_path = os.path.join(oc, "config.plist")
    kexts_dir = os.path.join(oc, "Kexts")
    with open(cfg_path, "rb") as fh:
        cfg = plistlib.load(fh)
    entries = cfg.get("Kernel", {}).get("Add", [])
    loaded = [e.get("BundlePath", "") for e in entries if isinstance(e, dict)]
    present = []
    if os.path.isdir(kexts_dir):
        present = sorted(n for n in os.listdir(kexts_dir) if n.endswith(".kext"))
    mapped = [n for n in loaded if n in MAP_KEYSTS]
    conflicts = [n for n in loaded if n in ("USBInjectAll.kext", "UTBDefault.kext")]
    log("已加载的 USB 映射：" + (", ".join(mapped) if mapped else "无"))
    log("冲突 kext：" + (", ".join(conflicts) if conflicts else "无"))
    return {
        "ok": True, "config": cfg_path, "kexts_present": present,
        "kexts_loaded": loaded, "maps_loaded": mapped,
        "conflicts_loaded": conflicts,
        "has_dependency": "USBToolBox.kext" in loaded,
    }


def main():
    p = argparse.ArgumentParser(description="USB 端口定制工具（探测 / 生成 / 注入 / 检查）")
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("probe", help="探测本机 USB 控制器与端口")
    pr.add_argument("--json", default="")

    g = sub.add_parser("generate", help="按方案生成 USBMap.kext")
    g.add_argument("--plan", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--json", default="")

    a = sub.add_parser("apply", help="把 kext 装进 EFI 并改 config.plist")
    a.add_argument("--efi", required=True)
    a.add_argument("--kext", action="append", default=[])
    a.add_argument("--json", default="")

    i = sub.add_parser("inspect", help="检查 EFI 里已有的 USB 映射状态")
    i.add_argument("--efi", required=True)
    i.add_argument("--json", default="")

    au = sub.add_parser("auto", help="一键自动：探测→推断类型→生成→注入 EFI")
    au.add_argument("--efi", required=True)
    au.add_argument("--model", default="MacPro7,1")
    au.add_argument("--json", default="")

    args = p.parse_args()
    handlers = {"probe": probe, "generate": generate, "apply": apply,
                "inspect": inspect, "auto": auto}
    try:
        return _finish(handlers[args.cmd](args), args)
    except Exception as exc:
        log("失败：" + str(exc))
        return _finish({"ok": False, "error": str(exc)}, args)


if __name__ == "__main__":
    sys.exit(main())
