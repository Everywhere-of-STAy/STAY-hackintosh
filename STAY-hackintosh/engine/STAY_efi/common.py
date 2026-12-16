"""独立 EFI 引擎通用工具：日志、报告归一化、类型安全读取。"""

import copy
import json
import os
import re
import sys
import tempfile


def log(message=""):
    sys.stdout.write("{}\n".format(message))
    sys.stdout.flush()


def read_json(path):
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle)


def write_json(path, value):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)


def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_list(value):
    if isinstance(value, list):
        return value
    if value in (None, ""):
        return []
    return [value]


def text(value, default=""):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def lower(value):
    return text(value).lower()


def report_blob(report):
    """把报告拍平成可被关键词搜索的字符串，避免依赖某几个固定字段名。"""
    try:
        return json.dumps(report, ensure_ascii=False, sort_keys=True).lower()
    except Exception:
        return str(report).lower()


REQUIRED_SECTIONS = (
    "Motherboard", "CPU", "GPU", "Network", "USB Controllers", "Storage Controllers",
)


def normalize_report(path, logger=log):
    """补齐采集器未导出的空段，不改动用户原始报告。

    以前的失败来自“某段不存在就裸链 .get().get()”；这里只补空段，
    不猜设备、不伪造硬件，保证后续规则能按名称/特征稳定判断。
    """
    path = os.path.abspath(os.path.expanduser(str(path)))
    try:
        data = read_json(path)
    except Exception as exc:
        logger("  [硬件报告] 读取失败（{}），按原始路径继续。".format(type(exc).__name__))
        return path, {}

    if not isinstance(data, dict):
        logger("  [硬件报告] 格式不是 JSON 对象，按原始路径继续。")
        return path, {}

    missing = [key for key in REQUIRED_SECTIONS
               if key not in data or data[key] is None]
    if not missing:
        return path, data

    fixed = copy.deepcopy(data)
    for key in missing:
        fixed[key] = {}

    fd, tmp = tempfile.mkstemp(prefix="stay-report-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(fixed, handle, ensure_ascii=False)
        logger("  [硬件报告] 补齐未导出空段：{}（原文件未改动）".format("、".join(missing)))
        return tmp, fixed
    except Exception as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        logger("  [硬件报告] 补段失败（{}），按原始路径继续。".format(type(exc).__name__))
        return path, data


def find_first_key(section, *needles):
    """在报告的字典段里按名称找第一个命中的条目。"""
    data = as_dict(section)
    for key, value in data.items():
        hay = "{} {}".format(key, report_blob(value))
        if all(needle.lower() in hay for needle in needles):
            return text(key), as_dict(value)
    return "", {}


def contains_any(blob, *needles):
    return any(text(needle).lower() in blob.lower() for needle in needles if needle)


def flatten_devices(section):
    """把报告中的设备段转成可展示的 (名称, 信息) 列表。

    兼容两种采集格式：
      1. 字典：{设备名: {Device ID:..., ...}, ...}（旧采集器）
      2. 列表：[{Name:..., Device ID:..., Vendor:...}, ...]（自研采集器）
    以前只处理字典，导致列表格式的 GPU/网卡整段被当成空，核显识别失败、
    SMBIOS 误判成 MacPro7,1、framebuffer/兼容性规则全部失效。
    """
    result = []
    if isinstance(section, list):
        for item in section:
            if not isinstance(item, dict):
                continue
            name = text(item.get("Name") or item.get("name") or item.get("Device") or "")
            if not name:
                # 没有名称也保留整条信息，避免丢设备；用一个稳定的显示名。
                name = text(item.get("Device ID") or "Unnamed Device")
            result.append((name, item))
        return result
    for key, value in as_dict(section).items():
        result.append((text(key), as_dict(value) if isinstance(value, dict) else {"value": value}))
    return result


def device_id(info):
    return text(info.get("Device ID") or info.get("Device") or info.get("device_id"))


def major_darwin(value):
    match = re.match(r"^\s*(\d+)", text(value))
    return int(match.group(1)) if match else 0


def normalize_darwin(value):
    """把 macOS 版本归一为 Darwin 字符串。

    - 已是 Darwin（<=25 的主版本，如 21/23/25.99.99）原样保留。
    - 营销版本 26.x（Tahoe）-> 25.99.99；27+ 按 每代 +1 推算暂映射到 25.x 上限。
    这样 UI 传 25.99.99 或历史调用传 26.0 都得到一致的 Darwin 主版本。
    """
    major = major_darwin(value)
    if not major:
        return text(value)
    if major <= 25:
        return "{}.99.99".format(major) if "." not in text(value) else text(value)
    # 营销版本：26(Tahoe)->Darwin 25，更新系统暂按 25 上限处理
    darwin_major = min(25, major - 1)
    return "{}.99.99".format(darwin_major)
