"""设备仿冒引擎（ID 驱动）。

发现「需要仿冒才能被 macOS 驱动」的设备时，按 PCI Device ID 自动匹配规则，
给出 DeviceProperties 注入项、需要追加的 boot-args 与原因说明。

规则库：
1. Intel Skylake 核显（gen6，HD 5xx / Iris）：
   macOS 14 (Darwin 23)+ 移除了原生驱动，仿冒 Kaby Lake HD 620：
   device-id=16590000 + KBL ig-platform-id + AAPL,GfxYTile（修复闪烁）。
2. AMD Polaris 12 / Lexa 独显（RX 550/540 等）：
   macOS 无原生驱动，仿冒 Baffin 67FF（RX 550 640SP / RX 560）：
   device-id=ff670000 + no-gfx-spoof + model + -radcodec（启用 H264 解码）。

ID 库以 pci.ids / Intel 官方 / STAY 引擎数据为来源全量收录。
"""

from . import pci_ids
from .common import major_darwin


def _little_endian(pid):
    """短 PID（如 '67FF'）→ DeviceProperties Data 用小端 hex（'ff670000'）。"""
    raw = str(pid or "").strip().upper().replace("0X", "")
    if "-" in raw:
        raw = raw.split("-")[-1]
    raw = raw.zfill(4)[:4]
    if len(raw) % 2:
        raw = "0" + raw
    # 按字节对倒序：67 FF → FF 67 → "ff67"；Data 再补足 4 字节 → "ff670000"
    pairs = [raw[i:i + 2] for i in range(0, len(raw), 2)][::-1]
    return ("".join(pairs).lower()) + "0000"


# ── Intel Skylake iGPU（HD 5xx / Iris / Iris Pro，gen6）────────────────
# 来源：Intel 官方 + STAY 引擎CPU/GPU 数据 + pci.ids（全量）。
SKYLAKE_IGPU_IDS = frozenset((
    "1902", "1906", "190A", "190B", "190E",
    "1912", "1913", "1915", "1916", "1917", "191A", "191B", "191D", "191E",
    "1921", "1923", "1926", "1927", "192A", "192B", "192D",
    "1932", "193A", "193B", "193D",
))

# ── AMD Polaris 12 / Lexa（RX 550/540 系列）────────────────────────────
# 来源：pci.ids（全量 Lexa / Polaris12 条目）。
# 注意：67FF 是 Baffin（RX 550 640SP / RX 560），原生驱动支持；Lexa 需仿冒成它。
AMD_LEXA_IDS = frozenset((
    "6980",  # Polaris12
    "6981",  # Lexa XT [Radeon PRO WX 3200]
    "6985",  # Lexa XT [Radeon PRO WX 3100]
    "6986",  # Polaris12
    "6987",  # Lexa [Radeon 540X/550X/630 / RX 640 / E9171 MCM]
    "698F",  # Lexa XT [Radeon PRO WX 3100 / Barco MXRT 4700]
    "6995",  # Lexa XT [Radeon PRO WX 2100]
    "699F",  # Lexa PRO [Radeon 540/540X/550/550X / RX 540X/550/550X]
))

# 仿冒目标 device-id（小端字节序的十六进制字符串，写入 DeviceProperties 为 Data）
KBL_HD620_DEVICE_ID = "16590000"   # 0x5916 Kaby Lake HD 620
BAFFIN_67FF_DEVICE_ID = "ff670000"  # 0x67FF Baffin RX 550 640SP / RX 560

# PCI 路径：Intel 平台核显固定在 0x2,0x0；独显默认在 PEG0 根端口（0x1,0x0）
IGPU_PATH = "PciRoot(0x0)/Pci(0x2,0x0)"
DGPU_PATH = "PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)"


def _gpu_pid(gpu):
    return str(gpu.get("pid") or "").strip().upper().replace("0X", "")


def _gpu_vendor(gpu):
    return str(gpu.get("vendor") or "").strip().lower()


def _gpu_matches_by_name(gpu, keywords):
    """没有 pid 时（旧报告/测试数据）按名称兜底，纯 ID 优先。"""
    if _gpu_pid(gpu):
        return False
    name = str(gpu.get("name") or "").lower()
    return any(k in name for k in keywords)


