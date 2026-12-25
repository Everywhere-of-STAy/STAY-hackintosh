from Scripts.datasets import cpu_data
from Scripts.datasets import gpu_data
from Scripts.datasets import kext_data
from Scripts.datasets import os_data
from Scripts.datasets import pci_data
from Scripts.datasets import codec_layouts
from Scripts.extra_drivers import amd_gpu
from Scripts import utils
import re
import copy
import os
import shutil

try:
    long
    unicode
except NameError:
    long = int
    unicode = str


class KextMaestro:
    def __init__(self):
        self.utils = utils.Utils()
        self._forced_off_kexts = set()
        self.matching_keys = [
            "IOPCIMatch",
            "IONameMatch",
            "IOPCIPrimaryMatch",
            "idProduct",
            "idVendor",
            "HDAConfigDefault"
        ]
        self.ock_files_dir = os.path.join(os.path.dirname(
            os.path.dirname(os.path.realpath(__file__))), "OCK_Files")
        self.kexts = [copy.copy(kext) for kext in kext_data.kexts]

    def extract_pci_id(self, kext_path):
        if not os.path.exists(kext_path):
            return []

        plist_path = os.path.join(kext_path, "Contents", "Info.plist")
        plist_data = self.utils.read_file(plist_path)

        pci_ids = []

        for personality_name, properties in plist_data.get("IOKitPersonalities", {}).items():
            matching_keys = [
                key for key in self.matching_keys if key in properties]

            if not matching_keys:
                continue

            match_key = matching_keys[0]

            if match_key in ["IOPCIMatch", "IOPCIPrimaryMatch"]:
                pci_list = properties[match_key].split(" ")
                for pci_id in pci_list:
                    vendor_id = pci_id[-4:]
                    device_id = pci_id[2:6]
                    pci_ids.append(
                        "{}-{}".format(vendor_id, device_id).upper())
            elif match_key == "IONameMatch":
                for pci_id in properties[match_key]:
                    vendor_id = pci_id[3:7]
                    device_id = pci_id.split(",")[1].zfill(4)
                    pci_ids.append(
                        "{}-{}".format(vendor_id, device_id).upper())
            elif match_key == "idProduct":
                vendor_id = self.utils.int_to_hex(
                    properties["idVendor"]).zfill(4)
                device_id = self.utils.int_to_hex(
                    properties["idProduct"]).zfill(4)
                pci_ids.append("{}-{}".format(vendor_id, device_id).upper())
            elif match_key == "HDAConfigDefault":
                for codec_layout in properties[match_key]:
                    codec_id = self.utils.int_to_hex(
                        codec_layout.get("CodecID")).zfill(8)
                    pci_ids.append("{}-{}".format(codec_id[:4], codec_id[-4:]))
                pci_ids = sorted(list(set(pci_ids)))

        return pci_ids

    def is_intel_hedt_cpu(self, processor_name, cpu_codename):
        # Gulftown / Bloomfield 的 Core i7-9x0X 型号名无 "Xeon"，
        # 须先于 [66:] 分支判定，否则会被误判为 False。
        if cpu_codename in {"Gulftown", "Bloomfield"}:
            return True

        if cpu_codename in cpu_data.IntelCPUGenerations[45:66]:
            return cpu_codename.endswith(("-X", "-P", "-W", "-E", "-EP", "-EX"))

        if cpu_codename in cpu_data.IntelCPUGenerations[66:]:
            return "Xeon" in processor_name

        return False

    def is_kext_compatible(self, kext, target_darwin_version):
        return self.utils.parse_darwin_version(kext.min_darwin_version) <= self.utils.parse_darwin_version(target_darwin_version) <= self.utils.parse_darwin_version(kext.max_darwin_version)

    def get_kext_status(self, kext, target_darwin_version):
        if kext.required:
            return "required"

        if self.is_kext_compatible(kext, target_darwin_version):
            return "selected" if kext.checked else "available"

        if kext.checked:
            return "force_loaded"

        if kext.allow_force_load:
            return "force_available"

        if self.utils.parse_darwin_version(target_darwin_version) > self.utils.parse_darwin_version(kext.max_darwin_version):
            return "not_needed"

        return "requires_newer"

    def check_kext(self, index, target_darwin_version, force_load=False, checking=None):
        if index is None or not 0 <= index < len(self.kexts):
            return False

        kext = self.kexts[index]
        checking = checking or set()

        # 精确定制 USB 时通用映射驱动属于硬排除项，依赖补全也不能把它勾回来。
        if kext.name in self._forced_off_kexts:
            return False

        if kext.checked:
            return True

        if index in checking:
            return True

        if not self.is_kext_compatible(kext, target_darwin_version) and not (force_load and kext.allow_force_load):
            return False

        checking.add(index)
        for requires_kext_name in kext.requires_kexts:
            requires_kext_index = kext_data.kext_index_by_name.get(
                requires_kext_name)
            if not self.check_kext(requires_kext_index, target_darwin_version, force_load, checking):
                checking.remove(index)
                return False
        checking.remove(index)

        kext.checked = True

        if kext.conflict_group_id:
            for other_index, other_kext in enumerate(self.kexts):
                if other_kext.conflict_group_id == kext.conflict_group_id and other_kext.name != kext.name:
                    self.uncheck_kext(other_index)

        return True

    def select_required_kexts(self, hardware_report, macos_version, needs_oclp, acpi_patches, skip_kexts=None):
        # skip_kexts：本工具开启精确定制 USB 后传入的通用映射驱动黑名单。
        # 这些驱动不再被默认勾选，也不会被依赖补全重新勾回来。
        skip_kexts = set(skip_kexts or ())
        self._forced_off_kexts = skip_kexts

        self.utils.head("选择所需内核驱动")
        print("")
        print("正在匹配所需内核驱动…")

        for kext in self.kexts:
            kext.checked = bool(kext.required and kext.name not in skip_kexts)

        selected_kexts = []  # UTB 系列已移除：USB 端口由自研精确映射生成，不再勾选通用映射驱动

        if "Intel" in hardware_report.get("CPU").get("Manufacturer"):
            selected_kexts.extend(("SMCProcessor", "SMCSuperIO"))

        if "Laptop" in hardware_report.get("Motherboard").get("Platform") and not "SURFACE" in hardware_report.get("Motherboard").get("Name"):
            selected_kexts.append("SMCBatteryManager")
            if "DELL" in hardware_report.get("Motherboard").get("Name"):
                selected_kexts.append("SMCDellSensors")
            selected_kexts.append("SMCLightSensor")

        if not (" Core" in hardware_report.get("CPU").get("Processor Name") and
                hardware_report.get("CPU").get("Codename") in cpu_data.IntelCPUGenerations[28:]) or \
                self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("23.0.0"):
            selected_kexts.append("RestrictEvents")

        if any(codec_properties.get("Device ID") in codec_layouts.data for codec_properties in hardware_report.get("Sound", {}).values()):
            # macOS 26 (Darwin 25+) 音频走 SimpleHDA：它自带原版 AppleHDA 恢复，
            # v1.0.3 起不再需要 AppleALC.kext，且兼容旧的 alcid= / layout-id。
            # 两者同时加载会重复注入 AppleHDA，故 Tahoe 只装 SimpleHDA。
            if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("25.0.0"):
                selected_kexts.append("SimpleHDA")
            else:
                selected_kexts.append("AppleALC")

        # AppleMCEReporterDisabler 用于多路 / HEDT / AMD 平台禁用 MCE 报告。
        # 原 `Codename in IntelCPUGenerations[:4]` 照搬上游"从老到新"切片，
        # 在本项目"从新到老"列表里实际命中 Arrow Lake 消费级 CPU，会误装。
        # 改用 HEDT 语义判定，与多路条件合并，杜绝列表下标漂移。
        if "AMD" in hardware_report.get("CPU").get("Manufacturer") and self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("21.4.0") or \
                int(hardware_report.get("CPU").get("CPU Count")) > 1 and self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("19.0.0") or \
                self.is_intel_hedt_cpu(hardware_report.get("CPU").get("Processor Name"),
                                       hardware_report.get("CPU").get("Codename")):
            selected_kexts.append("AppleMCEReporterDisabler")

        if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("22.0.0") and not "AVX2" in hardware_report.get("CPU").get("SIMD Features"):
            selected_kexts.append("CryptexFixup")

        # 1401 arrow-lake-ctr：Arrow Lake 桌面加载 CpuTopologyRebuild 会在
        # "PCI configuration end" 后卡死；能装起 macOS 15/26 的 225F 实测配置
        # 不加载它。笔记本固件常隐藏超线程/E 核开关，仍保留该 kext 做软件重映射。
        _cpr_codename = str(hardware_report.get("CPU").get("Codename") or "")
        _cpr_name = str(hardware_report.get("CPU").get("Processor Name") or "")
        _cpr_laptop = hardware_report.get("Motherboard").get("Platform") == "Laptop"
        _cpr_arrow_desktop = (
            "Arrow Lake" in _cpr_codename
            or (not _cpr_codename and re.search(r"Core\(TM\) Ultra [3579] 2\d\d(?:K|KF|F|T|H|HX|U)?(?: Plus)?\b(?!V)", _cpr_name))
        ) and not _cpr_laptop
        if "Lunar Lake" not in _cpr_codename and \
            "Meteor Lake" not in _cpr_codename and \
            not _cpr_arrow_desktop and \
            _cpr_codename in cpu_data.IntelCPUGenerations[:20] and \
                int(hardware_report.get("CPU").get("Core Count")) > 6:
            selected_kexts.append("CpuTopologyRebuild")

        if self.is_intel_hedt_cpu(hardware_report.get("CPU").get("Processor Name"), hardware_report.get("CPU").get("Codename")):
            selected_kexts.append("CpuTscSync")

        for bluetooth_name, bluetooth_props in hardware_report.get("Bluetooth", {}).items():
            usb_id = bluetooth_props.get("Device ID")

            if usb_id in pci_data.AtherosBluetoothIDs:
                selected_kexts.extend(("Ath3kBT", "Ath3kBTInjector"))
            elif usb_id in pci_data.BroadcomBluetoothIDs:
                selected_kexts.extend(("BrcmFirmwareData", "BrcmPatchRAM2",
                                      "BrcmPatchRAM3", "BrcmBluetoothInjector", "BlueToolFixup"))
            elif usb_id in pci_data.IntelBluetoothIDs:
                selected_kexts.extend(
                    ("IntelBluetoothFirmware", "IntelBTPatcher", "IntelBluetoothInjector", "BlueToolFixup"))
            elif usb_id in pci_data.RealtekBluetoothIDs:
                selected_kexts.extend(
                    ("RealtekBluetoothFirmware", "BlueToolFixup"))
            elif usb_id == pci_data.BluetoothIDs[-1]:
                selected_kexts.append("BlueToolFixup")

        for network_name, network_props in hardware_report.get("Network", {}).items():
            device_id = network_props.get("Device ID")

            if device_id in pci_data.BroadcomWiFiIDs and self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("23.0.0") and needs_oclp:
                selected_kexts.append("IOSkywalkFamily")
                if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("25.0.0"):
                    selected_kexts.append("AirPortBrcmNIC-Tahoe")

            if device_id in pci_data.BroadcomWiFiIDs[:15]:
                selected_kexts.append("AirportBrcmFixup")
            elif device_id == pci_data.BroadcomWiFiIDs[15] and self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("19.0.0"):
                selected_kexts.append("AirportBrcmFixup")
            elif device_id in pci_data.BroadcomWiFiIDs[16:18] and self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("20.0.0"):
                selected_kexts.append("AirportBrcmFixup")
            elif device_id in pci_data.IntelWiFiIDs:
                print("\n*** Found {} is Intel WiFi device.".format(network_name))
                print("")
                darwin_major = self.utils.parse_darwin_version(macos_version)[0]
                # 只列当前 macOS 真正兼容的驱动：老 AirportItlwm 在 kext_data 里
                # 限到 Darwin 24（Sequoia），Tahoe 25+ 自动排除，避免开机初始化
                # 阶段"提前上车"导致 kernel panic（群友 Tahoe + AX211 实测）。
                wifi_options = [
                    name for name in ("ForbiddenItlwm", "AirportItlwm", "itlwm")
                    if self.is_kext_compatible(
                        self.kexts[kext_data.kext_index_by_name[name]], macos_version)
                ] or ["itlwm"]
                native_fork_available = "ForbiddenItlwm" in wifi_options
                print("\033[1;93mNote:\033[0m Intel WiFi compatible kexts on {}:".format(
                    os_data.get_macos_name_by_darwin(macos_version)))
                for _idx, _name in enumerate(wifi_options, 1):
                    print("{}. \033[1m{}\033[0m".format(_idx, _name))
                print("")
                # 优先推荐带原生 Wi-Fi 菜单的 ForbiddenItlwm；没有则退回 itlwm。
                recommended_option = 1 if native_fork_available else len(wifi_options)
                choice = self.utils.request_input("Select Intel Wi-Fi kext (default: {}): ".format(
                    wifi_options[recommended_option - 1])).strip() or str(recommended_option)
                if not choice.isdigit() or not 1 <= int(choice) <= len(wifi_options):
                    choice = str(recommended_option)
                selected_name = wifi_options[int(choice) - 1]
                selected_kexts.append(selected_name)
                if selected_name == "ForbiddenItlwm":
                    selected_kexts.append("BTLEAdvFixup")
                elif selected_name == "AirportItlwm" and darwin_major >= 24:
                    needs_oclp = True
                    selected_kexts.append("IOSkywalkFamily")
            elif device_id in pci_data.AtherosWiFiIDs[:8]:
                selected_kexts.append("corecaptureElCap")
                if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("25.0.0"):
                    selected_kexts.append("AirPortAtheros40-Tahoe")
                if self.utils.parse_darwin_version(macos_version) > self.utils.parse_darwin_version("20.99.99"):
                    selected_kexts.append("AMFIPass")
            elif device_id in pci_data.rtw88WiFiIDs:
                selected_kexts.append("Feixiao")
            elif device_id in pci_data.rtw89WiFiIDs:
                selected_kexts.append("AirPort_RTW89")
                if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("23.0.0"):
                    needs_oclp = True
                    selected_kexts.append("IOSkywalkFamily")
            elif device_id in pci_data.IntelI22XIDs:
                selected_kexts.append("AppleIGC")
            elif device_id in pci_data.AtherosE2200IDs:
                selected_kexts.append("AtherosE2200Ethernet")
            elif device_id in pci_data.IntelMausiIDs:
                selected_kexts.append("IntelMausiEthernet")
            elif device_id in pci_data.RealtekRTL8100IDs:
                selected_kexts.append("RealtekRTL8100")
            elif device_id in pci_data.RealtekRTL8111IDs:
                selected_kexts.append("RealtekRTL8111")
            elif device_id in pci_data.AppleIGBIDs:
                selected_kexts.append("AppleIGB")
            elif device_id in pci_data.BroadcomBCM57XXIDs:
                selected_kexts.append("CatalinaBCM5701Ethernet")
            elif device_id in pci_data.IntelX500IDs:
                selected_kexts.append("IntelLucy")
            elif device_id in pci_data.RealtekRTL812xIDs:
                selected_kexts.append("RTL812xLucy")

        # 空 Network 段时 all() 恒真，不能据此判定「全是 USB 网卡」。
        if hardware_report.get("Network") and all(network_props.get("Bus Type") == "USB" for network_props in hardware_report.get("Network", {}).values()):
            selected_kexts.append("NullEthernet")

        if "Laptop" in hardware_report.get("Motherboard").get("Platform"):
            if "SURFACE" in hardware_report.get("Motherboard").get("Name"):
                selected_kexts.append("BigSurface")
            else:
                if "ASUS" in hardware_report.get("Motherboard").get("Name"):
                    selected_kexts.append("AsusSMC")
                selected_kexts.append("BrightnessKeys")

                for device_name, device_props in hardware_report.get("Input").items():
                    if not device_props.get("Device"):
                        continue

                    device_id = device_props.get("Device")
                    idx = None
                    if device_id in pci_data.InputIDs:
                        idx = pci_data.InputIDs.index(device_id)

                    if "PS/2" in device_props.get("Device Type", "None"):
                        selected_kexts.append("VoodooPS2Controller")
                        if device_id.startswith("SYN"):
                            selected_kexts.append("VoodooRMI")
                        elif idx is not None and 75 < idx < 79:
                            selected_kexts.append("VoodooSMBus")
                    if "I2C" in device_props.get("Device Type", "None"):
                        selected_kexts.append("VoodooI2CHID")
                        if idx is not None:
                            if idx < 76:
                                selected_kexts.append("AlpsHID")
                            elif 78 < idx:
                                selected_kexts.append("VoodooRMI")

        for device_name, device_info in hardware_report.get("System Devices", {}).items():
            if device_info.get("Bus Type") == "ACPI" and device_info.get("Device") in pci_data.YogaHIDs:
                selected_kexts.append("YogaSMC")

        if any(patch.checked for patch in acpi_patches if patch.name == "BATP"):
            selected_kexts.append("ECEnabler")

        for controller_name, controller_props in hardware_report.get("SD Controller", {}).items():
            if controller_props.get("Device ID") in pci_data.RealtekCardReaderIDs:
                if controller_props.get("Device ID") in pci_data.RealtekCardReaderIDs[5:]:
                    selected_kexts.append("Sinetek-rtsx")
                else:
                    selected_kexts.append("RealtekCardReader")

        for controller_name, controller_props in hardware_report.get("Storage Controllers", {}).items():
            if controller_props.get("Device ID") == "1C5C-174A":
                selected_kexts.append("PC711Probe")

            if "NVMe" in controller_name or "NVM Express" in controller_name:
                selected_kexts.append("NVMeFix")
            elif not "AHCI" in controller_name or "AMD" in hardware_report.get("CPU").get("Manufacturer"):
                if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("20.0.0"):
                    if controller_props.get("Device ID") in pci_data.UnsupportedSATAControllerIDs:
                        selected_kexts.append("CtlnaAHCIPort")
                else:
                    if controller_props.get("Device ID") in pci_data.UnsupportedSATAControllerIDs[15:]:
                        selected_kexts.append("SATA-unsupported")

        for controller_name, controller_props in hardware_report.get("USB Controllers").items():
            device_id = controller_props.get("Device ID")
            subsystem_id = controller_props.get("Subsystem ID", "0"*8)
            unsupported_controller = next(
                (controller for controller in pci_data.UnsupportedUSBControllerIDs if device_id == controller[0]), None)

            if unsupported_controller:
                subsystem_ids = unsupported_controller[1]

                if len(subsystem_ids) > 0 and subsystem_id not in subsystem_ids:
                    continue

                if device_id.startswith("1022"):
                    if "Laptop" in hardware_report.get("Motherboard").get("Platform"):
                        selected_kexts.append("GenericUSBXHCI")
                else:
                    selected_kexts.append("XHCI-unsupported")

        _cpu_code = str(hardware_report.get("CPU").get("Codename") or "")
        if "Sandy Bridge" in _cpu_code:
            selected_kexts.append("ASPP-Override")

        if "Sandy Bridge" in _cpu_code or "Ivy Bridge" in _cpu_code:
            selected_kexts.extend(
                ("AppleIntelCPUPowerManagement", "AppleIntelCPUPowerManagementClient"))

        if needs_oclp:
            selected_kexts.extend(("AMFIPass", "RestrictEvents"))

        for gpu_name, gpu_props in hardware_report.get("GPU", {}).items():
            if "Integrated GPU" in gpu_props.get("Device Type"):
                if "AMD" in gpu_props.get("Manufacturer"):
                    # TurboAPU（BSD-3-Clause，macOS 13-26）只桥接 Vega(GFX9) APU；
                    # RDNA2/3 APU（如 R9000P 2022 的 680M/Rembrandt 1002:1681、
                    # 780M/Phoenix 1002:15BF）装 Vega 驱动没有加速，是无效 kext。
                    # 按 device ID 精确分流：Vega 才装 TurboAPU，RDNA 交给系统内驱动页方案。
                    _amd = amd_gpu.classify(gpu_props)
                    if _amd and _amd[1] == amd_gpu.APU_VEGA:
                        selected_kexts.append("TurboAPU")
                    elif _amd and _amd[1] == amd_gpu.APU_RDNA:
                        print("\n*** Found {} is an AMD RDNA APU ({}).".format(gpu_name, _amd[0]))
                        print("")
                        print("\033[91mImportant:\033[0m TurboAPU does NOT support RDNA iGPUs (680M/780M).")
                        print("680M/660M: use Radeonized; 780M/760M/740M: use nullarc (system driver page).")
                        print("")
                    # APU 已单独选驱动：不能落到下面的 WhateverGreen 分支，
                    # 它们同属 GPU 冲突组，同时提交会互相把对方从 config 里踢掉。
                    continue
                elif "Intel" in gpu_props.get("Manufacturer") and self.utils.pci_did(gpu_props.get("Device ID")) in gpu_data.WhateverXeDeviceIDs:
                    print("\n*** Found {} is Intel {} GPU.".format(gpu_name,
                          gpu_props.get("Codename")))
                    print("")
                    print(
                        "\033[91mImportant:\033[0m WhateverXe is experimental.")
                    print(
                        "Apply the Xe root patch from https://github.com/b00t0x/WhateverXe-Graphics")
                    print(
                        "AMFIPass Mod will be used. For all OCLP patches, use https://github.com/b00t0x/OpenCore-Legacy-Patcher")
                    print("")
                    self.utils.request_input("Press Enter to continue...")
                    selected_kexts.append("WhateverXe")
                    break
                else:
                    selected_kexts.append("WhateverGreen")
            else:
                if gpu_props.get("Codename") in ("Turing", "Ampere", "Ada Lovelace", "Blackwell"):
                    print("\n*** Found {} is NVIDIA {} GPU.".format(gpu_name,
                          gpu_props.get("Codename")))
                    print("")
                    print(
                        "\033[91mImportant:\033[0m NullMoth NVIDIA driver is experimental.")
                    print(
                        "Driver installation guide: https://github.com/HighDelay/nvidia-macos-driver-nvk")
                    print("")
                    self.utils.request_input("Press Enter to continue...")
                    selected_kexts.append("AMFIPass")
                    continue

                if "Navi 22" in gpu_props.get("Codename"):
                    selected_kexts.append("NootRX")
                    break

                if gpu_props.get("Codename") in {"Navi 21", "Navi 23"}:
                    print("\n*** Found {} is AMD {} GPU.".format(gpu_name,
                          gpu_props.get("Codename")))
                    print("")
                    print("\033[91mImportant: Black Screen Fix\033[0m")
                    print("若详细模式后出现黑屏：")
                    print("    1. Use ProperTree to open config.plist")
                    print(
                        "    2. Navigate to NVRAM -> Add -> 7C436110-AB2A-4BBB-A880-FE41995C9F82 -> boot-args")
                    print("    3. Remove \"-v debug=0x100 keepsyms=1\" from boot-args")
                    print("")
                    recommended_option = 2
                    recommended_name = "WhateverGreen"
                    print("\033[1;93mNote:\033[0m")
                    print(
                        "- AMD {} GPUs have two available kext options:".format(gpu_props.get("Codename")))
                    print(
                        "- You can try different kexts after installation to find the best one for your system")
                    print("")
                    print("1. \033[1mNootRX\033[0m - Uses latest GPU firmware")
                    print(
                        "2. \033[1mWhateverGreen\033[0m - Uses original Apple firmware")
                    print("")

                    if any(other_gpu_props.get("Manufacturer") == "Intel" for other_gpu_props in hardware_report.get("GPU", {}).values()):
                        continue

                    kext_option = self.utils.request_input("Select kext for your AMD {} GPU (default: {}): ".format(
                        gpu_props.get("Codename"), recommended_name)).strip() or str(recommended_option)

                    if kext_option.isdigit() and 0 < int(kext_option) < 3:
                        selected_option = int(kext_option)
                    else:
                        print("\033[93mInvalid selection, using recommended option: {}\033[0m".format(
                            recommended_option))
                        selected_option = recommended_option

                    if selected_option == 1:
                        selected_kexts.append("NootRX")
                    elif selected_option == 2:
                        selected_kexts.append("WhateverGreen")

                    continue

                selected_kexts.append("WhateverGreen")

        if "Laptop" in hardware_report.get("Motherboard").get("Platform") and ("ASUS" in hardware_report.get("Motherboard").get("Name") or "TurboAPU" in selected_kexts or "NootedRed" in selected_kexts):
            selected_kexts.append("ForgedInvariant")

        selected_kexts = [name for name in dict.fromkeys(selected_kexts)
                          if name not in skip_kexts]
        force_load_kexts = self.verify_kext_compatibility(
            selected_kexts, macos_version)

        for name in selected_kexts:
            self.check_kext(kext_data.kext_index_by_name.get(
                name), macos_version, name in force_load_kexts)

        return needs_oclp

    def install_kexts_to_efi(self, macos_version, kexts_directory):
        for kext in self.kexts:
            if not kext.checked:
                continue

            source_kext_path = kext.source_path
            if not source_kext_path or not os.path.isdir(source_kext_path):
                raise FileNotFoundError(
                    "Selected kext {} is missing from {} (source: {}).".format(kext.name, self.ock_files_dir, source_kext_path))
            destination_kext_path = os.path.join(
                kexts_directory, os.path.basename(source_kext_path))
            try:
                shutil.copytree(source_kext_path,
                                destination_kext_path, dirs_exist_ok=True)
            except (OSError, shutil.Error) as error:
                raise OSError("Could not copy selected kext {} from {} to {}: {}".format(
                    kext.name, source_kext_path, destination_kext_path, error)) from error

    def process_kext(self, kexts_directory, kext_path):
        try:
            plist_path = self.utils.find_matching_paths(os.path.join(
                kexts_directory, kext_path), extension_filter=".plist", name_filter="Info")[0][0]
            bundle_info = self.utils.read_file(
                os.path.join(kexts_directory, kext_path, plist_path))

            if isinstance(bundle_info.get("CFBundleIdentifier", None), (str, unicode)):
                pass
        except Exception:
            return None

        executable_path = os.path.join(
            "Contents", "MacOS", bundle_info.get("CFBundleExecutable", "None"))
        if not os.path.exists(os.path.join(kexts_directory, kext_path, executable_path)):
            executable_path = ""

        bundle_libraries = {
            bundle_identifier: bundle_version
            for bundle_identifier, bundle_version in bundle_info.get("OSBundleLibraries", {}).items()
        }

        if bundle_info.get("CFBundleExecutable", "None") == "AppleALC":
            # TurboAPU 官方要求加载顺序 Lilu -> TurboAPU -> AppleALC；
            # 给 AppleALC 补上对 TurboAPU 的 OSBundleLibraries 伪依赖，
            # 让 Kernel/Add 的拓扑排序把 TurboAPU 排在 AppleALC 之前。
            if any(kext.checked and kext.name == "TurboAPU" for kext in self.kexts):
                bundle_libraries["io.github.weachy.TurboAPU"] = "0.7.4"
            elif any(kext.checked and kext.name == "NootedRed" for kext in self.kexts):
                bundle_libraries["org.ChefKiss.NootedRed"] = "0.8.10"
        # SimpleHDA v1.0.3 起不再依赖 AppleALC，不再注入 as.vit9696.AppleALC
        # 伪依赖（否则会强制 AppleALC 进加载链）。它只需 Lilu，已由 requires_kexts 声明。

        return {
            "BundlePath": kext_path.replace("\\", "/").lstrip("/"),
            "Enabled": True,
            "ExecutablePath": executable_path.replace("\\", "/").lstrip("/"),
            "PlistPath": plist_path.replace("\\", "/").lstrip("/"),
            "BundleIdentifier": bundle_info.get("CFBundleIdentifier"),
            "BundleVersion": bundle_info.get("CFBundleVersion"),
            "BundleLibraries": bundle_libraries
        }

    def modify_kexts(self, plist_path, hardware_report, macos_version):
        try:
            bundle_info = self.utils.read_file(plist_path)

            if bundle_info.get("IOKitPersonalities").get("itlwm").get("WiFiConfig"):
                from Scripts import wifi_profile_extractor

                wifi_profiles = wifi_profile_extractor.WifiProfileExtractor().get_profiles()

                if wifi_profiles:
                    bundle_info["IOKitPersonalities"]["itlwm"]["WiFiConfig"] = {
                        "WiFi_{}".format(index): {
                            "password": profile[1],
                            "ssid": profile[0]
                        }
                        for index, profile in enumerate(wifi_profiles, start=1)
                    }
            elif bundle_info.get("IOKitPersonalities").get("VoodooTSCSync"):
                bundle_info["IOKitPersonalities"]["VoodooTSCSync"]["IOPropertyMatch"]["IOCPUNumber"] = 0 if self.utils.parse_darwin_version(
                    macos_version) >= self.utils.parse_darwin_version("21.0.0") else int(hardware_report["CPU"]["Core Count"]) - 1
            elif bundle_info.get("IOKitPersonalities").get("AmdTscSync"):
                bundle_info["IOKitPersonalities"]["AmdTscSync"]["IOPropertyMatch"]["IOCPUNumber"] = 0 if self.utils.parse_darwin_version(
                    macos_version) >= self.utils.parse_darwin_version("21.0.0") else int(hardware_report["CPU"]["Core Count"]) - 1
            else:
                return

            self.utils.write_file(plist_path, bundle_info)
        except Exception:
            return

    def load_kexts(self, hardware_report, macos_version, kexts_directory):
        kernel_add = []
        unload_kext = []

        if self.kexts[kext_data.kext_index_by_name.get("IO80211ElCap")].checked:
            unload_kext.extend((
                "AirPortBrcm4331",
                "AppleAirPortBrcm43224"
            ))
        elif self.kexts[kext_data.kext_index_by_name.get("VoodooSMBus")].checked:
            unload_kext.append("VoodooPS2Mouse")
        elif self.kexts[kext_data.kext_index_by_name.get("VoodooRMI")].checked:
            if not self.kexts[kext_data.kext_index_by_name.get("VoodooI2C")].checked:
                unload_kext.append("RMII2C")
            else:
                unload_kext.extend((
                    "VoodooSMBus",
                    "RMISMBus",
                    "VoodooI2CHID"
                ))

        kext_paths = self.utils.find_matching_paths(
            kexts_directory, extension_filter=".kext")
        bundle_list = []

        for kext_path, type in kext_paths:
            bundle_info = self.process_kext(kexts_directory, kext_path)

            if bundle_info:
                self.modify_kexts(os.path.join(kexts_directory, kext_path, bundle_info.get(
                    "PlistPath")), hardware_report, macos_version)

                bundle_list.append(bundle_info)

        bundle_dict = {bundle["BundleIdentifier"]
            : bundle for bundle in bundle_list}

        sorted_bundles = []

        visited = set()
        seen_identifier = set()

        def visit(bundle):
            kext_name = os.path.splitext(
                os.path.basename(bundle.get("BundlePath")))[0]

            if kext_name in unload_kext or (bundle.get("BundlePath"), bundle.get("BundleIdentifier")) in visited:
                return

            bundle["MaxKernel"] = os_data.get_latest_darwin_version()
            bundle["MinKernel"] = os_data.get_lowest_darwin_version()

            registry_name = {"rtw88": "Feixiao"}.get(kext_name, kext_name)
            selected_kext = next((kext for kext in self.kexts if kext.checked and
                                  (kext.name == registry_name or kext.name.startswith(registry_name + "-"))), None)
            if selected_kext is not None:
                bundle["MaxKernel"] = selected_kext.max_darwin_version
                bundle["MinKernel"] = selected_kext.min_darwin_version

            for dep_identifier in bundle.get("BundleLibraries"):
                if dep_identifier in bundle_dict:
                    visit(bundle_dict[dep_identifier])

                    bundle["MaxKernel"] = bundle["MaxKernel"] if self.utils.parse_darwin_version(bundle["MaxKernel"]) < self.utils.parse_darwin_version(
                        bundle_dict[dep_identifier].get("MaxKernel", "99.99.99")) else bundle_dict[dep_identifier]["MaxKernel"]
                    bundle["MinKernel"] = bundle["MinKernel"] if self.utils.parse_darwin_version(bundle["MinKernel"]) > self.utils.parse_darwin_version(
                        bundle_dict[dep_identifier].get("MinKernel", "0.0.0")) else bundle_dict[dep_identifier]["MinKernel"]

            wifi_identifier = bundle.get("BundleIdentifier")
            if wifi_identifier in ("com.apple.driver.AirPort.BrcmNIC", "com.apple.driver.AirPort.Atheros40"):
                if bundle["BundlePath"].endswith("-Tahoe.kext"):
                    bundle["MinKernel"] = "25.0.0"
                else:
                    bundle["MaxKernel"] = "24.99.99"
                    bundle["MinKernel"] = "23.0.0" if wifi_identifier == "com.apple.driver.AirPort.BrcmNIC" else "18.0.0"

            if kext_name == "AirPortBrcm4360_Injector":
                bundle["MaxKernel"] = "19.99.99"
            elif kext_name in {"AirportItlwm", "ForbiddenItlwm", "BTLEAdvFixup"}:
                bundle["MaxKernel"] = macos_version[:2] + \
                    bundle["MaxKernel"][2:]
                if self.utils.parse_darwin_version(bundle["MinKernel"]) < self.utils.parse_darwin_version(macos_version[:2] + ".0.0"):
                    bundle["MinKernel"] = macos_version[:2] + ".0.0"

            visited.add((bundle.get("BundlePath"),
                        bundle.get("BundleIdentifier")))

            identifier = bundle.get("BundleIdentifier")
            if identifier in ("com.apple.driver.AirPort.BrcmNIC", "com.apple.driver.AirPort.Atheros40"):
                identifier = (
                    identifier, bundle["MinKernel"], bundle["MaxKernel"])
            if identifier in seen_identifier:
                bundle["Enabled"] = False
            else:
                seen_identifier.add(identifier)

            sorted_bundles.append(bundle)

        for bundle in bundle_list:
            visit(bundle)

        latest_darwin_version = (os_data.get_latest_darwin_version(
        ), os_data.get_latest_darwin_version(include_beta=False))
        lowest_darwin_version = os_data.get_lowest_darwin_version()

        for bundle in sorted_bundles:
            kernel_add.append({
                "Arch": "Any",
                "BundlePath": bundle.get("BundlePath"),
                "Comment": "",
                "Enabled": bundle.get("Enabled"),
                "ExecutablePath": bundle.get("ExecutablePath"),
                "MaxKernel": "" if bundle.get("MaxKernel") in latest_darwin_version else bundle.get("MaxKernel"),
                "MinKernel": "" if bundle.get("MinKernel") == lowest_darwin_version else bundle.get("MinKernel"),
                "PlistPath": bundle.get("PlistPath")
            })

        return kernel_add

    def uncheck_kext(self, index):
        if index is None or not 0 <= index < len(self.kexts):
            return False

        kext = self.kexts[index]

        if not kext.checked:
            return True

        dependents = [
            (other_index, other_kext)
            for other_index, other_kext in enumerate(self.kexts)
            if other_kext.checked and kext.name in other_kext.requires_kexts
        ]

        if kext.required or any(dependent.required for _, dependent in dependents):
            return False

        kext.checked = False

        for dependent_index, _ in dependents:
            self.uncheck_kext(dependent_index)

        for dependency_name in kext.requires_kexts:
            dependency_index = kext_data.kext_index_by_name.get(
                dependency_name)
            dependency = self.kexts[dependency_index]
            if not dependency.required and not any(other_kext.checked and dependency_name in other_kext.requires_kexts for other_kext in self.kexts):
                self.uncheck_kext(dependency_index)

        return True

    def verify_kext_compatibility(self, kext_names, target_darwin_version):
        incompatible_kexts = []

        for kext_name in dict.fromkeys(kext_names):
            kext_index = kext_data.kext_index_by_name.get(kext_name)
            if kext_index is None:
                continue

            kext = self.kexts[kext_index]
            if not self.is_kext_compatible(kext, target_darwin_version) and kext.allow_force_load:
                incompatible_kexts.append(
                    (kext.name, "Lilu" in kext.requires_kexts))

        if not incompatible_kexts:
            return set()

        while True:
            self.utils.head("驱动兼容性检查")
            print("\nIncompatible kexts for the current macOS version ({}):\n".format(
                target_darwin_version))

            for index, (kext_name, is_lilu_dependent) in enumerate(incompatible_kexts, start=1):
                print("{:2}. {:25}{}".format(index, kext_name,
                      " - Lilu Plugin" if is_lilu_dependent else ""))

            print("\n\033[1;93mNote:\033[0m")
            print(
                "- With Lilu plugins, using the \"-lilubetaall\" boot argument will force them to load.")
            print(
                "- Forcing unsupported kexts can cause system instability. \033[0;31mProceed with caution.\033[0m")
            print("")

            option = self.utils.request_input("Do you want to force load {} on the unsupported macOS version? (yes/No): ".format(
                "these kexts" if len(incompatible_kexts) > 1 else "this kext"))

            if option.lower() == "yes":
                return {kext_name for kext_name, _ in incompatible_kexts}
            elif option.lower() == "no":
                return set()

    def kext_configuration_menu(self, macos_version):
        current_category = None
        messages = []

        while True:
            contents = []
            contents.append("")
            contents.append("List of available kexts:")

            for index, kext in enumerate(self.kexts, start=1):
                if kext.category != current_category:
                    current_category = kext.category
                    category_header = "Category: {}".format(
                        current_category if current_category else "Uncategorized")
                    contents.append(
                        f"\n{category_header}\n" + "=" * len(category_header))
                status = self.get_kext_status(kext, macos_version)
                marker = {
                    "required": "[R]",
                    "selected": "[*]",
                    "force_loaded": "[!]",
                    "available": "[ ]",
                    "force_available": "[?]",
                    "not_needed": "[-]",
                    "requires_newer": "[-]"
                }[status]
                line = "{} {:2}. {:35} - {:60}".format(
                    marker, index, kext.name, kext.description)
                if status in ("required", "selected"):
                    line = "\033[1;32m{}\033[0m".format(line)
                elif status == "force_loaded":
                    line = "\033[1;93m{}\033[0m".format(line)
                elif status in ("not_needed", "requires_newer"):
                    line = "\033[90m{}\033[0m".format(line)
                contents.append(line)
            contents.append("")
            contents.append("\033[1;93mStatus:\033[0m")
            contents.append("- [R] Required   [*] Selected   [!] Force loaded")
            contents.append(
                "- [ ] Available  [?] Force available   [-] Unavailable")
            contents.append(
                "- When a plugin of a kext is selected, the entire kext will be automatically selected.")
            contents.append(
                "- You can select multiple kexts by entering their indices separated by commas (e.g., '1, 2, 3').")
            contents.append("")
            contents.append("B. Back")
            contents.append("Q. 退出")
            if messages:
                contents.append("")
                contents.extend("\033[1;96m{}\033[0m".format(
                    message) for message in messages)
                messages = []
            contents.append("")
            content = "\n".join(contents)

            self.utils.adjust_window_size(content)
            self.utils.head("配置内核驱动", resize=False)
            print(content)
            option = self.utils.request_input("Select your option: ")
            if option.lower() == "b":
                return
            if option.lower() == "q":
                self.utils.exit_program()
            indices = [int(i.strip()) - 1 for i in option.split(",")
                       if i.strip().isdigit()]
            indices = [index for index in indices if 0 <=
                       index < len(self.kexts)]
            kexts_to_enable = [
                self.kexts[index].name for index in indices if not self.kexts[index].checked]

            force_load_kexts = self.verify_kext_compatibility(
                kexts_to_enable, macos_version)

            for index in indices:
                kext = self.kexts[index]
                disable = kext.checked and not kext.required
                if not disable:
                    status = self.get_kext_status(kext, macos_version)
                    if status == "not_needed":
                        messages.append("{} is not needed on {}.".format(
                            kext.name, os_data.get_macos_name_by_darwin(macos_version)))
                        continue
                    if status == "requires_newer":
                        messages.append(
                            "{} requires a newer macOS version.".format(kext.name))
                        continue
                    if not self.is_kext_compatible(kext, macos_version) and kext.name not in force_load_kexts:
                        messages.append(
                            "{} could not be selected because it is unavailable on this macOS version.".format(kext.name))
                        continue

                if disable:
                    checked_dependents = [
                        other_kext.name for other_kext in self.kexts if other_kext.checked and kext.name in other_kext.requires_kexts]
                    self.uncheck_kext(index)
                    if checked_dependents:
                        messages.append("{} and dependent kext{} {} disabled.".format(
                            kext.name, "s" if len(checked_dependents) > 1 else "", ", ".join(checked_dependents)))
                else:
                    conflicts = [other_kext.name for other_kext in self.kexts if other_kext.checked and kext.conflict_group_id and other_kext.conflict_group_id ==
                                 kext.conflict_group_id and other_kext.name != kext.name]
                    if self.check_kext(index, macos_version, kext.name in force_load_kexts):
                        if conflicts:
                            messages.append("{} selected, mutually exclusive kext{} disabled: {}.".format(
                                kext.name, "s" if len(conflicts) > 1 else "", ", ".join(conflicts)))
                    else:
                        messages.append(
                            "{} could not be selected because a required dependency is unavailable.".format(kext.name))
