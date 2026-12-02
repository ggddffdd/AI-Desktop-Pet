"""老变异脚本 → 新 harness 适配层。

## 背景

`tools/` 下 60 多个 `mutation_check_v*.py` 是分四代长出来的，各有自己的数据形状：

| 代次 | 形状 | 例子 |
|---|---|---|
| 第 1 代 | `{"name","file","old","new","tests":[...]}` | v015~v050 |
| 第 1 代变体 | `_base.MUTATIONS = MUTATIONS`（共用 v048 运行器） | v049、v050 |
| 第 2 代 | `(rel, bak, old, new, target, label)` 六元组 | v051~v081 |
| 第 2 代变体 | `(rel, old, new, target)` 四元组 | v052~v054、v082~v091 |
| 第 3 代 | 不存 old/new，靠源码快照逐字节比对 | v092、v098、v100、v103、v104 |

**不统一形状就无法统一加固**：这些脚本各自实现的 `main()` 全是
`returncode == 0` 一刀切，跑不出「环境不可用 / SKIP / 真 MISS」三态。
本模块只做一件事：把它们已有的 `MUTATIONS` 数据**原样读出来**，转成
`_mutation_harness.Mutation`，交给同一个 `Harness` 跑。

## 原则：不猜、不改语义

- 只读老脚本的 `MUTATIONS`，**不动它的 main()**（老脚本仍可独立运行）。
- 读不出来（第 3 代快照式）就如实报出来，不假装能接。
- 每条变异的目标测试原样带进 `Mutation.spec`，交给 harness 按条跑。

用法
----
    python tools/migrate_mutation_scripts.py --list      # 只看能不能读出来
    python tools/migrate_mutation_scripts.py v015 v018   # 跑指定脚本（新路径）
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from _mutation_harness import Harness, Mutation  # noqa: E402

ROOT = os.path.dirname(HERE)


def _looks_like_path(value):
    """判断一个字符串是「源码文件路径」而不是「变异的名字」。

    只看形状，不猜语义：路径必然以 .py 结尾，或者以 app/tests/tools/main 开头。
    名字里几乎不会出现这两种形态（v088~v104 的名字都是「1. 气泡退回…」这种）。
    """
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    if text.endswith(".py"):
        return True
    head = text.replace("\\", "/").split("/")[0]
    return head in ("app", "tests", "tools") or text.startswith("D:")


def _spec_from_runner(mod):
    """从脚本的 `run_tests()` 源码里捞 pytest 的测试定位参数。

    只认「看起来像 tests/ 下文件或节点」的字符串字面量：`"tests/test_x.py"`、
    `"tests/test_x.py::Class"`、`"tests.test_x"`。捞不到就返回 None（不瞎猜）。
    这是**兜底**，不是主路径 —— 数据里写了 spec 就绝不覆盖。
    """
    import ast

    func = getattr(mod, "run_tests", None)
    if func is None:
        return None
    try:
        tree = ast.parse(open(func.__code__.co_filename, encoding="utf-8").read())
    except OSError:
        return None
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != func.__name__:
            continue
        found = []
        for sub in ast.walk(node):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                text = sub.value.strip()
                if text.startswith("tests/") or text.startswith("tests."):
                    # tests.xxx 点分写法交给 harness 的 _to_pytest_specs 转换
                    found.append(text)
        if found:
            return " ".join(dict.fromkeys(found))   # 去重保序
    return None


def _relativize(path):
    """把绝对路径压成项目内相对路径（`app/x.py`）；已经是相对路径就原样返回。"""
    if not isinstance(path, str):
        return path
    text = path.strip()
    if not os.path.isabs(text):
        return text.replace("\\", "/")
    try:
        rel = os.path.relpath(text, ROOT)
    except ValueError:      # Windows 上跨盘符时会抛
        return text
    return rel.replace("\\", "/")


def _normalize(name):
    """允许简写：`v015` / `mutation_check_v015` / `mutation_check_v015.py` 都认。"""
    name = name.strip()
    if name.endswith(".py"):
        name = name[:-3]
    if not name.startswith("mutation_check_"):
        name = "mutation_check_" + name
    return name


def _load(name):
    """按文件路径载入老脚本模块（不走包导入，避免触发它的 main）。"""
    path = os.path.join(HERE, _normalize(name) + ".py")
    spec = importlib.util.spec_from_file_location("_mc_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def extract(name):
    """从老脚本抽出 [(name, file, old, new, spec)]；读不出返回 (None, 原因)。"""
    mod = _load(name)
    raw = getattr(mod, "MUTATIONS", None)
    if raw is None:
        return None, "没有 MUTATIONS"

    # 第 2 代有些把目标测试放模块级（`TEST = "tests.test_x"`），元组里不带 target。
    # 不认这个变量的话这些脚本的 spec 会变成空串 → 变异跑全量测试 → 又慢又歪。
    module_spec = getattr(mod, "TEST", None) or getattr(mod, "TESTS", None)
    if isinstance(module_spec, (list, tuple)):
        module_spec = " ".join(module_spec)
    if module_spec is not None and not isinstance(module_spec, str):
        module_spec = None
    # 有些脚本（v103/v104/v092…）既不把测试写进数据、也没有模块级 TEST，而是
    # 硬编码在 `run_tests()` 里。不抓出来的话 spec 是空串 → harness 跑全量测试
    # → 又慢又容易受无关失败牵连。从函数源码里捞 pytest 的定位参数作为兜底。
    if not module_spec:
        module_spec = _spec_from_runner(mod)

    # v092 这类把测试目标写成模块级 `TEST_WEB` / `TEST_UI` / `TEST_IDX` 常量，
    # 元组第 4 项引用的就是这些名字。迁移层拿到的已经是**值**（字符串），
    # 所以这里不需要再解变量名——留着这份映射只为诊断时能说清来源。
    _named = {k: v for k, v in vars(mod).items()
              if k.startswith("TEST") and isinstance(v, str)}

    out = []
    for item in raw:
        if isinstance(item, dict):
            got = {
                "name": item.get("name") or "?",
                "file": item.get("file") or item.get("path"),
                "old": item.get("old"),
                "new": item.get("new"),
                "spec": " ".join(item.get("tests") or []) or None,
            }
        elif isinstance(item, (tuple, list)):
            if len(item) == 6:      # (rel, bak, old, new, target, label)
                rel, _bak, old, new, target, label = item
                got = {"name": label, "file": rel, "old": old, "new": new, "spec": target}
            elif len(item) == 5:
                # ⚠️ 5 元组也有两种顺序，混在一起解析会把字段全搬错：
                #   v051~v082：(文件, 备份后缀, 原串, 新串, 名称)
                #   v092     ：(名称, 文件, 原串, 新串, 测试)
                # 判别看第 0 项：是路径 → 老顺序；否则第 4 项才是路径/测试。
                if _looks_like_path(item[0]):
                    rel, _bak, old, new, label = item
                    got = {"name": label, "file": rel, "old": old,
                           "new": new, "spec": None}
                else:
                    label, rel, old, new, target = item
                    got = {"name": label, "file": rel, "old": old,
                           "new": new, "spec": target}
            elif len(item) == 4:
                # ⚠️ 4 元组有**两种完全不同的字段顺序**，一律按老顺序解析会全盘错位：
                #   v052~v054、v083~v087：(文件, 原串, 新串, 测试)
                #   v088~v104            ：(名称, 文件, 原串, 新串)
                # 判别依据可靠：第二种的第 0 项是人写的名字（含中文/序号），
                # 第 1 项才是路径；第一种第 0 项必然是 `app/xxx.py` 这种路径。
                if _looks_like_path(item[0]):
                    rel, old, new, target = item
                    label = "%s :: %s" % (
                        rel, (old or "")[:28].replace("\n", "⏎"))
                    got = {"name": label, "file": rel, "old": old,
                           "new": new, "spec": target}
                else:
                    label, rel, old, new = item
                    got = {"name": label, "file": rel, "old": old,
                           "new": new, "spec": None}
            else:
                return None, "元组长度 %d 不认识" % len(item)
        elif isinstance(item, Mutation):
            # 已经接过 harness 的脚本（v099/v105）本身就是 Mutation 列表
            got = {"name": item.name, "file": item.path, "old": item.old,
                   "new": item.new, "spec": item.spec}
        else:
            return None, "条目类型 %s 不认识" % type(item).__name__

        # ⚠️ 注意 new 可以是空串（"把这行删掉"），不能用 falsy 判断。
        if not got.get("file") or not got.get("old"):
            return None, "条目缺 file/old：%r" % got.get("name")
        if got.get("new") is None:
            return None, "条目缺 new：%r" % got.get("name")
        if not got.get("spec") and module_spec:
            got["spec"] = module_spec
        # v088 之后的脚本把 `os.path.join(ROOT, "app/x.py")` 的绝对路径直接写进了
        # 元组，而 harness 会再拼一次 self.root —— 不转相对路径就变成
        # `D:\AI-Desktop-Pet\D:\AI-Desktop-Pet\app\x.py`，定位必失败。
        got["file"] = _relativize(got["file"])
        out.append(got)
    return out, None


def build(name):
    """转成 Harness 能跑的 Mutation 列表。"""
    rows, why = extract(name)
    if rows is None:
        return None, why
    muts = []
    for r in rows:
        # 老脚本的第 2 代自带 `.bak-*` 备份后缀，harness 用内存原文还原更可靠，
        # 这里只需要 rel/old/new 三个字段。
        muts.append(Mutation(r["name"], r["file"], r["old"], r["new"], spec=r["spec"]))
    return muts, None


def cmd_list(names):
    print("%-32s %6s  %s" % ("脚本", "变异数", "状态"))
    print("-" * 70)
    ok = bad = 0
    for n in names:
        rows, why = extract(n)
        if rows is None:
            print("%-32s %6s  ❌ %s" % (n, "-", why))
            bad += 1
        else:
            spec_kinds = {("按条" if r["spec"] else "无") for r in rows}
            print("%-32s %6d  ✅ 可接（spec %s）" % (n, len(rows), "/".join(spec_kinds)))
            ok += 1
    print("-" * 70)
    print("可接 %d 个，读不出 %d 个" % (ok, bad))
    return 0


def cmd_run(names):
    total_red = total_all = 0
    failed_scripts = []
    for n in names:
        muts, why = build(n)
        if muts is None:
            print("[跳过] %s：%s" % (n, why))
            failed_scripts.append((n, why))
            continue
        h = Harness(title="%s（harness 接入版）" % n, spec="")
        h.run(muts).report()
        c = h.counts()
        total_red += c["red"]
        total_all += len(h.results)
        if h.exit_code() != 0:
            failed_scripts.append((n, h.verdict()))
        print("")
    print("=" * 70)
    print("合计：%d/%d 条变异为红" % (total_red, total_all))
    for n, why in failed_scripts:
        print("  需关注 %s：%s" % (n, why))
    return 0 if not failed_scripts else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scripts", nargs="*", help="不给则处理全部")
    ap.add_argument("--list", action="store_true", help="只检查能否读出数据")
    opts = ap.parse_args()

    if opts.scripts:
        names = opts.scripts
    else:
        names = sorted(
            n[:-3] for n in os.listdir(HERE)
            if n.startswith("mutation_check_") and n.endswith(".py")
        )
    return cmd_list(names) if opts.list else cmd_run(names)


if __name__ == "__main__":
    sys.exit(main())
