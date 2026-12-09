"""v1.0.19 之后的工具轮 · 变异验证：锚体检解析器的每条判据都必须能抓住对应改坏。

M1 把元组分支整个删掉 → 「每个脚本至少一条锚」「元组脚本被覆盖」必须红。
M2 把 _mutation_tuple_nodes 改成扫全树 Tuple（回到误认普通元组的状态）
   → 「锚不指向不存在的文件」必须红（v114/v118 会被抽出假锚）。
M3 去掉 resolver（old/new 认反）→ 「old 是变异前原文」「v083 old 是 mcp__」必须红。
M4 去掉 _looks_like_path 的空格/中文排除（v111 变异名被当路径）
   → 「锚不指向不存在的文件」必须红。

还原一律写回原文 + 字节级核对，绝不用 git restore。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
AUDIT = ROOT / "tools" / "audit_mutation_anchors.py"
TESTS = "tests.test_anchor_audit_v120"

MUTATIONS = [
    {
        "id": "M1",
        "file": AUDIT,
        "desc": "删掉元组分支（回到只认 dict/Mutation 的状态）",
        "old": (
            "        elif isinstance(node, ast.Tuple):\n"
            "            # 只认 MUTATIONS 列表里的元组，普通代码元组一律不碰\n"
            "            if id(node) in tuple_ids:\n"
            "                item = _strings_in_tuple(node, consts, resolver)\n"
        ),
        "new": "        # MUTATION: 元组分支被删\n",
        "tests": [
            f"{TESTS}.CoverageMustIncludeEveryScriptTests.test_every_script_yields_at_least_one_anchor",
            f"{TESTS}.CoverageMustIncludeEveryScriptTests.test_tuple_style_scripts_are_covered",
        ],
    },
    {
        "id": "M2",
        "file": AUDIT,
        "desc": "_mutation_tuple_nodes 改成扫全树（误认普通代码元组）",
        "old": (
            "    out = []\n"
            "    for node in tree.body:\n"
            "        if not isinstance(node, ast.Assign):\n"
            "            continue\n"
        ),
        "new": (
            "    return [n for n in ast.walk(tree) if isinstance(n, ast.Tuple)]  # MUTATION\n"
            "    out = []\n"
            "    for node in tree.body:\n"
            "        if not isinstance(node, ast.Assign):\n"
            "            continue\n"
        ),
        "tests": [
            f"{TESTS}.OrdinaryTuplesAreNotMutationsTests.test_no_anchor_points_at_nonexistent_file",
        ],
    },
    {
        "id": "M3",
        "file": AUDIT,
        "desc": "去掉 resolver 裁决（old/new 认反）",
        "old": (
            "    if resolver is not None:\n"
            "        # 用源码命中数裁决：命中的是 old（变异前的原文）\n"
        ),
        "new": (
            "    if False:  # MUTATION: resolver 裁决被短路\n"
            "        # 用源码命中数裁决：命中的是 old（变异前的原文）\n"
        ),
        "tests": [
            f"{TESTS}.OldMustBeTheRealAnchorTests.test_old_is_not_the_mutated_text",
            f"{TESTS}.OldMustBeTheRealAnchorTests.test_v083_old_is_the_pre_mutation_value",
        ],
    },
    {
        "id": "M4",
        "file": AUDIT,
        "desc": "去掉 _looks_like_path 的空格/中文排除（变异名被当路径）",
        "old": (
            '    if " " in s:  # 变异名字里有空格，路径没有\n'
            "        return False\n"
            "    if any(ord(ch) > 127 for ch in s):  # 中文描述不是路径\n"
            "        return False\n"
        ),
        "new": "    # MUTATION: 空格与中文排除被删\n",
        "tests": [
            f"{TESTS}.OrdinaryTuplesAreNotMutationsTests.test_no_anchor_points_at_nonexistent_file",
        ],
    },
    {
        "id": "M5",
        "file": AUDIT,
        "desc": "零锚脚本不再报警、退出码回 0（回到静默跳过的状态）",
        "old": (
            "    code = 1 if empty else 0\n"
            "    if empty:\n"
            '        print("⚠ 零锚脚本 %d 个 —— 体检对它们完全没覆盖，必须修：" % len(empty))\n'
            "        for n in empty:\n"
            '            print("    %s" % n)\n'
            '        print("=" * 72)\n'
        ),
        "new": "    code = 0  # MUTATION: 零锚不再报警、退出码回 0\n",
        "tests": [
            f"{TESTS}.ZeroAnchorScriptsMustBeReportedTests.test_main_exits_nonzero_when_a_script_has_no_anchors",
            f"{TESTS}.ZeroAnchorScriptsMustBeReportedTests.test_main_output_names_the_uncovered_script",
        ],
    },
]


def run_tests(test_ids):
    proc = subprocess.run(
        [PY, "-m", "pytest", *test_ids, "-q", "--no-header", "-p", "no:cacheprovider"],
        capture_output=True, text=True, timeout=900, cwd=str(ROOT),
    )
    return proc.returncode != 0, proc.stdout[-1500:]


def _baseline_targets():
    """把各条变异登记的测试 id 还原成目标测试文件——基线跑整份文件。

    工单要求基线跑「脚本自己的目标测试文件」；只跑 id 的话，往目标文件里
    新加的用例不在基线里，闸门会漏（破坏性验证就测不出来）。
    """
    files = []
    for mut in MUTATIONS:
        for test_id in mut["tests"]:
            head = test_id.split("::")[0]
            if not head.endswith(".py"):
                parts = head.split(".")
                head = ""
                for size in range(len(parts), 0, -1):
                    candidate = "/".join(parts[:size]) + ".py"
                    if (ROOT / candidate).exists():
                        head = candidate
                        break
                if not head:
                    head = test_id  # 认不出来就原样交给 pytest，让它自己报错
            if head not in files:
                files.append(head)
    return files


def main():
    # 开局基线闸门（照抄 v117/v114）：基线本身红（环境病/判据坏）时，每条变异
    # 都会显示「抓住」，那是假红。必须在任何变异注入、任何源码修改之前跑；
    # 基线不绿直接拒跑，不输出任何 RED/MISS 变异结论。
    baseline_targets = _baseline_targets()
    try:
        baseline_red, baseline_tail = run_tests(baseline_targets)
    except RuntimeError as exc:
        print("基线不绿，变异无意义，先修判据（判据没跑起来：%s）" % exc)
        return 2
    baseline_rc = 1 if baseline_red else 0
    print("基线 %s returncode=%d（应为 0）" % (baseline_targets, baseline_rc))
    if baseline_rc != 0:
        print("基线不绿，变异无意义，先修判据")
        print(baseline_tail[-1500:])
        return 2

    original = AUDIT.read_bytes()
    results = []
    try:
        for m in MUTATIONS:
            src = AUDIT.read_text(encoding="utf-8")
            n = src.count(m["old"])
            assert n == 1, f"{m['id']} 锚命中 {n} 次（必须恰为 1）"
            AUDIT.write_text(src.replace(m["old"], m["new"], 1), encoding="utf-8")

            red, tail = run_tests(m["tests"])
            results.append((m["id"], m["desc"], red))
            print(f"{'RED  OK' if red else 'MISS!!'} {m['id']} {m['desc']}")
            if not red:
                print("  判据没变红：", tail[-600:])

            AUDIT.write_bytes(original)
            assert AUDIT.read_bytes() == original, f"{m['id']} 还原不干净"
    finally:
        AUDIT.write_bytes(original)

    all_ids = [t for m in MUTATIONS for t in m["tests"]]
    green, tail = run_tests(all_ids)
    print(f"\n还原后全绿: {green}")
    if not green:
        print(tail[-1200:])

    missed = [r for r in results if not r[2]]
    print(f"\n变异 {len(results) - len(missed)}/{len(results)} 全红")
    return 1 if (missed or not green) else 0


if __name__ == "__main__":
    sys.exit(main())
