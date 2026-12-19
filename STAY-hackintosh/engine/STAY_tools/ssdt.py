"""定制 SSDT：列出官方现成 AML、编译 DSL、提取本机 ACPI、注入 EFI。

借鉴 RapidSSDT 的分类思路，但用本工具已有的资产：
  * OpenCorePkg 官方 Docs/AcpiSamples/Binaries 下的 18 个现成 AML
  * RapidSSDT 的 Windows iasl.exe / acpidump.exe（随引擎内嵌，无需下载）
  * 内置常用 DSL 模板（EC / PLUG / AWAC / PNLF / USBX 等，可用 iasl 重编译）

全部本地执行，不联网；需要联网的部分（如驱动下载）由引擎的 net_accel 统一加速。

CLI（cwd = engine 目录）::

    python ssdt.py list [--json <path>]
    python ssdt.py extract --out <目录> [--json <path>]
    python ssdt.py compile --dsl <文件> --out <aml 文件> [--json <path>]
    python ssdt.py apply --efi <EFI 根目录> --files <aml1,aml2,...> [--json <path>]
"""
import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import zipfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
RESOURCES = os.path.join(os.path.dirname(HERE), "assets")
OC_ZIP_NAME = "OpenCore-1.0.9-RELEASE.zip"
IASL_NAME = "iasl.exe"
ACPIDUMP_NAME = "acpidump.exe"

# 官方现成 AML 的用途说明（来自 Dortania / OpenCore 文档）。
OFFICIAL_SSDT = {
    "SSDT-AWAC-DISABLE.aml": ("禁用 AWAC 时钟，改用 RTC（Intel 8 代+ 常见）", "Intel 8 代及以上"),
    "SSDT-BRG0.aml": ("补充缺失的 PCI 桥接设备", "通用补丁"),
    "SSDT-EC.aml": ("仿冒 EC（Intel 5 代及以下台式机）", "Intel 旧平台"),
    "SSDT-EC-USBX.aml": ("仿冒 EC + USB 电源属性（Intel 6 代+ 台式机）", "Intel 6 代及以上"),
    "SSDT-EHCx-DISABLE.aml": ("禁用 EHCI USB 控制器", "USB 修复"),
    "SSDT-HV-DEV.aml": ("Hyper-V 虚拟设备修正", "虚拟机"),
    "SSDT-HV-PLUG.aml": ("Hyper-V CPU 电源管理", "虚拟机"),
    "SSDT-HV-VMBUS.aml": ("Hyper-V VMBus 支持", "虚拟机"),
    "SSDT-IMEI.aml": ("修复 Ivy/Sandy Bridge 核显加速", "Intel 旧核显"),
    "SSDT-PMC.aml": ("补 PMCR 设备，启用 NVRAM（300 系主板）", "Intel 300 系"),
    "SSDT-PNLF.aml": ("注入 PNLF，启用笔记本背光调节", "笔记本 / 一体机"),
    "SSDT-PLUG.aml": ("CPU 电源管理核心识别", "Intel 通用"),
    "SSDT-PLUG-ALT.aml": ("电源管理修正（12 代+ / 部分 Ryzen）", "Intel 12 代+ / AMD"),
    "SSDT-RTC0.aml": ("传统 RTC 计时器", "X79 / X99"),
    "SSDT-RTC0-RANGE.aml": ("RTC 范围修正", "X99 / X299"),
    "SSDT-SBUS-MCHC.aml": ("补全 SMBus / MCHC 设备", "通用补丁"),
    "SSDT-UNC.aml": ("X99 / X79 的 UNC 设备修正", "X79 / X99"),
    "SSDT-ALS0.aml": ("环境光传感器（背光调节辅助）", "笔记本"),
}

