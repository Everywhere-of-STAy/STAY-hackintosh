#!/usr/bin/env python3
"""Headless driver for STAY EFI 引擎.

这个文件里没有任何 EFI 生成逻辑。它把 upstream/STAY EFI 引擎（原封不动，
未做任何修改）当作库导入，然后照抄它自己 main() 的调用顺序跑一遍：

    Select Hardware Report
      -> CompatibilityChecker.check_compatibility
      -> select_macos_version
      -> HardwareCustomizer.hardware_customization
      -> SMBIOS.select_smbios_model
      -> ACPIGuru.select_acpi_patches
      -> KextMaestro.select_required_kexts
      -> SMBIOS.smbios_specific_options
      -> gatheringFiles.gather_bootloader_kexts
      -> build_opencore_efi          <-- EFI 全部由 STAY EFI 引擎自己生成

唯一做的事，是把它本来要问用户的那几个 input() 自动回答掉
（运行时替换 utils.Utils.request_input），并把结论导出成 JSON 给界面用。

用法：
    python stay_engine.py analyze --report Report.json --acpi ACPI/ [--macos 22.99.99] [--options opt.json] --json out.json
    python stay_engine.py build   --report Report.json --acpi ACPI/ --out out/ [--macos 22.99.99] [--options opt.json] --json out.json

--options 是界面透传的用户选择，对应 STAY EFI 引擎主菜单的
「3. Customize ACPI Patch」「4. Customize Kexts」「5. Customize SMBIOS Model」
以及 hardware_customization 里弹出的设备组合选择：

    {
      "smbios": "iMacPro1,1",
      "kexts": {"Lilu": true, "WhateverGreen": false},
      "acpi_patches": {"SSDT-EC": true},
      "device_choices": {"GPU": "2", "WiFi": "1", "Bluetooth": "1"}
    }

只列出需要改动的项；没列出的保持 STAY 引擎自己的判定。上游源码一行不改：
kext 的勾选仍然通过 STAY 引擎自己的 check_kext / uncheck_kext 完成，
所以依赖关系和互斥组还是它的规则。
"""

import argparse
import collections
import importlib.util
import json
import os
import re
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
if ENGINE_ROOT not in sys.path:
    sys.path.insert(0, ENGINE_ROOT)
CORE_DIR = os.path.join(ENGINE_ROOT, "STAY_upstream", "STAY_core")
CORE_MAIN = os.path.join(CORE_DIR, "STAY_core.py")

# NullMoth NVIDIA 支持已整合进引擎的 Scripts/extra_drivers/nvidia.py：Turing 及更新的 RTX 卡在
# STAY 引擎眼里是「不支持」，装了 NullMoth 驱动后能跑 macOS 15 Sequoia / 26 Tahoe。
# 这里只读取上游的 GSP 固件表，不依赖任何旧封装层。
BOOT_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"

# 匹配所有 CSI 控制序列：颜色（...m）、窗口尺寸（8;行;列t）、光标/清屏等。
# 上游 Utils.adjust_window_size() 会打印 "\033[8;30;100t" 设置终端大小；
# 在 exe 的子进程里没有真实终端，这串控制字符被界面吞掉 ESC 后只剩 "[8;30;100t"
# 漏到状态栏（别人机器上表现为「卡在 8;30;100t」）。这里统一过滤掉。
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def plain(text):
    return _ANSI.sub("", text or "")


def log(message=""):
    sys.stdout.write("{}\n".format(message))
    sys.stdout.flush()


MODERN_NVIDIA_CODENAMES = ("Turing", "Ampere", "Ada Lovelace", "Blackwell")


def _without_modern_nvidia_codename(hardware_report):
    """报告副本，但引擎在里面认不出现代 NVIDIA 卡（其余字段全部保留）。"""
    gpus = hardware_report.get("GPU") or {}
    if not any(g.get("Codename") in MODERN_NVIDIA_CODENAMES for g in gpus.values()):
        return hardware_report
    return dict(hardware_report,
                GPU={name: dict(g, Codename="") if g.get("Codename") in MODERN_NVIDIA_CODENAMES else g
                     for name, g in gpus.items()})


def modern_nvidia_stays_ours():
    """让 Turing 及更新 NVIDIA 卡的 boot-args / SIP 由 NullMoth 驱动层决定。

    引擎自己会屏蔽 IONDRVSupport；屏蔽之后、NullMoth 驱动装上之前，Mac 上没有显示驱动，
    安装器会黑屏。这里把那三项交回 nullmoth.apply，引擎其余改动保留。"""
    from Scripts import config_prodigy  # noqa: PLC0415 - 引擎加载后才可导入

    prodigy = config_prodigy.ConfigProdigy
    if getattr(prodigy, "_stay_modern_nvidia", False):
        return
    block, csr, args = prodigy.block_kext_bundle, prodigy.csr_active_config, prodigy.boot_args

    def block_kext_bundle(self, modern_nvidia_gpus, macos_version, kexts):
        return block(self, False, macos_version, kexts)

    def csr_active_config(self, modern_nvidia_gpus, macos_version):
        return csr(self, False, macos_version)

    def boot_args(self, hardware_report, macos_version, needs_oclp, kexts, config):
        return args(self, _without_modern_nvidia_codename(hardware_report),
                    macos_version, needs_oclp, kexts, config)

    prodigy.block_kext_bundle = block_kext_bundle
    prodigy.csr_active_config = csr_active_config
    prodigy.boot_args = boot_args
    prodigy._stay_modern_nvidia = True


def load_opencore_simplify():
    """把 STAY_core.py 当模块加载（它的 __main__ 段不会执行）。"""
    if not os.path.isdir(CORE_DIR):
        raise RuntimeError("找不到 STAY_core：{}".format(CORE_DIR))
    if CORE_DIR not in sys.path:
        sys.path.insert(0, CORE_DIR)
    # 下载加速外挂：引擎仍只提交原始 URL，工具侧在这里接管镜像选择与回退。
    try:
        from STAY_usbboot.stayboot import transport as stay_transport  # noqa: PLC0415
        stay_transport.install()
    except Exception:  # noqa: BLE001 - 加速层缺失不影响引擎本身
        pass
    spec = importlib.util.spec_from_file_location("stay_core_main", CORE_MAIN)
    module = importlib.util.module_from_spec(spec)
    sys.modules["stay_core_main"] = module
    spec.loader.exec_module(module)
    # 必须在任何 config 生成之前挂上，否则引擎会先写好错误的 GPU 策略。
    modern_nvidia_stays_ours()
    return module


class OutputTap:
    """把 STAY 引擎的 print 同时写回 stdout 和一份缓冲区。

    只在缓冲里留最近一段输出：引擎被问到某个选择时，紧挨着它上面就是
    STAY 引擎自己打印的候选项（带真实设备名 / kext 名 / 说明）。把它们原样解析出来
    交给界面，界面的标签就和原版菜单完全一致，不需要我们重写一套描述。
    """

    def __init__(self, stream):
        self.stream = stream
        self.buffer = []
        self.recent = collections.deque(maxlen=80)  # 滚动留存最近输出，供 SystemExit 提取原因

    def write(self, text):
        # 写回真实 stdout 前先剥掉终端控制序列，否则 "[8;30;100t" 这类乱码会
        # 经 C# 的进程输出重定向漏到界面状态栏，看起来就像卡在这一行。
        clean = plain(text)
        if clean:
            self.stream.write(clean)
            try:
                self.stream.flush()
            except Exception:
                pass
        if text:
            self.buffer.append(clean)
        if clean.strip():
            self.recent.append(clean.strip())

    def flush(self):
        try:
            self.stream.flush()
        except Exception:
            pass

    def isatty(self):
        return False

    def drain(self):
        text = "".join(self.buffer)
        self.buffer = []
        return text


# 界面是主导，引擎服从界面的选择：以下几组都算用户的自定义项，
# 由界面列出候选、用户决定，引擎按所选值生成 EFI：
#   - 固件类型（UEFI / Legacy）
#   - 显卡设备组合（如 RX550 独显 + HD530 核显）
#   - 无线网卡 / 蓝牙设备，以及 Intel Wi-Fi、AMD 显卡驱动
# Codec Layout 与音频方案由判定内核自动决定；音频在 macOS 26 固定走 HDA，
# 不出现 OCLP 声卡选项。
# 这里登记需要「引擎采用界面值」的提问；其余提问仍走引擎默认值静默推进。
CHOICE_KEYS = (
    ("Firmware", "UEFI / Legacy 固件", ("build efi for uefi",)),
    ("GPU", "显卡设备组合", ("select a gpu",)),
    ("WiFi", "无线网卡设备", ("select a wifi",)),
    ("Bluetooth", "蓝牙设备", ("select a bluetooth",)),
    ("IntelWiFi", "Intel Wi-Fi 驱动", ("select intel wi-fi kext",)),
    ("AMDGPUKext", "AMD 显卡驱动", ("select kext for your amd",)),
)


def _version_tuple(value):
    """把 STAY 引擎的 Darwin 版本串变成可比较三元组；缺 minor/patch 当 99。"""
    parts = str(value or "").strip().split(".")
    if not parts or not parts[0].isdigit():
        return None
    def part(index):
        return int(parts[index]) if len(parts) > index and parts[index].isdigit() else 99
    return (part(0), part(1), part(2))


def _major(value):
    version = _version_tuple(value)
    return version[0] if version else None


def _parse_choices(printed, key):
    """从 STAY 引擎刚打印的文字里抽出候选项，保留它自己的说明文字。"""
    lines = [ln.rstrip() for ln in printed.splitlines()]
    options = []

    # Codec Layout 的格式是 "ID   Comment"（ID 是数字，可能很大），不是 "1. xxx"
    if key == "CodecLayout":
        if "List of Codec Layouts" not in printed:
            return []
        started = False
        for line in lines:
            if line.strip().startswith("ID") and "Comment" in line:
                started = True
                continue
            if not started:
                continue
            if line.strip().startswith("-"):
                continue
            if not line.strip() or line.strip().startswith("Note:"):
                break
            match = re.match(r"^\s*(\d{1,6})\s{1,}(.+)$", line)
            if match:
                options.append({"value": match.group(1).strip(),
                                "label": match.group(2).strip(),
                                "detail": ""})
        return options[:80]

    # 其余都是 "1. xxx" / "2. xxx"，后面可能跟 "   • ..." 或 Compatibility 行
    current = None
    for line in lines:
        match = re.match(r"^\s*(\d{1,3})[\.\)]\s+(.+)$", line)
        if match:
            current = {"value": match.group(1).strip(),
                       "label": match.group(2).strip(),
                       "detail": ""}
            options.append(current)
            continue
        if current and re.match(r"^\s{2,}(\u2022|-|Device ID:|Compatibility:|OCLP Compatibility:)", line):
            extra = line.strip()
            if extra not in current["detail"]:
                current["detail"] = (current["detail"] + "  " + extra).strip()
    return options


