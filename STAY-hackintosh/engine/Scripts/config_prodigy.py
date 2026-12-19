from Scripts.datasets import chipset_data
from Scripts.datasets import cpu_data
from Scripts.datasets import mac_model_data
from Scripts.datasets import gpu_data
from Scripts.datasets import kext_data
from Scripts.datasets import os_data
from Scripts.datasets import pci_data
from Scripts.datasets import codec_layouts
from Scripts import gathering_files
from Scripts import smbios
from Scripts import utils
import random


class ConfigProdigy:
    def __init__(self):
        self.g = gathering_files.gatheringFiles()
        self.smbios = smbios.SMBIOS()
        self.utils = utils.Utils()
        self.cpuids = {
            "Ivy Bridge": "A9060300",
            "Haswell": "C3060300",
            "Broadwell": "D4060300",
            "Coffee Lake": "EB060800",
            "Comet Lake": "55060A00",
            "Ice Lake": "E5060700"
        }

    def mmio_whitelist(self, motherboard_chipset):
        booter_mmiowhitelist = []

        if "Ice Lake" in motherboard_chipset:
            booter_mmiowhitelist.append({
                "Address": 4284481536,
                "Comment": "MMIO 0xFF600000",
                "Enabled": True
            })
        elif motherboard_chipset in chipset_data.AMDChipsets[18:]:
            booter_mmiowhitelist.append({
                "Address": 4244635648,
                "Comment": "MMIO 0xFD000000",
                "Enabled": True
            })

        return booter_mmiowhitelist

    def add_booter_patch(self, smbios_model, macos_version):
        booter_patch = []

        mac_device = mac_model_data.get_mac_device_by_name(smbios_model)
        if not self.utils.parse_darwin_version(mac_device.initial_support) <= self.utils.parse_darwin_version(macos_version) <= self.utils.parse_darwin_version(mac_device.last_supported_version):
            booter_patch.append({
                "Arch": "x86_64",
                "Comment": "Skip Board ID check",
                "Count": 0,
                "Enabled": True,
                "Find": self.utils.hex_to_bytes("0050006C006100740066006F0072006D0053007500700070006F00720074002E0070006C006900730074"),
                "Identifier": "Apple",
                "Limit": 0,
                "Mask": self.utils.hex_to_bytes(""),
                "Replace": self.utils.hex_to_bytes("002E002E002E002E002E002E002E002E002E002E002E002E002E002E002E002E002E002E002E002E002E"),
                "ReplaceMask": self.utils.hex_to_bytes(""),
                "Skip": 0
            })

        return booter_patch

    def is_low_end_intel_cpu(self, processor_name):
        return any(cpu_branding in processor_name for cpu_branding in ("Celeron", "Pentium"))

    @staticmethod
    def smbios_supports_apple_secure_boot(smbios_model):
        """T2 机型才有真实的 Apple Secure Boot manifest。

        非 T2 机型（2017 及更早）若把 SecureBootModel 设为 Default，OpenCore 会
        回退到 x86legacy manifest，boot.efi 校验恢复/系统镜像的 OS.dmg.root_hash
        时找不到对应签名文件，卡在 EXITBS:START（实机日志：
        x86\\legacyacap.im4m + <standard\\OS.dmg.root_hash> Err(0x0)）。
        这些机型必须 SecureBootModel=Disabled。
        """
        t2_models = (
            "iMacPro1,1", "iMac20,1", "iMac20,2", "iMac21,1", "iMac21,2",
            "Macmini8,1", "MacPro7,1",
            "MacBookAir8,1", "MacBookAir8,2", "MacBookAir9,1",
            "MacBookPro15,1", "MacBookPro15,2", "MacBookPro15,3", "MacBookPro15,4",
            "MacBookPro16,1", "MacBookPro16,2", "MacBookPro16,3", "MacBookPro16,4",
        )
        return any(smbios_model.startswith(model) for model in t2_models)

    def is_dell_latitude_5290(self, hardware_report):
        """识别 Dell Latitude 5290 / 5290 2-in-1。

        参考 EFI 的 SMBIOS 是 MacBookPro15,2，但核显 framebuffer、声卡 layout
        和旋转相关 NVRAM 清理都做了机型专属定制；这里只认 Dell 5290，避免
        误伤其他 UHD 620 笔记本。
        """
        board = (hardware_report or {}).get("Motherboard") or {}
        name = str(board.get("Name") or "").upper()
        manufacturer = str(board.get("Manufacturer") or "").upper()
        return "LATITUDE 5290" in name and (not manufacturer or "DELL" in manufacturer)

    def igpu_properties(self, platform, integrated_gpu, monitor, macos_version, is_dell_5290=False):
        igpu_properties = {}

        device_id = self.utils.pci_did(integrated_gpu[1].get("Device ID"))

        if device_id.startswith(("0042", "0046")):
            igpu_properties["framebuffer-patch-enable"] = "01000000"
            igpu_properties["framebuffer-singlelink"] = "01000000"
        elif device_id.startswith("01") and not device_id[-2] in ("5", "6"):
            native_supported_ids = (
                "0106", "1106", "1601", "0116", "0126", "0102")
            if not device_id in native_supported_ids:
                igpu_properties["device-id"] = "26010000"
            igpu_properties["AAPL,snb-platform-id"] = "10000300"
            if platform == "Desktop":
                if not any(monitor_info.get("Connected GPU") == integrated_gpu[0] for monitor_name, monitor_info in monitor.items() if monitor_info.get("Connector Type") != "VGA"):
                    igpu_properties["AAPL,snb-platform-id"] = "00000500"
                    igpu_properties["device-id"] = "02010000"
            elif platform == "Laptop":
                if any(tuple(map(int, "1600x900".split("x"))) <= tuple(map(int, monitor_info.get("Resolution").split("x"))) for monitor_name, monitor_info in monitor.items()):
                    igpu_properties["AAPL00,DualLink"] = "01000000"
                igpu_properties["AAPL,snb-platform-id"] = "00000100"
        elif device_id.startswith("01"):
            native_supported_ids = ("0152", "0156", "0162", "0166")
            if not device_id in native_supported_ids:
                igpu_properties["device-id"] = "62010000"
            if platform == "Desktop":
                if not any(monitor_info.get("Connected GPU") == integrated_gpu[0] for monitor_name, monitor_info in monitor.items() if monitor_info.get("Connector Type") != "VGA"):
                    igpu_properties["AAPL,ig-platform-id"] = "07006201"
                    return igpu_properties
                igpu_properties["AAPL,ig-platform-id"] = "0A006601"
            elif platform == "NUC":
                igpu_properties["AAPL,ig-platform-id"] = "0B006601"
            elif platform == "Laptop":
                igpu_properties["AAPL,ig-platform-id"] = "03006601"
                if any(tuple(map(int, "1600x900".split("x"))) <= tuple(map(int, monitor_info.get("Resolution").split("x"))) for monitor_name, monitor_info in monitor.items()):
                    igpu_properties["AAPL,ig-platform-id"] = "04006601"
                    igpu_properties["framebuffer-memorycount"] = "02000000"
                    igpu_properties["framebuffer-pipecount"] = "02000000"
                    igpu_properties["framebuffer-portcount"] = "04000000"
                    igpu_properties["framebuffer-stolenmem"] = "00000004"
                    igpu_properties["framebuffer-con1-enable"] = "01000000"
                    igpu_properties["framebuffer-con1-alldata"] = "020500000004000007040000030400000004000081000000040600000004000081000000"
        elif device_id.startswith(("04", "0A", "0C", "0D")):
            native_supported_ids = ("0D26", "0A26", "0A2E", "0D22", "0412")
            if not device_id in native_supported_ids:
                igpu_properties["device-id"] = "12040000"
            if platform == "Desktop":
                if not any(monitor_info.get("Connected GPU") == integrated_gpu[0] for monitor_name, monitor_info in monitor.items() if monitor_info.get("Connector Type") != "VGA"):
                    igpu_properties["AAPL,ig-platform-id"] = "04001204"
                    return igpu_properties
                igpu_properties["AAPL,ig-platform-id"] = "0300220D"
                igpu_properties["framebuffer-stolenmem"] = "00003001"
                igpu_properties["framebuffer-fbmem"] = "00009000"
            elif platform == "NUC":
                igpu_properties["AAPL,ig-platform-id"] = "0300220D"
                igpu_properties["framebuffer-cursormem"] = "00009000"
            elif platform == "Laptop":
                igpu_properties["AAPL,ig-platform-id"] = "0600260A"
                if device_id.startswith(("0A2", "0D2")):
                    igpu_properties["AAPL,ig-platform-id"] = "0500260A"
                igpu_properties["framebuffer-cursormem"] = "00009000"
        elif device_id.startswith(("0B", "16")):
            native_supported_ids = (
                "0BD1", "0BD2", "0BD3", "1606", "160E", "161E", "1626", "1622", "1612", "162B")
            if not device_id in native_supported_ids:
                igpu_properties["device-id"] = "26160000"
            if platform == "Desktop":
                igpu_properties["AAPL,ig-platform-id"] = "07002216"
            elif platform == "NUC":
                igpu_properties["AAPL,ig-platform-id"] = "02001616"
            elif platform == "Laptop":
                igpu_properties["AAPL,ig-platform-id"] = "06002616"
            igpu_properties["framebuffer-stolenmem"] = "00003001"
            igpu_properties["framebuffer-fbmem"] = "00009000"
        elif device_id.startswith(("09", "19")) and self.utils.parse_darwin_version(macos_version) < self.utils.parse_darwin_version("22.0.0"):
            native_supported_ids = (
                "1916", "191E", "1926", "1927", "1912", "1932", "1902", "1917", "193B", "191B")
            if not device_id in native_supported_ids:
                igpu_properties["device-id"] = "1B190000"
            if device_id in ("1906", "190B"):
                igpu_properties["device-id"] = "02190000"
            if device_id.startswith("191E"):
                igpu_properties["AAPL,ig-platform-id"] = "00001E19"
            if platform == "Desktop":
                if not any(monitor_info.get("Connected GPU") == integrated_gpu[0] for monitor_name, monitor_info in monitor.items()):
                    igpu_properties["AAPL,ig-platform-id"] = "01001219"
                    return igpu_properties
                igpu_properties["AAPL,ig-platform-id"] = "00001219"
            elif platform == "NUC":
                igpu_properties["AAPL,ig-platform-id"] = "02001619"
                if device_id.startswith(("1926", "1927")):
                    igpu_properties["AAPL,ig-platform-id"] = "02002619"
                elif device_id.startswith(("1932", "193B", "193A", "193D")):
                    igpu_properties["AAPL,ig-platform-id"] = "05003B19"
            elif platform == "Laptop":
                igpu_properties["AAPL,ig-platform-id"] = "00001619"
                if device_id.startswith(("1902", "1906", "190B")):
                    igpu_properties["AAPL,ig-platform-id"] = "00001B19"
            igpu_properties["framebuffer-stolenmem"] = "00003001"
            igpu_properties["framebuffer-fbmem"] = "00009000"
        elif device_id.startswith(("09", "19", "59", "87C0")):
            native_supported_ids = (
                "5912", "5916", "591B", "591C", "591E", "5926", "5927", "5923", "87C0")
            if not device_id in native_supported_ids:
                igpu_properties["device-id"] = "16590000"
            if device_id.startswith(("5917", "5916", "5921")):
                igpu_properties["AAPL,ig-platform-id"] = "00001659"
            if platform == "Desktop":
                if not any(monitor_info.get("Connected GPU") == integrated_gpu[0] for monitor_name, monitor_info in monitor.items()):
                    igpu_properties["AAPL,ig-platform-id"] = "03001259"
                    return igpu_properties
                igpu_properties["AAPL,ig-platform-id"] = "00001259"
            elif platform == "NUC":
                igpu_properties["AAPL,ig-platform-id"] = "00001E59"
                if device_id.startswith(("5912", "591B", "591A", "591D")):
                    igpu_properties["AAPL,ig-platform-id"] = "00001B59"
                elif device_id.startswith(("5926", "5927")):
                    igpu_properties["AAPL,ig-platform-id"] = "02002659"
            elif platform == "Laptop":
                igpu_properties["AAPL,ig-platform-id"] = "00001B59"
                # 5916/5917/5921 是 Kaby Lake GT2 (HD/UHD 620) 的笔记本 ID，
                # 与上面第 188 行的通用意图一致，统一走 00001659 平台。
                # 此前这里只回填 5917/87C0，导致 5916 笔记本被错误覆盖成
                # 00001B59 + con1 定制（真机 Inspiron 5567 用 00001659）。
                if device_id.startswith(("5917", "5916", "5921", "87C0")):
                    igpu_properties["AAPL,ig-platform-id"] = "00001659"
                else:
                    igpu_properties["framebuffer-con1-alldata"] = "01050A00000800008701000002040A000008000087010000"
                    igpu_properties["framebuffer-con1-enable"] = "01000000"
                    igpu_properties["#framebuffer-con1-alldata"] = "01050A00000800008701000003060A000004000087010000"
                    igpu_properties["#framebuffer-con1-enable"] = "01000000"
                # Dell Latitude 5290 2-in-1 的可启动 EFI 用 26MB framebuffer +
                # con0 定制走 eDP/HDMI；默认 1659 平台 ID 会在跑码中途触发 🚫。
                # 这套值只对该机型生效，其他 UHD 620 笔记本维持原规则。
                if is_dell_5290 and device_id.startswith("5917"):
                    igpu_properties.update({
                        "AAPL,GfxYTile": "01000000",
                        "AAPL,ig-platform-id": "02002659",
                        "dpcd-max-link-rate": "0A000000",
                        "enable-dpcd-max-link-rate-fix": "01000000",
                        "enable-hdmi20": "01000000",
                        "framebuffer-con0-alldata": "0000120002000000980000000105120000040000c70300000204120000040000c7030000",
                        "framebuffer-con0-enable": "01000000",
                        "framebuffer-patch-enable": "01000000",
                        "framebuffer-unifiedmem": "00000080",
                    })
            igpu_properties["framebuffer-stolenmem"] = "00003001"
            igpu_properties["framebuffer-fbmem"] = "00009000"
        elif device_id.startswith(("3E", "87", "9B")):
            native_supported_ids = (
                "3E9B", "3EA5", "3EA6", "3E92", "3E91", "3E98", "9BC8", "9BC5", "9BC4")
            if not device_id in native_supported_ids:
                igpu_properties["device-id"] = "9B3E0000"
            if platform == "Desktop":
                if not any(monitor_info.get("Connected GPU") == integrated_gpu[0] for monitor_name, monitor_info in monitor.items()):
                    igpu_properties["AAPL,ig-platform-id"] = "0300913E" if not device_id.startswith(
                        "9B") else "0300C89B"
                    return igpu_properties
                igpu_properties["AAPL,ig-platform-id"] = "07009B3E" if self.utils.parse_darwin_version(
                    macos_version) < self.utils.parse_darwin_version("19.5.0") else "00009B3E"
                igpu_properties["framebuffer-stolenmem"] = "00003001"
            elif platform == "NUC":
                igpu_properties["AAPL,ig-platform-id"] = "07009B3E"
                if device_id.startswith(("3EA5", "3EA8")):
                    igpu_properties["AAPL,ig-platform-id"] = "0000A53E"
            elif platform == "Laptop":
                igpu_properties["AAPL,ig-platform-id"] = "0900A53E"
                if device_id.startswith(("3EA9", "3EA0")):
                    igpu_properties["AAPL,ig-platform-id"] = "00009B3E"
                igpu_properties["framebuffer-stolenmem"] = "00003001"
                igpu_properties["framebuffer-fbmem"] = "00009000"
        elif device_id.startswith("8A"):
            native_supported_ids = (
                "FF05", "8A70", "8A71", "8A51", "8A5C", "8A5D", "8A52", "8A53", "8A5A", "8A5B")
            if not device_id in native_supported_ids:
                igpu_properties["device-id"] = "528A0000"
            igpu_properties["AAPL,ig-platform-id"] = "0200518A"
            igpu_properties["enable-dbuf-early-optimizer"] = "01000000"
            igpu_properties["enable-dvmt-calc-fix"] = "01000000"
            igpu_properties["enable-cdclk-frequency-fix"] = "01000000"
            igpu_properties["framebuffer-stolenmem"] = "00003001"
            igpu_properties["framebuffer-fbmem"] = "00009000"

        if any(tuple(map(int, "3840x2160".split("x"))) <= tuple(map(int, monitor_info.get("Resolution").split("x"))) for monitor_name, monitor_info in monitor.items()):
            if platform == "Laptop":
                igpu_properties["enable-max-pixel-clock-override"] = "01000000"
            # 5290 的 con0 定制依赖参考 EFI 里的 stolenmem/fbmem 值，
            # 4K 外接屏时也不能剥掉，否则又变回未验证的 framebuffer 组合。
            if not is_dell_5290:
                if igpu_properties.get("framebuffer-stolenmem"):
                    del igpu_properties["framebuffer-stolenmem"]
                if igpu_properties.get("framebuffer-fbmem"):
                    del igpu_properties["framebuffer-fbmem"]

        for key in igpu_properties.keys():
            if key not in ("AAPL,ig-platform-id", "device-id"):
                igpu_properties["framebuffer-patch-enable"] = "01000000"
                break

        return dict(sorted(igpu_properties.items(), key=lambda item: item[0]))

    def select_audio_codec_layout(self, hardware_report, config=None, controller_required=False):
        try:
            for device_properties in config["DeviceProperties"]["Add"].values():
                if device_properties.get("layout-id"):
                    return None, None
        except Exception:
            pass

        codec_id = None
        audio_controller_properties = None

        for codec_properties in hardware_report.get("Sound", {}).values():
            if codec_properties.get("Device ID") in codec_layouts.data:
                codec_id = codec_properties.get("Device ID")

                if codec_properties.get("Controller Device ID"):
                    for device_name, device_properties in hardware_report.get("System Devices").items():
                        if device_properties.get("Device ID") == codec_properties.get("Controller Device ID"):
                            audio_controller_properties = device_properties
                            break
                break

        if not codec_id:
            return None, None

        if controller_required and not audio_controller_properties:
            return None, None

        # 参考 EFI 的 5290 2-in-1 用 layout 30；引擎数据里同机型条目是 77，
        # 且默认推荐会随机挑到 13 等其它 Dell layout。这里按机型锁定，
        # 其余 ALC295 机器继续走原来的交互选择。
        if self.is_dell_latitude_5290(hardware_report) and codec_id == "10EC-0295":
            return 30, audio_controller_properties

        available_layouts = codec_layouts.data.get(codec_id)

        recommended_authors = (
            "Mirone", "InsanelyDeepak", "Toleda", "DalianSky")
        recommended_layouts = [layout for layout in available_layouts if self.utils.contains_any(
            recommended_authors, layout.comment)]

        default_layout = random.choice(
            recommended_layouts or available_layouts)

        while True:
            contents = []
            contents.append("")
            contents.append("List of Codec Layouts:")
            contents.append("")
            contents.append("ID   Comment")
            contents.append(
                "------------------------------------------------------------------")
            for layout in available_layouts:
                line = "{:<4} {}".format(layout.id, layout.comment[:60])
                if layout == default_layout:
                    contents.append("\033[1;32m{}\033[0m".format(line))
                else:
                    contents.append(line)
            contents.append("")
            contents.append("\033[1;93mNote:\033[0m")
            contents.append("- The default layout may not be optimal.")
            contents.append(
                "- Test different layouts to find what works best for your system.")
            contents.append("")
            content = "\n".join(contents)

            self.utils.adjust_window_size(content)
            self.utils.head("选择 Codec Layout ID", resize=False)
            print(content)
            selected_layout_id = self.utils.request_input(
                f"Enter the ID of the codec layout you want to use (default: {default_layout.id}): ") or default_layout.id

            try:
                selected_layout_id = int(selected_layout_id)

                for layout in available_layouts:
                    if layout.id == selected_layout_id:
                        return selected_layout_id, audio_controller_properties
            except Exception:
                continue

    def deviceproperties(self, hardware_report, disabled_devices, macos_version, kexts):
        deviceproperties_add = {}

        def add_device_property(pci_path, properties):
            if not pci_path or not properties:
                return

            if not deviceproperties_add.get(pci_path):
                deviceproperties_add[pci_path] = {}

            deviceproperties_add[pci_path].update(properties)

        is_dell_5290 = self.is_dell_latitude_5290(hardware_report)
        if kexts[kext_data.kext_index_by_name["WhateverGreen"]].checked:
            for gpu_name, gpu_info in hardware_report.get("GPU", {}).items():
                if gpu_info.get("Device Type") == "Integrated GPU":
                    if "Intel" in gpu_info.get("Manufacturer"):
                        add_device_property(gpu_info.get("PCI Path", "PciRoot(0x0)/Pci(0x2,0x0)"), self.igpu_properties(
                            "NUC" if "NUC" in hardware_report.get("Motherboard").get(
                                "Name") else hardware_report.get("Motherboard").get("Platform"),
                            (gpu_name, gpu_info),
                            hardware_report.get("Monitor", {}),
                            macos_version,
                            is_dell_5290
                        ))
                        if deviceproperties_add.get(gpu_info.get("PCI Path", "PciRoot(0x0)/Pci(0x2,0x0)")):
                            if gpu_info.get("Codename") in ("Sandy Bridge", "Ivy Bridge"):
                                for device_name, device_info in hardware_report.get("System Devices", {}).items():
                                    device_id = device_info.get("Device ID")

                                    if not device_id in ("8086-1C3A", "8086-1E3A"):
                                        continue

                                    if "Sandy Bridge" in gpu_info.get("Codename") and device_id in "8086-1E3A":
                                        add_device_property(device_info.get(
                                            "PCI Path", "PciRoot(0x0)/Pci(0x16,0x0)"), {"device-id": "3A1C0000"})
                                    elif "Ivy Bridge" in gpu_info.get("Codename") and device_id in "8086-1C3A":
                                        add_device_property(device_info.get(
                                            "PCI Path", "PciRoot(0x0)/Pci(0x16,0x0)"), {"device-id": "3A1E0000"})
                elif gpu_info.get("Device Type") == "Discrete GPU":
                    if not gpu_info.get("Device ID") in pci_data.SpoofGPUIDs:
                        continue

                    add_device_property(gpu_info.get("PCI Path"), {
                        "device-id": self.utils.to_little_endian_hex(pci_data.SpoofGPUIDs.get(gpu_info.get("Device ID")).split("-")[-1]),
                        "model": gpu_name
                    })
        elif kexts[kext_data.kext_index_by_name["WhateverXe"]].checked:
            for gpu_info in hardware_report.get("GPU", {}).values():
                if "Intel" in gpu_info.get("Manufacturer", "") and self.utils.pci_did(gpu_info.get("Device ID")) in gpu_data.WhateverXeDeviceIDs:
                    add_device_property(gpu_info.get("PCI Path", "PciRoot(0x0)/Pci(0x2,0x0)"), {
                        "framebuffer-stolenmem": "0000C003",
                        "framebuffer-patch-enable": "01000000"
                    })

        # AppleALC (老系统) 或 SimpleHDA (Tahoe 26+) 任一启用，都要注入 layout-id——
        # SimpleHDA v1.0.3 起不再需要 AppleALC，但仍靠 layout-id / alcid 选布局。
        _alc_idx = kext_data.kext_index_by_name.get("AppleALC")
        _shda_idx = kext_data.kext_index_by_name.get("SimpleHDA")
        _audio_kext_on = ((_alc_idx is not None and kexts[_alc_idx].checked) or
                          (_shda_idx is not None and kexts[_shda_idx].checked))
        if _audio_kext_on:
            selected_layout_id, audio_controller_properties = self.select_audio_codec_layout(
                hardware_report, controller_required=True)

            if selected_layout_id and audio_controller_properties:
                add_device_property(audio_controller_properties.get(
                    "PCI Path"), {"layout-id": selected_layout_id})

        for network_name, network_props in hardware_report.get("Network", {}).items():
            device_id = network_props.get("Device ID")

            if device_id in pci_data.AtherosWiFiIDs[6:8]:
                add_device_property(network_props.get("PCI Path"), {
                    "IOName": "pci168c,2a",
                    "device-id": self.utils.hex_to_bytes("2A000000")
                })
            elif device_id in pci_data.BroadcomWiFiIDs[:18]:
                add_device_property(network_props.get("PCI Path"), {
                    "IOName": "pci14e4,43a0"
                })
            elif device_id in pci_data.BroadcomBCM57XXIDs[:-5]:
                add_device_property(network_props.get("PCI Path"), {
                    "IOName": "pci14e4,16b4",
                    "device-id": self.utils.hex_to_bytes("B4160000")
                })
            elif device_id in pci_data.AquantiaAqtionIDs[:2]:
                add_device_property(network_props.get("PCI Path"), {
                    "IOName": "1D6A-91B1"
                })
            elif device_id in pci_data.IntelWiFiIDs:
                if all((kexts[kext_data.kext_index_by_name.get("AirportItlwm")].checked, self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("24.0.0"))):
                    if all((kexts[kext_data.kext_index_by_name.get("IOSkywalkFamily")].checked, kexts[kext_data.kext_index_by_name.get("IO80211FamilyLegacy")].checked)):
                        add_device_property(network_props.get(
                            "PCI Path"), {"IOName": "pci14e4,43a0"})

            if not network_props.get("ACPI Path"):
                add_device_property(network_props.get(
                    "PCI Path"), {"built-in": "01"})

        for device_name, device_props in hardware_report.get("Storage Controllers", {}).items():
            if not device_props.get("ACPI Path"):
                add_device_property(device_props.get(
                    "PCI Path"), {"built-in": "01"})

        for device_name, device_props in disabled_devices.items():
            if "GPU" in device_name and not device_props.get("Disabled", False):
                add_device_property(device_props.get(
                    "PCI Path"), {"disable-gpu": True})

        for key, value in deviceproperties_add.items():
            for key_child, value_child in value.items():
                if isinstance(value_child, str):
                    deviceproperties_add[key][key_child] = self.utils.hex_to_bytes(
                        deviceproperties_add[key][key_child])

        return deviceproperties_add

    def block_kext_bundle(self, modern_nvidia_gpus, macos_version, kexts):
        kernel_block = []

        if kexts[kext_data.kext_index_by_name.get("IOSkywalkFamily")].checked:
            kernel_block.append({
                "Arch": "x86_64",
                "Comment": "Allow IOSkywalk Downgrade",
                "Enabled": True,
                "Identifier": "com.apple.iokit.IOSkywalkFamily",
                "MaxKernel": "",
                "MinKernel": "23.0.0",
                "Strategy": "Exclude"
            })

            if (kexts[kext_data.kext_index_by_name["LucyRTL8125Ethernet"]].checked or kexts[kext_data.kext_index_by_name["RTL812xLucy"]].checked) and self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("25.0.0"):
                kernel_block.append({
                    "Arch": "x86_64",
                    "Comment": "Prevent AppleEthernetRL boot panic with downgraded IOSkywalkFamily",
                    "Enabled": True,
                    "Identifier": "com.apple.driver.AppleEthernetRL",
                    "MaxKernel": "",
                    "MinKernel": "25.0.0",
                    "Strategy": "Exclude"
                })

        if modern_nvidia_gpus:
            kernel_block.append({
                "Arch": "x86_64",
                "Comment": "Prevent firmware framebuffer from taking display index 0 from NVRMFB",
                "Enabled": True,
                "Identifier": "com.apple.iokit.IONDRVSupport",
                "MaxKernel": "",
                "MinKernel": "24.0.0",
                "Strategy": "Exclude"
            })

        return kernel_block

    @staticmethod
    def is_intel_generation_at_or_newer(cpu_codename, oldest_codename):
        """代号是否等于/新于 oldest_codename（列表 0 为最新）。

        清单头部会持续插入新代，直接写 IntelCPUGenerations[:N] 的硬编码下标
        会随新增条目漂移（[:39] 曾从 Haswell-EX 漂到 Cannon Lake，把
        Haswell~Kaby Lake 全部漏掉）。用代号名当锚点，增删新代时边界不变。
        """
        generations = cpu_data.IntelCPUGenerations
        try:
            return generations.index(cpu_codename) <= generations.index(oldest_codename)
        except ValueError:
            return False

    def is_low_end_haswell_plus(self, processor_name, cpu_codename):
        return self.is_low_end_intel_cpu(processor_name) and self.is_intel_generation_at_or_newer(
            cpu_codename, "Haswell-EX")

    def is_intel_hedt_cpu(self, processor_name, cpu_codename):
        # Gulftown / Bloomfield 虽在列表尾部 [66:]，但 Core i7-9x0X 型号名里
        # 没有 "Xeon"，若先落进 [66:] 分支会被误判为 False。先把这两个
        # 明确的 HEDT 代号单独判定，再走后面的 Xeon 名称匹配。
        if cpu_codename in {"Gulftown", "Bloomfield"}:
            return True

        if cpu_codename in cpu_data.IntelCPUGenerations[45:66]:
            return cpu_codename.endswith(("-X", "-P", "-W", "-E", "-EP", "-EX"))

        if cpu_codename in cpu_data.IntelCPUGenerations[66:]:
            return "Xeon" in processor_name

        return False

    def spoof_cpuid(self, processor_name, cpu_codename, macos_version):
        if self.is_low_end_haswell_plus(processor_name, cpu_codename):
            return self.cpuids.get("Ivy Bridge")
        elif "Haswell" in cpu_codename and self.is_intel_hedt_cpu(processor_name, cpu_codename):
            return self.cpuids.get("Haswell")
        elif "Broadwell" in cpu_codename and self.is_intel_hedt_cpu(processor_name, cpu_codename):
            return self.cpuids.get("Broadwell")
        elif "Tiger Lake" in cpu_codename:
            return self.cpuids.get("Ice Lake")
        elif "Ice Lake" not in cpu_codename and self.is_intel_generation_at_or_newer(cpu_codename, "Comet Lake-U"):
            if not "Comet Lake" in cpu_codename:
                return self.cpuids.get("Comet Lake")
            if self.utils.parse_darwin_version(macos_version) < self.utils.parse_darwin_version("19.0.0"):
                return self.cpuids.get("Coffee Lake")

        return None

    def apply_amp_cpuid_workaround(self, cpuid_data_hex, cpuid_mask_hex, cpu_manufacturer, cpu_codename):
        """混合架构 P/E 核机型在 CPUID.1 EBX[23:16] 写入 128，规避卡 EXITBS:START。

        根因：OpenCore 1.0.8 的 ProvideCurrentCpuInfo AMP 补丁把 cores-per-package
        硬编码为 128，而移动版 Alder/Raptor Lake 在 CPUID.1 EBX[23:16] 只报 64，
        XNU 算出 0 线程/核后在打印任何文字前除零，表现为卡 EB 且无 verbose 输出
        （Acidanthera issue 2568 / OpCore-Simplify issue 754 / PR 661）。

        修复：把 byte 6（CPUID.1 EBX[23:16]，逻辑处理器容量）在 Data 写 80、
        Mask 写 FF，使容量为 128。1.0.8 下 128/128=1 不再除零；1.0.9（PR 661
        已修）下从 CPUID 读到的仍是自洽的 128，不会倒退。因此作为版本无关保险
        无条件注入到受影响的机型，覆盖旧版 exe 或内置包校验失败回退 1.0.8 的场景。

        参数用 hex 字符串（每字节 2 字符），EAX spoof（bytes 0-3）原样保留。
        """
        hybrid = ("AMD" not in str(cpu_manufacturer)
                  and self.is_intel_generation_at_or_newer(cpu_codename, "Alder Lake-N"))
        if not hybrid:
            return cpuid_data_hex, cpuid_mask_hex
        if len(cpuid_data_hex) < 14 or len(cpuid_mask_hex) < 14:
            return cpuid_data_hex, cpuid_mask_hex
        return (
            cpuid_data_hex[:12] + "80" + cpuid_data_hex[14:],
            cpuid_mask_hex[:12] + "FF" + cpuid_mask_hex[14:],
        )

    def load_kernel_patch(self, motherboard_chipset, cpu_manufacturer, cpu_codename, cpu_cores, gpu_manufacturer, networks, macos_version, kexts, provide_current_cpu_info):
        kernel_patch = []

        if "AMD" in cpu_manufacturer:
            kernel_patch.extend(self.g.get_kernel_patches(
                "AMD Vanilla Patches", self.g.amd_vanilla_patches_url))

        if any(network_props.get("Device ID") in pci_data.AquantiaAqtionIDs for network_props in networks.values()):
            kernel_patch.extend(self.g.get_kernel_patches(
                "Aquantia macOS Patches", self.g.aquantia_macos_patches_url))

        if provide_current_cpu_info and kexts[kext_data.kext_index_by_name.get("CpuTopologyRebuild")].checked:
            kernel_patch.extend(self.g.get_kernel_patches(
                "Hyper Threading Patches", self.g.hyper_threading_patches_url))

        if kexts[kext_data.kext_index_by_name.get("ForgedInvariant")].checked:
            if not "AMD" in cpu_manufacturer:
                kernel_patch.extend(self.g.get_kernel_patches(
                    "AMD Vanilla Patches", self.g.amd_vanilla_patches_url)[-6:-4])

        if kexts[kext_data.kext_index_by_name.get("CatalinaBCM5701Ethernet")].checked:
            kernel_patch.append({
                "Arch": "Any",
                "Base": "",
                "Comment": "Broadcom BCM577XX Patch",
                "Count": 1,
                "Enabled": True,
                "Find": self.utils.hex_to_bytes("E8CA9EFFFF66898300050000"),
                "Identifier": "com.apple.iokit.CatalinaBCM5701Ethernet",
                "Limit": 0,
                "Mask": self.utils.hex_to_bytes(""),
                "MaxKernel": "",
                "MinKernel": "20.0.0",
                "Replace": self.utils.hex_to_bytes("B8B416000066898300050000"),
                "ReplaceMask": self.utils.hex_to_bytes(""),
                "Skip": 0
            })

        latest_darwin_version = (os_data.get_latest_darwin_version(
        ), os_data.get_latest_darwin_version(include_beta=False))

        for patch in kernel_patch:
            if "AppleEthernetAquantiaAqtion" in patch["Identifier"]:
                patch["Enabled"] = patch["Base"] != ""
            elif "cpuid_cores_per_package" in patch["Comment"]:
                patch["Replace"] = patch["Replace"].hex()
                patch["Replace"] = self.utils.hex_to_bytes(
                    patch["Replace"][:2] + self.utils.int_to_hex(int(cpu_cores)) + patch["Replace"][4:])
            elif "IOPCIIsHotplugPort" in patch["Comment"]:
                if motherboard_chipset in chipset_data.AMDChipsets[17:] or cpu_codename in ("Raphael", "Storm Peak", "Phoenix", "Granite Ridge"):
                    patch["Enabled"] = True
            elif "_mtrr_update_action" in patch["Comment"]:
                if "TRX" in motherboard_chipset.upper():
                    patch["Enabled"] = False
                elif "AMD" in gpu_manufacturer:
                    if "algrey" in patch["Comment"].lower():
                        patch["Enabled"] = False
                    elif "shaneee" in patch["Comment"].lower():
                        patch["Enabled"] = True

            if "Beta" in os_data.get_macos_name_by_darwin(macos_version):
                if patch["MaxKernel"] in latest_darwin_version:
                    patch["MaxKernel"] = latest_darwin_version[0]

        return kernel_patch

    def boot_args(self, hardware_report, macos_version, needs_oclp, kexts, config):
        boot_args = [
            "-v",
            "debug=0x100",
            "keepsyms=1",
            # 跳过 boot.efi 的机型兼容性校验：当生成的 SMBIOS 机型与所装 macOS
            # 版本不匹配时（典型如老机型装 Tahoe），boot.efi 会直接甩出 🚫
            # 禁止符号并拒载系统卷。该参数对真实 Mac 无害（机型本就兼容时跳过
            # 检查不影响启动），故无条件加入，覆盖所有机型/版本组合。
            "-no_compat_check"
        ]

        if needs_oclp and self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("25.0.0"):
            boot_args.append("-amfipassbeta")

        if config["Booter"]["Quirks"]["ResizeAppleGpuBars"] != 0 and self.is_intel_hedt_cpu(hardware_report.get("CPU").get("Processor Name"), hardware_report.get("CPU").get("Codename")):
            boot_args.append("npci=0x2000")

        for kext in kexts:
            if not kext.checked:
                continue

            if "Lilu" in kext.requires_kexts and not self.utils.parse_darwin_version(kext.min_darwin_version) <= self.utils.parse_darwin_version(macos_version) <= self.utils.parse_darwin_version(kext.max_darwin_version):
                boot_args.append("-lilubetaall")

            if kext.name == "WhateverGreen":
                if any(tuple(map(int, "3840x2160".split("x"))) <= tuple(map(int, monitor_info.get("Resolution").split("x"))) for monitor_name, monitor_info in hardware_report.get("Monitor", {}).items()) and \
                        self.utils.parse_darwin_version(macos_version) < self.utils.parse_darwin_version("20.0.0"):
                    boot_args.append("-cdfon")

                if "Intel" in hardware_report.get("CPU").get("Manufacturer") and \
                        "Integrated GPU" in list(hardware_report.get("GPU").items())[-1][-1].get("Device Type"):
                    intergrated_gpu = list(
                        hardware_report.get("GPU").items())[-1]
                    if intergrated_gpu[-1].get("OCLP Compatibility"):
                        boot_args.append("ipc_control_port_options=0")

                    if "Ice Lake" in intergrated_gpu[-1].get("Codename"):
                        boot_args.extend(("-noDC9", "-igfxblr"))

                    _igpu_did = self.utils.pci_did(intergrated_gpu[-1].get("Device ID"))
                    if "Desktop" in hardware_report.get("Motherboard").get("Platform"):
                        if any(monitor_info.get("Connected GPU") == intergrated_gpu[0] for monitor_name, monitor_info in hardware_report.get("Monitor", {}).items()) and _igpu_did.startswith(("3E", "87", "9B")) and self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("19.4.0"):
                            boot_args.append("igfxonln=1")
                        if any(monitor_info.get("Connector Type") in ("DVI", "HDMI") for monitor_name, monitor_info in hardware_report.get("Monitor", {}).items() if monitor_info.get("Connected GPU") == intergrated_gpu[0]):
                            boot_args.append("-igfxvesa")
                    elif "Laptop" in hardware_report.get("Motherboard").get("Platform"):
                        if _igpu_did.startswith(("59", "8C", "3E", "87", "9B")) and _igpu_did != "5917":
                            boot_args.append("-igfxbl{}".format("t" if self.utils.parse_darwin_version(
                                macos_version) >= self.utils.parse_darwin_version("22.5.0") else "r"))

                discrete_gpu = list(hardware_report.get("GPU").items())[0][-1]
                if discrete_gpu.get("Device Type") == "Discrete GPU":
                    if "Navi" in discrete_gpu.get("Codename"):
                        boot_args.append("agdpmod=pikera")

                    if discrete_gpu.get("Device ID") in pci_data.SpoofGPUIDs:
                        boot_args.append("-radcodec")

                    if discrete_gpu.get("Device ID") in ("1002-6610", "1002-682B", "1002-6837", "1002-683D", "1002-683F"):
                        boot_args.append("radpg=15")

                    if discrete_gpu.get("Device ID") in ("1002-67B0", "1002-67B1", "1002-67B8", "1002-6810", "1002-6811"):
                        boot_args.append("-raddvi")

                    if discrete_gpu.get("OCLP Compatibility"):
                        if discrete_gpu.get("Manufacturer") == "AMD":
                            boot_args.append("-radvesa" if self.utils.parse_darwin_version(
                                macos_version) < self.utils.parse_darwin_version("23.0.0") else "-amd_no_dgpu_accel")
                        elif discrete_gpu.get("Manufacturer") == "NVIDIA" and not "Kepler" in discrete_gpu.get("Codename"):
                            boot_args.extend(
                                ("nvda_drv_vrl=1", "ngfxcompat=1", "ngfxgl=1"))
            elif kext.name == "WhateverXe":
                boot_args.extend(
                    ("-allow3d", "-disablegfxfirmware", "-igfxdvmt"))
            elif kext.name in ("AppleALC", "SimpleHDA"):
                # SimpleHDA 兼容 alcid=（也支持 shdaid=），Tahoe 上它替代 AppleALC，
                # 仍需 layout-id 才能选对布局，故两者都加 alcid=。
                selected_layout_id, _ = self.select_audio_codec_layout(
                    hardware_report, config)

                if selected_layout_id:
                    boot_args.append("alcid={}".format(selected_layout_id))
            elif kext.name == "VoodooI2C":
                boot_args.append("-vi2c-force-polling")
            elif kext.name == "CpuTopologyRebuild":
                boot_args.append("ctrsmt=full")
            elif kext.name == "BTLEAdvFixup":
                boot_args.append("-btleadv")

        if any(gpu.get("Codename") in ("Turing", "Ampere", "Ada Lovelace", "Blackwell")
                for gpu in hardware_report.get("GPU", {}).values()):
            boot_args.extend(("nvfb=1", "nvaccel=1", "nvfbheads=4", "-nvkmsnosmooth",
                             "amfi_get_out_of_my_way=0x1", "amfi=0x80", "ipc_control_port_options=0"))
            if kexts[kext_data.kext_index_by_name["WhateverGreen"]].checked:
                boot_args.append("gfxrst=4")

        return " ".join(dict.fromkeys(boot_args))

    def csr_active_config(self, modern_nvidia_gpus, macos_version):
        if modern_nvidia_gpus:
            return "430A0000"

        if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("20.0.0"):
            return "030A0000"
        elif self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("18.0.0"):
            return "FF070000"
        else:
            return "FF030000"

    def load_drivers(self, firmware_type, cpu_codename, macos_version, picker_mode):
        uefi_drivers = []
        required_drivers = ["HfsPlus.efi" if not cpu_codename in cpu_data.IntelCPUGenerations[64:]
                            else "HfsPlusLegacy.efi", "OpenRuntime.efi", "ResetNvramEntry.efi"]

        if firmware_type != "UEFI":
            required_drivers.append("OpenUsbKbDxe.efi")

        if picker_mode == "External":
            required_drivers.append("OpenCanopy.efi")

        if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("25.0.0"):
            required_drivers.append("apfs_aligned.efi")

        required_drivers = sorted(required_drivers, key=lambda x: x.lower())

        for driver in required_drivers:
            uefi_drivers.append({
                "Arguments": "",
                "Comment": "",
                "Enabled": True,
                "HideVerbose": "apfs_aligned.efi" in required_drivers,
                "LoadEarly": False,
                "Path": driver
            })

        return uefi_drivers

    def genarate(self, hardware_report, disabled_devices, smbios_model, macos_version, needs_oclp, kexts, config):
        del config["#WARNING - 1"]
        del config["#WARNING - 2"]
        del config["#WARNING - 3"]
        del config["#WARNING - 4"]

        modern_nvidia_gpus = any(gpu.get("Codename") in ("Turing", "Ampere", "Ada Lovelace", "Blackwell")
                                 for gpu in hardware_report.get("GPU", {}).values())

        config["Booter"]["MmioWhitelist"] = self.mmio_whitelist(
            hardware_report.get("Motherboard").get("Chipset"))
        config["Booter"]["Patch"] = self.add_booter_patch(
            smbios_model, macos_version) or config["Booter"]["Patch"]
        config["Booter"]["Quirks"]["AvoidRuntimeDefrag"] = not (hardware_report.get("BIOS").get(
            "Firmware Type") == "Legacy" and self.utils.parse_darwin_version(macos_version) != self.utils.parse_darwin_version("20.0.0"))
        # 同步上游 OpCore-Simplify 662067bb：12 代及更新的笔记本不做 MMIO 去虚拟化
        # （DevirtualiseMmio=True 在 Alder/Raptor/Meteor/Arrow Lake 笔记本上会加剧
        # EXITBS:START 卡死），仅 12 代+ 桌面 / 10~11 代及更早机型保持开启。
        config["Booter"]["Quirks"]["DevirtualiseMmio"] = len(config["Booter"]["MmioWhitelist"]) != 0 or \
            hardware_report.get("Motherboard").get("Chipset") in chipset_data.IntelChipsets[100:112] and ("Desktop" in hardware_report.get("Motherboard").get("Platform") or not "-8" in hardware_report.get("CPU").get("Processor Name")) or \
            hardware_report.get("Motherboard").get("Chipset") in chipset_data.IntelChipsets[112:145] + chipset_data.IntelChipsets[90:100] or \
            hardware_report.get("Motherboard").get("Chipset") in chipset_data.IntelChipsets[145:] and "Laptop" not in hardware_report.get("Motherboard").get("Platform") or \
            hardware_report.get("Motherboard").get("Chipset") == "TRX40"
        config["Booter"]["Quirks"]["EnableSafeModeSlide"] = hardware_report.get(
            "BIOS").get("Firmware Type") == "UEFI"
        config["Booter"]["Quirks"]["EnableWriteUnprotector"] = not (hardware_report.get("BIOS").get("Firmware Type") == "Legacy" or "AMD" in hardware_report.get(
            "CPU").get("Manufacturer") or hardware_report.get("Motherboard").get("Chipset") in chipset_data.IntelChipsets[90:100] + chipset_data.IntelChipsets[112:])
        config["Booter"]["Quirks"]["ProtectMemoryRegions"] = "GOOGLE" in hardware_report.get("Motherboard").get("Name") or any(device_props.get("Device ID") in pci_data.ChromebookIDs and device_props.get(
            "Subsystem ID") in pci_data.ChromebookIDs[device_props.get("Device ID")] for device_props in hardware_report.get("System Devices", {}).values())
        config["Booter"]["Quirks"]["FixupAppleEfiImages"] = not (hardware_report.get("BIOS").get(
            "Firmware Type") == "Legacy" and self.utils.parse_darwin_version("17.0.0") < self.utils.parse_darwin_version(macos_version))
        config["Booter"]["Quirks"]["ProtectUefiServices"] = hardware_report.get("Motherboard").get("Chipset") in chipset_data.IntelChipsets[112:] or \
            hardware_report.get("Motherboard").get("Chipset") in chipset_data.IntelChipsets[100:112] and (not "-8" in hardware_report.get(
                "CPU").get("Processor Name") or hardware_report.get("Motherboard").get("Chipset") == "Z390")
        config["Booter"]["Quirks"]["ProvideCustomSlide"] = hardware_report.get(
            "BIOS").get("Firmware Type") == "UEFI"
        config["Booter"]["Quirks"]["RebuildAppleMemoryMap"] = not config["Booter"]["Quirks"]["EnableWriteUnprotector"] if hardware_report.get("CPU").get(
            "Codename") not in cpu_data.IntelCPUGenerations[-11:] else self.utils.parse_darwin_version(macos_version) < self.utils.parse_darwin_version("10.0.0")
        config["Booter"]["Quirks"]["ResizeAppleGpuBars"] = 0 if any(gpu_props.get(
            "Resizable BAR", "Disabled") == "Enabled" for gpu_name, gpu_props in hardware_report.get("GPU", {}).items()) else -1
        config["Booter"]["Quirks"]["SetupVirtualMap"] = hardware_report.get("BIOS").get("Firmware Type") == "UEFI" and \
            hardware_report.get("Motherboard").get("Chipset") not in chipset_data.AMDChipsets[11:] and \
            hardware_report.get("Motherboard").get("Chipset") not in chipset_data.IntelChipsets[90:100]
        config["Booter"]["Quirks"]["SyncRuntimePermissions"] = "AMD" in hardware_report.get("CPU").get("Manufacturer") or hardware_report.get(
            "Motherboard").get("Chipset") in chipset_data.IntelChipsets[90:]

        config["DeviceProperties"]["Add"] = self.deviceproperties(
            hardware_report, disabled_devices, macos_version, kexts)

        config["Kernel"]["Block"] = self.block_kext_bundle(
            modern_nvidia_gpus, macos_version, kexts)
        spoof_cpuid = self.spoof_cpuid(
            hardware_report.get("CPU").get("Processor Name"),
            hardware_report.get("CPU").get("Codename"),
            macos_version
        )
        if spoof_cpuid:
            cpuid_data_hex = "{}{}".format(spoof_cpuid, "0"*8*3)
            cpuid_mask_hex = "{}{}".format("F"*8, "0"*8*3)
            # 混合架构 P/E 核机型（Alder/Raptor Lake 等）开 ProvideCurrentCpuInfo 时，
            # 注入 byte6=80/FF 作为卡 EXITBS:START 的版本无关保险（详见方法注释）。
            cpuid_data_hex, cpuid_mask_hex = self.apply_amp_cpuid_workaround(
                cpuid_data_hex, cpuid_mask_hex,
                hardware_report.get("CPU").get("Manufacturer"),
                hardware_report.get("CPU").get("Codename"))
            config["Kernel"]["Emulate"]["Cpuid1Data"] = self.utils.hex_to_bytes(cpuid_data_hex)
            config["Kernel"]["Emulate"]["Cpuid1Mask"] = self.utils.hex_to_bytes(cpuid_mask_hex)
        config["Kernel"]["Emulate"]["DummyPowerManagement"] = "AMD" in hardware_report.get("CPU").get("Manufacturer") or \
            self.is_low_end_intel_cpu(
                hardware_report.get("CPU").get("Processor Name"))
        config["Kernel"]["Force"] = []
        config["Kernel"]["Quirks"]["AppleCpuPmCfgLock"] = hardware_report.get(
            "CPU").get("Codename") in cpu_data.IntelCPUGenerations[62:]
        config["Kernel"]["Quirks"]["AppleXcpmCfgLock"] = False if "AMD" in hardware_report.get(
            "CPU").get("Manufacturer") else not config["Kernel"]["Quirks"]["AppleCpuPmCfgLock"]
        config["Kernel"]["Quirks"]["AppleXcpmExtraMsrs"] = self.is_intel_hedt_cpu(hardware_report.get("CPU").get("Processor Name"), hardware_report.get(
            "CPU").get("Codename"))
        # AppleXcpmForceBoost 只对部分 Xeon/HEDT 有益（OpenCore 官方：
        # "Only certain Xeon models typically benefit"，强烈不建议普通系统开）。
        # 原写法 `[:4]` 是照搬上游"从老到新"列表的切片，本项目的
        # IntelCPUGenerations 是"从新到老"，[:4] 实际命中 Arrow Lake-S/H/HX/U
        # 最新消费级 CPU，会给它们错误开启强制睿频。改为按 HEDT 语义判定，
        # 且用 is_intel_hedt_cpu（不依赖列表下标，杜绝新增代漂移）。
        config["Kernel"]["Quirks"]["AppleXcpmForceBoost"] = self.is_intel_hedt_cpu(
            hardware_report.get("CPU").get("Processor Name"),
            hardware_report.get("CPU").get("Codename"))
        config["Kernel"]["Quirks"]["CustomSMBIOSGuid"] = True
        config["Kernel"]["Quirks"]["DisableIoMapper"] = not "AMD" in hardware_report.get(
            "CPU").get("Manufacturer")
        config["Kernel"]["Quirks"]["DisableRtcChecksum"] = "ASUS" in hardware_report.get(
            "Motherboard").get("Name") or "HP " in hardware_report.get("Motherboard").get("Name")
        config["Kernel"]["Quirks"]["ForceAquantiaEthernet"] = any(network_props.get(
            "Device ID") in pci_data.AquantiaAqtionIDs for network_props in hardware_report.get("Network", {}).values())
        config["Kernel"]["Quirks"]["LapicKernelPanic"] = "HP " in hardware_report.get(
            "Motherboard").get("Name")
        config["Kernel"]["Quirks"]["PanicNoKextDump"] = config["Kernel"]["Quirks"]["PowerTimeoutKernelPanic"] = True
        # 混合架构 P/E 核机型必须开 ProvideCurrentCpuInfo，否则 XNU 拓扑初始化
        # 除零卡 EXITBS:START（Acidanthera issue 2568 / nullmoth 1401 #110）。
        # 原来写 [4:20] 漏了索引 0-3 的 Arrow Lake（-S/H/HX/U 均为混合架构，
        # 1401 #110 实测 Arrow Lake-HX 不开就卡 EB），给它们 spoof 了 Comet Lake
        # 却不开 CPU 信息补丁，正是卡 EB 组合。
        # 用锚点"新于等于 Alder Lake-N"覆盖 Arrow~Alder 全部混合架构，
        # 未来往列表头插新代也不会漏。
        config["Kernel"]["Quirks"]["ProvideCurrentCpuInfo"] = "AMD" in hardware_report.get("CPU").get(
            "Manufacturer") or self.is_intel_generation_at_or_newer(
                hardware_report.get("CPU").get("Codename"), "Alder Lake-N")
        config["Kernel"]["Patch"] = self.load_kernel_patch(
            hardware_report.get("Motherboard").get("Chipset"),
            hardware_report.get("CPU").get("Manufacturer"),
            hardware_report.get("CPU").get("Codename"),
            hardware_report.get("CPU").get("Core Count"),
            list(hardware_report.get("GPU").items())[
                0][-1].get("Manufacturer"),
            hardware_report.get("Network", {}),
            macos_version,
            kexts,
            config["Kernel"]["Quirks"]["ProvideCurrentCpuInfo"]
        )

        config["Misc"]["BlessOverride"] = []
        config["Misc"]["Boot"]["PickerMode"] = "External"
        # U 盘安装/恢复项属于辅助启动项，Sample 默认 HideAuxiliary=True 会把它藏起来，
        # 开机必须按空格才看得到。引擎源头直接显示，保证安装盘一进菜单就可见。
        config["Misc"]["Boot"]["HideAuxiliary"] = False
        config["Misc"]["Boot"]["ShowPicker"] = True
        config["Misc"]["Debug"]["AppleDebug"] = config["Misc"]["Debug"]["ApplePanic"] = False
        config["Misc"]["Debug"]["DisableWatchDog"] = True
        config["Misc"]["Entries"] = []
        config["Misc"]["Security"]["AllowSetDefault"] = True
        config["Misc"]["Security"]["ScanPolicy"] = 0
        # SBM=Default 只对 T2 机型安全：非 T2 机型（如 MacBookPro14,3/13,3/11,5）
        # 没有真实 Secure Boot manifest，Default 会回退 x86legacy，
        # boot.efi 校验 OS.dmg.root_hash 失败卡 EXITBS:START（实机截图实证）。
        # 真机 Inspiron 5567 (MacBookPro14,3) 用 Disabled 反证了这一点。
        t2_capable = self.smbios_supports_apple_secure_boot(smbios_model)
        secure_boot_model = "Default" if t2_capable and not needs_oclp and self.utils.parse_darwin_version(
            "20.0.0") <= self.utils.parse_darwin_version(macos_version) < self.utils.parse_darwin_version("23.0.0") else "Disabled"
        config["Misc"]["Security"]["SecureBootModel"] = secure_boot_model
        # DmgLoading 必须跟 SecureBootModel 联动，否则从恢复/安装镜像启动会卡在
        # EXITBS:START：SBM=Disabled 时若保留模板默认 Signed，OpenCore 仍去校验
        # usr\standalone\OS.dmg.root_hash，找不到就 Err(0xE) 死在 boot.efi handoff
        # （Tahoe 26 恢复镜像实测）。SBM=Default 才需要 Signed 做签名校验。
        config["Misc"]["Security"]["DmgLoading"] = "Signed" if secure_boot_model == "Default" else "Any"
        config["Misc"]["Security"]["Vault"] = "Optional"
        config["Misc"]["Tools"] = []

        del config["NVRAM"]["Add"][
            "7C436110-AB2A-4BBB-A880-FE41995C9F82"]["#INFO (prev-lang:kbd)"]
        config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"] = self.boot_args(
            hardware_report, macos_version, needs_oclp, kexts, config)
        config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["csr-active-config"] = self.utils.hex_to_bytes(
            self.csr_active_config(modern_nvidia_gpus, macos_version))
        # 固件 NVRAM 里若残留过 secure-boot-model（以前用别的 EFI 启过机），
        # boot.efi 会读它并覆盖 config 里的 Disabled，重新开启 root_hash 校验，
        # 卡在 EXITBS:START。必须在 Delete 里显式清掉——只生成 EFI 不走 U 盘
        # 流程的用户也需要这一项，故放在生成源头（U 盘兜底 stick.py 里另有一份）。
        config["NVRAM"]["Delete"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"].append(
            "csr-active-config")
        config["NVRAM"]["Delete"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"].append(
            "secure-boot-model")
        # 5290 2-in-1 参考 EFI 会清掉旋转锁定变量；若机器此前用 Windows/原厂
        # EFI 写过该变量，OpenCore 继承后会和 MacBookPro15,2 的方向传感器冲突，
        # 表现就是跑码中途弹 🚫。只对该机型补清理，模板已有时不重复追加。
        if self.is_dell_latitude_5290(hardware_report):
            _nvram_delete = config["NVRAM"]["Delete"][
                "7C436110-AB2A-4BBB-A880-FE41995C9F82"]
            if "ForceDisplayRotationInEFI" not in _nvram_delete:
                _nvram_delete.append("ForceDisplayRotationInEFI")
        config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["prev-lang:kbd"] = self.utils.hex_to_bytes(
            "")

        config["PlatformInfo"]["Generic"].update(
            self.smbios.generate_smbios(smbios_model))
        config["PlatformInfo"]["Generic"]["ROM"] = self.utils.hex_to_bytes(
            config["PlatformInfo"]["Generic"]["ROM"])
        config["PlatformInfo"]["UpdateSMBIOSMode"] = "Custom"

        if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("25.0.0"):
            config["UEFI"]["APFS"]["EnableJumpstart"] = False
        config["UEFI"]["APFS"]["MinDate"] = config["UEFI"]["APFS"]["MinVersion"] = -1
        # 官方针对 EB|LD:OFS / Err(0xE) / EXITBS 的 UEFI 侧修复项。
        # 此前只有 U 盘写入 stick.py 兜底，直接生成 EFI 的用户拿不到，
        # 诊断页因此亮红灯。放在生成源头，覆盖所有产出路径。
        config["UEFI"]["APFS"]["JumpstartHotPlug"] = True
        config["UEFI"]["Output"]["ProvideConsoleGop"] = True
        config["UEFI"]["Drivers"] = self.load_drivers(hardware_report.get("BIOS").get(
            "Firmware Type"), hardware_report.get("CPU").get("Codename"), macos_version, config["Misc"]["Boot"]["PickerMode"])
        config["UEFI"]["Input"]["KeySupport"] = hardware_report.get(
            "BIOS").get("Firmware Type") == "UEFI"
        config["UEFI"]["Quirks"]["ForceOcWriteFlash"] = any(device_props.get("Device ID") in pci_data.ThinkPadTWX30IDs and device_props.get(
            "Subsystem ID") in pci_data.ThinkPadTWX30IDs[device_props.get("Device ID")] for device_props in hardware_report.get("System Devices", {}).values())
        config["UEFI"]["Quirks"]["EnableVectorAcceleration"] = not hardware_report.get(
            "CPU").get("Codename") in cpu_data.IntelCPUGenerations[:20]
        config["UEFI"]["Quirks"]["IgnoreInvalidFlexRatio"] = hardware_report.get(
            "CPU").get("Codename") in cpu_data.IntelCPUGenerations[50:]
        config["UEFI"]["Quirks"]["ReleaseUsbOwnership"] = True
        config["UEFI"]["Quirks"]["UnblockFsConnect"] = "HP " in hardware_report.get(
            "Motherboard").get("Name")
        config["UEFI"]["ReservedMemory"] = []

        if kexts[kext_data.kext_index_by_name.get("BlueToolFixup")].checked:
            config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["bluetoothExternalDongleFailed"] = self.utils.hex_to_bytes(
                "00")
            config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["bluetoothInternalControllerInfo"] = self.utils.hex_to_bytes(
                "0000000000000000000000000000")
            config["NVRAM"]["Delete"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"].extend(
                ["bluetoothExternalDongleFailed", "bluetoothInternalControllerInfo"])

        if kexts[kext_data.kext_index_by_name.get("RestrictEvents")].checked:
            revpatch = []
            revblock = []
            if self.utils.parse_darwin_version(macos_version) > self.utils.parse_darwin_version("23.0.0") or \
                    len(config["Booter"]["Patch"]) and self.utils.parse_darwin_version(macos_version) > self.utils.parse_darwin_version("20.4.0"):
                revpatch.append("sbvmm")
            if not (" Core" in hardware_report.get("CPU").get("Processor Name") and
                    hardware_report.get("CPU").get("Codename") in cpu_data.IntelCPUGenerations[28:]):
                config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]["revcpu"] = 1
                config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]["revcpuname"] = hardware_report.get(
                    "CPU").get("Processor Name")
                if self.utils.parse_darwin_version(macos_version) > self.utils.parse_darwin_version("23.0.0"):
                    revpatch.append("cpuname")
                config["PlatformInfo"]["Generic"]["ProcessorType"] = 1537 if int(
                    hardware_report.get("CPU").get("Core Count")) < 8 else 3841
            if "Intel" in hardware_report.get("CPU").get("Manufacturer") and \
                    "Integrated GPU" in list(hardware_report.get("GPU").items())[-1][-1].get("Device Type"):
                intergrated_gpu = list(
                    hardware_report.get("GPU").items())[-1][-1]
                if intergrated_gpu.get("OCLP Compatibility"):
                    config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]["OCLP-Settings"] = "-allow_amfi"
                    if self.utils.parse_darwin_version(macos_version) >= self.utils.parse_darwin_version("20.4.0"):
                        if intergrated_gpu.get("Codename") in ("Broadwell", "Haswell", "Ivy Bridge", "Sandy Bridge"):
                            revblock.append("media")
                        if intergrated_gpu.get("Codename") in ("Kaby Lake", "Skylake", "Broadwell", "Haswell"):
                            revpatch.append("asset")
                        elif intergrated_gpu.get("Codename") in ("Ivy Bridge", "Sandy Bridge"):
                            revpatch.append("f16c")
            if revpatch:
                config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]["revpatch"] = ",".join(
                    revpatch)
            if revblock:
                config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]["revblock"] = ",".join(
                    revblock)

        config["NVRAM"]["Delete"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"] = list(
            config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"].keys())

        return config
