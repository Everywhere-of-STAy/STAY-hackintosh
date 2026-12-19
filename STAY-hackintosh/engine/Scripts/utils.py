import os
import sys
import json
import plistlib
import shutil
import re
import binascii
import subprocess
import pathlib
import zipfile
import tempfile


def pci_did(value):
    """把各种写法的 PCI device ID 归一成 4 位大写 DDDD，取不到返回 ''。

    采集器写 '1002-73DF'，第三方/手工报告可能写 '1002:73df' 或裸 '73DF'。
    以前各处靠 value[5:] 硬砍前 5 位，裸 ID 会被砍成空串，导致 6700XT 等卡
    的 device ID 区间判定全部失效、被误判 Unsupported。统一走这里。
    """
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    # '1002-73DF' / '1002:73DF' → 取第 2 段（device ID）；裸 '73DF' 原样。
    # 兼容带子系统 ID 的三段式 '1002-73DF-00' / '8086-7D67-0000'：
    # device ID 永远是 vendor 之后的第 2 段。旧逻辑从最后一段倒着找，
    # 子系统 ID 恰好是 4 位 hex（如 0000）时会把 '8086-7D67-0000' 误读成
    # '0000'，导致 Core Ultra 7 255HX 的 7D67 核显进不了支持列表、被判
    # "系统不支持"。改为优先取第 2 段，仅当只有 1 段时才取它本身。
    segments = [s.strip().upper() for s in text.replace(":", "-").split("-")]
    if len(segments) >= 2 and re.fullmatch(r"[0-9A-F]{4}", segments[1]):
        return segments[1]
    # 单段裸 ID，或第 2 段不是 4 位 hex 时，退回找第一个符合的 4 位 hex 段。
    for seg in segments:
        if re.fullmatch(r"[0-9A-F]{4}", seg):
            return seg
    return ""


# ── STAY-hackintosh 非交互模式 ──────────────────────────────────────────────
# 引擎被当作库在无窗口的后台进程里调用，没有真人盯着键盘。开启后 request_input
# 不再读 stdin，而是按提示返回一个能让 STAY 引擎走自己默认分支的固定答案：
#   - 纯确认         -> 空串（STAY 引擎用 `or default` 采用建议值）
#   - 菜单 Select... -> "b"（返回，用当前已选/默认）
#   - 数字选择 1-N   -> "1"（第一项）
#   - yes/no         -> "no"（不强制加载、不启用 OCLP 等，保持安全默认）
# 这里不猜设备、不选 macOS、不联网导出、没有死循环检测——那些都由调用方
# （stay_engine.py）在调用引擎前用参数决定。默认值只负责让引擎的默认分支跑完。
NON_INTERACTIVE = False


def _non_interactive_answer(prompt):
    text = prompt or ""
    low = text.lower()
    # 纯确认 / 继续：空串即采用 STAY 引擎自己的默认
    if "press enter" in low or "enter to continue" in low or "enter to exit" in low:
        return ""
    if "enter to go back" in low or "enter to main menu" in low:
        return ""
    # macOS 版本、Codec Layout、Intel WiFi / AMD GPU kext：STAY 引擎用 `or default`
    if "macos version you want" in low or "codec layout" in low:
        return ""
    if "intel wi-fi kext" in low or "select kext for your amd" in low:
        return ""
    # 菜单类：b = Back，用当前默认
    if "select your option" in low or "select an option" in low:
        return "b"
    # yes/no：一律选 no，保持最保守的默认——不强制加载、不启用 OCLP、不扫描 WiFi。
    # 唯一例外是 UEFI 引导：现代机器都该用 UEFI，保持 STAY 引擎的推荐值 Yes。
    if "build efi for uefi" in low:
        return "yes"
    if "yes/no" in low or "(yes/" in low:
        return "no"
    # 数字选择（设备组合 / 设备 / Enter your choice）：第一项
    if "combination" in low or "select a " in low or "enter your choice" in low:
        return "1"
    if "option:" in low:
        return "b"
    # 其余：空串，让 STAY 引擎的 `or default` 生效
    return ""


