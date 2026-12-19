# -*- coding: utf-8 -*-
"""常驻守卫：AMD Vanilla 内核补丁必须有本地兜底，绝不能静默产出空 EFI。

背景（2026-12-19 真机诊断）：Zen4 + 780M 装 macOS 26 卡 Err(0xE)，
诊断「AMD 内核补丁完全缺失」。根因 get_kernel_patches 下载失败静默返回 []。
修复：内置 patches.plist 副本，下载失败时兜底；兜底也失败则明确抛错。

覆盖：
  1. 内置副本存在且含 27 条补丁，含 macOS 26 专用条目；
  2. 下载返回 None/异常 -> 用内置副本（不再返回空）；
  3. 下载返回空列表 -> 用内置副本；
  4. 下载正常 -> 用网络值，不碰内置副本；
  5. 内置副本缺失 -> 明确抛 RuntimeError（不静默）；
  6. 非 AMD 补丁下载失败 -> 仍走原降级路径返回 []，不误用 AMD 副本；
  7. 去掉了阻塞式 request_input。
"""
import os
import sys
import io
import inspect
import contextlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Scripts import gathering_files  # noqa: E402

PASS = FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  {} {}".format(label, detail))
    else:
        FAIL += 1
        print("  FAIL  {} {}".format(label, detail))


class FakeFetcher:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def fetch_and_parse_content(self, url, content_type):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def new_g(fetcher):
    g = gathering_files.gatheringFiles()
    g.fetcher = fetcher
    g.utils.request_input = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("不应出现阻塞式 request_input"))
    return g


def normal_patches():
    """完整的 AMD 补丁：条数达标（>=内置80%）且含核心数补丁。"""
    patches = [{"Comment": "algrey | cpuid_cores_per_package | net-{}".format(i),
                "MinKernel": "17.0.0", "MaxKernel": "25.99.99"} for i in range(25)]
    return {"Kernel": {"Patch": patches}}


def incomplete_patches():
    """残缺的 AMD 补丁：非空但缺核心数补丁、条数不足。"""
    return {"Kernel": {"Patch": [{"Comment": "random patch", "MinKernel": "17.0.0"}
                                 for _ in range(3)]}}


def main():
    print("=" * 72)
    print("[1] 内置副本存在且完整")
    g = new_g(FakeFetcher(None))
    bundled = g._bundled_amd_patches()
    check("内置副本可读", len(bundled) > 0, "补丁数={}".format(len(bundled)))
    check("内置副本 >= 20 条", len(bundled) >= 20, "补丁数={}".format(len(bundled)))
    has_26 = any("25.4.0" in str(p.get("MinKernel", "")) or "26" in str(p.get("Comment", ""))
                 for p in bundled)
    check("含 macOS 26 专用补丁", has_26)

    print("\n[2] 下载返回 None -> 内置副本兜底")
    g = new_g(FakeFetcher(None))
    with contextlib.redirect_stdout(io.StringIO()):
        patches = g.get_kernel_patches("AMD Vanilla Patches", g.amd_vanilla_patches_url)
    check("返回非空补丁", len(patches) == len(bundled), "got={}".format(len(patches)))

    print("\n[3] 下载抛异常 -> 内置副本兜底")
    g = new_g(FakeFetcher(OSError("network down")))
    with contextlib.redirect_stdout(io.StringIO()):
        patches = g.get_kernel_patches("AMD Vanilla Patches", g.amd_vanilla_patches_url)
    check("返回非空补丁", len(patches) == len(bundled), "got={}".format(len(patches)))

    print("\n[4] 下载返回空列表 -> 内置副本兜底")
    g = new_g(FakeFetcher({"Kernel": {"Patch": []}}))
    with contextlib.redirect_stdout(io.StringIO()):
        patches = g.get_kernel_patches("AMD Vanilla Patches", g.amd_vanilla_patches_url)
    check("返回非空补丁", len(patches) == len(bundled), "got={}".format(len(patches)))

    print("\n[5] 下载到完整内容 -> 用网络值")
    g = new_g(FakeFetcher(normal_patches()))
    with contextlib.redirect_stdout(io.StringIO()):
        patches = g.get_kernel_patches("AMD Vanilla Patches", g.amd_vanilla_patches_url)
    check("返回网络补丁", len(patches) == 25 and "cpuid_cores_per_package" in patches[0]["Comment"])

    print("\n[5b] 下载到残缺内容（非空但缺关键项）-> 走内置兜底")
    g = new_g(FakeFetcher(incomplete_patches()))
    with contextlib.redirect_stdout(io.StringIO()):
        patches = g.get_kernel_patches("AMD Vanilla Patches", g.amd_vanilla_patches_url)
    check("残缺内容不采用，返回内置副本", len(patches) == len(bundled), "got={}".format(len(patches)))
    check("未误用残缺的 3 条", len(patches) != 3)

    print("\n[6] 非 AMD 补丁下载失败 -> 原降级路径，不误用 AMD 副本")
    g = new_g(FakeFetcher(OSError("network down")))
    with contextlib.redirect_stdout(io.StringIO()):
        patches = g.get_kernel_patches("Aquantia macOS Patches", g.aquantia_macos_patches_url)
    check("返回空（不误用 AMD 副本）", patches == [], "got={}".format(patches))

    print("\n[7] 内置副本缺失 -> 明确抛错，不静默")
    g = new_g(FakeFetcher(None))
    g._bundled_amd_patches = lambda: []  # 只替换该实例，不污染类与其他用例
    raised = False
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            g.get_kernel_patches("AMD Vanilla Patches", g.amd_vanilla_patches_url)
    except RuntimeError:
        raised = True
    check("抛出 RuntimeError", raised)

    print("\n[8] 源码无阻塞式 request_input")
    src = inspect.getsource(gathering_files.gatheringFiles.get_kernel_patches)
    check("get_kernel_patches 无 request_input", "request_input" not in src)

    print("\n[9] 端到端：Zen4 8核 + Tahoe26(darwin25) 断网仍能生成 27 条 AMD 补丁")
    from Scripts.config_prodigy import ConfigProdigy  # noqa: E402
    from Scripts.datasets import kext_data  # noqa: E402
    cp = ConfigProdigy()
    cp.utils.request_input = lambda *a, **k: ""
    cp.utils.adjust_window_size = lambda *a, **k: None
    cp.g.fetcher.fetch_and_parse_content = lambda *a, **k: (_ for _ in ()).throw(
        OSError("offline"))
    kexts = __import__("copy").deepcopy(kext_data.kexts)
    for n in ("CpuTopologyRebuild", "ForgedInvariant"):
        i = kext_data.kext_index_by_name.get(n)
        if i is not None:
            kexts[i].checked = True
    with contextlib.redirect_stdout(io.StringIO()):
        patches = cp.load_kernel_patch("AMD", "AMD", "Phoenix", "8", "AMD",
                                       {}, "25.4.0", kexts, True)
    check("生成 27 条补丁", len(patches) == 27, "got={}".format(len(patches)))
    core = [p for p in patches if "cpuid_cores_per_package" in p.get("Comment", "")]
    check("四处核心数补丁齐全", len(core) == 4, "got={}".format(len(core)))
    all_08 = all((p["Replace"].hex()[2:4] == "08" if isinstance(p["Replace"], bytes)
                  else p["Replace"][2:4] == "08") for p in core)
    check("核心数替换为 08", all_08)

    print("\nRESULT: {} PASS, {} FAIL".format(PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
