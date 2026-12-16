#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把自研 USB 精确定制焊进 STAY 引擎生成链路。

STAY 引擎原生只按 PCI ID 勾 XHCI-unsupported / GenericUSBXHCI，再无条件塞一个
UTBDefault（全端口通用默认映射）——端口数超限、类型不对都会导致 USB 失灵甚至
启动异常。本模块在 EFI 落盘后调用 STAY_tools/usbmap.py auto：
  探测本机真实端口 → 自动推断类型 → 生成 Apple 原生合并映射 → 注入并移除 UTBDefault。

设计原则（与 CPUFriend 频比注入一致）：
  * 只在 options 未显式关闭时执行；
  * 探测模块缺失 / 需要管理员权限 / 无端口等任何失败，都只告警、保留 STAY 引擎原 EFI；
  * 不修改 STAY 引擎上游一行业务代码，纯外挂钩子。
"""
import os
import sys
from types import SimpleNamespace


def auto_map(efi_root, model="MacPro7,1", log=None):
    """对已生成的 EFI 做一键 USB 定制。返回 dict(applied, error, ...)。"""
    log = log or (lambda *_: None)
    result = {"applied": False, "error": ""}
    if not efi_root or not os.path.isdir(efi_root):
        result["error"] = "EFI 目录不存在"
        return result

    engine_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    tools_dir = os.path.join(engine_root, "STAY_tools")
    if engine_root not in sys.path:
        sys.path.insert(0, engine_root)

    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "stay_usbmap", os.path.join(tools_dir, "usbmap.py"))
        if spec is None or spec.loader is None:
            raise RuntimeError("找不到 STAY_tools/usbmap.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        args = SimpleNamespace(efi=efi_root, model=model, json="")
        outcome = module.auto(args) or {}
        if not outcome.get("ok", True):
            raise RuntimeError(str(outcome.get("error") or "USB 定制失败"))

        result["applied"] = True
        # usbmap.auto() 返回的 controllers/ports 已经是整数计数，不要再 len()。
        controllers = outcome.get("controllers") or 0
        ports = outcome.get("ports") or 0
        result["controllers"] = controllers if isinstance(controllers, int) else len(controllers)
        result["ports"] = ports if isinstance(ports, int) else len(ports)
        removed = outcome.get("kexts_removed") or []
        result["kexts_removed"] = removed
        removed_text = ",".join(removed) if isinstance(removed, (list, tuple)) else str(removed)
        log("  [USB 定制] 完成：{} 端口，已移除通用映射 {}".format(
            result["ports"], removed_text or "（无）"))
    except Exception as e:  # noqa: BLE001 - 失败不影响 STAY 引擎原 EFI
        result["error"] = str(e)
        log("  [USB 定制] 跳过（保留 STAY 引擎原 EFI）：{}".format(e))

    return result
