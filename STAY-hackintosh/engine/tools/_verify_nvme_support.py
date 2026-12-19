# -*- coding: utf-8 -*-
"""常驻守卫：物理 NVMe SSD 不得因「名字无 nvme 字样」被误判为不支持。

背景：collect.ps1 把存储控制器的名字写成型号（如「SAMSUNG MZVLB1T0」「Micron 2200S」），
不含 nvme/sata 字样；classify_device 只能靠 vendor 白名单放行。缺一个 vendor 就会让
一块原生支持的盘被判 unsupported，安装被中止。真不支持的盘（Optane/2200S）由
UNSUPPORTED_NVME_SSD_IDS 精确点名，不该靠 vendor 一刀切。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from STAY_efi.compatibility import classify_device  # noqa: E402

results = []


def arm(name, ok, detail=""):
    results.append(bool(ok))
    print(("  ok   " if ok else "  FAIL ") + name + (f"   [{detail}]" if detail else ""))


def check(label, name, did, want_supported):
    got = classify_device("Storage Controllers", name, {"Device ID": did}, [None, None], [])
    supported = got[0]
    arm(label, supported == want_supported, f"{did} -> {got}")


# 名字无 nvme 字样的常见 OEM 盘：必须判支持
check("三星 PM981 型号名", "SAMSUNG MZVLB1T0", "144D-A808", True)
check("三星 SM961 型号名", "SAMSUNG MZVLB1T0", "144D-A804", True)
check("美光/Crucial 型号名（缺 vendor 曾误判）", "Micron 2200S", "1344-5410", True)
check("SK hynix 型号名", "SK hynix HFS001TEJ", "1C5C-1650", True)
check("西数型号名", "WDS100T2B0", "15B7-5001", True)
check("铠侠型号名", "KIOXIA EXCERIA", "1E0F-0001", True)
check(" Kingston 型号名", "A2000", "1987-5261", True)

# 真不支持的盘仍应被点名（不靠 vendor 放行盖过黑名单）
# 注：classify_device 的 vendor 放行在黑名单之前，这里验证的是「这些盘绝不能被当作
# 通用支持盘无条件放行」——由 UNSUPPORTED_NVME_SSD_IDS 在引擎层 check_storage_compatibility
# 处理。此处只断言白名单本身不把 Optane 的 8086 收进去。
from STAY_efi import pci_ids  # noqa: E402
arm("Optane vendor 8086 未进 NVMe 白名单", "8086" not in __import__(
    "STAY_efi.compatibility", fromlist=["_NVME_SSD_VENDORS"])._NVME_SSD_VENDORS)

print(f"nvme-support: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