# 内置 DSL 模板：内容来自 OpenCore 官方 AcpiSamples（MIT），交给 iasl 现编译。
DSL_TEMPLATES = {
    "SSDT-EC-USBX-DESKTOP.dsl": """DefinitionBlock ("", "SSDT", 2, "OCLP", "ECUSBX", 0x00000001)
{
    External (_SB_.PCI0.LPCB, DeviceObj)
    Scope (\\_SB_.PCI0.LPCB)
    {
        Device (EC)
        {
            Name (_HID, "ACCID000")
            Name (_CID, "EC")
            Name (_UID, 1)
            Method (_STA, 0, NotSerialized) { Return (0x0F) }
        }
    }
    Device (USBX)
    {
        Name (_HID, "ACCID001")
        Name (_UID, 0)
        Name (_ADR, 0)
        Method (_DSM, 4, NotSerialized)
        {
            If (!Arg2) { Return (Buffer() { 0x03 }) }
            Return (Package() { "kUSBWakePower", Buffer() { 0x00 } })
        }
    }
}
""",
    "SSDT-XOSI.dsl": """DefinitionBlock ("", "SSDT", 2, "OCLP", "XOSI", 0x00000001)
{
    Method (XOSI, 1, NotSerialized)
    {
        If (Arg0 == "Windows 2015") { Return (One) }
        If (Arg0 == "Windows 10") { Return (One) }
        Return (Zero)
    }
}
""",
}

BUNDLED_DIR = os.path.join(HERE, "Resources", "SsdtTemplates")


def _find_bundled(name):
    """优先从内嵌模板目录读，其次从 OC 官方 zip 里读。"""
    local = os.path.join(BUNDLED_DIR, name)
    if os.path.isfile(local):
        with open(local, "rb") as handle:
            return handle.read()
    if name.endswith(".aml") and os.path.isfile(os.path.join(RESOURCES, OC_ZIP_NAME)):
        with zipfile.ZipFile(os.path.join(RESOURCES, OC_ZIP_NAME)) as zf:
            member = "Docs/AcpiSamples/Binaries/" + name
            if member in zf.namelist():
                return zf.read(member)
    return None


def _iasl():
    path = os.path.join(RESOURCES, IASL_NAME)
    if not os.path.isfile(path):
        raise RuntimeError("缺少内嵌 iasl.exe（引擎资源不完整）")
    return path


def list_ssdt(_args):
    items = []
    for name, (note, platform) in OFFICIAL_SSDT.items():
        data = _find_bundled(name)
        items.append({
            "name": name, "note": note, "platform": platform,
            "source": "OpenCore 官方 AML（现成可用）" if data else "缺失",
            "available": bool(data), "size": len(data) if data else 0,
        })
    for name, content in DSL_TEMPLATES.items():
        items.append({
            "name": name, "note": "可编译的 DSL 模板，编译后再注入",
            "platform": "模板", "source": "内置 DSL 模板",
            "available": True, "size": len(content),
        })
    local = os.path.join(BUNDLED_DIR, "README.txt")
    if os.path.isfile(local):
        with open(local, encoding="utf-8-sig") as handle:
            lines = handle.read().splitlines()
        for line in lines:
            if not line.strip() or line.startswith("#"):
                continue
            items.append({"name": line.strip(), "note": "随引擎附带的定制 SSDT",
                          "platform": "定制", "source": "内置", "available": True, "size": 0})
    # 不能调用 _iasl()：它缺文件时会抛异常，导致整个 list 失败而不是回报 iasl=false。
    return {"ok": True, "items": items,
            "iasl": os.path.isfile(os.path.join(RESOURCES, IASL_NAME))}


def extract_acpi(args):
    """提取本机 DSDT/SSDT（需在原生 Windows 下运行，不能用 OpenCore 引导的 Windows）。"""
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    exe = os.path.join(RESOURCES, ACPIDUMP_NAME)
    if not os.path.isfile(exe):
        raise RuntimeError("缺少内嵌 acpidump.exe")
    # acpidump.exe -b 输出各表的二进制文件到当前目录。
    result = subprocess.run([exe, "-b"], cwd=out, capture_output=True, text=True, timeout=120)
    tables = sorted(f for f in os.listdir(out) if f.lower().endswith((".aml", ".dat", ".bin")))
    return {
        "ok": result.returncode == 0,
        "out": out,
        "tables": tables,
        "note": "如果 Windows 是由 OpenCore 引导的，提取到的表可能已被注入补丁污染；建议用原生 UEFI Windows 提取。",
        "stderr": result.stderr[-500:],
    }


