"""变异脚本家族清点：这些脚本用了几代不同的写法，接 harness 前必须先分类。

背景
----
`_mutation_harness.py` 定义了 `Mutation(name, path, old, new)` 这一种形状。
但 tools/ 下 60 多个脚本是**分几代长出来的**，数据结构并不统一：

  第 1 代（v015~v049）：MUTATIONS = [{"file":..., "old":..., "new":..., "tests":[...]}, ...]
                        扁平 dict，测试列表写在条目里。
  第 2 代（v051~v104）：MUTATIONS = [(rel, bak, old, new, target, label), ...]
                        元组，每条自带备份后缀 `.bak-vXXXnn`，测试列表在模块级 TESTS。
  特例（v092）        ：不存 old/new，靠开始时给源码拍快照、跑完逐字节比对还原。
  特例（v103）        ：自带 `[OK] n/n 全部通过` 输出格式。

**结构不同不能硬套同一层壳**，硬套会让变异打偏却照样报绿。
本工具只做只读清点，输出每代的确切数量与代表脚本，供决定迁移策略。
"""

from __future__ import annotations

import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")


def _read(p):
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _tupled(node):
    """(rel, bak, old, new, target, label) 形态：6 个 str 常量的元组。"""
    if not isinstance(node, (ast.Tuple, ast.List)) or len(node.elts) != 6:
        return False
    return all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts)


def census():
    rows = []
    for name in sorted(os.listdir(TOOLS)):
        if not (name.startswith("mutation_check_") and name.endswith(".py")):
            continue
        path = os.path.join(TOOLS, name)
        text = _read(path)
        try:
            tree = ast.parse(text)
        except SyntaxError:
            rows.append((name, "语法错误", 0, ""))
            continue

        dicts = 0
        tuples = 0
        uses_harness = "_mutation_harness" in text
        uses_locate = "_mutation_locate" in text
        has_snapshot = ("snapshot" in text) or ("verify_restored" in text)
        has_bak_suffix = ".bak-" in text

        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                keys = {k.value for k in node.keys
                        if isinstance(k, ast.Constant) and isinstance(k.value, str)}
                if "old" in keys and ("file" in keys or "path" in keys):
                    dicts += 1
            elif isinstance(node, ast.Tuple):
                if _tupled(node):
                    tuples += 1

        if uses_harness:
            gen = "harness 已接入"
        elif dicts:
            gen = "第1代 dict"
        elif tuples:
            gen = "第2代 tuple"
        elif has_snapshot:
            gen = "特例 字节快照"
        else:
            gen = "未知/自定义"

        notes = []
        if has_bak_suffix:
            notes.append("bak后缀")
        if uses_locate:
            notes.append("locate")
        if has_snapshot:
            notes.append("snapshot")
        rows.append((name, gen, dicts + tuples, ",".join(notes)))
    return rows


def main():
    rows = census()
    print("=" * 78)
    print("%-30s %-16s %6s  %s" % ("脚本", "形态", "变异数", "特征"))
    print("-" * 78)
    gens = {}
    for name, gen, n, notes in rows:
        gens[gen] = gens.get(gen, 0) + 1
        print("%-30s %-16s %6d  %s" % (name, gen, n, notes))
    print("=" * 78)
    for gen, n in sorted(gens.items()):
        print("  %-18s %d 个脚本" % (gen, n))
    print("  合计 %d 个" % len(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
