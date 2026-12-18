#!/usr/bin/env python3
"""把用户在「网卡驱动」页选中的方案真正写进 STAY 引擎生成的 EFI。

只动 EFI/OC/Kexts 与 EFI/OC/config.plist 的 Kernel → Add / Block / boot-args，
其余 config 与所有 kext 保持 STAY 引擎原样。改动前备份 config.plist.pre-wifi。
"""
import hashlib
import os
import plistlib
import shutil
import sys
import zipfile

from Scripts.extra_drivers import wifi as wifi_drivers

CACHE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                     "HackintoshTool", "WiFiCache")

# 与新驱动互斥的 STAY 引擎原生 kext：装新驱动就必须移除这些 Add 项。
CONFLICTS = {
    "simplebcm": ("AirportItlwm.kext", "itlwm.kext", "IO80211FamilyLegacy.kext",
                  "IOSkywalkFamily.kext", "AirPortBrcmNIC.kext", "AirPortBrcm4360.kext",
                  "AirportBrcmFixup.kext"),
    "forbiddenitlwm": ("AirportItlwm.kext", "itlwm.kext", "AirportIntel.kext",
                       "ForbiddenItlwm.kext", "BTLEAdvFixup.kext", "IntelBTPatcher.kext",
                       "IO80211FamilyLegacy.kext", "IOSkywalkFamily.kext"),
    "airportintel": ("AirportItlwm.kext", "itlwm.kext", "ForbiddenItlwm.kext",
                     "BTLEAdvFixup.kext", "IntelBTPatcher.kext",
                     "IO80211FamilyLegacy.kext", "IOSkywalkFamily.kext"),
    "airportrtw89": (),
    # MT792x 只能有一套 Wi-Fi 驱动：装 MtkWireless 前移除 STAY 引擎及其它会装的卡驱动。
    "mtkwireless": ("AirportItlwm.kext", "itlwm.kext", "AirportIntel.kext",
                    "ForbiddenItlwm.kext", "BTLEAdvFixup.kext", "IntelBTPatcher.kext",
                    "SimpleBCM.kext", "AirPort_RTW89.kext", "AirPortRTW89Front.kext",
                    "IO80211FamilyLegacy.kext", "IOSkywalkFamily.kext"),
}

# 必须是 Apple 的标准 NVRAM GUID；OpenCore 只认这一个。
# 之前误写成 7C436424-1121-4CCF-B254-9D8A6E0CBE29，boot-args 写到了
# OpenCore 根本不读的节点，网卡驱动的启动参数全部失效。
BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"

BOOT_ARGS = {
    "simplebcm": ("-sbcmawdlcc",),
    "forbiddenitlwm": ("-btleadv",),
    "airportintel": ("-btleadv",),
    "airportrtw89": ("-broadtekp2poff", "-amfipassbeta"),
}


def log(msg=""):
    sys.stdout.write(str(msg) + "\n")
    sys.stdout.flush()


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _net():
    """统一网络引擎：所有下载决策与传输只此一份。"""
    try:
        from STAY_net import net_accel
    except ImportError:
        import net_accel  # noqa: PLC0415 - 旧调用方式兜底
    return net_accel


def _download(package):
    """下载驱动包：节点/分片/续传/校验全部由 STAY_net 统一处理。"""
    net = _net()
    os.makedirs(CACHE, exist_ok=True)
    dest = os.path.join(CACHE, package["name"])
    sha = package.get("sha256")
    if os.path.isfile(dest) and (not sha or _sha256(dest) == sha):
        return dest
    if os.path.isfile(dest):
        try:
            os.remove(dest)
        except OSError:
            pass
    log("  下载 {}（统一加速引擎）".format(package["name"]))
    if not net.download_file(package["url"], dest, sha, log=log):
        raise RuntimeError("{} 下载失败：统一网络引擎已尝试所有节点".format(package["name"]))
    return dest


def _kexts_in(zip_path):
    """返回 {顶层 kext 名: 前缀}，自动识别包里任意层级的 .kext 目录（跳过 dSYM）。"""
    out = {}
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            parts = name.split("/")
            for i, part in enumerate(parts):
                if part.endswith(".kext") and "dSYM" not in part:
                    out.setdefault(part, "/".join(parts[:i + 1]))
                    break
    return out


def _extract(zip_path, target):
    added = []
    with zipfile.ZipFile(zip_path) as z:
        kexts = _kexts_in(zip_path)
        for kext, prefix in kexts.items():
            dest = os.path.join(target, kext)
            if os.path.isdir(dest):
                shutil.rmtree(dest)
            for name in z.namelist():
                if name.startswith(prefix + "/"):
                    rel = name[len(prefix) + 1:]
                    if not rel:
                        continue
                    path = os.path.join(dest, *rel.split("/"))
                    if name.endswith("/"):
                        os.makedirs(path, exist_ok=True)
                    else:
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with z.open(name) as src, open(path, "wb") as fh:
                            shutil.copyfileobj(src, fh)
            added.append(kext)
    return added


def _template(entries):
    for e in entries:
        if isinstance(e, dict) and e.get("BundlePath"):
            return dict(e)
    return {"BundlePath": "", "Enabled": True, "ExecutablePath": "",
            "PlistPath": "Contents/Info.plist", "MinKernel": "", "MaxKernel": ""}


