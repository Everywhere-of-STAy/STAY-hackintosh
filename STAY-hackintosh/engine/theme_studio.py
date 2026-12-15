#!/usr/bin/env python3
"""OpenCore 主题包：检查、应用，以及本工具内置的主题编辑器。

遵循 OC Theme Studio 的 EFI 安装规则：
  * 只覆盖 EFI/OC/Resources/Image/<PickerVariant> 与 Font / Label / Sound，
    不碰 PlatformInfo（序列号 / MLB / ROM / UUID）、NVRAM、ACPI、Kernel/Kexts、
    Drivers、Tools、UEFI、DeviceProperties、Booter。
  * 只合并 Misc → Boot → PickerMode / PickerVariant。
  * 写入前备份原 Resources 与 config.plist。

命令：
    python theme_studio.py inspect <主题包>
    python theme_studio.py apply <主题包> <EFI 根目录>
    python theme_studio.py create <主题目录> [--name 名称] [--variant 变体] [--style 风格] [--color #RRGGBB] [--force]
    python theme_studio.py pack <主题目录> <输出.zip>
    python theme_studio.py import-efi <EFI 根目录> <主题目录>
    python theme_studio.py import-theme <主题包> <主题目录> [--name 名称]

create / pack 使用 Python 标准库生成 PNG 与 ICNS，不依赖 Pillow。
"""
import json
import math
import os
import plistlib
import re
import shutil
import struct
import sys
import tempfile
import time
import zipfile
import zlib

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

KEEP = ("Font", "Label", "Sound", "Image")
MERGE_KEYS = ("PickerMode", "PickerVariant")
FORMAT = "hackintosh-tool-theme/1"

STYLES = {
    "aurora":  {"name": "极光",   "color": "#59D2FE", "base": (13, 18, 38)},
    "cyber":   {"name": "赛博霓虹", "color": "#FF3AA7", "base": (10, 10, 22)},
    "ocean":   {"name": "深海",   "color": "#35C4D7", "base": (8, 26, 42)},
    "forest":  {"name": "森林",   "color": "#86D68A", "base": (12, 28, 24)},
    "sunset":  {"name": "落日",   "color": "#FF9E64", "base": (34, 16, 35)},
    "minimal": {"name": "极简",   "color": "#B7C6DA", "base": (22, 25, 31)},
}

ICON_KINDS = ("Apple", "Windows", "Linux", "Recovery", "Tools", "Restart", "ShutDown")
BOOT_LABELS = {
    "Apple": "macOS", "Windows": "Windows", "Linux": "Linux",
    "Recovery": "Recovery", "Tools": "Tools", "Restart": "Restart", "ShutDown": "ShutDown",
}
ASSET_FILES = {
    "background": "Background.png",
    "selected": "Selected.png",
    "cursor": "Cursor.png",
    "dot": "Dot.png",
    "btnFocus": "BtnFocus.png",
}


def log(msg=""):
    sys.stdout.write(str(msg) + "\n")
    sys.stdout.flush()


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=1))


# ── 小工具 ──────────────────────────────────────────────────────────────────
def _color(value, default="#59D2FE"):
    if not isinstance(value, str):
        value = ""
    m = re.fullmatch(r"\s*#?([0-9a-fA-F]{6})\s*", value)
    if not m:
        m = re.fullmatch(r"\s*#?([0-9a-fA-F]{3})\s*", value)
        if m:
            v = m.group(1)
            value = "#" + "".join(c * 2 for c in v)
        else:
            value = default
    else:
        value = "#" + m.group(1)
    v = value.lstrip("#")
    return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)), value


def _c8(v):
    return max(0, min(255, int(v)))


def _png_chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _png_bytes(width, height, pixel):
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0
        for x in range(width):
            r, g, b, a = pixel(x, y)
            raw.extend((_c8(r), _c8(g), _c8(b), _c8(a)))
    return (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + _png_chunk(b"IEND", b""))


def _write_png(path, width, height, pixel):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(_png_bytes(width, height, pixel))


def _icns_bytes(kind, accent):
    reps = {}
    for size, code in ((128, "ic07"), (256, "ic08")):
        reps[code] = _png_bytes(size, size, _icon_pixel(kind, accent, size))
    body = b"".join(code.encode("ascii") + struct.pack(">I", 8 + len(data)) + data
                    for code, data in reps.items())
    return b"icns" + struct.pack(">I", 8 + len(body)) + body


