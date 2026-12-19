#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归验证：本地恢复镜像必须在格式化 U 盘之前完成 Apple 签名+逐块哈希校验。

背景：用户本地 BaseSystem.dmg 第 83/92 块损坏，旧流程跳过 preflight，
先清空 U 盘再 copy_local 逐块校验，写到 89% 才失败，留下半残盘。
本守卫用合成数据证明：
  1. stick.py 本地分支在格式化前调用 verify_local_image；
  2. 损坏块在预检阶段被拒，错误信息含可操作引导；
  3. verify_local_image / copy_local 复用同一套 parse_chunklist 校验；
  4. 完整镜像通过预检，并把 chunklist 缓存回 info 供 copy_local 复用。
"""
import hashlib
import os
import struct
import sys
import tempfile

APPLE = os.path.join("..", "STAY_usbboot", "stayboot", "apple.py")
STICK = os.path.join("..", "STAY_usbboot", "stick.py")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print("  PASS  " + name)
    else:
        failed += 1
        print("  FAIL  " + name)


# ---- 源码级守卫 ----
stick_src = open(STICK, encoding="utf-8").read()
apple_src = open(APPLE, encoding="utf-8").read()

check("stick.py 本地分支调用 verify_local_image", "apple.verify_local_image(info)" in stick_src)
# 预检调用必须在「格式化调用」之前：比较的是调用点 _ps(_check_then_format_script(...)，
# 而非函数定义处。
check("预检位于格式化之前（调用顺序）",
      stick_src.index("apple.verify_local_image(info)") < stick_src.index("_ps(_check_then_format_script"))
check("verify_local_image 函数存在", "def verify_local_image(" in apple_src)
check("预检逐块走 parse_chunklist 验签", "parse_chunklist(cl)" in apple_src.split("def verify_local_image(")[1].split("def copy_local(")[0])
check("错误信息给出可操作引导（重新下载/清空文件夹）",
      "Re-download" in apple_src and "clear this folder" in apple_src)
check("copy_local 复用缓存 chunklist_bytes", 'info.get("chunklist_bytes")' in apple_src.split("def copy_local(")[1])


# ---- 行为级守卫：构造一个假的 chunklist 与 dmg ----
# parse_chunklist 会做 Apple RSA 验签，合成数据过不了真实签名。
# 这里 monkeypatch parse_chunklist 只做结构解析，专注验证「逐块哈希比对」逻辑本身。
sys.path.insert(0, "..")
from STAY_usbboot.stayboot import apple  # noqa: E402

CHUNK_SIZE = 8
N = 5
good_blocks = [bytes([i]) * CHUNK_SIZE for i in range(N)]
good_dmg = b"".join(good_blocks)
good_chunks = [(CHUNK_SIZE, hashlib.sha256(b).digest()) for b in good_blocks]

# 用假的 parse_chunklist 替换，避免 Apple 签名依赖；被 verify_local_image / copy_local 共同引用
apple.parse_chunklist = lambda data: list(fake_chunks)

with tempfile.TemporaryDirectory() as td:
    dmg = os.path.join(td, "BaseSystem.dmg")
    cl = os.path.join(td, "BaseSystem.chunklist")

    # 完整镜像：预检应通过
    open(dmg, "wb").write(good_dmg)
    open(cl, "wb").write(b"fake")
    fake_chunks = good_chunks
    info = {"image_path": dmg, "chunklist_path": cl, "product": "BaseSystem.dmg"}
    r = apple.verify_local_image(info)
    check("完整镜像预检通过", r["chunks"] == N and r["bytes"] == N * CHUNK_SIZE)
    check("预检缓存 chunklist 供复用", info.get("chunklist_bytes") == b"fake")

    # 损坏第 3 块：预检必须拒绝，且信息含引导
    bad = bytearray(good_dmg)
    bad[2 * CHUNK_SIZE] ^= 0xFF
    open(dmg, "wb").write(bytes(bad))
    info2 = {"image_path": dmg, "chunklist_path": cl}
    try:
        apple.verify_local_image(info2)
        check("损坏块被预检拒绝", False)
    except Exception as e:
        msg = str(e)
        check("损坏块被预检拒绝", "chunk 3/5" in msg)
        check("错误信息含可操作引导", "Re-download" in msg and "clear this folder" in msg)

    # 尺寸不符：预检拒绝
    open(dmg, "wb").write(good_dmg + b"extra")
    info3 = {"image_path": dmg, "chunklist_path": cl}
    try:
        apple.verify_local_image(info3)
        check("尺寸不符被预检拒绝", False)
    except Exception as e:
        check("尺寸不符被预检拒绝", "signed chunklist says" in str(e))

print("\n结果：%d 通过 / %d 失败" % (passed, failed))
sys.exit(0 if failed == 0 else 1)
