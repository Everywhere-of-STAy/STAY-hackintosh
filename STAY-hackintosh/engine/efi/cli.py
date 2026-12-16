#!/usr/bin/env python3
"""STAY-hackintosh 独立 EFI 引擎命令行入口。

用法：
    python efi/cli.py analyze --report Report.json --acpi ACPI/ [选项] --json out.json
    python efi/cli.py build   --report Report.json --acpi ACPI/ --out EFI输出/ [选项] --json out.json
    python efi/cli.py repair  --efi EFI目录/ [--macos 25.99.99] [选项]

不调用、不导入 OpCore-Simplify；只读取内置 OpenCorePkg 官方资产。
"""

import argparse
import json
import os
import sys
import traceback

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_ROOT = os.path.dirname(HERE)
for _path in (ENGINE_ROOT, HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from efi import ENGINE_VERSION  # noqa: E402
from efi import builder  # noqa: E402
from efi import planner  # noqa: E402
from efi.common import log, normalize_report, write_json  # noqa: E402


def build_parser():
    parser = argparse.ArgumentParser(description="STAY EFI 引擎 {}".format(ENGINE_VERSION))
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("analyze", "build"):
        item = sub.add_parser(name)
        item.add_argument("--report", required=True, help="硬件报告 Report.json")
        item.add_argument("--acpi", required=True, help="ACPI 转储目录（保留参数兼容）")
        item.add_argument("--macos", default="", help="Darwin 版本，如 25.99.99")
        item.add_argument("--options", default="", help="用户自定义选项 JSON")
        item.add_argument("--out", default="", help="build 输出目录")
        item.add_argument("--cache", default="", help="kext 下载缓存目录")
        item.add_argument("--json", dest="json_out", default="", help="结果 JSON 输出路径")

    fix = sub.add_parser("repair", help="修复已有 EFI 的卡 EB / EXITBS 配置")
    fix.add_argument("--efi", required=True, help="EFI 输出目录")
    fix.add_argument("--macos", default="", help="目标 macOS Darwin 版本")
    fix.add_argument("--amd", action="store_true", help="兼容旧命令行参数")
    fix.add_argument("--json", dest="json_out", default="", help="结果 JSON 输出路径")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "build" and not args.out:
        parser.error("build 需要 --out")

    code = 0
    try:
        if args.command == "repair":
            result = builder.repair(args, log)
        else:
            report_path, report = normalize_report(args.report, log)
            args.report = report_path
            if not report:
                raise RuntimeError("硬件报告为空或不是 JSON 对象：{}".format(report_path))
            plan = planner.build_plan(args, report, log)
            log("独立 EFI 引擎 {} · {} · SMBIOS {}".format(
                ENGINE_VERSION, plan["macos_name"] or plan["macos_version"], plan["smbios"]))
            log("选中 kext {} 个 · ACPI 补丁 {} 项".format(
                len(plan["kexts"]), len(plan["acpi_patches"])))
            if args.command == "build":
                result = builder.build(args, plan, log)
            else:
                result = plan
    except Exception as exc:
        traceback.print_exc()
        result = {"ok": False, "stage": "error", "error": "{}: {}".format(type(exc).__name__, exc)}
        code = 1

    if args.json_out:
        try:
            write_json(args.json_out, result)
        except Exception as exc:
            log("结果 JSON 写入失败：{}".format(exc))
            code = 1
    log("")
    log("RESULT_JSON={}".format(args.json_out or "-"))
    return code


if __name__ == "__main__":
    sys.exit(main())