class ChoiceCollector:
    """只做一件事：记录 STAY 引擎打印出来的候选项，供界面渲染「设备与驱动」页。

    这里**不回答任何问题**。引擎在 NON_INTERACTIVE 模式下自己用固定默认值推进
    （见 Scripts/utils.py），本类只是包在 request_input 外面顺手采集菜单选项。
    """

    def __init__(self, device_choices=None, tap=None):
        self.device_choices = device_choices or {}
        self.tap = tap
        self.answers = []
        self.choices = []

    def _record_choice(self, key, title, prompt, printed):
        options = _parse_choices(printed or "", key)
        if key == "Firmware" and not options:
            options = [
                {"value": "yes", "label": "UEFI（推荐）", "detail": ""},
                {"value": "no", "label": "Legacy", "detail": ""}
            ]
        self.choices.append({
            "key": key, "title": title, "prompt": prompt,
            "answer": str(self.device_choices.get(key, "") or ""), "options": options
        })

    def __call__(self, prompt="Press Enter to continue...", answer=""):
        text = plain(prompt).strip()
        low = text.lower()
        collected = self.tap.drain() if self.tap else ""

        self.answers.append({"prompt": text, "answer": str(answer)})
        for key, title, markers in CHOICE_KEYS:
            if any(marker in low for marker in markers):
                self._record_choice(key, title, text, collected)
                break
        return answer


def choice_options(prompter, macos=""):
    """给界面的结构化选择清单：只列引擎实际提问过的项目。

    音频方案由引擎在 macOS 26 下静默固定为 HDA，不提问、不出现在界面。
    """
    return [c for c in prompter.choices if c["options"]]


def _refresh_opencore_cache(cache, log):
    """生成前强制校验 OpenCorePkg 缓存是否为 acidanthera 官方稳定版。

    history.json 记录第三方 fork / 旧构建时，上游会误判"已是最新"并直接复用，
    导致 EFI 里混进非官方文件。这里按官方 latest release 的 url/id/sha 比对，
    任一不符就清掉缓存记录，逼迫上游重新下载官方 RELEASE 包。
    """
    import json as _json
    import shutil as _shutil

    try:
        from Scripts import gathering_files as _gf  # noqa: PLC0415 - 引擎加载后才可导入
        want = _gf.official_opencore_info()
        version = str(want.get("version") or "官方稳定版")
        official = {key: str(want.get(key) or "")
                    for key in ("id", "url", "sha256")}

        history_path = os.path.join(cache, "history.json")
        history = []
        try:
            with open(history_path, encoding="utf-8") as fh:
                history = _json.load(fh) or []
        except Exception:
            pass
        recorded = next((x for x in history if x.get("product_name") == "OpenCorePkg"), None)

        asset_dir = os.path.join(cache, "OpenCorePkg")
        need_refresh = recorded is None or not os.path.isdir(asset_dir)
        if recorded is not None:
            for key, expected in official.items():
                if str(recorded.get(key) or "") != expected:
                    need_refresh = True
                    break

        if need_refresh:
            log("  [OpenCore] 缓存不是官方稳定版，清除后改用内置官方包（官方 {}）。".format(version))
            if os.path.isdir(asset_dir):
                try:
                    _shutil.rmtree(asset_dir)
                except Exception as exc:
                    log("  [OpenCore] 清除旧缓存失败：{}（将尝试覆盖）".format(exc))
            history = [x for x in history if x.get("product_name") != "OpenCorePkg"]
            try:
                with open(history_path, "w", encoding="utf-8") as fh:
                    _json.dump(history, fh, ensure_ascii=False, indent=2)
            except Exception as exc:
                log("  [OpenCore] 更新下载历史失败：{}".format(exc))
        else:
            log("  [OpenCore] 缓存已是官方稳定版 {}，直接复用。".format(version))
    except Exception as exc:
        log("  [OpenCore] 无法校验官方版本（{}）；按上游缓存策略继续。".format(exc))


def export_config_model(result, state, options, log):
    """生成 EFI 后写一份 configModel.json，供「编辑 EFI」页日后重新导入加工。

    RapidEFI 的做法是把完整配置对象存成 configModel；这里面向 STAY 引擎生成的
    原生 config.plist，存成品配置快照 + 本次的用户选择，两个用途：
      1) 换机/重装时能看出这份 EFI 当初选了什么（版本、SMBIOS、驱动方案）
      2) 编辑 EFI 页读取它做对照，不重新解析也能显示配置意图
    写出失败不影响 EFI 本身。
    """
    try:
        import plistlib  # noqa: PLC0415
        efi_root = os.path.abspath(result["efi_dir"])
        config_path = os.path.join(efi_root, "OC", "config.plist")
        model_path = os.path.join(os.path.dirname(efi_root), "configModel.json")
        if not os.path.isfile(config_path):
            return None
        with open(config_path, "rb") as fh:
            cfg = plistlib.load(fh)

        def plain_value(value):
            if isinstance(value, bytes):
                return value.hex()
            if isinstance(value, dict):
                return {str(k): plain_value(v) for k, v in value.items()}
            if isinstance(value, list):
                return [plain_value(v) for v in value]
            return value

        model = {
            "format": "STAY-hackintosh/configModel/1",
            "generator": "STAY EFI 引擎",
            "version": str(result.get("opencore_version") or "1.0.8"),
            "macos": str(result.get("macos_version") or ""),
            "macos_name": str(result.get("macos_name") or ""),
            "smbios": str(result.get("smbios") or ""),
            "needs_oclp": bool(result.get("needs_oclp")),
            "wifi_driver": str(options.get("wifi_driver") or ""),
            "changes": [plain_value(x) for x in (result.get("changes") or state.get("changes") or [])],
            "config": plain_value(cfg),
        }
        with open(model_path, "w", encoding="utf-8") as fh:
            json.dump(model, fh, ensure_ascii=False, indent=2)
        log("configModel 已保存：{}".format(model_path))
        return model_path
    except Exception as exc:  # noqa: BLE001 - 附加文件失败不影响 EFI
        log("  [configModel] 保存失败（不影响 EFI）：{}".format(exc))
        return None


def default_cache():
    """优先本工具的缓存；旧目录只在已存在时复用，避免重新下载。"""
    local = os.environ.get("LOCALAPPDATA") or ""
    candidates = [
        os.environ.get("HACKINTOSHTOOL_CACHE") or "",
        os.path.join(local, "STAY-hackintosh", "OCK_Files"),
        os.path.join(local, "HackintoshTool", "OCK_Files"),
        os.path.join(local, "NullMoth", "1401", "OCK_Files"),
        os.path.join(HERE, "OCK_Files"),
    ]
    for path in candidates:
        if path and os.path.isdir(path) and os.listdir(path):
            return path
    return candidates[1] or os.path.join(HERE, "OCK_Files")


def major(darwin):
    try:
        return int(str(darwin).split(".")[0])
    except (TypeError, ValueError):
        return None


# [STAY 自研] 报告规范化：把 STAY 自研采集器的报告补齐为 STAY 引擎期望的形状。
# 自研采集器不导出 Monitor.Resolution / Connector Type，而 STAY 引擎的
# config_prodigy.boot_args()/igpu_properties() 直接对这些字段 .split()，
# 缺字段会让 build 在生成 config 时 AttributeError。这里在报告读入后补齐，
# 不改 STAY 引擎源码、不伪造硬件，只填安全默认值。
def _stay_normalize_report(report):
    if not isinstance(report, dict):
        return report
    monitors = report.get("Monitor")
    if isinstance(monitors, dict):
        for name, info in list(monitors.items()):
            if not isinstance(info, dict):
                monitors[name] = {}
                info = monitors[name]
            # 自研采集器没给分辨率：填 0x0，让 STAY 引擎的「>=1600x900/3840x2160」判断为 False，
            # 等价于「未接高分辨率显示器」，不改变真实硬件语义。
            if not info.get("Resolution"):
                info["Resolution"] = "0x0"
            if not info.get("Connector Type"):
                info["Connector Type"] = ""
            if "Connected GPU" not in info:
                info["Connected GPU"] = ""
    return report


def tahoe_boot_hardening(cfg, macos_version, detected, log, change):
    """Tahoe 26 卡 EB（OS.dmg.root_hash Err(0xE) / EXITBS:START）的安全加固。

    官方 Kernel Issues 与社区实测对 Tahoe 的两条已知修复：
      1) DmgLoading=Signed —— 必须配合 SecureBootModel=Disabled 才不会去校验恢复镜像 root_hash；
      2) AMD 平台在 Tahoe 上 WhateverGreen 的 AMD connector patching 会 panic，安装期应移除
         （Dortania macOS 26 Tahoe 页明确写：唯一办法是整份移除 WhateverGreen.kext）。
    Intel 平台的 WhateverGreen 负责核显输出，绝不能移除；SetupVirtualMap 由 STAY 引擎按芯片组决定，
    这里不覆盖，避免误伤 AM4/500 系等需要关闭它的板子。返回是否有改动。
    """
    if (major(macos_version) or 0) < 26:
        return False
    changed = False
    sec = cfg.setdefault("Misc", {}).setdefault("Security", {})
    # 1) 恢复镜像必须用 Apple 签名版本，root_hash 校验关掉后仍能正常加载。
    if sec.get("DmgLoading") != "Signed":
        old = sec.get("DmgLoading")
        sec["DmgLoading"] = "Signed"
        changed = True
        log("  [Tahoe 加固] DmgLoading: {} → Signed（避免 OS.dmg.root_hash Err(0xE)）".format(old))
        change("tahoe-dmg-loading", str(old or ""), "Signed",
               "Tahoe recovery image must be Apple-signed when Secure Boot is disabled")

    # 2) AMD 平台：Tahoe 安装期移除 WhateverGreen（官方建议，桌面进系统后如需可自行加回）。
    # detected 在 build 路径里是 gpu_drivers.detect() 的结果（键为 garnet/nullarc 等），
    # 真正的硬件 GPU 字典在 report["GPU"]；repair 路径则直接传 {"GPU": ...}。
    # 两种形状都要兼容，否则 Tahoe + AMD 这条修复在生成 EFI 时永远不会生效。
    detection = detected if isinstance(detected, dict) else {}
    gpus = detection.get("GPU") if isinstance(detection.get("GPU"), dict) else detection
    amd = any(
        isinstance(g, dict) and str(g.get("Manufacturer") or "").lower() == "amd"
        for g in (gpus or {}).values()
    )
    if amd:
        kernel = cfg.setdefault("Kernel", {}).setdefault("Add", [])
        kept = []
        wg_removed = False
        for entry in kernel:
            bundle = str((entry or {}).get("BundlePath") or "")
            if bundle.lower().startswith("whatevergreen.kext"):
                wg_removed = True
                log("  [Tahoe 加固] 移除 WhateverGreen.kext：Tahoe 上会导致 AMD connector patching panic")
                change("tahoe-remove-whatgreen", bundle, "removed",
                       "Dortania: remove WhateverGreen entirely on macOS 26 (AMD connector patching)")
                continue
            kept.append(entry)
        if wg_removed:
            cfg["Kernel"]["Add"] = kept
            changed = True
    return changed


