#!/usr/bin/env python3
"""把引擎打包成内嵌资源 zip（适配 STAY_ 命名后的目录结构）。

用法：python tools/make_embedded.py

输入：
  engine/                     引擎代码（STAY_efi / STAY_collect / STAY_upstream ...）
  Resources/PythonRuntime.zip 已存在的离线 Python 运行时（本脚本只校验，不重打）

输出：
  Resources/Engine.zip       引擎包
  Resources/manifest.json    版本/哈希，供运行时判断是否需要重新释放
"""
import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine"
OUT = ROOT / "Resources"
RUNTIME_ZIP = OUT / "PythonRuntime.zip"


def collect(base: Path, skip):
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [
            d for d in dirnames
            if d not in {"__pycache__", ".git", ".github"}
        ]
        for f in filenames:
            p = Path(dirpath) / f
            if skip(p):
                continue
            yield p, p.relative_to(base).as_posix()


def zip_dir(base: Path, dest: Path, skip=lambda p: False):
    tmp = dest.with_name(dest.name + ".building")
    count = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p, rel in collect(base, skip):
            info = zipfile.ZipInfo(rel, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (p.stat().st_mode & 0xFFFF) << 16
            with open(p, "rb") as fh:
                z.writestr(info, fh.read())
            count += 1
    os.replace(str(tmp), str(dest))
    h = hashlib.sha256(dest.read_bytes()).hexdigest()
    print("  {}: {} 文件, {:.1f} MB, sha256={}".format(
        dest.name, count, dest.stat().st_size / 1048576, h[:16]))
    return h


def main():
    if not (ENGINE / "STAY_efi" / "cli.py").exists():
        sys.exit("缺少引擎：{}".format(ENGINE / "STAY_efi" / "cli.py"))
    if not (ENGINE / "STAY_collect" / "scanner.py").exists():
        sys.exit("缺少采集器：{}".format(ENGINE / "STAY_collect" / "scanner.py"))
    if not RUNTIME_ZIP.exists():
        sys.exit("缺少运行时：{}".format(RUNTIME_ZIP))
    # 校验运行时 zip 里确实有解释器，避免打出一个装不上的包
    with zipfile.ZipFile(RUNTIME_ZIP) as rz:
        if "python.exe" not in rz.namelist():
            sys.exit("PythonRuntime.zip 不含 python.exe")
        runtime_hash = hashlib.sha256(RUNTIME_ZIP.read_bytes()).hexdigest()

    OUT.mkdir(parents=True, exist_ok=True)

    # stayboot 只保留启动盘必需的模块
    stayboot_keep = {"__init__.py", "apple.py", "transport.py", "usbwriter.py", "validate.py"}

    def engine_skip(p: Path):
        rel = p.relative_to(ENGINE).as_posix()
        name = p.name
        if rel.startswith((".git/", ".github/")):
            return True
        if "__pycache__" in rel or name.endswith((".pyc", ".pyo")):
            return True
        if name in {"README.md", "requirements.txt", ".gitignore", ".gitattributes",
                    "macserial.linux", "STAY_core.bat", "STAY_core.command"}:
            return True
        # STAY_ 命名后的 stayboot 子目录
        if rel.startswith("STAY_usbboot/stayboot/") and name not in stayboot_keep:
            return True
        # Windows 内置 Python 不需要 Linux ELF 版 macserial
        if rel == "STAY_upstream/STAY_core/Scripts/macserial":
            return True
        return False

    print("打包内嵌资源：")
    eng_hash = zip_dir(ENGINE, OUT / "Engine.zip", engine_skip)

    manifest = {
        "runtimeVersion": "3.11.9-offline-1",
        "engineHash": eng_hash,
        "runtimeHash": runtime_hash,
    }
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print("已生成 manifest.json")


if __name__ == "__main__":
    main()