def _png_to_icns(data):
    """把用户选的 PNG 直接包成 ICNS（ic08 条目就是原始 PNG 字节，OC 原生支持）。"""
    if data[:4] == b"icns":
        return data
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError("图标必须是 PNG 或 ICNS 文件。")
    rep = b"ic08" + struct.pack(">I", 8 + len(data)) + data
    return b"icns" + struct.pack(">I", 8 + len(rep)) + rep


def _icns_to_png(data):
    """从 ICNS 里取出可预览的 PNG（给界面用），取不到返回 None。"""
    if data[:4] != b"icns":
        return None
    pos = 8
    while pos + 8 <= len(data):
        size = struct.unpack(">I", data[pos + 4:pos + 8])[0]
        if size < 8 or pos + size > len(data):
            break
        chunk = data[pos + 8:pos + size]
        if chunk[:8] == b"\x89PNG\r\n\x1a\n":
            return chunk
        pos += size
    return None


def _icon_pixel(kind, accent, size):
    ar, ag, ab = accent
    cx = cy = (size - 1) / 2.0
    radius = size * 0.40
    edge = size * 0.018

    def pixel(x, y):
        dx, dy = x - cx, y - cy
        d = math.hypot(dx, dy)
        if d > radius:
            return (0, 0, 0, 0)
        border = d > radius - max(2, edge * 3)
        base = accent if border else (17, 20, 30)
        # 白色符号：用简单几何保持各图标可辨认，不依赖任何绘图库。
        q = radius / 10.0
        sym = False
        if kind == "Apple":
            sym = d < q * 4.0 or (q * 1.5 < dx < q * 5.5 and -q * 6.5 < dy < -q * 3.4)
        elif kind == "Windows":
            sym = (abs(dx - q * 2.2) < q * 1.8 and abs(dy - q * 2.2) < q * 1.8) or \
                  (abs(dx + q * 2.2) < q * 1.8 and abs(dy - q * 2.2) < q * 1.8) or \
                  (abs(dx - q * 2.2) < q * 1.8 and abs(dy + q * 2.2) < q * 1.8) or \
                  (abs(dx + q * 2.2) < q * 1.8 and abs(dy + q * 2.2) < q * 1.8)
        elif kind == "Linux":
            sym = (abs(dx) < q * 2.6 and abs(dy + q) < q * 3.2) or \
                  (abs(abs(dx) - q * 1.2) < q * 0.6 and abs(dy + q * 2.2) < q * 0.7)
        elif kind == "Recovery":
            sym = (abs(dx) < q * 1.9 and abs(dy) < q * 6.0) or \
                  (abs(dy) < q * 1.9 and abs(dx) < q * 6.0)
        elif kind == "Tools":
            sym = (abs(dx - q * 1.8) < q * 1.4 and dy > -q * 4.0 and dy < q * 5.0) or \
                  (d < q * 2.6 and dx < -q * 0.5)
        elif kind == "Restart":
            sym = (q * 3.2 < d < q * 5.4 and dx < -q * 1.0) or \
                  (dx < -q * 3.0 and -q * 5.4 < dy < -q * 2.4)
        else:  # ShutDown
            sym = (q * 3.2 < d < q * 5.2 and dy < q * 2.0) or \
                  (abs(dx) < q * 1.2 and q * 0.5 < dy < q * 5.5)
        if sym:
            return (246, 248, 252, 255)
        return (base[0], base[1], base[2], 255)

    return pixel