def eb_hardening_config(cfg, macos_version, detected, log, change,
                        installer_menu=False, amd_override=False):
    """EB / EXITBS:START 通用加固。生成 EFI 与修复已有 EFI 共用这一套逻辑。

    之前加固只写在 build 的 6c 里，用户拿旧版工具生成的 EFI、或手工改过
    config.plist 后就没有任何补救手段。这里把规则收敛到一处，repair 命令
    直接复用，避免两处逻辑不一致造成"又有人卡 EB"。
    """
    changed = False

    # STAY 引擎对「台式机 Intel 核显 + DVI/HDMI」会自动加 -igfxvesa，强制 VESA 帧缓冲。
    boot = cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(BOOT_GUID, {})
    boot_args = str(boot.get("boot-args") or "").split()
    if "-igfxvesa" in boot_args:
        before = " ".join(boot_args)
        boot["boot-args"] = " ".join(a for a in boot_args if a != "-igfxvesa")
        changed = True
        log("  [显卡参数] 移除 -igfxvesa：会强制 VESA 模式并丢失核显加速")
        change("boot-args/-igfxvesa", before, str(boot["boot-args"]),
               "avoid forcing VESA framebuffer and losing Intel iGPU acceleration")

    # OpenCore 只认精确的 "Disabled"；小写 disabled / 空串都可能回落成 Default，
    # 那就会去找 usr/standalone/OS.dmg.root_hash 并停在 EXITBS:START。
    sec = cfg.setdefault("Misc", {}).setdefault("Security", {})
    if sec.get("SecureBootModel") != "Disabled":
        old = sec.get("SecureBootModel")
        sec["SecureBootModel"] = "Disabled"
        changed = True
        log("  [安全启动] SecureBootModel: {} → Disabled（避免恢复镜像 root_hash 校验失败）".format(old))
        change("SecureBootModel", str(old or ""), "Disabled",
               "disable Apple Secure Boot root_hash check on non-Apple hardware")

    # 关键：STAY 引擎只在 NVRAM>Delete 里清 csr-active-config，从不清 secure-boot-model。
    # 只要固件 NVRAM 里残留过 Default（比如以前用别的 EFI 启过），boot.efi 会读它，
    # 忽略 config 里的 Disabled —— 这正是"config 已改对、新 EFI 照样卡 EB"的根因。
    nvram_del = cfg.setdefault("NVRAM", {}).setdefault("Delete", {}).setdefault(BOOT_GUID, [])
    # 兼容被旧版 gpu.py 写坏成 dict 的配置，否则 append 会抛 AttributeError
    # 并让 6c 的整批加固都不落盘。
    if isinstance(nvram_del, dict):
        nvram_del = [key for key, value in nvram_del.items() if value]
        cfg["NVRAM"]["Delete"][BOOT_GUID] = nvram_del
    if "secure-boot-model" not in nvram_del:
        nvram_del.append("secure-boot-model")
        changed = True
        log("  [安全启动] NVRAM 清理 secure-boot-model：避免固件残留覆盖 config 的 Disabled")
        change("NVRAM/Delete/secure-boot-model", "", "added",
               "firmware NVRAM can override config SecureBootModel and re-enable root_hash check")

    # 官方文档对 [EB|LD:OFS] Err(0xE) 的明确修复：UEFI>APFS>JumpstartHotPlug。
    # STAY 引擎在 macOS 25+ 反而关掉 EnableJumpstart，从不开 HotPlug，两个键互不冲突。
    apfs = cfg.setdefault("UEFI", {}).setdefault("APFS", {})
    if apfs.get("JumpstartHotPlug") is not True:
        before = apfs.get("JumpstartHotPlug")
        apfs["JumpstartHotPlug"] = True
        changed = True
        log("  [恢复镜像] JumpstartHotPlug: {} → True（官方针对 Err(0xE) 的修复）".format(before))
        change("UEFI/APFS/JumpstartHotPlug", str(before), "True",
               "Dortania: enable APFS JumpstartHotPlug for EB|LD:OFS Err(0xE)")

    # 官方文档对 EXITBS:START 的 UEFI 侧修复，官方 sample 默认即为 True。
    output = cfg.setdefault("UEFI", {}).setdefault("Output", {})
    if output.get("ProvideConsoleGop") is not True:
        before = output.get("ProvideConsoleGop")
        output["ProvideConsoleGop"] = True
        changed = True
        log("  [启动输出] ProvideConsoleGop: {} → True（官方针对 EXITBS 的修复）".format(before))
        change("UEFI/Output/ProvideConsoleGop", str(before), "True",
               "Dortania: enable ConsoleGop to get past EXITBS:START")

    # 官方 sample 默认 Signed；配合 SBM Disabled 才不会去校验恢复镜像 root_hash。
    # 这条对所有 macOS 版本成立，不限 Tahoe。
    if sec.get("DmgLoading") != "Signed":
        before = sec.get("DmgLoading")
        sec["DmgLoading"] = "Signed"
        changed = True
        log("  [恢复镜像] DmgLoading: {} → Signed（避免 OS.dmg.root_hash Err(0xE)）".format(before))
        change("DmgLoading", str(before or ""), "Signed",
               "use Apple-signed recovery image when Secure Boot is disabled")

    # Tahoe 26+：AMD 平台移除 WhateverGreen。
    tahoe_detected = detected
    if amd_override and not tahoe_detected:
        tahoe_detected = {"GPU": {"repair": {"Manufacturer": "AMD"}}}
    if tahoe_boot_hardening(cfg, macos_version, tahoe_detected, log, change):
        changed = True

    # 修复已有 EFI 时顺带修好启动盘菜单，避免"看不到 Install macOS"。
    if installer_menu:
        menu = cfg.setdefault("Misc", {}).setdefault("Boot", {})
        if menu.get("HideAuxiliary") is not False:
            before = menu.get("HideAuxiliary")
            menu["HideAuxiliary"] = False
            changed = True
            change("HideAuxiliary", str(before), "False",
                   "show recovery installer entry in OpenCore picker")
        if menu.get("ShowPicker") is not True:
            before = menu.get("ShowPicker")
            menu["ShowPicker"] = True
            changed = True
            change("ShowPicker", str(before), "True",
                   "always show OpenCore picker on boot")
    return changed


def repair_efi(args):
    """修复现有 EFI 的 EB / EXITBS 相关配置；不动 kext、ACPI、序列号。"""
    import plistlib  # noqa: PLC0415
    import shutil  # noqa: PLC0415

    root = os.path.abspath(args.efi)
    candidates = [
        os.path.join(root, "EFI", "OC", "config.plist"),
        os.path.join(root, "OC", "config.plist"),
        os.path.join(root, "config.plist"),
    ]
    config_path = next((p for p in candidates if os.path.isfile(p)), None)
    if config_path is None:
        raise RuntimeError("在 {} 下找不到 EFI/OC/config.plist".format(root))

    with open(config_path, "rb") as fh:
        cfg = plistlib.load(fh)
    backup = config_path + ".pre-ebfix"
    if not os.path.exists(backup):
        shutil.copy2(config_path, backup)
    log("已备份 config.plist → {}".format(os.path.basename(backup)))

    changes = []
    changed = eb_hardening_config(
        cfg, args.macos or "", None, log,
        lambda rule, before, after, why: changes.append({
            "rule": rule, "before": before, "after": after, "why": why,
        }),
        installer_menu=True,
        amd_override=bool(getattr(args, "amd", False)),
    )
    if changed:
        with open(config_path, "wb") as fh:
            plistlib.dump(cfg, fh)

    sec = cfg.get("Misc", {}).get("Security", {})
    boot = cfg.get("NVRAM", {}).get("Add", {}).get(BOOT_GUID, {})
    return {
        "ok": True,
        "config": config_path,
        "backup": backup,
        "changed": bool(changed),
        "changes": changes,
        "final": {
            "SecureBootModel": sec.get("SecureBootModel"),
            "DmgLoading": sec.get("DmgLoading"),
            "boot-args": boot.get("boot-args", ""),
        },
        "hint": "如果仍是 macOS 26 + AMD 显卡卡 EB，请重新生成 EFI（生成时会自动移除 WhateverGreen）。",
    }


def version_menu(os_data, native, oclp):
    """照 select_macos_version 的列表逻辑，生成界面用的版本清单。"""
    if not native or not native[0] or not native[-1]:
        return []
    oclp_min = major(oclp[-1]) if oclp else 99
    oclp_max = major(oclp[0]) if oclp else 0
    low = min(major(native[0]), oclp_min)
    high = max(major(native[-1]), oclp_max)
    items = []
    for index in range(low, high + 1):
        name = os_data.get_macos_name_by_darwin(str(index))
        items.append({
            "darwin": str(index),
            "name": plain(name),
            "requires_oclp": bool(oclp) and oclp_min <= index <= oclp_max,
        })
    return items


DEVICE_GROUPS = ("GPU", "Sound", "Biometric", "Network", "Storage Controllers", "Bluetooth", "SD Controller")


def collect_devices(checker, report, customized, disabled):
    """把 check_compatibility 写进报告的 Compatibility 字段读出来（不改判定）。"""
    devices = []

    cpu = report.get("CPU") or {}
    if cpu:
        compat = list(cpu.get("Compatibility") or [])
        devices.append({
            "group": "CPU",
            "name": cpu.get("Processor Name") or "CPU",
            "device_type": "CPU",
            "device_id": "",
            "compat": [str(x) if x else "" for x in compat],
            "oclp": [],
            "text": plain(checker.show_macos_compatibility(compat)),
            "status": "enabled",
        })

    for group in DEVICE_GROUPS:
        kept = customized.get(group) or {}
        for name, props in (report.get(group) or {}).items():
            compat = list(props.get("Compatibility") or [])
            oclp = list(props.get("OCLP Compatibility") or [])
            devices.append({
                "group": group,
                "name": name,
                "device_type": props.get("Device Type") or "",
                "device_id": props.get("Device ID") or "",
                "compat": [str(x) if x else "" for x in compat],
                "oclp": [str(x) if x else "" for x in oclp],
                "text": plain(checker.show_macos_compatibility(compat)),
                "status": "enabled" if name in kept else "disabled",
            })

    # STAY 自研兼容性判定：STAY 引擎的原始 "Unsupported" 不考虑 OCLP/驱动/仿冒
    # 三条路径，且会混入 Windows 软件音频端点。这里做二次判定与过滤，
    # 给界面输出 supported / support_kind / spoof 字段（用户明确要求自研判定）。
    try:
        from STAY_efi import compatibility  # noqa: PLC0415
        devices = compatibility.enrich_devices(devices, report)
    except Exception as e:  # noqa: BLE001 - 判定失败退回 STAY 引擎原始列表
        print("  [兼容判定] 自研层失败，沿用 STAY 引擎原始结果：{}".format(e))
    return devices


def load_nvidia():
    """加载引擎内置的 NullMoth NVIDIA 支持模块。缺失时返回 None，其余功能照常。"""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from Scripts.extra_drivers import nvidia as nullmoth  # noqa: PLC0415 - 引擎内置，缺了就跳过
        return nullmoth
    except Exception as exc:  # noqa: BLE001 - 英伟达支持是附加能力，不能拖垮主流程
        log("[警告] 未加载 NullMoth 英伟达支持：{}".format(exc))
        return None


