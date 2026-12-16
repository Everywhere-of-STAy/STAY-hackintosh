# -*- coding: utf-8 -*-
"""CPUFriend 精确频比数据（STAY_efi.cpufriend_data）

问题背景
--------
SSDT-PLUG 只写入 plugin-type = 1，让 X86PlatformPlugin 接管电源管理；
真正决定「睿频能冲到多少、每一档用什么倍频」的是 Apple 私有的
FrequencyVectors 二进制表 —— 它藏在 macOS 的
X86PlatformPlugin.kext/Contents/Resources/Mac-xxxx.plist 里。

CPUFriend.kext 只是一个 Lilu 插件框架，单独放进 EFI 不会有任何效果。
它需要一个 CPUFriendDataProvider.kext，把上述 plist 原文以 base64 塞进
IOKitPersonalities → CPUFriendDataProvider → cf-frequency-data，
才会真正替换掉 XCPM 的频比数据。

本模块把这一步从 macOS 搬到 Windows：
  1. cpufriend_profiles.json 内置从真实 EFI 提取的 FrequencyVectors；
  2. 按 CPU 代际 / 平台（移动 or 桌面）挑选最贴近的模板；
  3. 生成纯数据 CPUFriendDataProvider.kext（无 MacOS 二进制）；
  4. 注册进 config.plist 的 Kernel.Add，放在 CPUFriend.kext 之后。

注意：Skylake 借用 Kaby Lake 数据、Alder Lake 借用 Raptor Lake 数据，
是黑苹果社区的通行做法（相邻代际微架构相同），也和本工具实机验证过的
HD530 → HD620 仿冒思路一致。

公开数据源（仅提取 Apple 电源管理数据，不含任何第三方可执行代码）：
  - Hikaruleon/Acer-A515-51G-Hackintosh      (Kaby Lake  i5-7200U)
  - Giovix92/efi_x550vxk                      (Kaby Lake  i7-7700HQ)
  - Drowningfish223/Xps-7590-BigSur           (Coffee Lake i7-8750H)
  - Speeedo83/Dell-Inspiron-5491-2in1         (Comet Lake i7-10510U)
  - zJiaJun/Hackintosh-B760M-13600KF-6650xt   (Raptor Lake i5-13600KF)
"""

import base64
import json
import os
import plistlib
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROFILES_PATH = os.path.join(_HERE, "cpufriend_profiles.json")

BUNDLE_ID = "org.acidanthera.driver.CPUFriendDataProvider"
BUNDLE_PATH = "CPUFriendDataProvider.kext"
COMMENT = "Custom CPU Frequency Data"

_cache = None


