#!/usr/bin/env python3
"""STAY-hackintosh 自研硬件采集器入口。

用法：
    python hw/scanner.py -e -o <输出目录>

只读系统自带 CIM/WMI（通过 collect.ps1），不依赖任何第三方 Python 库。
输出与旧 Hardware-Sniffer 兼容的 Report.json 与 ACPI/ 目录，
保持 C# EngineRunner.ScanHardwareAsync 的契约不变。

退出码：
    0 成功
    1 参数错误
    3 采集失败
    4 报告写入失败
    5 ACPI 导出失败（需管理员权限）
"""

import argparse
import json
import os
import subprocess
import sys
import traceback

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_ROOT = os.path.dirname(HERE)
EXIT_OK, EXIT_ARGS, EXIT_COLLECT, EXIT_REPORT, EXIT_ACPI = 0, 1, 3, 4, 5


def run_powershell(script, raw_path, timeout=180):
    """调用 collect.ps1；PS 把 JSON 以 UTF-8 写入 raw_path 后读取。

    不通过 stdout 传 JSON：Windows PowerShell 5.1 重定向下使用 OEM 代码页，
    中文设备名会被破坏，进而让 json.loads 失败。
    """
    ps = "powershell.exe"
    cmd = [
        ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", script,
    ]
    env = os.environ.copy()
    env["STAY_REPORT_RAW"] = raw_path
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env)
    try:
        with open(raw_path, "r", encoding="utf-8-sig") as handle:
            return handle.read()
    except OSError:
        err = proc.stderr.decode("utf-8", errors="replace")
        out = proc.stdout.decode("utf-8", errors="replace")
        raise RuntimeError("PowerShell 采集失败：{}".format((err or out)[-500:]))


def parse_json_loose(text):
    """从 PowerShell 输出里提取 JSON（可能夹杂警告行）。"""
    text = text.strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("采集输出里没有 JSON：{}".format(text[:300]))
    return json.loads(text[start:end + 1])


def dump_acpi(output_dir, logger):
    """用内置 acpidump.exe 导出 ACPI 表到 <output>/ACPI/。"""
    acpi_dir = os.path.join(output_dir, "ACPI")
    os.makedirs(acpi_dir, exist_ok=True)
    acpidump = os.path.join(ENGINE_ROOT, "assets", "acpidump.exe")
    if not os.path.isfile(acpidump):
        raise FileNotFoundError("找不到 acpidump.exe（需要管理员权限导出 ACPI）")
    # acpidump -b 把所有表导出为 .aml 到当前目录
    proc = subprocess.run([acpidump, "-b"], cwd=acpi_dir,
                          capture_output=True, timeout=180)
    # acpidump -b 生成的是 .dat；下游 SSDT/EFI 工具只读 .aml。
    for name in os.listdir(acpi_dir):
        if name.lower().endswith(".dat"):
            src = os.path.join(acpi_dir, name)
            dst = os.path.join(acpi_dir, name[:-4] + ".aml")
            try:
                os.replace(src, dst)
            except OSError:
                pass
    amls = [f for f in os.listdir(acpi_dir) if f.lower().endswith(".aml")]
    if not amls:
        err = proc.stderr.decode("utf-8", errors="replace")[-300:]
        raise RuntimeError("ACPI 导出失败（需要管理员权限）：{}".format(err))
    logger("  ACPI 导出 {} 张表".format(len(amls)))
    return acpi_dir


def normalize_report(report, logger):
    """补齐上游会采集、但本采集器可能缺省的段，保证 planner 不报错。"""
    for key in ("GPU", "Network", "Sound", "MEDIA", "AudioEndpoint",
                "USB Controllers", "Storage Controllers", "Input", "Bluetooth",
                "Monitor", "System Devices"):
        report.setdefault(key, {})
    # CPU/Motherboard/BIOS 必须有
    for key in ("CPU", "Motherboard", "BIOS"):
        if not isinstance(report.get(key), dict) or not report[key]:
            report[key] = {}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="STAY 自研硬件采集器")
    parser.add_argument("-e", "--export", action="store_true", help="导出硬件报告")
    parser.add_argument("-o", "--output-dir", default="SysReport", help="输出目录")
    args = parser.parse_args(argv)
    if not args.export:
        parser.print_help()
        return EXIT_ARGS

    def logger(msg):
        print(msg, flush=True)

    output_dir = os.path.abspath(args.output_dir)
    os.makedirs(output_dir, exist_ok=True)

    # 1. 采集硬件
    raw_path = os.path.join(output_dir, ".collect-raw.json")
    try:
        logger("[1/2] 采集硬件信息（自研采集器，纯系统 CIM/WMI）…")
        raw = run_powershell(os.path.join(HERE, "collect.ps1"), raw_path)
        report = normalize_report(parse_json_loose(raw), logger)
    except Exception as exc:
        traceback.print_exc()
        print("硬件采集失败：{}".format(exc), file=sys.stderr)
        return EXIT_COLLECT
    finally:
        try:
            os.remove(raw_path)
        except OSError:
            pass

    # 2. 写 Report.json
    report_path = os.path.join(output_dir, "Report.json")
    try:
        with open(report_path, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
        logger("  报告：{}".format(report_path))
    except Exception as exc:
        traceback.print_exc()
        print("报告写入失败：{}".format(exc), file=sys.stderr)
        return EXIT_REPORT

    # 3. 导出 ACPI（失败不致命，但返回 5 让 C# 提示权限）
    try:
        dump_acpi(output_dir, logger)
    except Exception as exc:
        print("ACPI 导出失败：{}".format(exc), file=sys.stderr)
        return EXIT_ACPI

    logger("完成。报告目录：{}".format(output_dir))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
