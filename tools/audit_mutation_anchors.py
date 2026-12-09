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
    """定位器允许重定位的范围：app/ 下全部 .py + 根目录 *.py + packaging/*.spec。"""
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
    pkg = os.path.join(root, "packaging")
    if os.path.isdir(pkg):
        for n in os.listdir(pkg):
            if n.endswith(".spec"):
                out.append(os.path.join(pkg, n))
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


def _strings_in_call(node, consts=None):
    """从 Mutation("名字", path, old, new) 里取出四元组。

    path 可能是模块级变量（CHAT / BUBBLE / MAIN），old/new 可能是隐式多行拼接，
    所以走 _literal_str 求值而不是要求 ast.Constant。
    """
    consts = consts or {}
    args = node.args
    if len(args) < 4:
        return {}
    vals = [_literal_str(a, consts) for a in args[:4]]
    if not all(isinstance(v, str) for v in vals):
        return {}
    return {"name": vals[0], "file": vals[1], "old": vals[2], "new": vals[3]}


def _module_consts(tree):
    """把模块级的「变量 = 字符串常量 / 路径拼接」解析成 {名字: 字符串}。

    老脚本大量写成 `ST = "app/screen_text.py"` / `MAIN = ROOT / "main.py"`，
    变异元组里再引用变量名。只认字面量解析不到，必须先建这张表。
    """
    consts = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        tgt = node.targets[0]
        if not isinstance(tgt, ast.Name):
            continue
        val = _literal_str(node.value, consts)
        if val is not None:
            consts[tgt.id] = val
    return consts


