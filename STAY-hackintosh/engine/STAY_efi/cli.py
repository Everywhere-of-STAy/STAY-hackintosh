#!/usr/bin/env python3
"""STAY-hackintosh EFI 引擎命令行入口。

EFI 基座由内置 STAY EFI 引擎生成（真机验证能启动），STAY 自研增强融入其
生成流程。本文件是 C# 界面与引擎之间的薄适配层：
  * 保持 analyze/build/repair 命令与全部参数不变（C# 无需改动）；
  * 把自研采集器的报告转换成 STAY 引擎期望的格式（Device ID 横杠、Monitor 字段）；
  * 转发给 stay_engine.py 执行。

用法：
    python efi/cli.py analyze --report Report.json --acpi ACPI/ [选项] --json out.json
    python efi/cli.py build   --report Report.json --acpi ACPI/ --out EFI输出/ [选项] --json out.json
    python efi/cli.py repair  --efi EFI目录/ [--macos 25.99.99] [选项]
"""

import argparse
import json
import os
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_ROOT = os.path.dirname(HERE)
for _path in (ENGINE_ROOT, HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def build_parser():
    parser = argparse.ArgumentParser(description="STAY-hackintosh EFI 引擎")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("analyze", "build"):
        item = sub.add_parser(name)
        item.add_argument("--report", required=True, help="硬件报告 Report.json")
        item.add_argument("--acpi", required=True, help="ACPI 转储目录")
        item.add_argument("--macos", default="", help="Darwin 版本，如 25.99.99")
        item.add_argument("--options", default="", help="用户自定义选项 JSON")
        item.add_argument("--out", default="", help="build 输出目录")
        item.add_argument("--cache", default="", help="kext 下载缓存目录")
        item.add_argument("--offline-pack", action="store_true", help="整包模式：只用本地缓存，不逐个驱动联网")
        item.add_argument("--json", dest="json_out", default="", help="结果 JSON 输出路径")

    fix = sub.add_parser("repair", help="修复已有 EFI 的卡 EB / EXITBS 配置")
    fix.add_argument("--efi", required=True, help="EFI 输出目录")
    fix.add_argument("--macos", default="", help="目标 macOS Darwin 版本")
    fix.add_argument("--amd", action="store_true", help="AMD 显卡兼容参数")
    fix.add_argument("--json", dest="json_out", default="", help="结果 JSON 输出路径")
    return parser


def adapt_report(path):
    """把 STAY 自研采集器报告转成 STAY 引擎期望格式，返回可传给 stay_engine 的路径。

    自研采集器与 STAY 引擎的 Hardware-Sniffer 有两点差异：
      1. Device ID 用冒号（1002:699F），STAY 引擎用横杠且靠 [5:] 截取 → 必须转横杠；
      2. Monitor 段可能缺 Resolution / Connector Type，STAY 引擎直接 .split() → 补齐。
    不修改用户原始报告，写临时文件。转换失败时返回原路径，交给引擎报错。
    """
    try:
        with open(os.path.abspath(os.path.expanduser(str(path))), encoding="utf-8-sig") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return path

        def convert(obj):
            if isinstance(obj, dict):
                for k, v in list(obj.items()):
                    if k == "Device ID" and isinstance(v, str) and ":" in v:
                        obj[k] = v.replace(":", "-")
                    else:
                        convert(v)
            elif isinstance(obj, list):
                for v in obj:
                    convert(v)
        convert(data)

        # 第三方/手工报告常缺这些段；下游多处 get(段).get(字段) 直接链式取值，
        # 缺段会崩 NoneType。这里在报告入口统一补空 dict，消除同类隐患。
        for section in ("CPU", "Motherboard", "BIOS", "GPU", "Sound", "Network",
                        "Bluetooth", "Monitor", "Input", "USB Controllers", "Camera",
                        "Storage Controllers", "SD Controller", "Biometric"):
            if not isinstance(data.get(section), dict):
                data[section] = {}

        monitors = data["Monitor"]
        for name, info in monitors.items():
            if not isinstance(info, dict):
                continue
            info.setdefault("Resolution", "0x0")
            info.setdefault("Connector Type", "")
            info.setdefault("Connected GPU", "")

        fd, tmp = tempfile.mkstemp(prefix="stay-report-stay_engine-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        return tmp
    except Exception as exc:
        print("  [报告适配] 跳过转换（{}）：{}".format(type(exc).__name__, exc), flush=True)
        return path


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "build" and not args.out:
        parser.error("build 需要 --out")

    # 把 C# 传来的参数原样转发给 stay_engine.main()：stdout 重定向、错误处理、JSON
    # 写入都由 stay_engine.main 统一管理（直接调 stay_engine.run 会污染 sys.stdout）。
    import stay_engine  # noqa: E402 - 与 efi/ 平级，已加入 sys.path

    forwarding = [args.command]
    if args.command == "repair":
        forwarding += ["--efi", args.efi]
        if args.macos:
            forwarding += ["--macos", args.macos]
        if getattr(args, "amd", False):
            forwarding += ["--amd"]
    else:
        forwarding += ["--report", adapt_report(args.report), "--acpi", args.acpi]
        if args.macos:
            forwarding += ["--macos", args.macos]
        if args.options:
            forwarding += ["--options", args.options]
        if args.out:
            forwarding += ["--out", args.out]
        if args.cache:
            forwarding += ["--cache", args.cache]
        if getattr(args, "offline_pack", False):
            forwarding += ["--offline-pack"]
    if args.json_out:
        forwarding += ["--json", args.json_out]

    # stay_engine.main() 内部用 argparse 读 sys.argv，这里把转发参数装进去
    old_argv = sys.argv
    sys.argv = [old_argv[0]] + forwarding
    try:
        return stay_engine.main()
    finally:
        sys.argv = old_argv


if __name__ == "__main__":
    sys.exit(main())