def nvidia_gpu_pass(checker, nullmoth, state):
    """先让 STAY 引擎跑它自己的 GPU 检查，
    再把 NVIDIA 支持列表里的卡标成 macOS 15/26 可用。

    STAY 引擎对 Turing 及更新的卡会判为不支持并把机器直接退出（"You cannot install macOS
    without a supported GPU"），所以这一步必须包在 check_gpu_compatibility 外面。"""
    original = checker.check_gpu_compatibility

    def wrapped():
        exited = None
        try:
            original()
        except SystemExit as exc:  # STAY 引擎的 utils.exit_program()
            exited = exc
        cards = nullmoth.mark(checker.hardware_report, legacy=False)
        state["cards"] = cards
        if not cards:
            # AMD 核显（如 Ryzen 7 6800H 的 Radeon 680M / 1002:1681）和部分 Intel
            # 核显不在 STAY 引擎支持表里，它会判 (None,None) 直接 exit_program()。
            # 保留接显示器的那张卡按 firmware framebuffer
            # 基本显示继续构建（macOS 能装能进桌面，只是无加速）——这里照搬同一兜底。
            if exited is not None:
                basic = nullmoth.basic_display(checker.hardware_report)
                if not basic:
                    raise exited
                state["basic_display"] = basic
                gpus = checker.hardware_report.get("GPU") or {}
                checker._restrict_native_compatibility(  # noqa: SLF001
                    checker._widest_compatibility(g.get("Compatibility") for g in gpus.values()))  # noqa: SLF001
            return
        # 卡被保留后要重算可安装区间，否则版本菜单还是退出前那份全局默认值
        gpus = checker.hardware_report.get("GPU") or {}
        checker._restrict_native_compatibility(  # noqa: SLF001 - 与上游调用方式一致
            checker._widest_compatibility(g.get("Compatibility") for g in gpus.values()))  # noqa: SLF001
        state["mux"] = nullmoth.mux_help(checker.hardware_report)
        state["tested"] = bool(nullmoth.tested(checker.hardware_report))

    checker.check_gpu_compatibility = wrapped


def ensure_amfipass(maestro, macos, log):
    """STAY 引擎只在 OCLP 的 Wi-Fi 上选 AMFIPass；NullMoth 驱动需要它（否则 WindowServer 加载不了驱动）。"""
    from Scripts.datasets import kext_data  # noqa: PLC0415 - 引擎加载后才可导入

    if maestro.check_kext(kext_data.kext_index_by_name.get("AMFIPass"), macos):
        return True
    log("[提示] 该系统版本选不上 AMFIPass；NullMoth 驱动的安装程序会自己补上")
    return False


def apply_nvidia(nullmoth, config_path, hardware, disabled, log):
    """英伟达相关改动交给 nullmoth.apply() 执行：
    boot-args（nvfb/nvaccel/…）、csr-active-config、gfxrst=4、笔记本 acpi-wake-type。
    之后补上 Resizable BAR 卡需要的两条 quirk。"""
    import plistlib  # noqa: PLC0415
    import types  # noqa: PLC0415

    with open(config_path, "rb") as handle:
        cfg = plistlib.load(handle)

    changes = []

    def change(rule, before, after, why):
        changes.append({"rule": rule, "before": before, "after": after, "why": why})

    result = types.SimpleNamespace(
        hardware=hardware,
        disabled_devices={k: (v.get("Device ID") if isinstance(v, dict) else v)
                          for k, v in (disabled or {}).items()},
    )
    driver = nullmoth.apply(cfg, result, change, legacy_target=0)
    if driver:
        # RTX 卡开着 Resizable BAR 时，安装器在 "PCI configuration end" 之后黑屏；
        # 置 0 才能进安装器，装完再由驱动把它恢复
        cfg["Booter"]["Quirks"]["ResizeAppleGpuBars"] = 0
        cfg["UEFI"]["Quirks"]["ResizeGpuBars"] = -1
        change("nullmoth-installer-bar", "", "ResizeAppleGpuBars=0",
               "keeps the installer's screen alive on a Resizable BAR NVIDIA card")

    with open(config_path, "wb") as handle:
        plistlib.dump(cfg, handle)

    for item in changes:
        log("  [英伟达] {}: {}".format(item["rule"], item["after"] or item["before"]))
    boot_args = (cfg.get("NVRAM", {}).get("Add", {}).get(BOOT_GUID) or {}).get("boot-args", "")
    return {"driver": bool(driver), "changes": changes, "boot_args": boot_args}


def load_options(path):
    """读取界面透传的选项文件；没有文件时返回空字典（= 全部照 STAY 引擎的判定）。"""
    if not path:
        return {}
    with open(path, "r", encoding="utf-8-sig") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("--options 必须是 JSON 对象")
    return data


def option_lists(o, macos, smbios, hidden_kexts=None):
    """导出 STAY 引擎自己算出的可选项清单，界面据此画出和它一样的复选框。

    这里不新增任何判定：checked / required / status 全部读自 STAY 引擎的对象，
    SMBIOS 的兼容区间也直接来自它的 mac_devices 数据。
    """
    from Scripts.datasets.mac_model_data import mac_devices  # noqa: PLC0415

    kexts = []
    hidden = set(hidden_kexts or ())
    for kext in o.k.kexts:
        # 精确定制 USB 已经生成原生 USBMap.kext，通用 UTB 系列不再出现在界面上。
        if kext.name in hidden:
            continue
        kexts.append({
            "name": kext.name,
            "description": plain(getattr(kext, "description", "") or ""),
            "category": getattr(kext, "category", "") or "",
            "checked": bool(getattr(kext, "checked", False)),
            "required": bool(getattr(kext, "required", False)),
            "status": o.k.get_kext_status(kext, macos),
        })

    patches = []
    for patch in o.ac.patches:
        patches.append({
            "name": patch.name,
            "description": plain(getattr(patch, "description", "") or ""),
            "checked": bool(getattr(patch, "checked", False)),
        })

    parse = o.s.utils.parse_darwin_version
    smbios_list = []
    for device in mac_devices:
        supported = parse(device.initial_support) <= parse(macos) <= parse(device.last_supported_version)
        if not supported and device.name != smbios:
            continue
        smbios_list.append({
            "name": device.name,
            "cpu": device.cpu,
            "generation": device.cpu_generation or "",
            "discrete_gpu": str(device.discrete_gpu or ""),
            "supported": supported,
            "laptop": device.name.startswith("MacBook"),
        })

    return kexts, patches, smbios_list


def _auto_turbo_kexts(options, report, log):
    """按 CPU 平台自动勾选睿频/电源管理 kext（通用，不写死机型）。

    工具面向所有用户，睿频方案按平台智能匹配：
      * Intel → CPUFriend（acidanthera 框架），精确频比由 6e 阶段本地生成的
                CPUFriendDataProvider.kext 提供（不依赖网络下载）；
      * AMD   → AMDRyzenCPUPowerManagement + SMCAMDProcessor（固定 release 直链）。
    用户若在 options["kexts"] 里显式设置过这些 kext，则不覆盖其选择。
    只勾选 STAY 引擎kext_data 真实存在的项，避免误伤。
    """
    from Scripts.datasets import kext_data  # noqa: PLC0415

    cpu = report.get("CPU") or {}
    manufacturer = str(cpu.get("Manufacturer") or "").lower()
    wanted = options.setdefault("kexts", {})

    candidates = []
    if "intel" in manufacturer:
        candidates = ["CPUFriend"]
    elif "amd" in manufacturer:
        candidates = ["AMDRyzenCPUPowerManagement", "SMCAMDProcessor"]

    added = []
    for name in candidates:
        if name in kext_data.kext_index_by_name and name not in wanted:
            wanted[name] = True
            added.append(name)
    if added:
        log("  [睿频] 自动勾选：{}（按 CPU 平台通用匹配）".format(", ".join(added)))
    return added


# 精确定制会生成不依赖任何第三方框架的 USBMap.kext；这些通用映射驱动
# 留着只会多下载、多占用 Kernel 槽位，甚至和定制映射抢端口。
_LEGACY_USB_KEYSTS = ("USBToolBox", "UTBDefault", "USBInjectAll", "UTBMap")


def _usb_custom_enabled(options):
    return bool(options.get("usbmap", True))


def _drop_legacy_usb_kexts(kexts, options, log):
    """开启 USB 定制时，在下载前就取消通用 USB 驱动，而不是事后从 EFI 里删。"""
    if not _usb_custom_enabled(options):
        return []
    dropped = []
    for kext in kexts or []:
        name = getattr(kext, "name", None)
        if name in _LEGACY_USB_KEYSTS and getattr(kext, "checked", False):
            kext.checked = False
            dropped.append(name)
    if dropped:
        log("  [USB] 已停用通用映射驱动：{}（由精确定制映射替代）。".format(", ".join(dropped)))
    return dropped


def apply_custom_options(o, options, macos, log):
    """把界面选择写回 STAY 引擎的对象状态（等价于在主菜单里勾选）。

    kext 的开关调用 STAY 引擎自己的 check_kext / uncheck_kext，
    所以依赖补全、互斥组禁用、required 不可关这些规则一个都不重写。
    """
    from Scripts.datasets import kext_data  # noqa: PLC0415

    applied = {"kexts": [], "acpi_patches": [], "skipped": []}

    wanted = options.get("kexts") or {}
    if wanted:
        enable_names = [name for name, on in wanted.items() if on]
        force = o.k.verify_kext_compatibility(enable_names, macos)
        for name, on in wanted.items():
            index = kext_data.kext_index_by_name.get(name)
            if index is None:
                applied["skipped"].append("kext:" + str(name))
                continue
            ok = o.k.check_kext(index, macos, name in force) if on else o.k.uncheck_kext(index)
            if ok:
                applied["kexts"].append({"name": name, "checked": bool(on)})
            else:
                applied["skipped"].append("kext:" + str(name))

    wanted_patches = options.get("acpi_patches") or {}
    for name, on in wanted_patches.items():
        for patch in o.ac.patches:
            if patch.name == name:
                patch.checked = bool(on)
                applied["acpi_patches"].append({"name": name, "checked": bool(on)})
                break
        else:
            applied["skipped"].append("patch:" + str(name))

    for item in applied["kexts"]:
        log("  [自定义] kext {} → {}".format(item["name"], "选中" if item["checked"] else "取消"))
    for item in applied["acpi_patches"]:
        log("  [自定义] ACPI {} → {}".format(item["name"], "选中" if item["checked"] else "取消"))
    for name in applied["skipped"]:
        log("  [自定义] 忽略不存在的项 " + name)

    return applied


# 上游 kext_data.py 里指向的这些仓库已从 GitHub 整体下线（API 与 release 地址均 404）。
# STAY 引擎的 fetch_latest_products_info 取不到资产时，gather_bootloader_kexts 会直接
# raise ValueError 并中断整个 EFI 生成。这里在生成清单前取消勾选，EFI 照常产出。
_DEAD_GITHUB_REPOS = {
    ("thegwchr", "RealtekBluetoothFirmware"),
    ("thegwchr", "Feixiao"),
    # laobamac/itlwm 的 latest release API 返回 404（2026-11 实测），
    # AirportItlwm-laobamac 取不到 -RELEASE 资产，STAY 引擎会直接中止 EFI 生成。
    ("laobamac", "itlwm"),
    # 2026-11-30 全量检查 60 个 kext 仓库，以下 release 已 404；
    # 有静态 download_info 的 kext（如 RealtekRTL8100 / NullEthernet）不在此列，
    # 它们仍走自己的直链，仓库 404 不影响下载。
    # ChefKissInc/NootRX 旧 GitHub 仓库已归档并迁到 Gitea；download_info 已换成
    # 官方 Nightly 直链，不能再按死仓库跳过（旧链接 nightly.link 才 404）。
    ("ChefKissInc", "SMCRadeonSensors"),
    ("RattletraPM", "GUX-RyzenXHCIFix"),
    ("RehabMan", "VoodooTSCSync"),
    ("donatengit", "AppleIGB"),
}


def _kext_repo_name(kext):
    return (getattr(kext, "github_repo", None) or {}).get("repo")


