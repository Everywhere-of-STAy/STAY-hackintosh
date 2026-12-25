from Scripts.datasets import cpu_data
from Scripts.datasets import gpu_data
from Scripts.datasets import os_data
from Scripts.datasets import pci_data
from Scripts.datasets import codec_layouts
from Scripts.extra_drivers import amd_gpu
from Scripts import utils
import re
import time


class CompatibilityChecker:
    def __init__(self):
        self.utils = utils.Utils()

    def _widest_compatibility(self, compatibilities):
        compatibilities = [
            compatibility for compatibility in compatibilities
            if compatibility and compatibility != (None, None)
        ]

        if not compatibilities:
            return (None, None)

        return (
            max(compatibilities, key=lambda compatibility: self.utils.parse_darwin_version(
                compatibility[0]))[0],
            min(compatibilities, key=lambda compatibility: self.utils.parse_darwin_version(
                compatibility[1]))[1]
        )

    def _restrict_native_compatibility(self, compatibility):
        max_version, min_version = compatibility

        if max_version is None:
            return

        if self.utils.parse_darwin_version(max_version) < self.utils.parse_darwin_version(self.max_native_macos_version):
            self.max_native_macos_version = max_version

        if self.utils.parse_darwin_version(min_version) > self.utils.parse_darwin_version(self.min_native_macos_version):
            self.min_native_macos_version = min_version

    def show_macos_compatibility(self, device_compatibility):
        if not device_compatibility:
            return "\033[90mUnchecked\033[0m"

        if not device_compatibility[0]:
            return "\033[0;31mUnsupported\033[0m"

        max_compatibility = self.utils.parse_darwin_version(
            device_compatibility[0])[0]
        min_compatibility = self.utils.parse_darwin_version(
            device_compatibility[-1])[0]
        max_version = self.utils.parse_darwin_version(
            os_data.get_latest_darwin_version())[0]
        min_version = self.utils.parse_darwin_version(
            os_data.get_lowest_darwin_version())[0]

        if max_compatibility == min_version:
            return "\033[1;36mMaximum support up to {}\033[0m".format(
                os_data.get_macos_name_by_darwin(device_compatibility[-1])
            )

        if min_version < min_compatibility or max_compatibility < max_version:
            return "\033[1;32m{} to {}\033[0m".format(
                os_data.get_macos_name_by_darwin(device_compatibility[-1]),
                os_data.get_macos_name_by_darwin(device_compatibility[0])
            )

        return "\033[1;36mUp to {}\033[0m".format(
            os_data.get_macos_name_by_darwin(device_compatibility[0])
        )

    def is_low_end_intel_cpu(self, processor_name):
        return any(cpu_branding in processor_name for cpu_branding in ("Celeron", "Pentium"))

    def check_cpu_compatibility(self):
        max_version = os_data.get_latest_darwin_version()
        min_version = os_data.get_lowest_darwin_version()

        cpu = self.hardware_report.get("CPU")
        # ARM（高通骁龙 SQ1/Snapdragon 等 Windows on ARM 设备）根本无法安装黑苹果。
        # 采集器已把这类机器的 Architecture 标为 ARM 且清空 SIMD；这里显式拦截，
        # 第三方报告即使没清 SIMD 也会被 Architecture 字段挡住。
        _arch = str(cpu.get("Architecture") or "").upper()
        is_arm = _arch.startswith("ARM") or _arch in ("AARCH64", "ARM64") or \
            any(t in (cpu.get("Processor Name") or "").lower()
                for t in ("snapdragon", "sq1", "sq2", "sq3", "qualcomm"))

        if is_arm or "SSE4" not in (cpu.get("SIMD Features") or ""):
            max_version = min_version = None
        else:
            if "SSE4.2" not in self.hardware_report.get("CPU").get("SIMD Features"):
                min_version = "18.0.0"
                if "SSE4.1" in self.hardware_report.get("CPU").get("SIMD Features"):
                    max_version = "21.99.99"

        self.hardware_report["CPU"]["Compatibility"] = (
            max_version, min_version)

        print("{}- {}: {}".format(" "*3, self.hardware_report.get("CPU").get("Processor Name"),
              self.show_macos_compatibility(self.hardware_report["CPU"].get("Compatibility"))))

        if max_version == min_version and max_version == None:
            print("")
            if is_arm:
                print("检测到 ARM 架构处理器（如高通骁龙 SQ1 / Snapdragon）。")
                print(
                    "macOS 黑苹果只能在 x86_64 平台上运行，ARM 设备无法安装 macOS，")
                print("本工具不支持 ARM 机器。")
            else:
                print("缺少必需的 SSE4.x 指令集。")
                print(
                    "Your CPU is not supported by macOS versions newer than Sierra (10.12).")
            print("")
            self.utils.request_input()
            self.utils.exit_program()

        self.max_native_macos_version = max_version
        self.min_native_macos_version = min_version

    def check_gpu_compatibility(self):
        if not self.hardware_report.get("GPU"):
            print("")
            print("未检测到显卡！")
            print(
                "Please make sure to export the hardware report with the GPU information")
            print("and try again.")
            print("")
            self.utils.request_input()
            self.utils.exit_program()

        for gpu_name, gpu_props in self.hardware_report["GPU"].items():
            # 报告可能来自手工编辑 / 第三方采集器，字段缺失时不能让整个分析崩在
            # 这里（界面只会显示一句 NoneType TypeError）。用空串兜底后继续走判定。
            gpu_props = gpu_props if isinstance(gpu_props, dict) else {}
            gpu_manufacturer = gpu_props.get("Manufacturer") or ""
            gpu_codename = gpu_props.get("Codename") or ""
            _device_id_raw = gpu_props.get("Device ID") or ""
            # 采集器给 "VVVV-DDDD"，第三方/手工报告可能给 "VVVV:DDDD" 或裸 "DDDD"。
            # 统一用 utils.pci_did 归一，裸 ID 不再被旧逻辑 [5:] 砍成空串。
            device_id = self.utils.pci_did(_device_id_raw)

            max_version = os_data.get_latest_darwin_version()
            min_version = os_data.get_lowest_darwin_version()
            ocl_patched_max_version = os_data.get_latest_darwin_version(
                include_beta=False)
            ocl_patched_min_version = "20.0.0"
            navi_requires_developer_mode = False

            if "Intel" in gpu_manufacturer:
                if device_id in gpu_data.IntelXeLPGDeviceIDs:
                    # Core Ultra 核显（Xe-LPG / Xe2 / Xe3，如 Y9000P 2025 的 275HX/7D67）：
                    # Apple 无原生驱动，WEX(WhateverXe) 官方明确不支持 Xe-LPG 及之后，
                    # WhateverGreen 也无加速能力。但机器能装 macOS 进桌面（固件基础显示），
                    # 不能判 (None,None) 中止安装——那是 2024+ 新机型的系统性误判。
                    # 加速只走实验性 WTLIntelGfx/XeGfx（作者声明有 kernel panic 风险），
                    # 提示在系统内驱动页给出，判定层这里给"基础显示可装"的宽松区间。
                    min_version = "20.0.0"
                elif device_id in gpu_data.WhateverXeDeviceIDs:
                    min_version = "20.0.0"
                elif device_id in gpu_data.IntelGPUDeviceIDs["Iron Lake"] and self.hardware_report.get("Motherboard").get("Platform") != "Desktop":
                    max_version = "17.99.99"
                elif device_id in gpu_data.IntelGPUDeviceIDs["Sandy Bridge"] and device_id not in ("0102", "0106", "010A"):
                    max_version = "17.99.99"
                elif device_id in gpu_data.IntelGPUDeviceIDs["Ivy Bridge"] and device_id not in ("0152", "0156"):
                    max_version = "20.99.99"
                elif device_id in gpu_data.IntelGPUDeviceIDs["Haswell"] | gpu_data.IntelGPUDeviceIDs["Broadwell"]:
                    max_version = "21.99.99"
                elif device_id in gpu_data.IntelGPUDeviceIDs["Skylake"] | gpu_data.IntelGPUDeviceIDs["Kaby Lake"] | gpu_data.IntelGPUDeviceIDs["Coffee Lake"]:
                    # 3E90/3E93/3E99/3E9C/3EA1/3EA4/9B21/9BA0/9BA2/9BA4/9BA5/9BA8/
                    # 9BAA/9BAB/9BAC 是 Coffee Lake UHD 610/620；config_prodigy.igpu_properties
                    # 明确给这批非原生 ID 注入 device-id=9B3E0000 走 WhateverGreen 仿冒，
                    # 这里若判 (None, None) 会让整台机器中止安装，仿冒路径永远走不到。
                    pass
                elif device_id in gpu_data.IntelGPUDeviceIDs["Ice Lake"]:
                    min_version = "19.4.0"
                elif device_id in gpu_data.IntelGPUDeviceIDs["Rocket Lake"]:
                    # 11 代桌面 UHD 750/770（4C80/4C8A/4C8B/4C8C/4C90/4C9A）：
                    # Apple 在 macOS 11.3（Darwin 20.4.0）加入原生支持，既不在
                    # WhateverXeDeviceIDs 也不在旧 Skylake/Kaby/Coffee 分支里，
                    # 旧逻辑会直接落到 else 判 (None,None) 中止安装。
                    min_version = "20.4.0"
                else:
                    max_version = min_version = None

                # config_prodigy.is_low_end_haswell_plus 会给 Haswell 及更新的 Celeron/Pentium
                # 注入 Ivy Bridge CPUID 并开 DummyPowerManagement；这里一刀切判不支持会
                # 让这条已存在的放行路径永远走不到。只有无 spoof 路径的老低端 CPU 才拒绝。
                _cpu = self.hardware_report.get("CPU") or {}
                _generations = cpu_data.IntelCPUGenerations
                _codename = _cpu.get("Codename")
                _low_end_spoofable = (
                    "SSE4.2" in (_cpu.get("SIMD Features") or "")
                    and _codename in _generations
                    and _generations.index(_codename) <= _generations.index("Haswell-EX")
                )
                if self.is_low_end_intel_cpu(_cpu.get("Processor Name") or "") and not _low_end_spoofable:
                    max_version = min_version = None
            elif "AMD" in gpu_manufacturer:
                # device ID 是硬件铁证；codename 只是采集器给的绰号，可能缺失或写成
                # "RX 6600 XT" / "Navi 23 XT" / "RDNA" 等非精确形式。旧逻辑只认 codename
                # 字符串，导致设备 ID 明确受支持（如 1002:731F 的 RX 5700 XT、1002:747E
                # 的 RX 7800 XT）一旦 codename 不精确就被判 Unsupported 并中止安装。
                # 这里用 device ID 区间兜底（与 STAY 引擎 AMD_DID_RANGE_ARCH 一致）：
                #   Navi 10/14/12 = 7310-731F / 7340-734F / 7360-736F
                #   Navi 21/22/23/24 = 73A0-73FF / 7420-743F
                #   Navi 31/32/33 (RDNA3) = 7448-745F / 7470-747F / 7480-749F
                # 型号名（report 的 gpu_name，如 "Radeon RX 5700 XT"）也纳入识别，
                # 因为采集器可能只给型号名而 codename 为空。
                _amd_did = None
                try:
                    _amd_did = int(device_id, 16)
                except (ValueError, TypeError):
                    pass
                _gpu_label = "{} {}".format(gpu_name, gpu_codename).lower()

                def _in(lo, hi):
                    return _amd_did is not None and lo <= _amd_did <= hi

                _navi1_id = _in(0x7310, 0x731F) or _in(0x7340, 0x734F) or _in(0x7360, 0x736F)
                _navi2_id = _in(0x73A0, 0x73FF) or _in(0x7420, 0x743F)
                _navi3_id = _in(0x7448, 0x745F) or _in(0x7470, 0x747F) or _in(0x7480, 0x749F)
                # RDNA4/Navi 4x（RX 9070/9060，1002:7550-756F / 7590-75AF）：与 amd_gpu.py
                # 的 1401 分类表一致，固件基础显示可安装可进桌面，不能判 (None,None) 中止安装。
                _navi4_id = _in(0x7550, 0x756F) or _in(0x7590, 0x75AF)
                # GCN 1-3 老卡区间（与 amd_gpu.py NATIVE_LEGACY 一致）。
                _gcn_legacy_id = (
                    _in(0x6600, 0x6667) or _in(0x6780, 0x679F) or _in(0x6800, 0x681F) or
                    _in(0x6820, 0x684F) or _in(0x67A0, 0x67BF) or _in(0x6900, 0x693F) or
                    _in(0x7300, 0x730F))
                # Radeon VII = Vega 20 = 1002:66A0，Apple 原生免驱（Mojave 起）。
                # 采集器给的 codename 可能为空或 "Radeon VII"，用 device ID 区间兜底。
                _vega20_id = _in(0x66A0, 0x66AF)
                # 型号名兜底：5700/5600/5500 (RDNA1)、Radeon VII (Vega 20)
                _navi1_name = ("5700" in _gpu_label or "5600 xt" in _gpu_label or "5500" in _gpu_label)
                _vega20_name = ("radeon vii" in _gpu_label or "vega 20" in _gpu_label)
                # AMD APU 核显与 RDNA 独显共用 "RDNA3/RDNA2" 代号，而 APU 的 PCI DID
                # （15BF/1681/1638/150E...）不在独显区间内。旧逻辑先命中 RDNA3/RDNA4
                # 分支：780M（1002:15BF）被当成 RX 7000 独显塞进 OCLP developer mode，
                # codename 为空时更直接判 (None,None) 中止安装。统一复用 amd_gpu._APUS
                # 的权威分类（与 kext_maestro 的 TurboAPU 分流同一张表），并把 APU
                # 分支提到所有独显分支之前。
                _amd_gpu_class = None
                if re.fullmatch(r"[0-9A-Fa-f]{4}", device_id):
                    _amd_gpu_class = amd_gpu.classify({"Device ID": "1002-" + device_id})
                _is_amd_apu = bool(
                    _amd_gpu_class and _amd_gpu_class[1] in (amd_gpu.APU_VEGA, amd_gpu.APU_RDNA)
                ) or gpu_props.get("Device Type") == "Integrated GPU"
                if _is_amd_apu:
                    # Apple 无原生驱动，但有 TurboAPU / Radeonized / nullarc 等路径，
                    # 固件基础显示可装可进桌面，不应判 (None,None) 中止安装。
                    min_version = "19.0.0"
                elif "Navi 2" in gpu_codename or _navi2_id:
                    if not "AVX2" in self.hardware_report.get("CPU").get("SIMD Features"):
                        max_version = "21.99.99"
                        ocl_patched_min_version = "22.0.0"
                        navi_requires_developer_mode = True
                    else:
                        _navi21 = ("Navi 21" in gpu_codename or _in(0x73A0, 0x73BF))
                        if _navi21:
                            min_version = "20.5.0"
                        elif (gpu_codename in ("Navi 23", "Navi 22") or
                              _in(0x73C0, 0x73FF) or _in(0x7420, 0x743F)):
                            min_version = "21.2.0"
                        else:
                            max_version = min_version = None
                elif ("Navi 1" in gpu_codename or _navi1_id or _navi1_name or
                      gpu_codename == "RDNA"):
                    # RDNA1/Navi 10/14：Apple 原生驱动（5700XT=731F 在 AMD_APPLE_ACCEL_IDS 内）。
                    # 采集器把 RX 5xxx 标成 "RDNA"，这里一并识别。
                    if not "AVX2" in self.hardware_report.get("CPU").get("SIMD Features"):
                        max_version = "21.99.99"
                        ocl_patched_min_version = "22.0.0"
                        navi_requires_developer_mode = True
                    min_version = "19.0.0"
                elif ("Vega 20" in gpu_codename or _vega20_id or _vega20_name):
                    # Radeon VII / Vega 20：Apple 原生免驱（Mojave 10.14.5 起）。
                    # 采集器给的 codename 常为空或型号名，用 device ID / 型号名兜底，
                    # 避免这张免驱卡被误判 Unsupported 并中止安装。
                    if not "AVX2" in self.hardware_report.get("CPU").get("SIMD Features"):
                        max_version = "21.99.99"
                        ocl_patched_min_version = "22.0.0"
                    min_version = "18.6.0"
                elif ("Vega 10" in gpu_codename or "Polaris" in gpu_codename or
                      "Baffin" in gpu_codename or "Ellesmere" in gpu_codename or
                      device_id in ("6995", "699F") or
                      _in(0x6860, 0x687F) or          # Vega 10 (RX Vega 56/64)
                      _in(0x67C0, 0x67FF) or          # Polaris 10/20/30 (RX 470-590)
                      _in(0x67E0, 0x67FF) or          # Polaris 11/21 (RX 460-560)
                      _in(0x6980, 0x699F) or          # Polaris 12 (RX 540-550)
                      _amd_did == 0x6FDF or           # Polaris 20 RX 580 2048SP
                      _in(0x66A0, 0x66AF) or          # Vega 20 (已被上面拦，兜底)
                      _in(0x69A0, 0x69AF)):           # Vega 12 Pro
                    # Polaris / Vega 10/12：Apple 原生免驱。
                    # 采集器 codename 常写成笼统的 "Polaris" 或干脆空，必需 device ID 兜底，
                    # 否则 RX 580 / Vega 56 这类经典免驱卡会被误判 Unsupported 中止安装。
                    if not "AVX2" in self.hardware_report.get("CPU").get("SIMD Features"):
                        max_version = "21.99.99"
                        ocl_patched_min_version = "22.0.0"
                    min_version = "17.0.0"
                elif ("Navi 3" in gpu_codename or "RDNA3" in gpu_codename.upper() or _navi3_id or
                      "Navi 4" in gpu_codename or "RDNA4" in gpu_codename.upper() or _navi4_id):
                    # RDNA3/Navi 3x（RX 7000 系）与 RDNA4/Navi 4x（RX 9000 系）：
                    # 无 Apple 原生驱动，基础显示可装可进桌面，走 OCLP 区间放行、不中止安装
                    # （amd_gpu.py 的 1401 分类表立场）。
                    ocl_patched_max_version = os_data.get_latest_darwin_version(include_beta=False)
                    ocl_patched_min_version = "22.0.0"
                    max_version = "21.99.99"
                    navi_requires_developer_mode = True
                elif (self.utils.contains_any(gpu_data.AMDCodenames, gpu_codename) or
                      _gcn_legacy_id):
                    # GCN 1-3 老卡（Tahiti/Pitcairn/CapeVerde/Hawaii/Tonga/Fiji/…）：
                    # amd_gpu.py 标 NATIVE_LEGACY——老 macOS 原生支持，新 macOS 走基础显示。
                    # 用 device ID 区间兜底，避免 codename 为空时被误判中止安装。
                    max_version = "21.99.99"
                else:
                    max_version = min_version = None
            elif "NVIDIA" in gpu_manufacturer:
                if "Kepler" in gpu_codename:
                    max_version = "20.99.99"
                elif gpu_codename in ("Pascal", "Maxwell", "Fermi", "Tesla"):
                    max_version = "17.99.99"
                    min_version = "17.0.0"
                elif device_id in gpu_data.NvidiaSupportedDeviceIDs:
                    min_version = "24.0.0"
                else:
                    max_version = min_version = None

            # 空 Monitor 段时 all() 恒真，不能据此断言「所有显示器都是 VGA」而判不支持。
            if (max_version == min_version and max_version == None) or \
                ("Intel" in gpu_manufacturer and device_id.startswith(("01", "04", "0A", "0C", "0D")) and
                 self.hardware_report.get("Monitor") and
                 all(monitor_info.get("Connector Type") == "VGA" and monitor_info.get("Connected GPU", gpu_name) == gpu_name for monitor_name, monitor_info in self.hardware_report.get("Monitor", {}).items())):
                gpu_props["Compatibility"] = (None, None)
            else:
                gpu_props["Compatibility"] = (max_version, min_version)
                if self.utils.parse_darwin_version(max_version) < self.utils.parse_darwin_version(ocl_patched_max_version):
                    gpu_props["OCLP Compatibility"] = (ocl_patched_max_version, ocl_patched_min_version if self.utils.parse_darwin_version(
                        ocl_patched_min_version) > self.utils.parse_darwin_version("{}.{}.{}".format(int(max_version[:2]) + 1, 0, 0)) else "{}.{}.{}".format(int(max_version[:2]) + 1, 0, 0))

            print("{}- {}: {}".format(" "*3, gpu_name,
                  self.show_macos_compatibility(gpu_props.get("Compatibility"))))

            if "OCLP Compatibility" in gpu_props:
                print("{}- OCLP Compatibility{}: {}".format(" "*6, " (requires developer mode)" if navi_requires_developer_mode else "",
                      self.show_macos_compatibility(gpu_props.get("OCLP Compatibility"))))
            connected_monitors = []
            for monitor_name, monitor_info in self.hardware_report.get("Monitor", {}).items():
                if monitor_info.get("Connected GPU") == gpu_name:
                    connected_monitors.append("{} ({})".format(
                        monitor_name, monitor_info.get("Connector Type")))
                    if "Intel" in gpu_manufacturer and device_id.startswith(("01", "04", "0A", "0C", "0D")):
                        if monitor_info.get("Connector Type") == "VGA":
                            connected_monitors[-1] = "\033[0;31m{}{}\033[0m".format(
                                connected_monitors[-1][:-1], ", unsupported)")
            if connected_monitors:
                print("{}- Connected Monitor{}: {}".format(" "*6,
                      "s" if len(connected_monitors) > 1 else "", ", ".join(connected_monitors)))

        for gpu_props in self.hardware_report["GPU"].values():
            if not gpu_props.get("OCLP Compatibility"):
                continue
            max_version, min_version = gpu_props["OCLP Compatibility"]
            if self.ocl_patched_macos_version:
                min_version = min(
                    min_version, self.ocl_patched_macos_version[1], key=self.utils.parse_darwin_version)
            self.ocl_patched_macos_version = (max_version, min_version)

        gpu_compatibility = self._widest_compatibility(
            gpu_props.get("Compatibility")
            for gpu_props in self.hardware_report.get("GPU").values()
        )

        if gpu_compatibility == (None, None):
            print("")
            print("没有受支持的显卡，无法安装 macOS。")
            print(
                "Please do NOT spam my inbox or issue tracker about this issue anymore!")
            print("")
            self.utils.request_input()
            self.utils.exit_program()

        self._restrict_native_compatibility(gpu_compatibility)

    def check_sound_compatibility(self):
        for audio_device, audio_props in self.hardware_report.get("Sound", {}).items():
            codec_id = str(audio_props.get("Device ID") or "")

            max_version = min_version = None

            if "USB" in str(audio_props.get("Bus Type") or "") or \
                    codec_id.startswith("1002") or \
                    codec_id.startswith("8086") and not codec_id in pci_data.IntelSSTIDs or \
                    codec_id in codec_layouts.data:
                max_version, min_version = os_data.get_latest_darwin_version(
                ), os_data.get_lowest_darwin_version()

            audio_props["Compatibility"] = (max_version, min_version)

            print("{}- {}: {}".format(" "*3, audio_device,
                  self.show_macos_compatibility(audio_props.get("Compatibility"))))

            audio_endpoints = audio_props.get("Audio Endpoints")
            if audio_endpoints:
                print("{}- Audio Endpoint{}: {}".format(" "*6,
                      "s" if len(audio_endpoints) > 1 else "", ", ".join(audio_endpoints)))

    def check_biometric_compatibility(self):
        print(
            "   \033[1;93mNote:\033[0m Biometric authentication in macOS requires Apple T2 Chip,")
        print("     which is not available for Hackintosh systems.")
        print("")
        for biometric_device, biometric_props in self.hardware_report.get("Biometric", {}).items():
            biometric_props["Compatibility"] = (None, None)
            print("{}- {}: {}".format(" "*3, biometric_device,
                  self.show_macos_compatibility(biometric_props.get("Compatibility"))))

    def check_network_compatibility(self):
        for device_name, device_props in self.hardware_report.get("Network", {}).items():
            bus_type = str(device_props.get("Bus Type") or "")
            device_id = str(device_props.get("Device ID") or "")

            max_version = os_data.get_latest_darwin_version()
            min_version = os_data.get_lowest_darwin_version()
            ocl_patched_max_version = os_data.get_latest_darwin_version(
                include_beta=False)
            ocl_patched_min_version = "20.0.0"

            if device_id in pci_data.AtherosWiFiIDs[:8]:
                max_version = "17.99.99"
            elif device_id in pci_data.AtherosWiFiIDs[8:]:
                max_version = "20.99.99"
            elif device_id in pci_data.rtw89WiFiIDs:
                max_version = "22.99.99"
                ocl_patched_min_version = "23.0.0"
            elif device_id in pci_data.MediaTekWiFiIDs:
                # MT792x（含 R9000P 2022 的 14C3-0616）：Tahoe 26 有原生 Wi-Fi 菜单驱动
                # （Dino-VN/MtkWireless，见可选驱动层 wifi.py），引擎本身不注入 kext。
                # 不阻塞安装，兼容性按全区间显示，驱动由「网卡驱动」页单独指引。
                min_version = "19.0.0"
            elif device_id in pci_data.IntelI22XIDs:
                min_version = "19.0.0"
            elif device_id in pci_data.AquantiaAqtionIDs:
                min_version = "21.0.0"

            if device_id in set(pci_data.EthernetIDs) | set(pci_data.WirelessUSBIDs):
                device_props["Compatibility"] = (max_version, min_version)
            elif device_id in pci_data.WirelessCardIDs:
                if device_id in pci_data.AtherosWiFiIDs[:8] or device_id in pci_data.rtw89WiFiIDs:
                    device_props["OCLP Compatibility"] = (
                        ocl_patched_max_version, ocl_patched_min_version)
                    self.ocl_patched_macos_version = (ocl_patched_max_version, self.ocl_patched_macos_version[-1] if self.ocl_patched_macos_version and self.utils.parse_darwin_version(
                        self.ocl_patched_macos_version[-1]) < self.utils.parse_darwin_version(device_props.get("OCLP Compatibility")[-1]) else device_props.get("OCLP Compatibility")[-1])
                device_props["Compatibility"] = (max_version, min_version)
            elif bus_type.startswith("PCI"):
                device_props["Compatibility"] = (None, None)

            print("{}- {}: {}".format(" "*3, device_name,
                  self.show_macos_compatibility(device_props.get("Compatibility"))))

            if "OCLP Compatibility" in device_props:
                print("{}- OCLP Compatibility: {}".format(" "*6,
                      self.show_macos_compatibility(device_props.get("OCLP Compatibility"))))

    def check_storage_compatibility(self):
        if not self.hardware_report.get("Storage Controllers"):
            print("")
            print("未检测到存储控制器！")
            print(
                "Please make sure to export the hardware report with the storage controller information")
            print("and try again.")
            print("")
            self.utils.request_input()
            self.utils.exit_program()

        storage_controllers = {
            controller_name: controller_props
            for controller_name, controller_props in self.hardware_report["Storage Controllers"].items()
            if controller_props.get("Bus Type") == "PCI" and controller_props.get("Disk Drives")
        }

        for controller_name, controller_props in storage_controllers.items():

            device_id = controller_props.get("Device ID")
            subsystem_id = controller_props.get("Subsystem ID", "0"*8)

            max_version = os_data.get_latest_darwin_version()
            min_version = os_data.get_lowest_darwin_version()

            if device_id in pci_data.IntelVMDIDs:
                print("")
                print("macOS 不支持 Intel VMD 控制器。")
                print(
                    "Please disable Intel VMD in the BIOS settings and try again with new hardware report.")
                print("")
                self.utils.request_input()
                self.utils.exit_program()

            unsupported_subsystem_ids = pci_data.UnsupportedNVMeSSDIDs.get(
                device_id)
            if unsupported_subsystem_ids and subsystem_id in unsupported_subsystem_ids:
                max_version = min_version = None
            elif device_id == "1C5C-174A":
                min_version = "20.0.0"

            controller_props["Compatibility"] = (max_version, min_version)

            print("{}- {}: {}".format(" "*3, controller_name,
                  self.show_macos_compatibility(controller_props.get("Compatibility"))))

        storage_compatibility = self._widest_compatibility(
            controller_props.get("Compatibility")
            for controller_props in storage_controllers.values()
        )

        if storage_controllers and storage_compatibility == (None, None):
            print("")
            print("未找到兼容 macOS 的存储控制器！")
            print("请考虑更换兼容的 NVMe 固态硬盘。")
            print(
                "Western Digital NVMe SSDs are generally recommended for good macOS compatibility.")
            print("")
            self.utils.request_input()
            self.utils.exit_program()

        if storage_controllers:
            self._restrict_native_compatibility(storage_compatibility)

    def check_bluetooth_compatibility(self):
        for bluetooth_name, bluetooth_props in self.hardware_report.get("Bluetooth", {}).items():
            device_id = bluetooth_props.get("Device ID")

            max_version = os_data.get_latest_darwin_version()
            min_version = os_data.get_lowest_darwin_version()

            if device_id in pci_data.AtherosBluetoothIDs:
                max_version = "20.99.99"
            elif device_id in pci_data.BluetoothIDs:
                pass
            else:
                max_version = min_version = None

            bluetooth_props["Compatibility"] = (max_version, min_version)

            print("{}- {}: {}".format(" "*3, bluetooth_name,
                  self.show_macos_compatibility(bluetooth_props.get("Compatibility"))))

    def check_sd_controller_compatibility(self):
        for controller_name, controller_props in self.hardware_report.get("SD Controller", {}).items():
            device_id = controller_props.get("Device ID")

            max_version = os_data.get_latest_darwin_version()
            min_version = os_data.get_lowest_darwin_version()

            if not device_id in pci_data.RealtekCardReaderIDs:
                max_version = min_version = None

            controller_props["Compatibility"] = (max_version, min_version)

            print("{}- {}: {}".format(" "*3, controller_name,
                  self.show_macos_compatibility(controller_props.get("Compatibility"))))

    def get_suggested_macos_version(self):
        suggested_macos_version = self.max_native_macos_version

        for device_type in ("GPU", "Network", "Bluetooth", "SD Controller"):
            for device_props in self.hardware_report.get(device_type, {}).values():
                compatibility = device_props.get("Compatibility", (None, None))
                if compatibility == (None, None):
                    continue

                if device_type == "GPU" and device_props.get("Device Type") == "Integrated GPU":
                    device_id = self.utils.pci_did(device_props.get("Device ID"))

                    # AMD APU 的兼容区间已由 check_gpu_compatibility 按 TurboAPU /
                    # Radeonized / nullarc 路径给出（macOS 13–26），这里再一刀切压回
                    # Ventura 22.99.99 会与 APU 自身 (25.99.99, 19.0.0) 以及独显
                    # min_version=24.0.0 矛盾，给出连独显都装不了的矛盾建议。
                    if device_id.startswith(("59", "87C0")):
                        suggested_macos_version = "22.99.99"
                    elif device_id.startswith(("09", "19")):
                        suggested_macos_version = "21.99.99"

                if self.utils.parse_darwin_version(suggested_macos_version) > self.utils.parse_darwin_version(compatibility[0]):
                    suggested_macos_version = compatibility[0]

        while "Beta" in os_data.get_macos_name_by_darwin(suggested_macos_version):
            suggested_macos_version = "{}{}".format(
                int(suggested_macos_version[:2]) - 1, suggested_macos_version[2:])

        return suggested_macos_version

    def check_compatibility(self, hardware_report):
        # 报告可能来自手工编辑或第三方采集器：缺基础段时不能让下游的
        # .get("CPU").get(...) 链式取值崩在 NoneType 上（界面只会显示 TypeError）。
        # 补齐为空 dict，判定逻辑照常推进，只是把该设备当作无兼容信息。
        for section in ("CPU", "Motherboard", "GPU", "Sound", "Network", "Bluetooth",
                        "BIOS", "Input", "USB Controllers", "Monitor", "Camera",
                        "Storage Controllers", "SD Controller", "Biometric"):
            if not isinstance(hardware_report.get(section), dict):
                hardware_report[section] = {}
        # CPU 段内字段缺失同样会让 in / 字符串操作崩在 None 上。
        hardware_report["CPU"].setdefault("SIMD Features", "")
        hardware_report["CPU"].setdefault("Processor Name", "")
        self.hardware_report = hardware_report
        self.ocl_patched_macos_version = None

        self.utils.head("兼容性检查")
        print("")
        print("正在检查以下设备与 macOS 的兼容性：")
        print("")

        steps = [
            ('CPU', self.check_cpu_compatibility),
            ('GPU', self.check_gpu_compatibility),
            ('Sound', self.check_sound_compatibility),
            ('Biometric', self.check_biometric_compatibility),
            ('Network', self.check_network_compatibility),
            ('Storage Controllers', self.check_storage_compatibility),
            ('Bluetooth', self.check_bluetooth_compatibility),
            ('SD Controller', self.check_sd_controller_compatibility)
        ]

        index = 0
        for device_type, function in steps:
            if self.hardware_report.get(device_type):
                index += 1
                print("{}. {}:".format(index, device_type))
                time.sleep(0.25)
                function()

        print("")
        self.utils.request_input()

        return (
            hardware_report,
            (self.min_native_macos_version, self.max_native_macos_version),
            self.ocl_patched_macos_version,
            self.get_suggested_macos_version()
        )
