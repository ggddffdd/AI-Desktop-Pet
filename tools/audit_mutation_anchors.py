"""锚文本体检：把 tools/mutation_check_*.py 里所有变异锚，按定位器语义逐条核对。

为什么需要它
------------
`_mutation_harness.py` 能如实报出「这条锚 SKIP 了」，但只有**真跑到那一条**才知道。
60 多个脚本串行跑一遍要很久，而且一旦某条锚过时，只会在跑到时才发现。
这个工具是一次性静态体检：改代码后跑一遍，就知道哪几条锚已经不认路了。

三种结论
--------
- `hit`        登记文件里恰好命中 1 次 —— 直接可用
- `relocatable` 登记文件 0 命中，但全项目里恰好 1 个文件 1 处命中 ——
               `resolve_mutation_path` 会自动重定位，可用（打印 RELOCATED）
- `stale`      两种都对不上 —— **真失效**，必须改锚，否则该变异测不到任何东西

注意：`stale` 不等于「代码里没这段了」，也可能是「同一段出现 2 次以上」，
那时定位器会退回登记文件由脚本自己报错。两种情况都要人看原文。

用法
----
    python tools/audit_mutation_anchors.py            # 全量体检
    python tools/audit_mutation_anchors.py --stale    # 只看真失效的，带原文
"""

from __future__ import annotations

import argparse
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

# 老脚本与 v1xx 新脚本的字段名不同：老脚本用扁平 dict 的 "file"，
# 新脚本用 Mutation("名字", path, old, new)。两种都要认。
_PATH_KEYS = ("file", "path", "target", "source")


def _norm(s):
    """行尾归一。锚文本跨平台比对必须做，否则 CRLF 文件永远 0 命中。"""
    return s.replace("\r\n", "\n").replace("\r", "\n")


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return _norm(f.read())
    except OSError:
        return None


def _candidates(root):
    """定位器允许重定位的范围：app/ 下全部 .py + 根目录 *.py。"""
    out = []
    app = os.path.join(root, "app")
    for base, _dirs, files in os.walk(app):
        for n in files:
            if n.endswith(".py"):
                out.append(os.path.join(base, n))
    for n in os.listdir(root):
        p = os.path.join(root, n)
        if n.endswith(".py") and os.path.isfile(p):
            out.append(p)
    return out


def _strings_in_dict(node):
    """从 ast.Dict 里取出 file/old/new。"""
    got = {}
    for k, v in zip(node.keys, node.values):
        if not isinstance(k, ast.Constant) or not isinstance(k.value, str):
            continue
        key = k.value
        if key in _PATH_KEYS and isinstance(v, ast.Constant) and isinstance(v.value, str):
            got.setdefault("file", v.value)
        elif key == "old" and isinstance(v, ast.Constant) and isinstance(v.value, str):
            got["old"] = v.value
        elif key == "new" and isinstance(v, ast.Constant) and isinstance(v.value, str):
            got["new"] = v.value
        elif key in ("desc", "name", "label") and isinstance(v, ast.Constant):
            got.setdefault("name", str(v.value))
    return got


def _strings_in_call(node):
    """从 Mutation("名字", path, old, new) 里取出四元组。"""
    args = node.args
    if len(args) < 4:
        return {}
    vals = []
    for a in args[:4]:
        vals.append(a.value if isinstance(a, ast.Constant) else None)
    if not all(isinstance(v, str) for v in vals):
        return {}
    return {"name": vals[0], "file": vals[1], "old": vals[2], "new": vals[3]}


def collect(path):
    """从一个脚本里抽出全部 (名字, file, old, new)。看不懂的脚本静默跳过。"""
    text = _read(path)
    if text is None:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    found = []
    for node in ast.walk(tree):
        item = None
        if isinstance(node, ast.Dict):
            item = _strings_in_dict(node)
        elif isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if name == "Mutation":
                item = _strings_in_call(node)
        if not item or "old" not in item or "file" not in item:
            continue
        item.setdefault("name", "?")
        found.append(item)
    return found


def classify(root, rel_file, old):
    """按 `resolve_mutation_path` 的语义判定这条锚还能不能用。"""
    needle = _norm(old)
    registered = os.path.join(root, rel_file.replace("/", os.sep))
    text = _read(registered)

    reg_hits = text.count(needle) if text is not None else 0
    if reg_hits == 1:
        return "hit", registered, reg_hits, []

    hits = []
    for p in _candidates(root):
        body = _read(p)
        if body is not None and needle in body:
            hits.append((p, body.count(needle)))
    if len(hits) == 1 and hits[0][1] == 1:
        return "relocatable", hits[0][0], reg_hits, hits
    return "stale", registered, reg_hits, hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stale", action="store_true", help="只列出真失效的，带 old/new 原文")
    ap.add_argument("--root", default=ROOT)
    opts = ap.parse_args()

    root = os.path.abspath(opts.root)
    scripts = sorted(
        os.path.join(TOOLS, n)
        for n in os.listdir(TOOLS)
        if n.startswith("mutation_check_") and n.endswith(".py")
    )

    counts = {"hit": 0, "relocatable": 0, "stale": 0}
    stale_rows = []
    per_script = {}

    for sp in scripts:
        items = collect(sp)
        if not items:
            continue
        local = []
        for it in items:
            kind, where, reg_hits, hits = classify(root, it["file"], it["old"])
            counts[kind] += 1
            local.append((kind, it, where, reg_hits, hits))
            if kind == "stale":
                stale_rows.append((os.path.basename(sp), it, where, reg_hits, hits))
        per_script[os.path.basename(sp)] = local

    total = sum(counts.values())
    print("=" * 72)
    print("锚文本体检：%d 个脚本 / %d 条锚" % (len(per_script), total))
    print("  hit         %d" % counts["hit"])
    print("  relocatable %d  （登记路径过时，但定位器能唯一找回）" % counts["relocatable"])
    print("  stale       %d  （真失效，必须改锚）" % counts["stale"])
    print("=" * 72)

    if opts.stale:
        for script, it, where, reg_hits, hits in stale_rows:
            print()
            print("### %s :: %s" % (script, it["name"]))
            print("  file: %s" % it["file"])
            if reg_hits == 0:
                print("  登记文件命中 0 次；全项目命中 %d 个文件" % len(hits))
                for p, c in hits[:5]:
                    print("     %s ×%d" % (os.path.relpath(p, root), c))
            else:
                print("  登记文件命中 %d 次（不唯一，锚太短）" % reg_hits)
                for p, c in hits[:5]:
                    print("     %s ×%d" % (os.path.relpath(p, root), c))
            print("  OLD : %r" % it["old"])
            print("  NEW : %r" % it.get("new"))
        return 0

    # 默认视图：只报有 stale 的脚本，其余给一行状态
    for name, local in per_script.items():
        bad = [x for x in local if x[0] == "stale"]
        moved = [x for x in local if x[0] == "relocatable"]
        if not bad and not moved:
            continue
        flags = []
        if bad:
            flags.append("stale=%d" % len(bad))
        if moved:
            flags.append("moved=%d" % len(moved))
        print("%-34s %s" % (name, " ".join(flags)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