def _find_failed_kext(kexts, product_name, skipped_names):
    """把上游报错里的 product_name 映射回实际的 kext。

    STAY 引擎在 kext 没有 download_info 时会把 product_name 换成 github_repo["repo"]，
    例如 USBToolBox / UTBDefault 都指向仓库 "kext"。报错里就只有 "kext"，
    只按 kext.name 匹配会找不到，兜底逻辑因此失效并中断整个 EFI 生成。
    """
    candidates = [k for k in kexts or []
                  if getattr(k, "checked", False) and k.name not in skipped_names]
    target = next((k for k in candidates
                   if getattr(k, "name", None) == product_name
                   or _kext_repo_name(k) == product_name), None)
    if target is not None:
        return target
    prefixed = [k for k in candidates
                if product_name.startswith(getattr(k, "name", "\0"))
                or product_name.startswith(_kext_repo_name(k) or "\0")]
    return max(prefixed, key=lambda k: len(k.name)) if prefixed else None


def _drop_unavailable_kexts(kexts, log):
    """取消勾选上游源已下线的 kext，返回被跳过的名字列表。"""
    skipped = []
    for kext in kexts or []:
        if not getattr(kext, "checked", False):
            continue
        repo = getattr(kext, "github_repo", None) or {}
        if (repo.get("owner"), repo.get("repo")) not in _DEAD_GITHUB_REPOS:
            continue
        kext.checked = False
        skipped.append(kext.name)
        log("  [跳过] {}：上游仓库已从 GitHub 下线，无法下载。".format(kext.name))
    if skipped:
        log("  上述 kext 未写入 EFI；如确实需要，请自行放入 EFI/OC/Kexts 并在 config.plist 中启用。")
    return skipped


# NootRX 官方仓库已从 GitHub 迁到自建 Gitea，原 nightly.link 工作流链接 404。
# 官网 https://chefkiss.dev/applehax/nootrx 给出的 Nightly Build 是正确的直链；
# 但该站有 Cloudflare 挑战，脚本直连可能拿到 403 页面。准备一个可下载的镜像兜底。
_NOOTRX_NIGHTLY = "https://git.chefkiss.dev/api/packages/AppleHax/generic/NootRX/nightly/Artifacts.zip"
_NOOTRX_MIRROR = "https://github.com/kimichiii/NootRX/releases/download/nightly/NootRX-1.0.0-RELEASE.zip"


class _HtmlResponseError(IOError):
    """加速节点返回了反爬 HTML 页；应把它标记为坏节点，后续不再尝试。"""


def _sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _disk_free_mb(path):
    """返回目标盘剩余空闲 MB；拿不到就返回 None，不阻断流程。"""
    try:
        import shutil
        return shutil.disk_usage(path).free // (1024 * 1024)
    except Exception:
        return None


def _no_space_message(need_mb, free_mb, what):
    return ("磁盘空间不足：{} 需要约 {} MB，当前仅剩 {} MB。"
            "请清理磁盘（尤其是 %TEMP%\\.net 和旧版构建产物）后重试。").format(
                what, need_mb, free_mb if free_mb is not None else "未知")


def _fetch_into(url, part, start):
    """从单个节点写入 .part；支持 Range 续传，返回实际字节数。"""
    import http.client
    import time
    import urllib.request

    headers = {"User-Agent": "STAY-hackintosh", "Accept-Encoding": "identity"}
    if start:
        headers["Range"] = "bytes={}-".format(start)
    response = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=45)
    try:
        status = response.getcode()
        # 节点可能返回 403/404 页面；不经检查就当文件内容收下会污染 EFI。
        if status not in (200, 206):
            raise IOError("节点返回 HTTP {}".format(status))
        # gitwarp 等加速节点偶尔用 200 + text/html 的反爬页冒充下载内容，
        # 必须识别出来并标记坏节点，否则无 SHA 的下载（OcBinaryData 等）会中招。
        content_type = ""
        if hasattr(response, "headers") and response.headers is not None:
            content_type = response.headers.get("Content-Type", "") or ""
        if "text/html" in content_type.lower():
            raise _HtmlResponseError("节点返回了反爬网页")
        length = response.headers.get("Content-Length") if hasattr(response, "headers") else None
        resume = bool(start) and status == 206
        written = start if resume else 0
        expected = None
        if length and str(length).isdigit():
            total = int(length)
            expected = written + total if resume else total
        deadline = time.monotonic() + 300          # 单节点总上限 5 分钟
        last_progress = time.monotonic()
        host = ""
        try:
            import urllib.parse
            host = urllib.parse.urlsplit(url).hostname or "节点"
        except Exception:
            pass
        with open(part, "ab" if resume else "wb") as handle:
            while True:
                if time.monotonic() > deadline:
                    raise IOError("单个下载源超过 5 分钟")
                try:
                    chunk = response.read(1 << 16)
                except http.client.IncompleteRead as exc:
                    # 上游 _download_with_progress 不处理这个异常，已下载内容全部丢失。
                    handle.write(exc.partial)
                    written += len(exc.partial)
                    handle.flush()
                    raise IOError("连接中断，只收到 {} / {} 字节".format(
                        written, expected if expected is not None else "?"))
                if not chunk:
                    break
                handle.write(chunk)
                written += len(chunk)
                # 关键：C# 那边有「连续 3 分钟无输出就杀进程」的看门狗。
                # 慢节点可能几十秒才吐一点数据，不主动报进度就会被误杀成
                # 「退出码 -1、没有返回结果」。每 20 秒报一次，看门狗就不会触发。
                now = time.monotonic()
                if now - last_progress >= 20:
                    last_progress = now
                    size_text = "{:.1f}/{:.1f} MB".format(
                        written / (1024 * 1024),
                        expected / (1024 * 1024) if expected else written / (1024 * 1024))
                    log("  [下载中] {} {}".format(host, size_text))
        if expected is not None and written != expected:
            raise IOError("文件不完整，只收到 {} / {} 字节".format(written, expected))
        return written
    finally:
        try:
            response.close()
        except Exception:
            pass


def _probe_range_size(candidate):
    """用 Range 0-0 探测文件总大小；节点不支持分片时返回 0。"""
    import urllib.request
    try:
        request = urllib.request.Request(candidate, headers={
            "User-Agent": "STAY-hackintosh",
            "Accept-Encoding": "identity",
            "Range": "bytes=0-0",
        })
        response = urllib.request.urlopen(request, timeout=6)
    except Exception:
        return 0
    try:
        if response.getcode() != 206:
            return 0
        content_type = (response.headers.get("Content-Type") or "").lower()
        if "text/html" in content_type:
            return 0
        match = re.search(r"bytes\s+0-0/(\d+)", response.headers.get("Content-Range") or "")
        return int(match.group(1)) if match else 0
    finally:
        try:
            response.close()
        except Exception:
            pass


def _fetch_range_worker(candidate, start, end, path, result, stop_event, net_accel):
    """下载一个字节区间到独立分片文件；不写共享 .part，避免线程互相覆盖。"""
    import http.client
    import time
    import urllib.parse
    import urllib.request

    expected = end - start + 1
    try:
        request = urllib.request.Request(candidate, headers={
            "User-Agent": "STAY-hackintosh",
            "Accept-Encoding": "identity",
            "Range": "bytes={}-{}".format(start, end),
        })
        response = urllib.request.urlopen(request, timeout=45)
        try:
            if response.getcode() != 206:
                raise IOError("节点不支持分片下载")
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "text/html" in content_type:
                if net_accel is not None:
                    try:
                        net_accel._bad_nodes.add(net_accel._node_prefix(candidate))
                    except Exception:
                        pass
                raise _HtmlResponseError("节点返回了反爬网页")
            written = 0
            deadline = time.monotonic() + 300
            with open(path, "wb") as handle:
                while written < expected:
                    if stop_event.is_set():
                        raise IOError("其他分片已失败，停止本分片")
                    if time.monotonic() > deadline:
                        raise IOError("分片下载超过 5 分钟")
                    try:
                        chunk = response.read(min(1 << 16, expected - written))
                    except http.client.IncompleteRead as exc:
                        handle.write(exc.partial)
                        written += len(exc.partial)
                        if written < expected:
                            raise IOError("分片连接中断，只收到 {} / {} 字节".format(written, expected))
                        break
                    if not chunk:
                        break
                    handle.write(chunk)
                    written += len(chunk)
            if written != expected:
                raise IOError("分片不完整，只收到 {} / {} 字节".format(written, expected))
            result["done"] = True
        finally:
            try:
                response.close()
            except Exception:
                pass
    except Exception as exc:
        result["error"] = exc
        if getattr(exc, "errno", None) == 28:
            stop_event.set()
        if net_accel is not None and not isinstance(exc, _HtmlResponseError):
            try:
                host = urllib.parse.urlsplit(candidate).hostname or ""
            except Exception:
                host = ""
            log("  [分片中断] {}：{}".format(host, exc))


