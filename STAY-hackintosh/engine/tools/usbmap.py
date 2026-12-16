#!/usr/bin/env python3
"""USB 端口映射：工具内探测 + 生成 + 注入 EFI 一条龙。

全部离线完成，不需要用户下载任何外部工具：
  probe     —— 调用内嵌的 usbdump.exe 读取本机 xHCI 控制器 / 端口真实数据
               （端口号、PCI 位置、速度、Type-C、companion），规范化成 JSON
  generate  —— 按用户在工具里勾选的端口与类型，生成标准 USBMap.kext
               采用 Apple 原生 AppleUSBHostMergeProperties 格式（不依赖任何第三方 kext）
  apply     —— 把生成的 kext 复制进 EFI/OC/Kexts 并改 config.plist 的 Kernel > Add
  inspect   —— 检查 EFI 里现有的 USB 映射状态

探测原理与端口类型编码遵循 USBToolBox (MIT) 与 corpnewt/USBMap (MIT)：
  https://github.com/USBToolBox/tool   https://github.com/corpnewt/USBMap

命令：
  python usbmap.py probe [--json <输出json>]
  python usbmap.py generate --plan <方案json> --out <kext输出目录> [--json <输出json>]
  python usbmap.py apply --efi <EFI根目录> --kext <kext目录> [--usbtoolbox-kext <zip>] [--json <输出json>]
  python usbmap.py inspect --efi <EFI根目录> [--json <输出json>]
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

# 端口物理类型（与 USBToolBox / USBMap 通用）
PORT_TYPES = {
    0: "USB 2.0 Type-A",
    3: "USB 3.0 Type-A",
    8: "Type-C（仅 USB2）",
    9: "Type-C（USB2 + USB3，带切换）",
    10: "Type-C（USB2 + USB3，无切换）",
    255: "内部端口（蓝牙 / 摄像头）",
}
# 速度：0 低速 1 全速 2 高速 3 超高速 4 超高速+
SPEED_NAMES = {0: "USB 1.1 低速", 1: "USB 1.1 全速", 2: "USB 2.0 高速",
               3: "USB 3.0 超高速", 4: "USB 3.1 超高速+", 9999: "未知"}

MAP_KEYSTS = ("UTBMap.kext", "USBMap.kext", "USBPorts.kext")
# 冲突的旧「映射」kext。USBToolBox.kext 是依赖驱动，绝不能在这里移除。
CONFLICT_KEYSTS = (
    "USBInjectAll.kext", "UTBDefault.kext", "USBPorts.kext",
    "USBMap.kext", "UTBMap.kext",
)


def log(msg):
    print("[USBMap] " + str(msg), flush=True)


# ───────────────────────────── 探测 ─────────────────────────────

def _port_class(port):
    """从 ConnectionInfoV2 得到端口本身的 USB 协议类别（速度档）。"""
    v2 = port.get("ConnectionInfoV2")
    if not v2:
        return 9999
    p = (v2.get("SupportedUsbProtocols") or {})
    if p.get("Usb300"):
        return 3
    if p.get("Usb200") and p.get("Usb110"):
        return 2
    if p.get("Usb110"):
        return 1
    return 9999


def _connected(port):
    return str((port.get("ConnectionInfo") or {}).get("ConnectionStatus", "")).endswith("DeviceConnected")


def _device_name(port):
    props = port.get("UsbDeviceProperties") or {}
    node = port.get("DeviceInfoNode") or {}
    ci = port.get("ConnectionInfo") or {}
    desc = (ci.get("DeviceDescriptor") or {})
    if desc.get("iProduct"):
        for s in port.get("StringDescs") or []:
            if s.get("DescriptorIndex") == desc["iProduct"]:
                for part in s.get("StringDescriptor") or []:
                    b = part.get("bString")
                    if b:
                        return b
    return props.get("DeviceDesc") or node.get("DeviceDescName") or ""


def _all_hub_ports(raw):
    """展平所有 hub 的端口，供 companion 关系查找。"""
    result = []
    def walk(hub):
        if not hub:
            return
        name = hub.get("HubName")
        for p in hub.get("HubPorts") or []:
            if not p:
                continue
            idx = ((p.get("PortConnectorProps") or {}).get("ConnectionIndex")
                   or (p.get("ConnectionInfo") or {}).get("ConnectionIndex") or 0)
            result.append((name, idx, p))
            # 外接 hub 的级联端口
            walk({"HubName": name, "HubPorts": p.get("HubPorts")})
    for c in raw:
        walk(c.get("RootHub"))
    return result


def _guess_type(port, class_map):
    """依照 USBToolBox 的推断规则给出端口类型猜测。"""
    connector = (port.get("PortConnectorProps") or {}).get("UsbPortProperties") or {}
    type_c = bool(connector.get("PortConnectorIsTypeC"))
    user_connectable = bool(connector.get("PortIsUserConnectable", True))
    pcls = _port_class(port)
    comp = port.get("PortConnectorProps") or {}
    comp_port = comp.get("CompanionPortNumber") or 0
    comp_hub = comp.get("CompanionHubSymbolicLinkName") or ""

    if not _connected(port):
        return None
    if type_c:
        return 9
    if not user_connectable:
        return 255
    comp_cls = class_map.get((comp_hub, comp_port)) if comp_port else None
    if ((pcls == 3 and comp_cls == 2) or (pcls == 2 and comp_cls == 3)):
        return 3
    if pcls == 3 and not comp_port:
        return 255
    return 0


def probe(args):
    here = os.path.dirname(os.path.abspath(__file__))
    usbdump = os.path.join(here, "usbdump.exe")
    if not os.path.isfile(usbdump):
        raise RuntimeError("缺少内嵌探测模块 usbdump.exe（引擎文件不完整）")
    log("读取本机 USB 控制器与端口…")
    try:
        r = subprocess.run([usbdump], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except Exception as exc:
        raise RuntimeError("调用 usbdump.exe 失败：" + str(exc))
    try:
        raw = json.loads(r.stdout.decode("utf-8", "replace"))
    except Exception:
        raise RuntimeError("解析探测数据失败：" + r.stderr.decode("utf-8", "replace")[:200])

    class_map = {}
    for hub, idx, p in _all_hub_ports(raw):
        class_map[(hub, idx)] = _port_class(p)

    controllers = []
    for c in raw:
        if c.get("DeviceInfoType") != "HostControllerInfo":
            continue
        ci = c.get("ControllerInfo") or {}
        props = c.get("UsbDeviceProperties") or {}
        flavor = str(ci.get("ControllerFlavor", ""))
        # 控制器类别：0x30 XHCI（现代主流）；老机器可能 EHCI/OHCI
        cclass = "XHCI"
        desc = str(props.get("DeviceDesc", ""))
        if "EHCI" in desc or "OHCI" in desc or "UHCI" in desc:
            cclass = "EHCI"
        bdf = [c.get("BusNumber", 0), c.get("BusDevice", 0), c.get("BusFunction", 0)]
        root = c.get("RootHub") or {}
        ports = []
        for i, p in enumerate(root.get("HubPorts") or []):
            if not p:
                continue
            conn = (p.get("PortConnectorProps") or {})
            idx = conn.get("ConnectionIndex") or (p.get("ConnectionInfo") or {}).get("ConnectionIndex") or (i + 1)
            uprops = conn.get("UsbPortProperties") or {}
            guess = _guess_type(p, class_map)
            pcls = _port_class(p)
            # 默认勾选：用户可连接的端口都保留；内部（不可连接）端口也保留供蓝牙/摄像头
            ports.append({
                "index": idx,
                "name": "Port " + str(idx),
                "class": pcls,
                "class_name": SPEED_NAMES.get(pcls, "未知"),
                "connected": _connected(p),
                "device": _device_name(p),
                "type_c": bool(uprops.get("PortConnectorIsTypeC")),
                "user_connectable": bool(uprops.get("PortIsUserConnectable", True)),
                "companion_port": conn.get("CompanionPortNumber") or 0,
                "guessed": guess,
                "guessed_name": PORT_TYPES.get(guess, "") if guess is not None else "",
                "comment": "",
                "selected": True,
            })
        controllers.append({
            "name": ":".join(str(v) for v in bdf),
            "bdf": bdf,
            "vendor": "%04X" % int(c.get("VendorID", 0) or 0),
            "device": "%04X" % int(c.get("DeviceID", 0) or 0),
            "description": props.get("DeviceDesc", ""),
            "class": cclass,
            "root_ports": (ci.get("NumberOfRootPorts") or len(ports)),
            "ports": ports,
        })
        log("  控制器 %s：%d 个端口（已连接 %d）" %
            (controllers[-1]["name"], len(ports), sum(1 for x in ports if x["connected"])))

    if not controllers:
        raise RuntimeError("没有探测到 USB 控制器。请确认以管理员身份运行，且系统 USB 驱动正常。")
    return {
        "ok": True,
        "controllers": controllers,
        "hint": "逐个把 USB 设备插到每个物理口后点「重新探测」，让工具看到设备并自动补全端口类型。",
    }


# ───────────────────────────── 生成 ─────────────────────────────

def _swap32(n):
    """端口号 -> 4 字节小端 data（与 USBToolBox 的 hexswap 等价）。"""
    return struct.pack("<I", int(n))


def generate(args):
    with open(args.plan, "r", encoding="utf-8") as fh:
        plan = json.load(fh)

    # Info.plist 模板：CFBundleIdentifier 不填第三方依赖，避免生成必须装 kext 的映射。
    plist = {
        "CFBundleDevelopmentRegion": "English",
        "CFBundleGetInfoString": "v1.0 STAY-hackintosh USBMap",
        "CFBundleIdentifier": "com.STAY.USBMap",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "USBMap",
        "CFBundlePackageType": "KEXT",
        "CFBundleShortVersionString": "1.0",
        "CFBundleSignature": "????",
        "CFBundleVersion": "1.0",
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
        # 用 pcidebug（bus:device:function）精确匹配控制器，多控制器机器也各归各位。
        personality = {
            "CFBundleIdentifier": "com.apple.driver.AppleUSBHostMergeProperties",
            "IOClass": "AppleUSBHostMergeProperties",
            "IOProviderClass": "AppleUSBHostController",
            "IOParentMatch": {
                "IOPropertyMatch": {"pcidebug": ":".join(str(v) for v in bdf)}
            },
            "model": model,
            "IOProviderMergeProperties": {"ports": {}, "port-count": b""},
        }
        prefix_index = {}
        highest = 0
        for p in selected:
            idx = int(p.get("index", 0))
            if idx <= 0:
                continue
            highest = max(highest, idx)
            pcls = int(p.get("class", 9999))
            try:
                ptype = int(p.get("type", 0))
            except (ValueError, TypeError):
                ptype = 0
            prefix = "SS" if c.get("class") == "XHCI" and pcls == 3 else \
                     ("HS" if c.get("class") == "XHCI" and pcls == 2 else "PRT")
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
        key = str(c.get("name") or ":".join(str(v) for v in bdf))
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
    log("位置：" + os.path.join(out, "USBMap.kext"))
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
    ):
        if candidate and os.path.isfile(os.path.join(candidate, "config.plist")):
            return candidate
    raise RuntimeError("在 {} 下找不到 OC/config.plist".format(efi_root))


def collect_kexts(path, workdir):
    found = []
    path = os.path.abspath(path)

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
        if args.usbtoolbox_kext:
            for name, src in collect_kexts(args.usbtoolbox_kext, work):
                if name == "USBToolBox.kext" or name.startswith("USBToolBox"):
                    if name not in dict(sources):
                        sources.append((name, src))
        if not sources:
            raise RuntimeError("没有从 --kext 里找到任何 .kext。")

        names = [n for n, _ in sources]
        maps = [n for n in names if n in MAP_KEYSTS]
        if not maps:
            raise RuntimeError("没有找到 USB 映射 kext（USBMap.kext / UTBMap.kext）。选中的是：" + ", ".join(names))

        if "UTBMap.kext" in maps and "USBToolBox.kext" not in names:
            installed = os.path.isdir(os.path.join(kexts_dir, "USBToolBox.kext"))
            if not installed:
                raise RuntimeError("UTBMap.kext 依赖 USBToolBox.kext，但 EFI 里没有，也没提供依赖包。")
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
            "ok": True, "efi": os.path.abspath(args.efi), "config": cfg_path,
            "backup": backup, "kexts_copied": copied, "kexts_removed": removed,
            "kexts_added": added, "maps": maps,
        }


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
    result = {
        "ok": True, "config": cfg_path, "kexts_present": present,
        "kexts_loaded": loaded, "maps_loaded": mapped,
        "conflicts_loaded": conflicts,
        "has_dependency": "USBToolBox.kext" in loaded,
    }
    log("已加载的 USB 映射：" + (", ".join(mapped) if mapped else "无"))
    log("冲突 kext：" + (", ".join(conflicts) if conflicts else "无"))
    return result


def main():
    p = argparse.ArgumentParser(description="USB 端口映射工具（探测 / 生成 / 注入）")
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
    a.add_argument("--usbtoolbox-kext", default="")
    a.add_argument("--json", default="")

    i = sub.add_parser("inspect", help="检查 EFI 里已有的 USB 映射状态")
    i.add_argument("--efi", required=True)
    i.add_argument("--json", default="")

    args = p.parse_args()
    try:
        result = {"probe": probe, "generate": generate,
                  "apply": apply, "inspect": inspect}[args.cmd](args)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False, indent=2)
        log("完成。")
        return 0
    except Exception as exc:
        log("失败：" + str(exc))
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump({"ok": False, "error": str(exc)}, fh, ensure_ascii=False, indent=2)
        return 1


if __name__ == "__main__":
    sys.exit(main())