def detect(plan, macos):
    """检测需要仿冒的设备，返回动作列表。

    每个动作：
      rule      规则标识
      role      "igpu" / "dgpu"
      path      DeviceProperties 的 PCI 路径
      device    原设备 ID（Vendor:Device）
      props     {键: 值}，值为 hex 字符串（Data）或普通字符串（String）
      boot_args 需追加的启动参数
      why       原因说明
    """
    if not isinstance(plan, dict):
        return []
    darwin = major_darwin(macos)
    gpus = plan.get("gpus") or []
    actions = []

    for gpu in gpus:
        if not isinstance(gpu, dict):
            continue
        vendor = _gpu_vendor(gpu)
        pid = _gpu_pid(gpu)

        # ── Intel Skylake 核显 → 仿冒 Kaby Lake HD 620 ──
        if vendor == "intel" and (
            pid in SKYLAKE_IGPU_IDS
            or _gpu_matches_by_name(gpu, ("hd graphics 5", "hd 5", "iris 5", "iris pro 5", "p530", "p580"))
        ):
            if darwin >= 23:
                actions.append({
                    "rule": "skylake-spoof-device-id",
                    "role": "igpu",
                    "path": IGPU_PATH,
                    "device": "8086:" + pid if pid else "8086",
                    "props": {
                        "device-id": KBL_HD620_DEVICE_ID,
                        "AAPL,GfxYTile": "01000000",
                        "hda-gfx": "onboard-1",
                    },
                    "boot_args": [],
                    "why": "Skylake(gen6) 在 Sonoma 14+ 被移除原生驱动，仿冒 Kaby Lake HD 620（0x5916）获取 QE/CI 加速",
                })
            continue

        # ── AMD Lexa / Polaris 12 独显 → 仿冒 Baffin 67FF ──
        if vendor == "amd" and (
            pid in AMD_LEXA_IDS
            or _gpu_matches_by_name(gpu, ("rx 550", "rx550", "rx 540", "lexa"))
        ):
            target = pci_ids.SPOOF_GPU_IDS.get("1002-" + pid, "1002-67FF")
            target_pid = target.split("-")[-1]
            actions.append({
                "rule": "amd-lexa-spoof-device-id",
                "role": "dgpu",
                "path": DGPU_PATH,
                "device": "1002:" + pid if pid else "1002",
                "props": {
                    "device-id": _little_endian(target_pid),
                    "no-gfx-spoof": "01000000",
                    "hda-gfx": "onboard",
                    "model": "Radeon RX 550",
                },
                "boot_args": ["-radcodec"],
                "why": "RX 550 Lexa(Polaris 12) macOS 无原生驱动，仿冒 Baffin 67FF(RX 550 640SP/560) 并加 -radcodec 启用硬解",
            })
            continue

        # ── 通用仿冒表（STAY 引擎SpoofGPUIDs + QuickEFI spoofId，按 Device ID 全量匹配）──
        vid = "1002" if vendor == "amd" else ("8086" if vendor == "intel" else "")
        key = "{}-{}".format(vid, pid) if vid and pid else ""
        target = pci_ids.SPOOF_GPU_IDS.get(key)
        # Intel 核显的 ID 变体不在这里仿冒（交由 framebuffer/核显仿冒规则统一处理），
        # 通用表只对独立显卡生效，避免干扰核显 ig-platform-id 逻辑。
        is_intel_igpu = vendor == "intel" and (
            gpu.get("arch") in ("HD 5xx (Skylake)", "UHD 6xx", "UHD 7xx", "Iris Plus", "Xe", "Xe2", "Intel-Other")
            or any(k in str(gpu.get("name", "")).lower() for k in ("hd graphics", "uhd", "iris")))
        if target and target.upper() != key.upper() and not is_intel_igpu:
            target_pid = target.split("-")[-1]
            role = "dgpu"
            args = []
            if vendor == "amd":
                args.append("-radcodec")
                if key in ("1002-6610", "1002-682B", "1002-6837", "1002-683D", "1002-683F"):
                    args.append("radpg=15")
                if key in ("1002-67B0", "1002-67B1", "1002-67B8", "1002-6810", "1002-6811"):
                    args.append("-raddvi")
            actions.append({
                "rule": "pci-id-spoof-device-id",
                "role": role,
                "path": DGPU_PATH,
                "device": "{}:{}".format(vid, pid),
                "props": {
                    "device-id": _little_endian(target_pid),
                    "model": str(gpu.get("name") or ""),
                },
                "boot_args": args,
                "why": "该设备 ID 不在 macOS 原生支持表，按仿冒表映射为 {}(0x{})，让系统用同芯片受支持型号的驱动".format(target, target_pid),
            })
            continue

        # Intel 核显兜底（无 PID 老报告）：按名称识别 Skylake
        if vendor == "intel" and not pid and _gpu_matches_by_name(gpu, ("hd graphics 5", "hd 5", "iris 5", "iris pro 5", "p530", "p580")):
            if darwin >= 23:
                actions.append({
                    "rule": "skylake-spoof-device-id",
                    "role": "igpu",
                    "path": IGPU_PATH,
                    "device": "8086",
                    "props": {
                        "device-id": KBL_HD620_DEVICE_ID,
                        "AAPL,GfxYTile": "01000000",
                        "hda-gfx": "onboard-1",
                    },
                    "boot_args": [],
                    "why": "Skylake(gen6) 在 Sonoma 14+ 被移除原生驱动，仿冒 Kaby Lake HD 620（0x5916）获取 QE/CI 加速",
                })

    return actions


def boot_args(actions):
    """收集所有仿冒动作要求的 boot-args（去重保序）。"""
    result = []
    for action in actions or []:
        for item in action.get("boot_args", ()):
            if item and item not in result:
                result.append(item)
    return result