def _parallel_fetch(candidates, destination, sha256_hash, total, net_accel):
    """多节点并行分片下载；任何一片失败就清理并回退串行逻辑。"""
    import hashlib
    import queue
    import shutil
    import threading
    import time

    # 节点去重；快的节点通过共享队列多领分片，慢节点只承担一片。
    unique = []
    seen = set()
    for item in candidates:
        prefix = net_accel._node_prefix(item) if net_accel is not None else item
        if prefix in seen:
            continue
        seen.add(prefix)
        unique.append(item)
    workers = min(len(unique), 4)
    count = min(8, max(2, total // (1024 * 1024)))
    if workers < 2 or count < 2:
        return False

    part = destination + ".part"
    chunk_paths = []
    chunks = queue.Queue()
    block = total // count
    for index in range(count):
        start = index * block
        end = total - 1 if index == count - 1 else (index + 1) * block - 1
        path = "{}.chunk{}".format(part, index)
        chunk_paths.append(path)
        chunks.put((index, start, end, path, 0))
        try:
            os.remove(path)
        except OSError:
            pass
    log("  [加速] 并行 {} 节点分片下载 {:.1f} MB（{} 片）".format(
        workers, total / (1024 * 1024), count))

    results = [{} for _ in range(count)]
    stop_event = threading.Event()

    def _worker(url):
        while not stop_event.is_set():
            try:
                index, start, end, path, attempt = chunks.get_nowait()
            except queue.Empty:
                return
            try:
                _fetch_range_worker(url, start, end, path,
                                    results[index], stop_event, net_accel)
                if results[index].get("error") and attempt < 2 and not stop_event.is_set():
                    results[index].pop("error", None)
                    log("  [分片重试] 第 {} 片换节点重试（{}/2）".format(index + 1, attempt + 1))
                    chunks.put((index, start, end, path, attempt + 1))
            except Exception:
                pass
            finally:
                chunks.task_done()

    threads = []
    for index in range(workers):
        thread = threading.Thread(target=_worker, args=(unique[index % len(unique)],), daemon=True)
        thread.start()
        threads.append(thread)

    deadline = time.monotonic() + 330
    try:
        while True:
            if stop_event.is_set():
                raise IOError("磁盘空间不足或分片失败，已停止并行下载")
            if all(not thread.is_alive() for thread in threads):
                break
            if time.monotonic() > deadline:
                raise IOError("并行下载超过总时限")
            for thread in threads:
                if thread.is_alive():
                    thread.join(timeout=20)
            done = 0
            for path in chunk_paths:
                try:
                    done += os.path.getsize(path)
                except OSError:
                    pass
            log("  [下载中] 并行 {} 节点 {:.1f}/{:.1f} MB".format(
                workers, done / (1024 * 1024), total / (1024 * 1024)))
        for thread in threads:
            thread.join()
        for result in results:
            if result.get("error"):
                raise result["error"]
        actual = 0
        for path in chunk_paths:
            actual += os.path.getsize(path)
        if actual != total:
            raise IOError("分片合计 {} 字节，期望 {} 字节".format(actual, total))
        digest = hashlib.sha256()
        for path in chunk_paths:
            with open(path, "rb") as handle:
                for block_data in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(block_data)
        if sha256_hash and digest.hexdigest().lower() != str(sha256_hash).lower():
            raise IOError("并行下载 SHA-256 不符")
        with open(part, "wb") as output:
            for path in chunk_paths:
                with open(path, "rb") as handle:
                    shutil.copyfileobj(handle, output, 1 << 20)
        os.replace(part, destination)
        log("  [下载完成] {}（{} 字节，并行 {} 节点）".format(
            os.path.basename(destination), os.path.getsize(destination), workers))
        return True
    except Exception as exc:
        log("  [并行下载回退] {}".format(exc))
        return False
    finally:
        for path in chunk_paths:
            try:
                os.remove(path)
            except OSError:
                pass


def _robust_fetch(url, destination, sha256_hash=None):
    """多节点 + 断点续传 + 总时限 + SHA-256 校验，替换上游脆弱的下载实现。

    上游 ResourceFetcher.download_and_save_file 只有 10 秒连接超时、没有读取总时限、
    不处理 IncompleteRead / TimeoutError，10 MB 的 OpenCorePkg 经常下到一半就报
    'The read operation timed out' 让整个 EFI 生成失败。这里一处修好，所有下载
    （OpenCorePkg、kext、OcBinaryData、DSDT）都走同一条健壮路径。
    """
    import os
    import urllib.parse

    net_accel = None
    try:
        from STAY_net import net_accel as _net_accel
        net_accel = _net_accel
        # 内置镜像、历史快节点、接口直下与原始地址一起作为候选；
        # 首个成功的节点会被提到缓存首位，后续文件优先复用它。
        candidates = net_accel._candidates(url, True)
        log("  [加速] {} 个候选下载通道".format(len(candidates)))
    except Exception:
        candidates = [url]
    part = destination + ".part"
    last_error = None
    free = _disk_free_mb(os.path.dirname(destination) or ".")
    if free is not None and free < 64:
        log("  [磁盘空间不足] 下载 {} 前仅剩 {} MB，已停止以免写坏缓存。".format(
            os.path.basename(destination), free))
        return False
    # 大文件先试多节点并行分片。一次并行探测全部节点，避免逐个探测浪费时间。
    # 不支持 Range 的镜像会被剔除；直连 github.com 只有在没有足够镜像时才用。
    total = 0
    range_nodes = []
    if len(candidates) > 1:
        from collections import Counter
        from concurrent.futures import ThreadPoolExecutor
        probed = candidates[:8]
        with ThreadPoolExecutor(max_workers=8) as pool:
            sizes = list(pool.map(_probe_range_size, probed))
        usable = [(candidate, size) for candidate, size in zip(probed, sizes)
                  if size >= 2 * 1024 * 1024]
        if usable:
            total = Counter(size for _, size in usable).most_common(1)[0][0]
            range_nodes = [candidate for candidate, size in usable if size == total]
            if len(range_nodes) > 2 and url in range_nodes:
                range_nodes.remove(url)
            log("  [加速] {} 个节点支持分片".format(len(range_nodes)))
    if total >= 2 * 1024 * 1024 and _parallel_fetch(
            range_nodes, destination, sha256_hash, total, net_accel):
        return True
    for _round in range(3):
        for candidate in candidates:
            start = os.path.getsize(part) if os.path.isfile(part) else 0
            try:
                _fetch_into(candidate, part, start)
            except Exception as exc:  # 单节点失败就换下一个，保留 .part 供续传
                last_error = exc
                if getattr(exc, "errno", None) == 28:
                    log("  [磁盘空间不足] 写入 {} 时磁盘已满，停止换源重试。".format(
                        os.path.basename(destination)))
                    try:
                        os.remove(part)
                    except OSError:
                        pass
                    return False
                if net_accel is not None and isinstance(exc, _HtmlResponseError):
                    try:
                        net_accel._bad_nodes.add(net_accel._node_prefix(candidate))
                    except Exception:
                        pass
                host = urllib.parse.urlsplit(candidate).hostname or "源"
                log("  [下载中断] {}：{}".format(host, exc))
                continue
            if net_accel is not None:
                try:
                    net_accel._mark_working(url, candidate)
                except Exception:
                    pass
            got = _sha256_file(part)
            if sha256_hash and got.lower() != str(sha256_hash).lower():
                log("  [校验失败] {} SHA-256 不符，换源重下。".format(os.path.basename(destination)))
                last_error = IOError("SHA-256 不符")
                try:
                    os.remove(part)
                except OSError:
                    pass
                continue
            os.replace(part, destination)
            log("  [下载完成] {}（{} 字节）".format(
                os.path.basename(destination), os.path.getsize(destination)))
            return True
        # 一轮里所有节点都失败：清掉可能残留的坏分片，避免污染下一轮。
        if os.path.isfile(part):
            try:
                os.remove(part)
            except OSError:
                pass
    log("  [下载失败] {}：{}".format(os.path.basename(destination), last_error))
    return False


def _install_extract_guard(ocs_utils):
    """解压前预检磁盘空间；失败时清掉半成品，避免下次运行继续占空间。

    上游 utils.extract_zip_file 只是 zipfile.extractall，磁盘满时会留下半解压目录，
    而 gathering_files 的 finally 用 ignore_errors=True 静默吞掉清理失败。
    """
    import shutil
    import zipfile

    original = ocs_utils.Utils.extract_zip_file

    def _guarded(self, zip_path, extraction_directory=None):
        dest = extraction_directory or os.path.splitext(zip_path)[0]
        need_mb = 0
        try:
            with zipfile.ZipFile(zip_path) as zf:
                need_mb = sum(info.file_size for info in zf.infolist()) // (1024 * 1024) + 1
        except Exception:
            pass
        free = _disk_free_mb(os.path.dirname(dest) or ".")
        if free is not None and free < need_mb + 64:
            raise IOError(_no_space_message(need_mb + 64, free,
                                            "解压 {}".format(os.path.basename(zip_path))))
        try:
            return original(self, zip_path, extraction_directory)
        except OSError as exc:
            if getattr(exc, "errno", None) == 28:
                shutil.rmtree(dest, ignore_errors=True)
                free = _disk_free_mb(os.path.dirname(dest) or ".")
                raise IOError(_no_space_message(need_mb, free,
                                                "解压 {}".format(os.path.basename(zip_path)))) from exc
            raise

    ocs_utils.Utils.extract_zip_file = _guarded


def _cleanup_stale_workdirs(cache):
    """清掉上次磁盘满/异常退出遗留的 .stay_engine-* 临时工作目录。"""
    import shutil
    try:
        names = os.listdir(cache)
    except OSError:
        return
    for name in names:
        if name.startswith(".stay_engine-"):
            shutil.rmtree(os.path.join(cache, name), ignore_errors=True)


def _install_nootrx_fallback(o):
    """修正上游 fetcher，并给 NootRX 官方源加镜像兜底。"""
    fetcher = getattr(getattr(o, "o", None), "fetcher", None)
    if fetcher is None:
        return

    original_make = fetcher._make_request

    def _make_request(url, timeout=10):
        response = original_make(url, timeout=timeout)
        # 上游把 403 Cloudflare 页面当成有效下载内容；这里只接受 200。
        if response is not None and getattr(response, "getcode", lambda: 200)() != 200:
            try:
                response.close()
            except Exception:
                pass
            return None
        return response

    fetcher._make_request = _make_request

    def _download(url, destination, sha256_hash=None):
        if _robust_fetch(url, destination, sha256_hash):
            return True
        if url != _NOOTRX_NIGHTLY:
            return False
        log("[下载兜底] NootRX 官方源不可直连，改用 GitHub 镜像。")
        # 镜像是固定 nightly 包，不能沿用官方动态包的 sha256。
        return _robust_fetch(_NOOTRX_MIRROR, destination, None)

    fetcher.download_and_save_file = _download


def run(args):
    module = load_opencore_simplify()
    # 上游的 GitHub 抓取统一走 gitwarp 网站 API + 节点回退；上游源码不动。
    from STAY_net import net_accel  # noqa: PLC0415 - CORE_DIR 加入 sys.path 后才能导入
    net_accel.install()
    from Scripts import utils as ocs_utils
    from Scripts.datasets import os_data
    _install_extract_guard(ocs_utils)

    options = load_options(getattr(args, "options", ""))
    tap = OutputTap(sys.stdout)
    global _LAST_TAP
    _LAST_TAP = tap
    real_stdout = sys.stdout
    sys.stdout = tap

    # 引擎原生非交互模式：request_input 不再读 stdin，直接用 Scripts/utils.py 里的
    # 固定默认值推进；stay_engine.py 这里彻底不做任何「自动应答/猜答案/按E/死循环检测」。
    ocs_utils.NON_INTERACTIVE = True
    device_choices = options.get("device_choices") or {}
    collector = ChoiceCollector(device_choices, tap)
    _original_request_input = ocs_utils.Utils.request_input
    # 界面主导：CHOICE_KEYS 登记的问题命中后，把界面选定的值作为真正答案
    # 交给引擎，引擎按它推进；其余问题才用非交互默认值静默推进。
    _answered = set()
    def _collect_only(self, prompt="Press Enter to continue..."):
        text = plain(prompt).strip().lower()
        user_value = None
        for key, _title, markers in CHOICE_KEYS:
            if key in _answered or not any(m in text for m in markers):
                continue
            chosen = str(device_choices.get(key, "") or "").strip()
            _answered.add(key)
            if chosen:
                user_value = chosen
            break
        answer = user_value if user_value is not None else _original_request_input(self, prompt)
        return collector(prompt, answer)
    ocs_utils.Utils.request_input = _collect_only

    cache = args.cache or default_cache()
    os.makedirs(cache, exist_ok=True)
    _cleanup_stale_workdirs(cache)
    log("STAY EFI 引擎: {}".format(CORE_DIR))
    log("下载缓存        : {}".format(cache))
    log("")

    o = module.StayCoreEngine()
    o.o.ock_files_dir = cache
    o.o.download_history_file = os.path.join(cache, "history.json")
    o.k.ock_files_dir = cache
    _install_nootrx_fallback(o)

    # NullMoth 英伟达支持：必须在 check_compatibility 之前挂上（它包装 GPU 检查）
    nvidia = load_nvidia()
    state = {"cards": [], "mux": None, "tested": False, "driver": False,
             "changes": [], "amfipass": None, "boot_args": "",
             "marked": [], "applied": [], "basic_display": None}
    if nvidia:
        nvidia_gpu_pass(o.c, nvidia, state)

    # STAY 引擎之外的实验性显卡驱动：RDNA3 APU / Core Ultra / Arc / Iris Xe。
    # 同样是可选附加层，只在 STAY 引擎判为不支持时才放行，其余判定仍是 STAY 引擎自己的。
    from Scripts.extra_drivers import gpu as gpu_drivers  # noqa: PLC0415 - 引擎内置的可选驱动层

    if not args.out:
        import tempfile
        args.out = tempfile.mkdtemp(prefix="stay_engine-out-")
    o.result_dir = os.path.abspath(args.out)

    # ── 1. 硬件报告 ─────────────────────────────────────────────────────────
    # 工具在硬件检测阶段已用内置采集器生成好报告。直接传给引擎的
    # select_hardware_report(preset_report=...)，引擎内部用 STAY 引擎自己的校验器
    # 读取后返回，跳过「拖入报告 / 按 E 联网导出」菜单——那条路的按 E 会联网
    # 下载采集器，国内网络必卡，就是「runtime 自动应答卡住 / 按 E 没用」的根因。
    report_path, report = o.select_hardware_report(preset_report=args.report)
    report = _stay_normalize_report(report)  # [STAY 自研] 补齐自研采集器缺省字段
    log("  硬件报告     : {}（引擎直接读取，跳过导出菜单）".format(report_path))
    # STAY 引擎的 "E. 导出报告" 分支就是这样读 ACPI 的
    o.ac.read_acpi_tables(os.path.abspath(args.acpi))

    # ── 2. 兼容性（STAY 引擎自己的 CompatibilityChecker） ─────────────────────
    # 新驱动必须在 check_compatibility 之前完成检测并挂上包装：
    # 检测需要报告里的 GPU 表（读报告后就有），包装要在 GPU 检查跑之前。
    detected = gpu_drivers.detect(report)
    if any(k != "whateverxe" for k in detected):
        gpu_drivers.install_gpu_pass(o.c, state, detected)

    # 无线网卡 / 隔空投送驱动（SimpleBCM / ForbiddenItlwm / AirportIntel）：
    # 只读报告识别网卡，不包装任何 STAY 引擎判定、不写 config.plist；EFI 照旧由 STAY 引擎生成。
    from Scripts.extra_drivers import wifi as wifi_drivers  # noqa: PLC0415 - 引擎内置的可选驱动层
    wifi_detected = wifi_drivers.detect(report)

    report, native, oclp, suggested = o.c.check_compatibility(report)

    if state["cards"]:
        log("")
        log("英伟达     : {} 交给 NullMoth 驱动（macOS 15 Sequoia / 26 Tahoe）".format(", ".join(state["cards"])))
        if not state["tested"]:
            log("             （在 NVIDIA 自己的支持列表里，但尚未用该驱动实测）")
        if state["mux"]:
            log(state["mux"])
    if state["basic_display"]:
        try:
            from Scripts.extra_drivers import amd_gpu as _amd_gpu
            note = _amd_gpu.note(state["basic_display"],
                                 (o.c.hardware_report.get("GPU") or {}).get(state["basic_display"], {}))
        except Exception:
            note = None
        log("")
        log("核显       : {} 不在 STAY 引擎支持列表，按固件基本显示放行（可安装可进桌面，无显卡加速）。".format(
            state["basic_display"]))
        if note:
            log("             " + note)

    if detected:
        for key, names in detected.items():
            spec = gpu_drivers.DRIVERS[key]
            log("")
            log("显卡驱动   : {} 命中 {}（{}）".format(spec["title"], ", ".join(names), spec["project"]))
            if key == "whateverxe":
                log("             STAY 引擎已原生支持，EFI 无需改动；进系统后装 WhateverXe Graphics")
            elif names[0] in state["marked"]:
                log("             STAY 引擎原本判为不支持，已按该驱动的支持区间放行")
            log("             " + spec["note"])
    state["gpu_drivers"] = gpu_drivers.describe(detected, state)

    if wifi_detected:
        for key, names in wifi_detected.items():
            spec = wifi_drivers.DRIVERS[key]
            log("")
            log("网卡驱动   : {} 命中 {}（{}）".format(spec["title"], ", ".join(names), spec["project"]))
            log("             支持系统：" + spec["macos"])
            log("             " + spec["note"])
            log("             仅提供驱动包下载与步骤；EFI 仍由 STAY 引擎原样生成，请按说明手动替换 kext。")

    # ── 3. macOS 版本（空 = 用它自己的建议值） ──────────────────────────────
    # NullMoth 驱动在 Sequoia 上测得最久，默认选它
    if state["cards"] and not args.macos and nvidia:
        suggested = "{}.99.99".format(nvidia.DEFAULT_DARWIN)
    # RDNA3 APU / Core Ultra 之类 STAY 引擎不认的卡，停在驱动实测的系统上
    driver_default = gpu_drivers.suggested_darwin(detected)
    if driver_default and not args.macos and not state["cards"]:
        suggested = driver_default
    # 用户在界面明确选的版本作为 suggested 交给引擎：非交互模式下 request_input
    # 返回空串，select_macos_version 会 `or suggested` 直接采用它。
    # 若用户没选，就用引擎自己的建议值（含上面针对特殊显卡的覆盖）。
    chosen = (args.macos or "").strip() or suggested
    macos = o.select_macos_version(native, oclp, chosen)
    if not macos and chosen != suggested:
        # 用户选的版本不在 STAY 引擎给出的可选范围，回退到引擎建议值，不让流程断掉。
        log("  [版本] 所选 Darwin {} 不在可选范围，改用引擎建议 {}。".format(chosen, suggested))
        macos = o.select_macos_version(native, oclp, suggested)

    # ── 4. 设备取舍 / SMBIOS / ACPI 补丁 / kext，全部 STAY 引擎自己的判定 ──────
    customized, disabled, needs_oclp = o.h.hardware_customization(report, macos)
    smbios = o.s.select_smbios_model(customized, macos)
    if not o.ac.ensure_dsdt():
        o.ac.select_acpi_tables()
    o.ac.select_acpi_patches(customized, disabled)
    # 精确定制 USB 时从源头就不勾选 UTB 系列：不下载、不进 EFI、不出现在自定义清单。
    usb_custom = _usb_custom_enabled(options)
    needs_oclp = o.k.select_required_kexts(
        customized, macos, needs_oclp, o.ac.patches,
        skip_kexts=set(_LEGACY_USB_KEYSTS) if usb_custom else None)
    if state["cards"]:
        state["amfipass"] = ensure_amfipass(o.k, macos, log)
    o.s.smbios_specific_options(customized, smbios, macos, o.ac.patches, o.k)

    # ── 4a. 用户在界面里的自定义选择（STAY 引擎主菜单的 3/4/5）───────────────
    # 必须在 smbios_specific_options 之后：它自己会按 SMBIOS 勾上 RestrictEvents / NoTouchID，
    # 用户的勾选最后写入才代表最终生效的 EFI。
    custom_smbios = str(options.get("smbios") or "").strip()
    if custom_smbios:
        smbios = custom_smbios
        o.s.smbios_specific_options(customized, smbios, macos, o.ac.patches, o.k)
    _auto_turbo_kexts(options, report, log)  # 通用睿频 kext 自动勾选（Intel→CPUFriend）
    applied = apply_custom_options(o, options, macos, log)
    _drop_legacy_usb_kexts(o.k.kexts, options, log)  # 定制 USB 时不再下载通用映射驱动
    if state["cards"] and options.get("kexts"):
        state["amfipass"] = any(k.name == "AMFIPass" and k.checked for k in o.k.kexts)
    # 必须在 option_lists 之前：让界面看到的勾选状态与实际写入 EFI 的一致。
    unavailable_kexts = _drop_unavailable_kexts(o.k.kexts, log)
    kext_options, acpi_options, smbios_options = option_lists(
        o, macos, smbios,
        hidden_kexts=set(_LEGACY_USB_KEYSTS) if usb_custom else None)

    kexts = [k.name for k in o.k.kexts if getattr(k, "checked", False)]
    patches = [p.name for p in o.ac.patches if getattr(p, "checked", False)]

    log("")
    # 99.99 是"取该大版本最新"的哨兵，不是真实 Darwin 号；展示时只显示主版本，避免误读为 OC 版本错误。
    _darwin_major = str(macos).split(".")[0]
    _darwin_display = _darwin_major if str(macos).endswith(".99.99") else macos
    log("目标 macOS : {} (Darwin {})".format(plain(os_data.get_macos_name_by_darwin(macos)), _darwin_display))
    log("SMBIOS     : {}".format(smbios))
    log("禁用设备   : {}".format(", ".join(disabled) if disabled else "无"))
    log("需要 OCLP  : {}".format("是" if needs_oclp else "否"))
    log("kext 数量  : {}".format(len(kexts)))

    result = {
        "ok": True,
        "stage": "analyzed",
        "macos_version": macos,
        "macos_name": plain(os_data.get_macos_name_by_darwin(macos)),
        # 统一成 [最低, 最高]：STAY 引擎的 native 是 (min, max)，oclp 是 (max, min)
        "native_range": [str(x) for x in (native[0], native[-1]) if x],
        "oclp_range": [str(x) for x in (oclp[-1], oclp[0])] if oclp else [],
        "suggested_version": str(suggested or ""),
        "versions": version_menu(os_data, native, oclp),
        "smbios": smbios,
        "needs_oclp": bool(needs_oclp),
        "disabled_devices": sorted(disabled.keys()) if isinstance(disabled, dict) else [],
        "devices": collect_devices(o.c, report, customized, disabled),
        "kexts": kexts,
        "unavailable_kexts": unavailable_kexts,
        "acpi_patches": patches,
        # STAY 引擎自己给出的候选清单 + 当前勾选，界面据此做自定义选项页
        "kext_options": kext_options,
        "acpi_options": acpi_options,
        "smbios_options": smbios_options,
        "custom_smbios": custom_smbios,
        "custom_applied": applied,
        "device_choices": options.get("device_choices") or {},
        # 第三方网卡驱动方案：全量清单（含未命中的）供界面画出可选项，
        # wifi_driver 是用户当前选中的方案 key（空 = 保持 STAY 引擎原生 Wi-Fi 驱动）。
        "wifi_options": wifi_drivers.options(wifi_detected, macos),
        "wifi_driver": str(options.get("wifi_driver") or "").strip(),
        "answers": collector.answers,
        # STAY 引擎自己打印出来的选择项（真实设备名 / kext 名 / 说明），界面照着画
        "choice_options": choice_options(collector, macos),
        "report": report_path,
        "acpi": os.path.abspath(args.acpi),
        "result_dir": o.result_dir,
        "efi_dir": os.path.join(o.result_dir, "EFI"),
    }

    if args.command == "build":
        # ── 5. 下载 OpenCorePkg / kext，然后 STAY 引擎自己 gen 出 EFI ──────────
        # 先清掉过时的 OpenCore 缓存，避免旧构建被复用导致卡 EXITBS:START。
        _refresh_opencore_cache(cache, log)
        # 下载阶段会自行把失效的单个驱动取消勾选并返回名单；
        # 引导程序失败仍然直接报错，不让用户拿到根本启动不了的 EFI。
        skipped_drivers = o.o.gather_bootloader_kexts(o.k.kexts, macos) or []
        for base in skipped_drivers:
            if base not in unavailable_kexts:
                unavailable_kexts.append(base)
            result["kexts"] = [k for k in result["kexts"] if k != base]
        result["unavailable_kexts"] = unavailable_kexts
        o.build_opencore_efi(customized, disabled, smbios, macos, needs_oclp)
        if not os.path.isdir(result["efi_dir"]):
            raise RuntimeError("STAY EFI 引擎未产出 EFI 目录：{}".format(result["efi_dir"]))
        # ── 6. 英伟达卡：在 STAY 引擎写出的 config.plist 上跑 NullMoth 驱动策略 ──
        if state["cards"] and nvidia:
            state.update(apply_nvidia(nvidia, os.path.join(result["efi_dir"], "OC", "config.plist"),
                                      report, disabled, log))
        # ── 6a. 实验性显卡驱动：在同一份 config.plist 上叠加 EFI 层要求 ────
        gpu_result = gpu_drivers.apply(result["efi_dir"], detected, log)
        state["applied"] = gpu_result["applied"]
        state["gpu_changes"] = gpu_result["changes"]
        result["gpu_kext_downloaded"] = gpu_result["kext_downloaded"]
        state["gpu_drivers"] = gpu_drivers.describe(detected, state)
        # ── 6b. 用户在「网卡驱动」页选中的方案：直接替换进 EFI，不再让用户手换 ──
        picked_wifi = str(options.get("wifi_driver") or "").strip()
        if picked_wifi and picked_wifi in wifi_drivers.DRIVERS and options.get("wifi_apply", True):
            from Scripts.extra_drivers import wifi_apply  # noqa: PLC0415 - 引擎内置驱动层，失败不影响 EFI 本身
            try:
                wifi_result = wifi_apply.apply(result["efi_dir"], picked_wifi, macos, log)
                result["wifi_applied"] = wifi_result
            except Exception as e:  # noqa: BLE001 - 保留 STAY 引擎原 EFI，界面报错
                result["wifi_apply_error"] = str(e)
                log("[网卡驱动] 应用失败：{}（EFI 仍是 STAY 引擎原样）".format(e))
        # ── 6c. 安全启动模型：非 Apple 硬件上必须 Disabled ──────────────────
        # STAY 引擎在某些判定下会把 SecureBootModel 设成 Default，此时加载 Apple 恢复镜像
        # 会去找 usr/standalone/DS.dmg.root_hash 校验，黑苹果上必然 Err(0xE) 起不来。
        # 我们用的就是 Apple 官方恢复镜像，但没有 Apple 的 Secure Boot 硬件，只能关掉校验。
        config_path = os.path.join(result["efi_dir"], "OC", "config.plist")
        if os.path.isfile(config_path):
            try:
                import plistlib  # noqa: PLC0415
                with open(config_path, "rb") as fh:
                    cfg = plistlib.load(fh)
                # 与「修复已有 EFI」共用同一套 EB 规则，避免两处逻辑漂移。
                # 把硬件报告里的 GPU 设备表也传进去：detected 是 gpu_drivers 的方案名，
                # Tahoe + AMD 移除 WhateverGreen 必须按真实硬件判断。
                hardware_gpu = {}
                try:
                    hardware_gpu = (report or {}).get("GPU") or {}
                except Exception:  # noqa: BLE001 - 报告形状异常时退回原行为
                    hardware_gpu = {}
                cfg_changed = eb_hardening_config(
                    cfg, macos, {"GPU": hardware_gpu, "gpu_detect": detected}, log,
                    lambda rule, before, after, why: state["changes"].append({
                        "rule": rule, "before": before, "after": after, "why": why,
                    }),
                )
                if cfg_changed:
                    with open(config_path, "wb") as fh:
                        plistlib.dump(cfg, fh)
            except Exception as e:  # noqa: BLE001 - 配置微调失败不影响 EFI 本身
                log("  [配置微调] 无法修改 config.plist：{}".format(e))

        # ── 6d. STAY 自研增强层（融入 STAY 引擎生成流程）─────────────────────
        # EFI 基座由 STAY EFI 引擎生成（真机验证能启动），这里把自研增强作为
        # 生成链路的一环焊进去，而不是外挂。增强以用户验证过的黄金配置为标准。
        # 失败只报警、不破坏 STAY 引擎原始 EFI。
        if os.path.isfile(config_path):
            try:
                from STAY_efi import enhance as stay_enhance  # noqa: PLC0415
                enhance_changes = stay_enhance.enhance_config(config_path, report, macos, log)
                if enhance_changes:
                    state["changes"].extend([
                        {**c, "source": "增强"} for c in enhance_changes
                    ])
                    log("  [增强] 已融入 {} 项配置修正".format(len(enhance_changes)))
            except Exception as e:  # noqa: BLE001 - 增强失败不影响 EFI 本身
                log("  [增强] 应用失败（保留原 EFI）：{}".format(e))

        # ── 6e. CPUFriend 精确频比数据（Intel 平台）─────────────────────────
        # SSDT-PLUG 只设 plugin-type，频比表来自 Apple 私有的 FrequencyVectors。
        # 内置模板库在 Windows 端重建 CPUFriendDataProvider.kext 并注册到 config；
        # AMD 平台自动跳过（走 AMDRyzenCPUPowerManagement + SMCAMDProcessor）。
        if os.path.isfile(config_path):
            try:
                from STAY_efi import cpufriend_data  # noqa: PLC0415
                cf_result = cpufriend_data.inject(result["efi_dir"], report, macos, log)
                if cf_result.get("applied"):
                    state.setdefault("turbo", {})
                    state["turbo"]["cpufriend_profile"] = cf_result.get("profile")
                    state["turbo"]["cpufriend_generation"] = cf_result.get("generation")
            except Exception as e:  # noqa: BLE001 - 频比注入失败不影响 EFI 本身
                log("  [睿频] 精确频比数据注入失败（保留 STAY 引擎原 EFI）：{}".format(e))

        # ── 6f. USB 精确定制（自研 usbmap.py auto）────────────────────────
        # STAY 引擎原生只按 PCI ID 勾 XHCI-unsupported，并塞一个 UTBDefault 通用
        # 映射。这里用自研探测生成 Apple 原生精确映射，自动移除 UTBDefault 等
        # 冲突项。探测失败（无管理员权限/无端口）只告警，保留原 EFI。
        # options["usbmap"] = False 可显式关闭。
        if os.path.isdir(result.get("efi_dir") or "") and options.get("usbmap", True):
            try:
                from STAY_efi import usbmap_inject  # noqa: PLC0415
                usb_result = usbmap_inject.auto_map(
                    result["efi_dir"], log=log)
                if usb_result.get("applied"):
                    state.setdefault("usb", {})
                    state["usb"]["auto_map"] = True
                    state["usb"]["ports"] = usb_result.get("ports")
                    state["usb"]["controllers"] = usb_result.get("controllers")
            except Exception as e:  # noqa: BLE001 - USB 定制失败不影响 EFI 本身
                log("  [USB 定制] 钩子异常（保留 STAY 引擎原 EFI）：{}".format(e))

        # 报出本次实际使用的官方 OpenCore 版本，便于核对是否用上了稳定版。
        try:
            with open(os.path.join(cache, "history.json"), encoding="utf-8") as fh:
                oc_hist = next((x for x in (json.load(fh) or [])
                                if x.get("product_name") == "OpenCorePkg"), None)
            if oc_hist:
                ver_m = re.search(r"OpenCore-([\d.]+)-", str(oc_hist.get("url") or ""))
                oc_ver = ver_m.group(1) if ver_m else ""
                result["opencore_version"] = oc_ver
                result["opencore_build"] = ""
                log("OpenCore    : {}（acidanthera 官方稳定版）".format(oc_ver or "1.0.8"))
        except Exception:
            pass

        result["stage"] = "built"
        result["boot_args"] = (state["boot_args"] or "").split() if isinstance(state["boot_args"], str) else []
        result["config_model"] = export_config_model(result, state, options, log)
        log("")
        log("EFI 已生成：{}".format(result["efi_dir"]))

    result["gpu_drivers"] = state.get("gpu_drivers") or []
    result["system_drivers"] = gpu_drivers.system_drivers(
        detected, nvidia_module=nvidia, nvidia_cards=state["cards"])
    result["nvidia"] = {
        "detected": bool(state["cards"]),
        "cards": state["cards"],
        "driver": bool(state["driver"]),
        "tested": bool(state["tested"]),
        "amfipass": state["amfipass"],
        "mux_help": state["mux"],
        "sip": nvidia.SIP_DRIVER.hex() if nvidia else "",
        "package": nvidia.PACKAGE if nvidia else {},
        "changes": state["changes"],
    }
    return result


_LAST_TAP = None  # run() 里设置的 OutputTap，main() 出错时用来还原 STAY 引擎的退出原因


def _exit_reason(exc):
    """STAY 引擎的 exit_program() 是 sys.exit(0)，真正原因在退出前 print 的文字里。

    这些文字被 OutputTap 收着但 main() 只看 exc.code 就丢了，界面只剩「无输出」。
    """
    if getattr(exc, "code", None):
        return str(exc.code)
    tap = _LAST_TAP
    if tap is None:
        return "无输出"
    # 倒着找退出前的实质性提示，跳过感谢/联系方式等固定横幅。
    skip = ("for more information", "to report errors", "contribute to the product",
            "facebook", "telegram", "github.com/lzhoang2801", "thank you for using",
            "press enter to exit", "─", "│")
    for line in reversed(list(tap.recent)):
        low = line.lower()
        if not line.strip() or any(s in low for s in skip):
            continue
        return line.strip()[:200]
    return "无输出"


def main():
    parser = argparse.ArgumentParser(description="Headless driver for STAY EFI 引擎")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("analyze", "build"):
        p = sub.add_parser(name)
        p.add_argument("--report", required=True, help="Hardware-Sniffer 生成的 Report.json")
        p.add_argument("--acpi", required=True, help="Hardware-Sniffer 导出的 ACPI 目录")
        p.add_argument("--macos", default="", help="Darwin 版本（留空 = 用 STAY 引擎推荐值）")
        p.add_argument("--options", default="", help="界面透传的自定义选项 JSON（kext / ACPI / SMBIOS / 设备组合）")
        p.add_argument("--out", default="", help="EFI 输出目录（build 必填）")
        p.add_argument("--cache", default="", help="OpenCorePkg / kext 下载缓存目录")
        p.add_argument("--json", dest="json_out", default="", help="结果 JSON 输出路径")

    fix = sub.add_parser("repair", help="修复已有 EFI 的卡 EB / EXITBS 配置")
    fix.add_argument("--efi", required=True, help="EFI 输出目录（含 EFI/OC/config.plist）")
    fix.add_argument("--macos", default="", help="目标 macOS Darwin 版本（26 时启用 Tahoe 规则）")
    fix.add_argument("--amd", action="store_true", help="AMD 显卡：macOS 26 时移除 WhateverGreen")
    fix.add_argument("--json", dest="json_out", default="", help="结果 JSON 输出路径")

    args = parser.parse_args()
    if args.command == "build" and not args.out:
        parser.error("build 需要 --out")

    try:
        result = repair_efi(args) if args.command == "repair" else run(args)
        code = 0
    except SystemExit as exc:  # STAY 引擎自己调用 exit_program() 的情况
        reason = _exit_reason(exc)
        result = {"ok": False, "error": "STAY EFI 引擎中止：{}".format(reason)}
        traceback.print_exc()
        code = 1
    except Exception as exc:  # noqa: BLE001 - 驱动层兜底，把错误原样回传界面
        result = {"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)}
        traceback.print_exc()
        code = 1

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
    log("")
    log("RESULT_JSON={}".format(args.json_out or "-"))
    return code


if __name__ == "__main__":
    sys.exit(main())