# ── 数据加载 ────────────────────────────────────────────────────────────────
def load_profiles():
    """读取内置频比模板库（进程内缓存）。"""
    global _cache
    if _cache is None:
        with open(_PROFILES_PATH, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        _cache = payload.get("profiles") or []
    return _cache


def profile_data(profile):
    """把模板里的 base64 还原成原始 Mac-*.plist 字节。"""
    return base64.b64decode(profile["cf_data_b64"])


# ── 平台识别 ────────────────────────────────────────────────────────────────
_CODENAMES = {
    "haswell": 4, "broadwell": 5,
    "skylake": 6, "kabylake": 7, "kaby lake": 7,
    "coffeelake": 8, "coffee lake": 8,
    "whiskeylake": 9, "whiskey lake": 9,
    "amberlake": 9, "amber lake": 9,
    "cometlake": 10, "comet lake": 10,
    "icelake": 11, "ice lake": 11,
    "rocketlake": 11, "rocket lake": 11,
    "alderlake": 12, "alder lake": 12,
    "raptorlake": 13, "raptor lake": 13,
    "meteorlake": 14, "meteor lake": 14,
    "arrowlake": 15, "arrow lake": 15,
    "pantherlake": 16, "panther lake": 16,
}


def _norm(text):
    return re.sub(r"[\s_\-()]+", " ", str(text or "")).strip().lower()


def detect_generation(report):
    """从硬件报告推断 Intel 代际号；无法判断返回 None。

    优先用采集器直接给出的 Codename（最可靠），再回退解析 CPU 型号。
    """
    cpu = (report or {}).get("CPU") or {}
    codename = _norm(cpu.get("Codename") or cpu.get("Code Name"))
    if codename:
        # 先整串匹配，再逐个代号子串匹配（兼容 "Comet Lake refresh" 之类）
        if codename in _CODENAMES:
            return _CODENAMES[codename]
        for key, gen in _CODENAMES.items():
            if key in codename:
                return gen

    name = str(cpu.get("Processor Name") or cpu.get("Name") or "")
    # Core Ultra 100/200 系列：Meteor Lake / Arrow Lake
    m = re.search(r"Core\s*Ultra\s*\d+\s*(\d{3})", name, re.I)
    if m:
        return 14 if int(m.group(1)) < 200 else 15
    # 传统 i3/i5/i7/i9 - XXXX
    m = re.search(r"\bi[3579]\s*-\s*(\d{4,5})", name, re.I)
    if m:
        num = int(m.group(1))
        if num >= 10000:
            return int(str(num)[:2])
        return int(str(num)[0])
    return None


def detect_mobile(report):
    """判断是笔记本平台。收集不到则返回 None（中性）。"""
    cpu = (report or {}).get("CPU") or {}
    name = str(cpu.get("Processor Name") or "")
    # 型号后缀是最可靠的判据：U/H/HQ/HK/Y = 移动，K/KF/KS/无后缀 = 桌面
    m = re.search(r"\bi[3579]\s*-\s*\d{4,5}\s*([A-Z]{0,3})\b", name, re.I)
    if m:
        suffix = m.group(1).upper()
        if suffix in ("U", "H", "HK", "HQ", "Y", "G7", "G1"):
            return True
        return False
    # 非 i 系列（Core Ultra / Xeon）退回关键词判断
    if re.search(r"\b(?:U|H|HK|HQ|Y)\b", name):
        return True
    # 报告里可能有明确的机型/主板字段
    mobo = (report or {}).get("Motherboard") or {}
    for key in ("Product Name", "Model", "Chassis"):
        val = str(mobo.get(key) or "")
        if re.search(r"notebook|laptop|book|latitude|thinkpad|inspiron|xps", val, re.I):
            return True
    return None


def is_intel(report):
    """只给 Intel 平台注入 Intel 频比数据，AMD 走 AMDRyzenCPUPowerManagement。"""
    cpu = (report or {}).get("CPU") or {}
    m = str(cpu.get("Manufacturer") or "").lower()
    name = str(cpu.get("Processor Name") or "").lower()
    return "intel" in m or "intel" in name or bool(re.search(r"\bi[3579]\s*-", name))


def detect_clock_mhz(report):
    """尽量取一个可参考的时钟（MHz）。取不到返回 None。

    基础频率也够用：这里只作为细粒度打分，代际与平台才是主判据。
    """
    cpu = (report or {}).get("CPU") or {}
    for key in ("MaxSpeed", "Maximum Clock Speed", "Max Clock Speed",
                "CurrentClockSpeed", "Clock Speed"):
        val = cpu.get(key)
        if val:
            m = re.search(r"(\d+(?:\.\d+)?)\s*(GHz|MHz)", str(val), re.I)
            if m:
                n = float(m.group(1))
                return int(n * 1000) if m.group(2).lower() == "ghz" else int(n)
    name = str(cpu.get("Processor Name") or "")
    m = re.search(r"@\s*(\d+(?:\.\d+)?)\s*GHz", name, re.I)
    if m:
        return int(float(m.group(1)) * 1000)
    return None


# ── 模板选择 ────────────────────────────────────────────────────────────────
def select_profile(report, smbios=None, log=None):
    """按代际 / 平台 / 时钟给模板打分，返回最贴近的一份，或 None。"""
    profiles = load_profiles()
    if not profiles:
        return None

    gen = detect_generation(report)
    mobile = detect_mobile(report)
    clock = detect_clock_mhz(report)

    def score(p):
        s = 0.0
        gdiff = abs((gen or 0) - int(p.get("gen") or 0))
        if gen is None:
            s += 0            # 代际未知，不偏袒任何模板
        elif gdiff == 0:
            s += 1000
        elif gdiff == 1:
            s += 520          # 相邻代际：Skylake→Kaby / Alder→Raptor
        elif gdiff == 2:
            s += 240
        elif gdiff <= 4:
            s += 60
        else:
            s -= 200

        if mobile is None:
            s += 40
        elif bool(mobile) == bool(p.get("mobile")):
            s += 160

        if clock and p.get("max_freq_mhz"):
            diff = abs(clock - int(p["max_freq_mhz"]))
            s += max(0.0, 120.0 - diff / 25.0)

        # SMBIOS 里带 iMac/MacPro 且报告是移动平台时轻微降权移动模板
        if smbios and mobile is False and "MacBook" in str(smbios):
            if p.get("mobile"):
                s -= 60
        return s

    ranked = sorted(profiles, key=score, reverse=True)
    best = ranked[0]
    if log and gen is not None and int(best.get("gen") or 0) != gen:
        log("  [睿频] 代际 {} 无原版模板，借用相邻代际 {} 的频比数据".format(
            gen, best.get("generation")))
    return best


# ── kext 生成 ───────────────────────────────────────────────────────────────
def build_provider_info(profile):
    """构造 DataProvider 的 Info.plist 字典（与官方 ResourceConverter 等价）。"""
    return {
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "CPUFriendDataProvider",
        "CFBundlePackageType": "KEXT",
        "CFBundleShortVersionString": "1.0.1",
        "CFBundleVersion": "1.0.1",
        "IOKitPersonalities": {
            "CPUFriendDataProvider": {
                "CFBundleIdentifier": "com.apple.driver.AppleACPIPlatform",
                "IOClass": "AppleACPICPU",
                "IONameMatch": "processor",
                "IOProbeScore": 1100,
                "IOProviderClass": "IOACPIPlatformDevice",
                "cf-frequency-data": profile_data(profile),
            }
        },
        "NSHumanReadableCopyright": "Copyright (c) 2017-2022 PMheart. All rights reserved.",
        "OSBundleRequired": "Root",
    }


def write_provider_kext(efi_root, profile):
    """在 EFI/OC/Kexts 下写出 CPUFriendDataProvider.kext，返回其路径。"""
    kext_dir = os.path.join(efi_root, "OC", "Kexts", BUNDLE_PATH)
    contents = os.path.join(kext_dir, "Contents")
    os.makedirs(contents, exist_ok=True)
    info_path = os.path.join(contents, "Info.plist")
    with open(info_path, "wb") as fh:
        plistlib.dump(build_provider_info(profile), fh, fmt=plistlib.FMT_XML)
    return kext_dir


def register_in_config(config_path):
    """把 DataProvider 追加到 Kernel.Add；已存在或无效则返回 (False, 原因)。"""
    if not os.path.isfile(config_path):
        return False, "config.plist 不存在"
    with open(config_path, "rb") as fh:
        cfg = plistlib.load(fh)
    kernel = cfg.setdefault("Kernel", {})
    add = kernel.setdefault("Add", [])
    for item in add:
        if str(item.get("BundlePath") or "") == BUNDLE_PATH:
            return False, "已注册，跳过"

    # CPUFriend 必须在 DataProvider 之前加载（Lilu 插件先于数据源）
    insert_at = len(add)
    for idx, item in enumerate(add):
        if str(item.get("BundlePath") or "") == "CPUFriend.kext":
            insert_at = idx + 1
            break

    add.insert(insert_at, {
        "BundlePath": BUNDLE_PATH,
        "Comment": COMMENT,
        "Enabled": True,
        "ExecutablePath": "",       # 纯数据 kext，没有 MacOS 二进制
        "MaxKernel": "",
        "MinKernel": "",
        "PlistPath": "Contents/Info.plist",
    })
    with open(config_path, "wb") as fh:
        plistlib.dump(cfg, fh, fmt=plistlib.FMT_XML)
    return True, "已注册到 Kernel.Add[{}]".format(insert_at)


def cpufriend_enabled(efi_root, config_path):
    """确认 CPUFriend 既已落盘又在 config 中启用，避免注入孤儿 DataProvider。"""
    kext = os.path.isdir(os.path.join(efi_root, "OC", "Kexts", "CPUFriend.kext"))
    if not kext or not os.path.isfile(config_path):
        return False
    try:
        with open(config_path, "rb") as fh:
            cfg = plistlib.load(fh)
        for item in (cfg.get("Kernel") or {}).get("Add") or []:
            if str(item.get("BundlePath") or "") == "CPUFriend.kext" and item.get("Enabled"):
                return True
    except Exception:
        return False
    return False


# ── 总入口 ──────────────────────────────────────────────────────────────────
def inject(efi_root, report, macos=None, log=None):
    """在 STAY 引擎生成的 EFI 上注入精确频比数据。

    返回 {"applied": bool, "profile": str, "reason": str}。
    任何异常都被调用方兜住，不影响 STAY 引擎原始 EFI。
    """
    log = log or (lambda *_: None)
    efi_root = os.path.abspath(efi_root or "")
    config_path = os.path.join(efi_root, "OC", "config.plist")

    if not is_intel(report):
        log("  [睿频] 非 Intel 平台，跳过 CPUFriend 精确频比数据")
        return {"applied": False, "profile": "", "reason": "非 Intel 平台"}

    if not cpufriend_enabled(efi_root, config_path):
        log("  [睿频] CPUFriend 未启用，跳过精确频比数据注入")
        return {"applied": False, "profile": "", "reason": "CPUFriend 未启用"}

    profile = select_profile(report, log=log)
    if not profile:
        log("  [睿频] 内置模板库为空，跳过")
        return {"applied": False, "profile": "", "reason": "模板库为空"}

    kext_dir = write_provider_kext(efi_root, profile)
    added, reason = register_in_config(config_path)

    freqs = profile.get("frequencies") or {}
    freq_desc = "/".join(sorted(freqs.keys(), key=int)) if freqs else "single-vector"
    log("  [睿频] 精确频比：{}（{}，{} 组向量，频比 {})".format(
        profile.get("cpu") or profile.get("id"),
        profile.get("generation"),
        profile.get("vector_count"),
        freq_desc))
    log("  [睿频] DataProvider 已写入 {}（{}）".format(os.path.basename(kext_dir), reason))
    return {
        "applied": True,
        "profile": profile.get("id") or "",
        "generation": profile.get("generation") or "",
        "reason": reason,
        "kext": kext_dir,
    }