def _literal_str(node, consts):
    """把一个 AST 节点求值成字符串（常量 / 变量引用 / 路径拼接 / 隐式拼接）。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _literal_str(node.left, consts)
        right = _literal_str(node.right, consts)
        # left 可能是解析不出的 ROOT（Path(__file__)...）——退化成只看右半边
        if right is not None:
            return (left.replace("\\", "/").rstrip("/") + "/" + right
                    if left is not None else right)
    if isinstance(node, ast.Call):
        # os.path.join(a, b, c) 之类
        fn = node.func
        name = getattr(fn, "attr", None) or getattr(fn, "id", None)
        if name in ("join", "abspath", "normpath", "resolve") and node.args:
            parts = [_literal_str(a, consts) for a in node.args]
            known = [p for p in parts if p is not None]
            # ROOT 解析不出时，只要后面有可用的相对路径片段就拼起来
            if known and any("." in p.split("/")[-1] for p in known):
                tail = [p.replace("\\", "/") for p in known if not p.startswith(("/", "C:", "c:"))]
                if tail:
                    return "/".join(t.strip("/") for t in tail)
    return None


def _looks_like_path(s):
    """像不像一个仓库内的相对路径（.py / .spec / .json … 都算）。

    必须排除变异名字 —— 它们常写成「M1 coze 别名整组删掉（真机 co/Coze.exe 又解析不到）」，
    里面既有 `/` 又有 `.exe`，很容易被当成路径（实测 v111 就这么认错了）。
    判据：路径不含空格、不含中文。
    """
    if not isinstance(s, str) or not s:
        return False
    if s.startswith(("tests.", "tests/")) or "::" in s:
        return False
    if "\n" in s:  # 多行锚文本不是路径
        return False
    if s.startswith(".bak"):
        return False
    if " " in s:  # 变异名字里有空格，路径没有
        return False
    if any(ord(ch) > 127 for ch in s):  # 中文描述不是路径
        return False
    return ("/" in s or "\\" in s) and "." in s.split("/")[-1]


def _mutation_tuple_nodes(tree):
    """只取「MUTATIONS = [ (...), (...) ]」这种赋值列表里的元组。

    **不能**用 ast.walk 扫全树的 Tuple —— 脚本里满是普通代码元组
    （`return (code, out)`、`for (a, b) in ...`），会把它们误认成变异定义，
    抽出 `app/xxx.py` 当 old（实测 v114/v118 就是这么被误判成 stale 的）。
    """
    out = []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for tgt in node.targets:
            if not (isinstance(tgt, ast.Name) and "MUTATION" in tgt.id.upper()):
                continue
            val = node.value
            if isinstance(val, (ast.List, ast.Tuple)):
                out.extend(e for e in val.elts if isinstance(e, ast.Tuple))
    return out


def _strings_in_tuple(node, consts, resolver=None):
    """从元组形式的变异定义里取出 file/old。

    各代脚本的元组结构**不统一**，old 的位置至少两种：

        (file, old, new, tests)                 ← v083 这类，old 在 index 1
        (file, bak, old, new, name)             ← v052/v0501 这类，old 在 index 2
        (name, FILE_VAR, old, new, TEST_VAR)     ← v088/v092/v1112 这类，old 在 index 2

    所以**不能按固定位置取**（早先按 index 2 取，v083 全被认反；
    按「取最长」取，11 条 new 被当成 old）。

    可靠做法：把 index 1 和 index 2 都当候选，**拿 resolver 去源码里查，
    能命中的是 old**——两个都命中说明锚不唯一（那本来就该报 stale）。
    resolver 为 None 时退回「index 2 优先」。
    """
    elts = node.elts
    if len(elts) < 4:
        return {}

    # file：index 0 或 1 里像路径的那个
    file = None
    for i in (0, 1):
        if i >= len(elts):
            break
        cand = _literal_str(elts[i], consts)
        if _looks_like_path(cand):
            file = cand
            break
    if file is None:
        return {}

    cands = []
    for i in (1, 2):
        if i < len(elts):
            s = _literal_str(elts[i], consts)
            if isinstance(s, str) and len(s) >= 4 and s != file:
                cands.append(s)
    if not cands:
        return {}

    if resolver is not None:
        # 用源码命中数裁决：命中的是 old（变异前的原文）
        scored = [(resolver(file, s), s) for s in cands]
        hit = [(n, s) for n, s in scored if n > 0]
        if len(hit) == 1:
            return {"file": file, "old": hit[0][1]}
        if len(hit) > 1:
            # 两个都命中 —— 选命中次数恰为 1 的那个；都不唯一就取第一个，交给 classify 判 stale
            once = [s for n, s in hit if n == 1]
            return {"file": file, "old": once[0] if once else hit[0][1]}
        # 都不命中：真失效锚，取 index 2（保持与旧行为一致，交给 classify 报 stale）
        return {"file": file, "old": cands[-1]}

    return {"file": file, "old": cands[-1]}


def collect(path, root=None):
    """从一个脚本里抽出全部 (名字, file, old, new)。

    认三种写法（历史上各代脚本不统一，漏掉任何一种都会让体检覆盖面打折）：
      1. 扁平 dict：{"file": "...", "old": "...", "new": "..."}
      2. Mutation("名字", path, old, new) 调用
      3. 元组：(file, old, new, tests) / (file, bak, old, new, name) / (name, FILE, old, new, TEST)
         —— old 位置不统一，靠源码命中数裁决（见 _strings_in_tuple）
    `file` / `old` 都可以是模块级变量（ST / MAIN / RUNTIME …），先建常量表再解析。

    root 给定时，元组里的 old/new 用「源码里命中的是 old」裁决，避免认反。
    """
    text = _read(path)
    if text is None:
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []

    resolver = None
    if root:
        def resolver(rel_file, needle):
            body = _read(os.path.join(root, rel_file.replace("/", os.sep)))
            return body.count(_norm(needle)) if body is not None else 0

    consts = _module_consts(tree)
    found = []
    tuple_nodes = _mutation_tuple_nodes(tree)
    tuple_ids = {id(n) for n in tuple_nodes}
    for node in ast.walk(tree):
        item = None
        if isinstance(node, ast.Dict):
            item = _strings_in_dict(node)
            # dict 里的 file 可能是变量（"file": MAIN），常量表再兜一层
            if item and "file" not in item:
                for k, v in zip(node.keys, node.values):
                    if (isinstance(k, ast.Constant) and k.value in _PATH_KEYS
                            and isinstance(v, ast.Name)):
                        resolved = consts.get(v.id)
                        if resolved:
                            item["file"] = resolved
                            break
        elif isinstance(node, ast.Tuple):
            # 只认 MUTATIONS 列表里的元组，普通代码元组一律不碰
            if id(node) in tuple_ids:
                item = _strings_in_tuple(node, consts, resolver)
        elif isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if name == "Mutation":
                item = _strings_in_call(node, consts)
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


def scan(root, tools=None):
    """跑一遍全量体检，返回 (counts, stale_rows, per_script, empty)。

    `empty` 是「一条锚都抽不出来」的脚本 —— 体检对它们**完全没覆盖**，
    绝不能静默跳过。实测教训：上一轮新写的 `mutation_check_v120.py` 因为
    变异定义里没写 `file` 字段，被 `collect()` 的收尾条件静默丢弃，
    体检照样报「76 脚本 / stale=0」看着健康，实际少扫了一个脚本。
    所以空脚本必须单独返回，交给调用方报警并让退出码非 0。
    """
    tools = tools or os.path.join(root, "tools")
    scripts = sorted(
        os.path.join(tools, n)
        for n in os.listdir(tools)
        if n.startswith("mutation_check_") and n.endswith(".py")
    )

    counts = {"hit": 0, "relocatable": 0, "stale": 0}
    stale_rows = []
    per_script = {}
    empty = []

    for sp in scripts:
        items = collect(sp, root)
        if not items:
            empty.append(os.path.basename(sp))
            continue
        local = []
        for it in items:
            kind, where, reg_hits, hits = classify(root, it["file"], it["old"])
            counts[kind] += 1
            local.append((kind, it, where, reg_hits, hits))
            if kind == "stale":
                stale_rows.append((os.path.basename(sp), it, where, reg_hits, hits))
        per_script[os.path.basename(sp)] = local
    return counts, stale_rows, per_script, empty


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stale", action="store_true", help="只列出真失效的，带 old/new 原文")
    ap.add_argument("--root", default=ROOT)
    opts = ap.parse_args()

    root = os.path.abspath(opts.root)
    counts, stale_rows, per_script, empty = scan(root)

    total = sum(counts.values())
    print("=" * 72)
    print("锚文本体检：%d 个脚本 / %d 条锚" % (len(per_script), total))
    print("  hit         %d" % counts["hit"])
    print("  relocatable %d  （登记路径过时，但定位器能唯一找回）" % counts["relocatable"])
    print("  stale       %d  （真失效，必须改锚）" % counts["stale"])
    print("=" * 72)

    code = 1 if empty else 0
    if empty:
        print("⚠ 零锚脚本 %d 个 —— 体检对它们完全没覆盖，必须修：" % len(empty))
        for n in empty:
            print("    %s" % n)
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
        return code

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
    return code


if __name__ == "__main__":
    sys.exit(main())