def _entry(template, kext, kext_dir):
    e = dict(template)
    e["BundlePath"] = kext
    e["Enabled"] = True
    info = os.path.join(kext_dir, kext, "Contents", "Info.plist")
    exe = ""
    if os.path.isfile(info):
        try:
            with open(info, "rb") as fh:
                exe = plistlib.load(fh).get("CFBundleExecutable", "")
        except Exception:
            pass
    if not exe:
        macos_dir = os.path.join(kext_dir, kext, "Contents", "MacOS")
        if os.path.isdir(macos_dir):
            names = os.listdir(macos_dir)
            exe = names[0] if names else ""
    e["ExecutablePath"] = "Contents/MacOS/" + exe if exe else ""
    e["PlistPath"] = "Contents/Info.plist"
    e["MinKernel"] = ""
    e["MaxKernel"] = ""
    return e


def apply(efi_root, driver_key, macos, log_fn=None):
    global log
    if log_fn:
        log = log_fn
    spec = wifi_drivers.DRIVERS.get(driver_key)
    if not spec:
        raise RuntimeError("未知的网卡驱动方案：" + str(driver_key))

    ocfg = os.path.join(efi_root, "OC", "config.plist")
    kext_dir = os.path.join(efi_root, "OC", "Kexts")
    if not os.path.isfile(ocfg):
        raise RuntimeError("EFI 里没有 OC/config.plist")
    os.makedirs(kext_dir, exist_ok=True)

    wanted = wifi_drivers.recommend_packages({driver_key: ["用户选择"]}, macos).get(driver_key, [])
    packages = [p for p in spec["packages"] if p["name"] in wanted] or [
        p for p in spec["packages"] if p.get("primary")]
    if not packages:
        raise RuntimeError("该方案没有适用于 {} 的驱动包".format(macos))

    log("[网卡驱动] 应用 {} · {}".format(spec["title"], macos))
    added = []
    for package in packages:
        zip_path = _download(package)
        added += _extract(zip_path, kext_dir)
    log("  已放入 kext：{}".format(", ".join(added)))

    with open(ocfg, "rb") as fh:
        cfg = plistlib.load(fh)
    backup = ocfg + ".pre-wifi"
    if not os.path.exists(backup):
        shutil.copyfile(ocfg, backup)

    kernel = cfg.setdefault("Kernel", {})
    entries = kernel.setdefault("Add", [])
    template = _template(entries)
    removed = [e.get("BundlePath") for e in entries
               if isinstance(e, dict) and e.get("BundlePath") in CONFLICTS.get(driver_key, ())]
    entries = [e for e in entries if not (isinstance(e, dict) and e.get("BundlePath") in CONFLICTS.get(driver_key, ()))]
    new_entries = [_entry(template, k, kext_dir) for k in added]
    # Lilu 插件必须排在 Lilu 之后；找不到 Lilu 时插到最前。
    pos = next((i + 1 for i, e in enumerate(entries)
                if isinstance(e, dict) and e.get("BundlePath") == "Lilu.kext"), 0)
    entries[pos:pos] = new_entries
    kernel["Add"] = entries

    blocks = kernel.setdefault("Block", [])
    if driver_key == "simplebcm":
        blocks[:] = [b for b in blocks if b.get("Identifier") != "com.apple.iokit.IOSkywalkFamily"]
    elif driver_key == "airportrtw89" and not any(
            b.get("Identifier") == "com.apple.iokit.IOSkywalkFamily" for b in blocks):
        blocks.append({"Identifier": "com.apple.iokit.IOSkywalkFamily", "Strategy": "Exclude",
                       "Arch": "x86_64", "MinKernel": "23.0.0", "MaxKernel": "", "Enabled": True})

    args = BOOT_ARGS.get(driver_key, ())
    if args:
        nvram = cfg.setdefault("NVRAM", {}).setdefault("Add", {})
        apple = nvram.setdefault(BOOT_GUID, {})
        # STAY 引擎写出的 boot-args 是普通字符串（见实际生成的 config.plist）：
        # NVRAM.Add[BOOT_GUID]["boot-args"] = "-v debug=0x100 ..."
        # 兼容历史 plist 里可能出现的 bytes 或 {"Value": ...} 结构。
        existing = apple.get("boot-args", "")
        if isinstance(existing, bytes):
            current = existing.rstrip(b"\x00").decode("utf-8", "replace")
        elif isinstance(existing, dict):
            v = existing.get("Value", "")
            current = (v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v or ""))
        else:
            current = str(existing or "")
        have = current.split()
        for a in args:
            if a not in have:
                have.append(a)
        # 写回字符串，与 STAY 引擎自己的写法保持一致，OpenCore 才能识别。
        apple["boot-args"] = " ".join(have).strip()

    if driver_key == "airportrtw89":
        cfg.setdefault("Misc", {}).setdefault("Security", {})["SecureBootModel"] = "Disabled"

    with open(ocfg, "wb") as fh:
        plistlib.dump(cfg, fh)

    report = os.path.join(os.path.dirname(efi_root), "网卡驱动已应用.txt")
    with open(report, "w", encoding="utf-8") as fh:
        fh.write("网卡驱动：{}\n目标系统：{}\n\n".format(spec["title"], macos))
        fh.write("替换/新增 kext：{}\n".format(", ".join(added)))
        fh.write("移除 STAY 引擎kext：{}\n".format(", ".join(removed) or "无"))
        fh.write("boot-args：{}\n\n".format(" ".join(args) or "无"))
        fh.write("原 config.plist 已备份为 config.plist.pre-wifi\n\n")
        fh.write("风险提示：\n")
        for line in spec["install"]:
            fh.write("- " + line + "\n")
        fh.write("\n" + spec["note"] + "\n")
    log("  已写入 config.plist（备份 config.plist.pre-wifi）")
    log("  说明：{}".format(report))
    return {"applied": driver_key, "kexts": added, "removed": removed, "report": report}