def _background_pixel(style, accent, width, height):
    ar, ag, ab = accent
    base = STYLES.get(style, STYLES["aurora"])["base"]

    def pixel(x, y):
        u = x / max(1, width - 1)
        v = y / max(1, height - 1)
        k = 0.16 + 0.30 * v
        r = base[0] * (1 - k) + ar * k * 0.42
        g = base[1] * (1 - k) + ag * k * 0.42
        b = base[2] * (1 - k) + ab * k * 0.42
        vig = 1.0 - 0.45 * min(1.0, ((u - 0.5) ** 2 + (v - 0.5) ** 2) * 2.4)
        r, g, b = r * vig, g * vig, b * vig
        if style == "aurora":
            band = math.exp(-((v - 0.34 - 0.07 * math.sin(u * 5.2)) ** 2) / 0.005)
            r += ar * band * 0.30
            g += ag * band * 0.30
            b += ab * band * 0.30
        elif style == "cyber":
            grid = 1 if (x % 88 < 2 or y % 66 < 2) else 0
            r += ar * grid * 0.20
            g += ag * grid * 0.20
            b += ab * grid * 0.20
            sun = math.hypot(u - 0.5, v - 0.72)
            if sun < 0.20:
                w = 1 - sun / 0.20
                r += ar * w * 0.35
                g += ag * w * 0.10
                b += ab * w * 0.25
        elif style == "ocean":
            wave = math.sin(u * 9.0 + v * 4.0) * math.exp(-((v - 0.62) ** 2) / 0.05)
            r += ar * wave * 0.16
            g += ag * wave * 0.16
            b += ab * wave * 0.16
        elif style == "forest":
            hill = 0.66 + 0.06 * math.sin(u * 6.3) + 0.03 * math.sin(u * 14.0)
            if v > hill:
                w = (v - hill) / (1 - hill)
                r = r * (1 - w) + (5, 14, 12)[0] * w
                g = g * (1 - w) + (5, 14, 12)[1] * w
                b = b * (1 - w) + (5, 14, 12)[2] * w
        elif style == "sunset":
            sun = math.hypot(u - 0.62, v - 0.58)
            if sun < 0.24:
                w = 1 - sun / 0.24
                r += 255 * w * 0.32
                g += 150 * w * 0.22
                b += 80 * w * 0.14
        grain = (((x * 73856093) ^ (y * 19349663)) % 15) - 7
        return r + grain * 0.7, g + grain * 0.7, b + grain * 0.7, 255

    return pixel


def _selected_pixel(accent):
    ar, ag, ab = accent
    width, height = 400, 84

    def pixel(x, y):
        m = min(x, y, width - 1 - x, height - 1 - y)
        if m < 4:
            return ar, ag, ab, 235
        if m < 12:
            return ar, ag, ab, 90
        return ar, ag, ab, 34

    return _png_bytes(width, height, pixel)


def _frame_pixel(accent, width, height, alpha):
    ar, ag, ab = accent

    def pixel(x, y):
        m = min(x, y, width - 1 - x, height - 1 - y)
        return (ar, ag, ab, alpha) if m < 3 else (0, 0, 0, 0)

    return _png_bytes(width, height, pixel)


def _cursor_pixel(accent):
    ar, ag, ab = accent
    width, height = 44, 88

    def pixel(x, y):
        u, v = x / width, y / height
        inside = (0.18 + v * 0.36) < u < (0.82 - v * 0.20) and 0.08 < v < 0.92
        return (ar, ag, ab, 225) if inside else (0, 0, 0, 0)

    return _png_bytes(width, height, pixel)


def _dot_pixel(accent):
    ar, ag, ab = accent
    size = 20
    c = (size - 1) / 2.0

    def pixel(x, y):
        return (ar, ag, ab, 230) if math.hypot(x - c, y - c) < size * 0.3 else (0, 0, 0, 0)

    return _png_bytes(size, size, pixel)


# ── 主题包读写 ──────────────────────────────────────────────────────────────
def _open_bundle(path):
    """返回 (临时目录或 None, 主题根目录)。"""
    if os.path.isdir(path):
        return None, path
    if not os.path.isfile(path):
        raise RuntimeError("主题包不存在：" + path)
    tmp = tempfile.mkdtemp(prefix="octheme-")
    try:
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if name.endswith("/") or ".." in name.split("/"):
                    continue
                target = os.path.join(tmp, *name.split("/"))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with z.open(name) as src, open(target, "wb") as fh:
                    shutil.copyfileobj(src, fh)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return tmp, tmp


def _find_resources(root):
    for rel in ("EFI/OC/Resources", "OC/Resources", "Resources"):
        p = os.path.join(root, *rel.split("/"))
        if os.path.isdir(p):
            return p
    return None


def _find_config(root):
    for rel in ("EFI/OC/config.plist", "OC/config.plist", "config.plist"):
        p = os.path.join(root, *rel.split("/"))
        if os.path.isfile(p):
            return p
    return None


def _manifest(root):
    for rel in ("oc-efi-manifest.json", "manifest.json", "theme.json"):
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    return json.load(fh)
            except Exception:
                return {}
    return {}


def _theme_info(root):
    info = _manifest(root)
    return info if info.get("format") == FORMAT or "variant" in info else {}


