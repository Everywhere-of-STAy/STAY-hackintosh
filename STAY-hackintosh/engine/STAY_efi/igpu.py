# -*- coding: utf-8 -*-
"""按 CPU 型号的 Intel 核显 framebuffer 表（数据源：QuickEFI iigpufb.json）。

表里每一项是一整套 DeviceProperties（ig-platform-id / device-id / framebuffer-*
/ enable-* / model 等），比按代际给一套固定值准确得多：同一代里桌面与
移动（i5-6400 vs i5-6300U）、UHD630 与 Iris Plus 的 platform-id 都不一样。

值格式：JSON 里以 0x 开头的字符串按字节序列转成 plist Data
（0x00001219 -> bytes 00 00 12 19），普通字符串保持 String。
"""

import json
import os
import re

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "igpu_tables.json")
_INDEX = None
_SKIP_KEYS = {"igpu", "_note", "note"}


def _load():
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    index = {}
    try:
        with open(_PATH, "r", encoding="utf-8-sig") as handle:
            raw = json.load(handle)
    except Exception:
        raw = {}
    for family, entries in raw.items():
        if not isinstance(entries, dict):
            continue
        for key, value in entries.items():
            if not isinstance(value, dict):
                continue
            model = key.split("(")[0].strip().lower()
            if not model:
                continue
            # 同一型号在表里只应出现一次；重复时保留字段更全的一条。
            old = index.get(model)
            if old is None or len(value) > len(old.get("raw", {})):
                index[model] = {"family": family, "key": key, "raw": value}
    _INDEX = index
    return _INDEX


def _to_value(value):
    if isinstance(value, str) and value.lower().startswith("0x"):
        raw = value[2:]
        if len(raw) % 2:
            raw = raw.zfill(len(raw) + 1)
        try:
            return bytes.fromhex(raw)
        except ValueError:
            return value
    return value


def normalize_cpu_name(name):
    """'Intel(R) Core(TM) i5-6400 CPU @ 2.70GHz' -> 'i5-6400'（小写）。"""
    text = str(name or "").lower()
    match = re.search(r"\b(i[3579]-\d{4,5}[a-z0-9]{0,2})\b", text)
    if match:
        return match.group(1)
    match = re.search(r"\b(g\d{4}[a-z0-9]{0,2}|n\d{4}|j\d{4})\b", text)
    return match.group(1) if match else ""


def lookup(cpu_name):
    """按 CPU 型号查整组 framebuffer 属性；未收录返回 None。"""
    model = normalize_cpu_name(cpu_name)
    if not model:
        return None
    entry = _load().get(model)
    if not entry:
        return None
    props = {}
    for key, value in entry["raw"].items():
        if key in _SKIP_KEYS:
            continue
        props[key] = _to_value(value)
    return {"family": entry["family"], "key": entry["key"], "props": props}


def models():
    return sorted(_load().keys())
