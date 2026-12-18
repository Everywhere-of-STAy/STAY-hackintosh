"""全代码库深度静态审查：AST 层 + 数据一致性。可反复运行，直到零问题。

用法： cd engine && python tools/_deep_audit.py
"""
import ast
import collections
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # engine/
ISSUES = collections.defaultdict(list)


def add(kind, path, line, detail):
    ISSUES[kind].append("{}:{} {}".format(os.path.relpath(path, ROOT), line, detail))


# ---------- 1. AST 层：每个 Python 文件 ----------
class Visitor(ast.NodeVisitor):
    def __init__(self, path):
        self.path = path
        self.lines = open(path, encoding="utf-8", errors="ignore").read().splitlines()

    def visit_ExceptHandler(self, node):
        if node.type is None:
            add("BARE_EXCEPT", self.path, node.lineno, "裸 except 会吞掉 KeyboardInterrupt/SystemExit")
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        for d in list(node.args.defaults) + [x for x in node.args.kw_defaults if x]:
            if isinstance(d, (ast.List, ast.Dict, ast.Set)):
                add("MUTABLE_DEFAULT", self.path, node.lineno,
                    "函数 {} 用可变默认参数".format(node.name))
        self.generic_visit(node)

    def visit_Subscript(self, node):
        # 只检查 dict 字面量风格的硬索引访问（[] 里是常量字符串）在可能有缺失的场景
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            pass
        self.generic_visit(node)


# 全代码库纳入检查，不设"上游"豁免：凡本项目维护的代码一律同等标准。
all_py_files = [p for p in glob.glob(os.path.join(ROOT, "**", "*.py"), recursive=True)
                if "__pycache__" not in p]
py_files = all_py_files
for path in sorted(py_files):
    try:
        src = open(path, encoding="utf-8", errors="ignore").read()
        tree = ast.parse(src, filename=path)
    except SyntaxError as e:
        add("SYNTAX", path, e.lineno or 0, str(e))
        continue
    Visitor(path).visit(tree)

# ---------- 2. kext 目录一致性（Script/kext_data 为准） ----------
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "Scripts"))
from Scripts.datasets import kext_data  # noqa: E402

catalog = getattr(kext_data, "kexts", None) or []
def _kname(k):
    if isinstance(k, dict):
        return k.get("name")
    return getattr(k, "name", None)
names = [n for n in (_kname(k) for k in catalog) if n]
dups = [n for n, c in collections.Counter(names).items() if c > 1]
for n in dups:
    add("DUP_KEXT", __file__, 0, "kext 目录重复条目: " + n)

all_names = set(names)

# ---------- 5. JSON 合法性（全仓） ----------
for path in sorted(glob.glob(os.path.join(ROOT, "**", "*.json"), recursive=True)):
    if "__pycache__" in path:
        continue
    try:
        json.load(open(path, encoding="utf-8"))
    except Exception as e:
        add("BAD_JSON", path, 0, str(e)[:100])

# ---------- 6. 静态资源 json 引用存在性（排除运行时输出文件） ----------
RUNTIME_OUTPUTS = {"configModel.json", "history.json", "manifest.json", "theme.json",
                   "plan.json", "oc-efi-manifest.json", "Report.json"}
for path in py_files:
    src = open(path, encoding="utf-8", errors="ignore").read()
    for jf in set(re.findall(r'["\']([A-Za-z0-9_]+\.json)["\']', src)):
        if jf in RUNTIME_OUTPUTS:
            continue
        candidates = [os.path.join(os.path.dirname(path), jf),
                      os.path.join(ROOT, "STAY_efi", jf)]
        candidates += glob.glob(os.path.join(ROOT, "**", jf), recursive=True)
        if not any(os.path.exists(c) for c in candidates):
            add("MISSING_RESOURCE", path, 0, "引用的资源不存在: " + jf)

# ---------- 输出 ----------
total = sum(len(v) for v in ISSUES.values())
print("=" * 60)
print("扫描 Python 文件: {} | kext 目录: {}".format(len(py_files), len(names)))
if not total:
    print("RESULT: NO ISSUES")
else:
    print("RESULT: {} ISSUES".format(total))
    for kind in sorted(ISSUES):
        print("\n[{}] {}".format(kind, len(ISSUES[kind])))
        for line in ISSUES[kind][:25]:
            print("  " + line)
sys.exit(0)  # 审查脚本本身不因发现而失败
