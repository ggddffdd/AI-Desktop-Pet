# -*- coding: utf-8 -*-
"""老变异脚本 test id 体检：钉死 21 个脚本引用的每个用例都真实存在。

为什么需要这道闸门（根因实测）：
  v015~v049 这 21 个脚本的 runner 走 `python -m unittest <dotted>`，
  unittest 原生支持 dotted 写法——pytest 的「dotted 0 收集 rc=4/5」在这里不成立。
  但 runner 一律用 `code != 0` 判「抓住变异」：实测把类名/方法名/模块名拼错时，
  unittest 返回 `FAILED (errors=1)` rc=1，会被误当成判据真红 = 假红。
  当前 186 个 id 全部有效（静态核对 0 bad），所以那批「全红」其实作数；
  本闸门把「id 必须真实存在」变成常驻判据，防止将来改测试名后静默假红。

用法：python tools/audit_legacy_mutation_ids.py        # 0=全有效，1=有失效 id
"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

# v015~v049：历史上用 dotted test id + unittest runner 的那批脚本。
LEGACY_SCRIPTS = [
    "v015", "v016", "v017", "v018", "v019", "v020", "v021", "v022",
    "v032", "v033", "v034", "v035", "v036", "v037", "v038", "v039",
    "v040", "v041", "v042", "v043", "v049",
]


def resolve_test_id(root, tid):
    """把 test id 解析成 (源文件相对路径, [模块级函数] 或 [类, 方法])。

    支持两种写法：
      tests.test_x.Class.test_m        (dotted，unittest runner 用)
      tools/eval_gap_check.py::C::test (pytest 风格，v016 里有)
    无法解析返回 (None, [])。
    """
    if "::" in tid:
        head, *rest = tid.split("::")
        rel = head if head.endswith(".py") else head.replace(".", "/") + ".py"
        chain = []
        for part in rest:
            chain.extend(part.split("."))
        return rel, chain
    parts = tid.split(".")
    for i in range(len(parts) - 1, 0, -1):
        rel = "/".join(parts[:i]) + ".py"
        if os.path.isfile(os.path.join(root, rel)):
            return rel, parts[i:]
    return None, []


def _defs_in_tree(tree):
    """返回 (模块级函数集, {类名: 方法集})。"""
    funcs = set()
    classes = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.add(node.name)
        elif isinstance(node, ast.ClassDef):
            classes[node.name] = {
                n.name for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    return funcs, classes


def _load_mutations(name, root=None):
    """import 变异脚本、取它已求值的 MUTATIONS（只定义不执行 main）。

    root 可指向临时目录，供判据造「坏 id」脚本自证体检非空转。
    """
    import importlib.util
    root = os.path.abspath(root or ROOT)
    path = os.path.join(root, "tools", "mutation_check_%s.py" % name)
    spec = importlib.util.spec_from_file_location("_audit_mc_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, "MUTATIONS", [])


def scan(root=None, names=None):
    """返回 (逐脚本统计, test id 总数, 失效清单)。

    失效项形如 (脚本名, test_id, 原因)，原因 ∈
    NO_MODULE / NO_CLASS / NO_METHOD / BAD_FORMAT / IMPORT_FAIL。
    """
    root = os.path.abspath(root or ROOT)
    names = list(names) if names is not None else list(LEGACY_SCRIPTS)
    per_script = []
    bad = []
    total = 0
    cache = {}
    for name in names:
        try:
            mutations = _load_mutations(name, root)
        except Exception as exc:
            bad.append((name, "<import>", "IMPORT_FAIL: %s: %s" % (type(exc).__name__, exc)))
            per_script.append((name, 0, 0))
            continue
        n_ids = sum(len(m.get("tests", [])) for m in mutations)
        total += n_ids
        for m in mutations:
            for tid in m.get("tests", []):
                rel, chain = resolve_test_id(root, tid)
                if not rel or not os.path.isfile(os.path.join(root, rel)):
                    bad.append((name, tid, "NO_MODULE"))
                    continue
                if rel not in cache:
                    with open(os.path.join(root, rel), "r", encoding="utf-8") as fh:
                        cache[rel] = _defs_in_tree(ast.parse(fh.read()))
                funcs, classes = cache[rel]
                if len(chain) == 1:
                    if chain[0] not in funcs:
                        bad.append((name, tid, "NO_METHOD"))
                elif len(chain) == 2:
                    if chain[0] not in classes:
                        bad.append((name, tid, "NO_CLASS"))
                    elif chain[1] not in classes[chain[0]]:
                        bad.append((name, tid, "NO_METHOD"))
                else:
                    bad.append((name, tid, "BAD_FORMAT"))
        per_script.append((name, len(mutations), n_ids))
    return per_script, total, bad


def main(argv=None):
    per_script, total, bad = scan()
    for name, n_mut, n_ids in per_script:
        print("[%s] %s: %d mutations / %d test ids" %
              ("BAD" if any(b[0] == name for b in bad) else "OK", name, n_mut, n_ids))
    print("=" * 60)
    print("TOTAL: %d test ids / %d bad" % (total, len(bad)))
    for name, tid, why in bad:
        print("  %s | %s | %s" % (why, name, tid))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