class Utils:
    def __init__(self, script_name = "STAY EFI 引擎"):
        self.script_name = script_name

    def pci_did(self, value):
        """实例入口：归一 PCI device ID 为 4 位大写 DDDD（见模块级 pci_did）。"""
        return pci_did(value)

    def clean_temporary_dir(self):
        temporary_dir = tempfile.gettempdir()
        
        for file in os.listdir(temporary_dir):
            if file.startswith("ocs_"):
    
                if not os.path.isdir(os.path.join(temporary_dir, file)):
                    continue

                try:
                    shutil.rmtree(os.path.join(temporary_dir, file))
                except Exception:
                    pass
    
    def get_temporary_dir(self):
        return tempfile.mkdtemp(prefix="ocs_")

    def write_file(self, file_path, data):
        file_extension = os.path.splitext(file_path)[1]

        with open(file_path, "w" if file_extension == ".json" else "wb") as file:
            if file_extension == ".json":
                json.dump(data, file, indent=4)
            else:
                if file_extension == ".plist":
                    data = plistlib.dumps(data)

                file.write(data)

    def read_file(self, file_path):
        if not os.path.exists(file_path):
            return None

        file_extension = os.path.splitext(file_path)[1]

        with open(file_path, "r" if file_extension == ".json" else "rb") as file_handle:
            if file_extension == ".plist":
                data = plistlib.load(file_handle)
            elif file_extension == ".json":
                data = json.load(file_handle)
            else:
                data = file_handle.read()
            return data

    def find_matching_paths(self, root_path, extension_filter=None, name_filter=None, type_filter=None):

        def is_valid_item(name):
            if name.startswith("."):
                return False
            if extension_filter and not name.lower().endswith(extension_filter.lower()):
                return False
            if name_filter and name_filter not in name:
                return False
            return True
        
        found_paths = []

        for root, dirs, files in os.walk(root_path):
            relative_root = root.replace(root_path, "")[1:]

            if type_filter in (None, "dir"):
                for d in dirs:
                    if is_valid_item(d):
                        found_paths.append((os.path.join(relative_root, d), "dir"))

            if type_filter in (None, "file"):
                for file in files:
                    if is_valid_item(file):
                        found_paths.append((os.path.join(relative_root, file), "file"))

        return sorted(found_paths, key=lambda path: path[0])

    def create_folder(self, path, remove_content=False):
        if os.path.exists(path):
            if remove_content:
                shutil.rmtree(path)
                os.makedirs(path)
        else:
            os.makedirs(path)

    def hex_to_bytes(self, string):
        try:
            hex_string = re.sub(r'[^0-9a-fA-F]', '', string)

            if len(re.sub(r"\s+", "", string)) != len(hex_string):
                return string
            
            return binascii.unhexlify(hex_string)
        except binascii.Error:
            return string
    
    def int_to_hex(self, number):
        return format(number, '02X')
    
    def to_little_endian_hex(self, hex_string):
        hex_string = hex_string.lower().lstrip("0x")

        return ''.join(reversed([hex_string[i:i+2] for i in range(0, len(hex_string), 2)])).upper()
    
    def string_to_hex(self, string):
        return ''.join(format(ord(char), '02X') for char in string)
    
    def extract_zip_file(self, zip_path, extraction_directory=None):
        if extraction_directory is None:
            extraction_directory = os.path.splitext(zip_path)[0]
        
        os.makedirs(extraction_directory, exist_ok=True)
        
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            zip_ref.extractall(extraction_directory)

    def contains_any(self, data, search_item, start=0, end=None):
        return next((item for item in data[start:end] if item.lower() in search_item.lower()), None)

    def normalize_path(self, path):
        path = re.sub(r'^[\'"]+|[\'"]+$', '', path)
        
        path = path.strip()
        
        path = os.path.expanduser(path)
        
        if os.name == 'nt':
            path = path.replace('\\', '/')
            path = re.sub(r'/+', '/', path)
        else:
            path = path.replace('\\', '')
        
        path = os.path.normpath(path)
        
        return str(pathlib.Path(path).resolve())
    
    def parse_darwin_version(self, darwin_version):
        major, minor, patch = map(int, darwin_version.split('.'))
        return major, minor, patch
    
    def open_folder(self, folder_path):
        if os.name == 'posix':
            if 'darwin' in os.uname().sysname.lower():
                subprocess.run(['open', folder_path])
            else:
                subprocess.run(['xdg-open', folder_path])
        elif os.name == 'nt':
            os.startfile(folder_path)

    def request_input(self, prompt="Press Enter to continue..."):
        if NON_INTERACTIVE:
            return _non_interactive_answer(prompt)
        user_response = input(prompt)

        if not isinstance(user_response, str):
            user_response = str(user_response)
        
        return user_response

    def progress_bar(self, title, steps, current_step_index, done=False):
        self.head(title)
        print("")
        if done:
            for step in steps:
                print("  [\033[92m✓\033[0m] {}".format(step))
        else:
            for i, step in enumerate(steps):
                if i < current_step_index:
                    print("  [\033[92m✓\033[0m] {}".format(step))
                elif i == current_step_index:
                    print("  [\033[1;93m>\033[0m] {}...".format(step))
                else:
                    print("  [ ] {}".format(step))
        print("")

    def head(self, text = None, width = 68, resize=True):
        if resize:
            self.adjust_window_size()
        os.system('cls' if os.name=='nt' else 'clear')
        if text == None:
            text = self.script_name
        separator = "═" * (width - 2)
        title = " {} ".format(text)
        if len(title) > width - 2:
            title = title[:width-4] + "..."
        title = title.center(width - 2)
        
        print("╔{}╗\n║{}║\n╚{}╝".format(separator, title, separator))
    
    def adjust_window_size(self, content=""):
        lines = content.splitlines()
        rows = len(lines)
        cols = max(len(line) for line in lines) if lines else 0
        print('\033[8;{};{}t'.format(max(rows+6, 30), max(cols+2, 100)))

    def exit_program(self):
        self.head()
        width = 68
        print("")
        print("更多信息、错误反馈与参与贡献：".center(width))
        print("")

        separator = "─" * (width - 4)
        print(f" ┌{separator}┐ ")
        
        contacts = {
            "Facebook": "https://www.facebook.com/macforce2601",
            "Telegram": "https://t.me/lzhoang2601",
            "GitHub": "https://github.com/stay-hackintosh/STAY-hackintosh"
        }
        
        for platform, link in contacts.items():
            line = f" * {platform}: {link}"
            print(f" │{line.ljust(width - 4)}│ ")

        print(f" └{separator}┘ ")
        print("")
        print("感谢使用！".center(width))
        print("")
        self.request_input("Press Enter to exit.".center(width))
        sys.exit(0)