def _pick_from_config(cfg_path):
    if not cfg_path:
        return {}
    try:
        with open(cfg_path, "rb") as fh:
            data = plistlib.load(fh)
        boot = (data.get("Misc") or {}).get("Boot") or {}
        return {k: boot[k] for k in MERGE_KEYS if k in boot}
    except Exception as e:
        log("WARN 读取主题包 config.plist 失败：" + str(e))
        return {}


def _assets_for(image_dir):
    found = {}
    for key, name in ASSET_FILES.items():
        if os.path.isfile(os.path.join(image_dir, name)):
            found[key] = name
    return found


def _clean_name(name):
    """跳过 macOS 压缩包里常见的垃圾条目。"""
    return name not in ("__MACOSX", ".DS_Store") and not name.startswith("._")


def _has_theme_files(directory):
    if not os.path.isdir(directory):
        return False
    return any(f.lower().endswith((".icns", ".png", ".l2x", ".lbl"))
               for f in os.listdir(directory) if _clean_name(f))


def _variant_dir(root, variant):
    """PickerVariant 允许用 \\ 或 / 表示子目录（chris1111\\Flavours-XXX）。"""
    parts = [p for p in re.split(r"[\\/]", variant or "") if p and p not in (".", "..")]
    return os.path.join(root, *parts) if parts else root


def _copy_tree_clean(src, dst):
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copytree(src, dst, ignore=lambda _, names: [n for n in names if not _clean_name(n)])


def _detect_variant(root, resources, preferred=""):
    """从 config / theme.json / 目录结构里推断真正的 PickerVariant。

    chris1111 主题仓库把图标放在 Resources/Image/chris1111/<主题名>/ 下，
    配置里要写 chris1111\\<主题名>，所以这里要能识别两层路径。
    """
    picker = _pick_from_config(_find_config(root))
    info = _theme_info(root)
    hints = [info.get("variant", ""), picker.get("PickerVariant", ""), preferred]
    image_root = os.path.join(resources, "Image") if resources else ""

    for hint in hints:
        hint = str(hint or "").strip().strip("\\/")
        if not hint:
            continue
        normalized = hint.replace("/", "\\")
        if os.path.isdir(_variant_dir(image_root, normalized)):
            return normalized

    candidates = []
    if os.path.isdir(image_root):
        for top in sorted(os.listdir(image_root)):
            if not _clean_name(top) or not os.path.isdir(os.path.join(image_root, top)):
                continue
            top_path = os.path.join(image_root, top)
            if _has_theme_files(top_path):
                candidates.append(top)
            for sub in sorted(os.listdir(top_path)):
                if not _clean_name(sub) or not os.path.isdir(os.path.join(top_path, sub)):
                    continue
                if _has_theme_files(os.path.join(top_path, sub)):
                    candidates.append(top + "\\" + sub)

    pref = os.path.splitext(os.path.basename(str(preferred or "")))[0].lower()
    for candidate in candidates:
        if pref and candidate.rsplit("\\", 1)[-1].lower() == pref:
            return candidate
    return candidates[0] if candidates else ""


# ── inspect ─────────────────────────────────────────────────────────────────
def cmd_inspect(args):
    tmp, root = _open_bundle(args.package)
    try:
        res = _find_resources(root)
        cfg = _find_config(root)
        info = _theme_info(root)
        manifest = _manifest(root)
        out = {
            "package": os.path.basename(args.package.rstrip("\\/")),
            "resources": bool(res),
            "config": bool(cfg),
            "picker": _pick_from_config(cfg),
            "images": [],
            "manifest_keys": sorted(manifest.keys())[:20],
            "theme": {
                "name": info.get("name", ""),
                "variant": info.get("variant", ""),
                "style": info.get("style", ""),
                "color": info.get("color", ""),
                "assets": info.get("assets", {}),
                "icons": list((info.get("icons") or {}).keys()),
            } if info else None,
        }
        if res:
            image = os.path.join(res, "Image")
            if os.path.isdir(image):
                entries = sorted(os.listdir(image))
                out["images"] = entries[:30]
                variant = _detect_variant(root, res, os.path.basename(args.package))
                if variant:
                    out["variant"] = variant
                    image_dir = _variant_dir(image, variant)
                    out["assets"] = _assets_for(image_dir)
                    out["icons"] = sorted(f for f in os.listdir(image_dir)
                                          if f.lower().endswith(".icns") and f not in ASSET_FILES.values())
        emit(out)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