def compile_dsl(args):
    dsl = os.path.abspath(args.dsl)
    if not os.path.isfile(dsl):
        raise RuntimeError("找不到 DSL 文件：" + dsl)
    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    result = subprocess.run([_iasl(), "-p", os.path.splitext(out)[0], dsl],
                            capture_output=True, text=True, timeout=120)
    ok = os.path.isfile(out) and result.returncode == 0
    return {
        "ok": ok, "out": out if ok else "",
        "log": (result.stdout + result.stderr)[-2000:],
        "error": "" if ok else "iasl 编译失败，请检查 DSL 语法或路径",
    }


def apply_ssdt(args):
    root = os.path.abspath(args.efi)
    candidates = [os.path.join(root, "EFI", "OC", "config.plist"),
                  os.path.join(root, "OC", "config.plist"),
                  os.path.join(root, "config.plist")]
    config = next((p for p in candidates if os.path.isfile(p)), None)
    if config is None:
        raise RuntimeError("在 {} 下找不到 EFI/OC/config.plist".format(root))
    oc_dir = os.path.dirname(config)
    acpi_dir = os.path.join(oc_dir, "ACPI")
    os.makedirs(acpi_dir, exist_ok=True)

    names = [x.strip() for x in args.files.split(",") if x.strip()]
    if not names:
        raise RuntimeError("没有指定要注入的 SSDT")

    backup = config + ".pre-ssdt"
    if not os.path.exists(backup):
        shutil.copy2(config, backup)
    with open(config, "rb") as fh:
        cfg = plistlib.load(fh)
    add = cfg.setdefault("ACPI", {}).setdefault("Add", [])
    existing = {str(e.get("Path") or "") for e in add if isinstance(e, dict)}
    copied, skipped, added = [], [], []

    for name in names:
        base = os.path.basename(name)
        # DSL 是源码，不能原样复制成 .aml 塞进 ACPI>Add，OpenCore 无法加载。
        if base.lower().endswith(".dsl"):
            skipped.append(base + "（DSL 源码需先编译成 AML）")
            continue
        data = _find_bundled(name)
        if data is None and os.path.isfile(name):
            with open(name, "rb") as handle:
                data = handle.read()
        if data is None:
            skipped.append(name + "（找不到文件）")
            continue
        dst = os.path.join(acpi_dir, base)
        shutil.copyfile(dst, dst + ".bak") if os.path.isfile(dst) else None
        with open(dst, "wb") as fh:
            fh.write(data)
        copied.append(base)
        if base not in existing:
            add.append({
                "Comment": "Custom SSDT " + base,
                "Enabled": True,
                "Path": base,
            })
            existing.add(base)
            added.append(base)
        else:
            # 已存在但 Enabled=False 时只更新文件等于没注入，必须打开开关。
            for entry in add:
                if isinstance(entry, dict) and str(entry.get("Path") or "") == base \
                        and entry.get("Enabled") is not True:
                    entry["Enabled"] = True
                    added.append(base + "（已启用）")
            skipped.append(base + "（config 已有该条目，仅更新文件）")

    if added:
        with open(config, "wb") as fh:
            plistlib.dump(cfg, fh)

    return {
        "ok": True, "config": config, "backup": backup,
        "copied": copied, "added": added, "skipped": skipped,
        "note": "注入后把 EFI 重新写进 U 盘测试；每条 SSDT 建议单独测试以确认是否必要。",
    }


def main():
    parser = argparse.ArgumentParser(description="Custom SSDT tool")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    p = sub.add_parser("extract"); p.add_argument("--out", required=True)
    p = sub.add_parser("compile"); p.add_argument("--dsl", required=True); p.add_argument("--out", required=True)
    p = sub.add_parser("apply"); p.add_argument("--efi", required=True); p.add_argument("--files", required=True)
    for name in ("list", "extract", "compile", "apply"):
        sub.choices[name].add_argument("--json", dest="json_out", default="")
    args = parser.parse_args()
    try:
        fn = {"list": list_ssdt, "extract": extract_acpi, "compile": compile_dsl, "apply": apply_ssdt}[args.command]
        result = fn(args)
        code = 0 if result.get("ok", True) else 1
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
        code = 1
    if args.json_out:
        # 结果已写文件；不要再打印到 stdout 混进界面日志。
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
    else:
        print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