# ── set-assets：自己换背景 / 换启动项图标 ──────────────────────────────────
def cmd_set_assets(args):
    root = os.path.abspath(args.theme_dir)
    info = _theme_info(root)
    if not info:
        raise RuntimeError("目录里没有 theme.json，不是可编辑的主题：" + root)
    variant = info.get("variant") or "Custom"
    image = os.path.join(root, "Resources", "Image", variant)
    os.makedirs(image, exist_ok=True)
    changed = []

    if args.background:
        src = os.path.abspath(args.background)
        if not os.path.isfile(src):
            raise RuntimeError("背景图不存在：" + src)
        with open(src, "rb") as fh:
            data = fh.read()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise RuntimeError("背景图必须是 PNG 格式。")
        with open(os.path.join(image, ASSET_FILES["background"]), "wb") as fh:
            fh.write(data)
        info.setdefault("assets", {})["background"] = ASSET_FILES["background"]
        changed.append("背景图")

    for spec in args.icon or []:
        if "=" not in spec:
            raise RuntimeError("图标参数格式应为 启动项=路径，例如 Apple=icon.png：" + spec)
        kind, path = spec.split("=", 1)
        kind = kind.strip()
        if kind not in ICON_KINDS:
            raise RuntimeError("未知启动项 " + kind + "；可用：" + "、".join(ICON_KINDS))
        src = os.path.abspath(path.strip())
        if not os.path.isfile(src):
            raise RuntimeError("图标文件不存在：" + src)
        with open(src, "rb") as fh:
            data = fh.read()
        icns = _png_to_icns(data)
        with open(os.path.join(image, kind + ".icns"), "wb") as fh:
            fh.write(icns)
        info.setdefault("icons", {})[kind] = kind + ".icns"
        # 存一份 PNG 供界面预览（不写进 EFI，apply 只拷 ICNS）。
        preview = _icns_to_png(icns)
        if preview:
            os.makedirs(os.path.join(root, "Preview"), exist_ok=True)
            with open(os.path.join(root, "Preview", kind + ".png"), "wb") as fh:
                fh.write(preview)
        changed.append(kind + " 图标")

    if not changed:
        raise RuntimeError("没有要替换的资源。")
    with open(os.path.join(root, "theme.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh, ensure_ascii=False, indent=2)
    log("OK 已替换：" + "、".join(changed))
    emit({"dir": root, "variant": variant, "changed": changed,
          "background": os.path.join(image, ASSET_FILES["background"]) if args.background else ""})
    return 0


# ── create：内置主题编辑器 ──────────────────────────────────────────────────
def cmd_create(args):
    root = os.path.abspath(args.dir)
    name = (args.name or os.path.basename(root) or "我的主题").strip()
    variant = (args.variant or "Custom").strip() or "Custom"
    if not re.fullmatch(r"[A-Za-z0-9 _-]{1,40}", variant):
        raise RuntimeError("变体名只能用英文字母、数字、空格、下划线和连字符（40 字符以内）。")
    style = args.style if args.style in STYLES else "aurora"
    accent, color = _color(args.color, STYLES[style]["color"])
    theme_json = os.path.join(root, "theme.json")
    if os.path.exists(theme_json) and not args.force:
        raise RuntimeError("这个目录已经是主题了；换一个目录，或加 --force 重新生成资源。")
    if os.path.exists(theme_json) and not args.name:
        name = _theme_info(root).get("name", name)
    os.makedirs(root, exist_ok=True)

    info = {
        "format": FORMAT,
        "name": name,
        "variant": variant,
        "style": style,
        "color": color,
        "pickerMode": "External",
        "assets": dict(ASSET_FILES),
        "icons": {kind: kind + ".icns" for kind in ICON_KINDS},
        "labels": dict(BOOT_LABELS),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(theme_json, "w", encoding="utf-8") as fh:
        json.dump(info, fh, ensure_ascii=False, indent=2)

    image = os.path.join(root, "Resources", "Image", variant)
    os.makedirs(image, exist_ok=True)
    log("生成背景 1600×900（" + STYLES[style]["name"] + " / " + color + "）…")
    _write_png(os.path.join(image, ASSET_FILES["background"]), 1600, 900,
               _background_pixel(style, accent, 1600, 900))
    with open(os.path.join(image, ASSET_FILES["selected"]), "wb") as fh:
        fh.write(_selected_pixel(accent))
    with open(os.path.join(image, ASSET_FILES["cursor"]), "wb") as fh:
        fh.write(_cursor_pixel(accent))
    with open(os.path.join(image, ASSET_FILES["dot"]), "wb") as fh:
        fh.write(_dot_pixel(accent))
    with open(os.path.join(image, ASSET_FILES["btnFocus"]), "wb") as fh:
        fh.write(_frame_pixel(accent, 300, 60, 210))
    # 同时导出 PNG 预览：界面右侧的大预览框要能立刻看到每个启动项图标，
    # 不能只给 ICNS（WinUI 的 Image 控件不认 ICNS）。
    preview = os.path.join(root, "Preview")
    os.makedirs(preview, exist_ok=True)
    for kind in ICON_KINDS:
        icns = _icns_bytes(kind, accent)
        with open(os.path.join(image, kind + ".icns"), "wb") as fh:
            fh.write(icns)
        png = _icns_to_png(icns)
        if png:
            with open(os.path.join(preview, kind + ".png"), "wb") as fh:
                fh.write(png)
    log("OK 已生成 " + str(len(ICON_KINDS)) + " 个启动项图标（含 PNG 预览）")
    emit({"dir": root, "name": name, "variant": variant, "style": style, "color": color,
          "imageDir": image, "assets": ASSET_FILES, "icons": ICON_KINDS})
    return 0


# ── pack ────────────────────────────────────────────────────────────────────
def cmd_pack(args):
    root = os.path.abspath(args.theme_dir)
    info = _theme_info(root)
    if not info:
        raise RuntimeError("目录里没有 theme.json，不是本工具可编辑的主题：" + root)
    variant = info.get("variant") or "Custom"
    out = os.path.abspath(args.output)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        res = os.path.join(root, "Resources")
        if os.path.isdir(res):
            for base, _, files in os.walk(res):
                for f in files:
                    full = os.path.join(base, f)
                    z.write(full, os.path.join("EFI", "OC", "Resources",
                                               os.path.relpath(full, res)).replace("\\", "/"))
                    count += 1
        else:
            raise RuntimeError("主题目录里没有 Resources 目录。")
        z.write(os.path.join(root, "theme.json"), "theme.json")
        minimal = {"Misc": {"Boot": {
            "PickerMode": info.get("pickerMode", "External"),
            "PickerVariant": variant,
        }}}
        z.writestr("EFI/OC/config.plist", plistlib.dumps(minimal))
    log("OK 主题包已生成：" + out + "（" + str(count) + " 个资源文件）")
    emit({"zip": out, "name": info.get("name", ""), "variant": variant, "files": count})
    return 0


# ── import-efi：把已有 EFI 里的主题变成可编辑主题 ───────────────────────────
def cmd_import_efi(args):
    efi_root = os.path.abspath(args.efi_root)
    nested = os.path.join(efi_root, "EFI")
    if not os.path.isfile(os.path.join(efi_root, "OC", "config.plist")) and os.path.isdir(nested):
        efi_root = nested
    oc = os.path.join(efi_root, "OC")
    src_res = os.path.join(oc, "Resources")
    if not os.path.isdir(src_res):
        raise RuntimeError("EFI 里没有 OC/Resources，无法导入主题。")

    picker = _pick_from_config(os.path.join(oc, "config.plist"))
    image_root = os.path.join(src_res, "Image")
    variants = [d for d in sorted(os.listdir(image_root))
                if os.path.isdir(os.path.join(image_root, d))] if os.path.isdir(image_root) else []
    variant = picker.get("PickerVariant") or (variants[0] if variants else "Custom")
    src_image = os.path.join(image_root, variant)
    if not os.path.isdir(src_image):
        src_image = image_root  # 平铺的 Image 目录

    dest = os.path.abspath(args.theme_dir)
    if os.path.exists(os.path.join(dest, "theme.json")):
        raise RuntimeError("目标目录已经是主题；请换一个目录。")
    dst_image = os.path.join(dest, "Resources", "Image", variant)
    os.makedirs(dst_image, exist_ok=True)
    for f in sorted(os.listdir(src_image)):
        src = os.path.join(src_image, f)
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(dst_image, f))
    for item in ("Font", "Label", "Sound"):
        src = os.path.join(src_res, item)
        if os.path.exists(src):
            dst = os.path.join(dest, "Resources", item)
            shutil.copytree(src, dst) if os.path.isdir(src) else shutil.copyfile(src, dst)

    accent, color = _color(None, STYLES["aurora"]["color"])
    info = {
        "format": FORMAT,
        "name": os.path.basename(dest) or "导入的主题",
        "variant": variant,
        "style": "imported",
        "color": color,
        "pickerMode": picker.get("PickerMode", "External"),
        "assets": _assets_for(dst_image),
        "icons": {f: f for f in sorted(os.listdir(dst_image))
                  if f.lower().endswith((".icns", ".png")) and f not in ASSET_FILES.values()},
        "labels": dict(BOOT_LABELS),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(os.path.join(dest, "theme.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh, ensure_ascii=False, indent=2)
    log("OK 已从 EFI 导入主题：" + variant)
    emit({"dir": dest, "name": info["name"], "variant": variant, "assets": info["assets"],
          "icons": list(info["icons"])})
    return 0


# ── import-theme：把仓库下载的 OC 主题包变成可编辑的本地主题 ──────────────
def cmd_import_theme(args):
    tmp, root = _open_bundle(args.package)
    try:
        res = _find_resources(root)
        if not res:
            raise RuntimeError("主题包里没有 Resources 目录（EFI/OC/Resources、OC/Resources 或 Resources）")
        preferred = args.name or os.path.splitext(os.path.basename(args.package))[0]
        variant = _detect_variant(root, res, preferred)
        if not variant:
            raise RuntimeError("主题包里没有可识别的 Image 变体目录。")

        dest = os.path.abspath(args.theme_dir)
        if os.path.exists(os.path.join(dest, "theme.json")):
            raise RuntimeError("目标目录已经是主题；请换一个目录。")

        src_image = _variant_dir(os.path.join(res, "Image"), variant)
        dst_image = os.path.join(dest, "Resources", "Image", *variant.split("\\"))
        _copy_tree_clean(src_image, dst_image)
        for item in ("Font", "Label", "Sound"):
            src = os.path.join(res, item)
            if os.path.exists(src):
                _copy_tree_clean(src, os.path.join(dest, "Resources", item))

        _, color = _color(None, STYLES["aurora"]["color"])
        icons = [f for f in sorted(os.listdir(dst_image))
                 if f.lower().endswith(".icns") and f not in ASSET_FILES.values()]
        info = {
            "format": FORMAT,
            "name": (args.name or os.path.splitext(os.path.basename(args.package))[0]).strip() or "仓库主题",
            "variant": variant,
            "style": "imported",
            "color": color,
            "pickerMode": "External",
            "assets": _assets_for(dst_image),
            "icons": {f: f for f in icons},
            "labels": dict(BOOT_LABELS),
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source": os.path.basename(args.package),
        }
        with open(os.path.join(dest, "theme.json"), "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False, indent=2)
        log("OK 已导入仓库主题：" + variant + "（" + str(len(icons)) + " 个图标）")
        emit({"dir": dest, "name": info["name"], "variant": variant,
              "assets": info["assets"], "icons": icons})
        return 0
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


# ── apply ───────────────────────────────────────────────────────────────────
def _replace_path(src, dst):
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    elif os.path.exists(dst):
        os.remove(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(src):
        shutil.copytree(src, dst)
    else:
        shutil.copyfile(src, dst)


def cmd_apply(args):
    efi_root = os.path.abspath(args.efi_root)
    # 界面传的是 EFI 的生成目录（里面有 EFI/），也允许直接传 EFI 目录本身。
    nested = os.path.join(efi_root, "EFI")
    if not os.path.isfile(os.path.join(efi_root, "OC", "config.plist")) and os.path.isdir(nested):
        efi_root = nested
    oc = os.path.join(efi_root, "OC")
    cfg_path = os.path.join(oc, "config.plist")
    if not os.path.isfile(cfg_path):
        raise RuntimeError("EFI 里没有 OC/config.plist：" + cfg_path)

    tmp, root = _open_bundle(args.package)
    try:
        src_res = _find_resources(root)
        if not src_res:
            raise RuntimeError("主题包里没有 Resources 目录（EFI/OC/Resources、OC/Resources 或 Resources）")
        src_cfg = _find_config(root)
        info = _theme_info(root)
        picker = _pick_from_config(src_cfg)
        variant = _detect_variant(root, src_res,
                                  os.path.splitext(os.path.basename(args.package))[0])
        if picker.get("PickerVariant"):
            picker["PickerVariant"] = str(picker["PickerVariant"]).replace("/", "\\").strip("\\/")
        if not picker.get("PickerMode") and info.get("pickerMode"):
            picker["PickerMode"] = info["pickerMode"]

        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = os.path.join(oc, "Resources.before-theme-" + stamp)
        if os.path.isdir(os.path.join(oc, "Resources")):
            shutil.copytree(os.path.join(oc, "Resources"), backup)
            log("OK 已备份原 Resources → " + os.path.basename(backup))
        backup_cfg = cfg_path + ".pre-theme-" + stamp
        shutil.copyfile(cfg_path, backup_cfg)
        log("OK 已备份原 config.plist → " + os.path.basename(backup_cfg))

        dest_res = os.path.join(oc, "Resources")
        os.makedirs(dest_res, exist_ok=True)
        # Font / Label / Sound 是完整资源桶，允许整桶替换。
        for item in ("Font", "Label", "Sound"):
            src = os.path.join(src_res, item)
            if not os.path.exists(src):
                continue
            _copy_tree_clean(src, os.path.join(dest_res, item))
            log("OK 写入 Resources/" + item)

        # Image 只覆盖目标变体，其他变体保持不动。
        image_written = False
        src_image = os.path.join(src_res, "Image")
        if os.path.isdir(src_image):
            src_variant = _variant_dir(src_image, variant) if variant else ""
            if variant and os.path.isdir(src_variant):
                dst_variant = os.path.join(dest_res, "Image", *variant.split("\\"))
                _copy_tree_clean(src_variant, dst_variant)
                log("OK 写入 Resources/Image/" + variant)
            else:
                _copy_tree_clean(src_image, os.path.join(dest_res, "Image"))
                log("OK 写入 Resources/Image（主题包未分变体）")
            image_written = True

        with open(cfg_path, "rb") as fh:
            cfg = plistlib.load(fh)
        boot = cfg.setdefault("Misc", {}).setdefault("Boot", {})
        changed = []
        for k, v in picker.items():
            if boot.get(k) != v:
                boot[k] = v
                changed.append(k)
        # 自定义图形主题需要 OpenCanopy 外部资源，否则会退回文本菜单。
        if image_written and boot.get("PickerMode") != "External":
            boot["PickerMode"] = "External"
            changed.append("PickerMode(External)")
        if variant and os.path.isdir(_variant_dir(os.path.join(dest_res, "Image"), variant)) and boot.get("PickerVariant") != variant:
            boot["PickerVariant"] = variant
            changed.append("PickerVariant(" + variant + ")")
        if changed:
            with open(cfg_path, "wb") as fh:
                plistlib.dump(cfg, fh)
            log("OK 合并 Misc → Boot：" + "、".join(changed))
        else:
            log("OK config.plist 的 Picker 设置无需改动")
        log("OK 主题已应用到 " + cfg_path)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="OpenCore 主题包 / 主题编辑器")
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("inspect")
    i.add_argument("package")
    i.set_defaults(func=cmd_inspect)

    a = sub.add_parser("apply")
    a.add_argument("package")
    a.add_argument("efi_root")
    a.set_defaults(func=cmd_apply)

    c = sub.add_parser("create")
    c.add_argument("dir")
    c.add_argument("--name", default="")
    c.add_argument("--variant", default="Custom")
    c.add_argument("--style", default="aurora", choices=sorted(STYLES.keys()))
    c.add_argument("--color", default="")
    c.add_argument("--force", action="store_true")
    c.set_defaults(func=cmd_create)

    k = sub.add_parser("pack")
    k.add_argument("theme_dir")
    k.add_argument("output")
    k.set_defaults(func=cmd_pack)

    m = sub.add_parser("import-efi")
    m.add_argument("efi_root")
    m.add_argument("theme_dir")
    m.set_defaults(func=cmd_import_efi)

    r = sub.add_parser("import-theme")
    r.add_argument("package")
    r.add_argument("theme_dir")
    r.add_argument("--name", default="")
    r.set_defaults(func=cmd_import_theme)

    s = sub.add_parser("set-assets")
    s.add_argument("theme_dir")
    s.add_argument("--background", default="")
    s.add_argument("--icon", action="append", default=[])
    s.set_defaults(func=cmd_set_assets)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except Exception as e:
        log("STOP " + str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
