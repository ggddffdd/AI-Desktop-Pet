"""v1.0.16 召回质量变异验证：改坏必红 + 还原复绿。

纪律（都是踩过的坑）：
- 锚必须带行首缩进，且先 assert 命中次数恰为 1（2 次命中比 0 次更危险）
- 锚必须覆盖完整语句（只换 return 第一行会留下孤立缩进 → 变异自己语法错）
- 还原一律直接写回原文 + 字节级核对，绝不用「反向 replace」推期望值
- 跑完必须查源文件语法
"""
import ast
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = sys.executable
TEST = "tests/test_recall_quality_v116.py"

MUTATIONS = [
    {
        "id": "M1",
        "desc": "覆盖率门槛失效（常量设 0）→ 误召回全部放回来",
        "file": "app/memory.py",
        "old": "_RECALL_MIN_COVERAGE = 0.4",
        "new": "_RECALL_MIN_COVERAGE = 0.0",
    },
    {
        "id": "M2",
        "desc": "门槛判断被反转成 <= → 反而只留低覆盖候选",
        "file": "app/memory.py",
        "old": "                if coverage < float(min_coverage):\n                    continue\n",
        "new": "                if coverage >= float(min_coverage):\n                    continue\n",
    },
    {
        "id": "M3",
        "desc": "排序退回纯 bm25（去掉覆盖率优先）→ 高覆盖被低覆盖顶掉",
        "file": "app/memory.py",
        "old": "            scored.sort(key=lambda item: (item[0], item[1]))",
        "new": "            scored.sort(key=lambda item: (item[1], item[0]))",
    },
    {
        "id": "M4",
        "desc": "覆盖率恒算成 1.0 → 门槛形同虚设",
        "file": "app/memory.py",
        "old": "                coverage = hits / float(len(tokens))",
        "new": "                coverage = 1.0",
    },
    {
        "id": "M5",
        "desc": "打分失败不再静默降级而是抛出去 → 阻塞主流程",
        "file": "app/memory.py",
        "old": "        except Exception:\n            # 打分失败就整段不召回：宁可不给参考，也不给模型喂没算过相关性的内容。\n            return \"\"\n",
        "new": "        except Exception:\n            raise\n",
    },
    {
        "id": "M6",
        "desc": "取池退回旧宽度 max_items+3 → 门槛过滤后真相关被漏掉",
        "file": "app/memory.py",
        "old": "            pool = max(8, int(max_items) * 6 + 12)",
        "new": "            pool = int(max_items) + 3",
    },
]


def syntax_ok(path):
    try:
        ast.parse(path.read_text(encoding="utf-8"))
        return True
    except SyntaxError:
        return False


def run_tests():
    r = subprocess.run(
        [PY, "-m", "pytest", TEST, "-q", "--no-header"],
        capture_output=True, text=True, cwd=str(ROOT),
    )
    return r.returncode


def main():
    # 开局基线闸门（照抄 v117/v114）：基线本身红（环境病/判据坏）时，每条变异
    # 都会显示「抓住」，那是假红。必须在任何变异注入、任何源码修改之前跑；
    # 基线不绿直接拒跑，不输出任何 红(抓住)/绿(漏网!) 结论。
    baseline_rc = run_tests()
    print("基线 returncode=%d（应为 0）" % baseline_rc)
    if baseline_rc != 0:
        print("基线不绿，变异无意义，先修判据")
        return 2

    results, failed = [], []
    for mut in MUTATIONS:
        path = ROOT / mut["file"]
        original = path.read_text(encoding="utf-8")

        count = original.count(mut["old"])
        if count != 1:
            print(f"[{mut['id']}] 锚命中 {count} 次（必须恰为 1）→ 变异打偏，不算数")
            failed.append(mut["id"])
            continue

        mutated = original.replace(mut["old"], mut["new"], 1)
        if mutated == original:
            print(f"[{mut['id']}] 变异未注入 → 不算数")
            failed.append(mut["id"])
            continue

        path.write_text(mutated, encoding="utf-8")
        mutated_syntax = syntax_ok(path)
        try:
            if not mutated_syntax:
                print(f"[{mut['id']}] 变异后语法就错 → 打偏，不算数")
                failed.append(mut["id"])
                continue
            red = run_tests() != 0
        finally:
            # 还原：直接写回原文 + 字节级核对（不用反向 replace 推期望值）
            path.write_text(original, encoding="utf-8")
            restored_ok = path.read_text(encoding="utf-8") == original

        if not restored_ok:
            print(f"[{mut['id']}] 还原不一致！已再写一次原文")
            path.write_text(original, encoding="utf-8")
            failed.append(mut["id"])
            continue
        if not syntax_ok(path):
            print(f"[{mut['id']}] 还原后语法坏了！")
            failed.append(mut["id"])
            continue

        status = "红(抓住)" if red else "绿(漏网!)"
        print(f"[{mut['id']}] {status}  {mut['desc']}")
        if not red:
            failed.append(mut["id"])
        results.append((mut["id"], red))

    print("\n--- 还原后全量复绿检查 ---")
    green = run_tests() == 0
    print("还原后判据全绿:", green)
    for f in (ROOT / "app/memory.py",):
        print(f"语法 {f.name}:", syntax_ok(f))

    caught = sum(1 for _i, red in results if red)
    print(f"\n变异被抓: {caught}/{len(MUTATIONS)}")
    if failed or not green:
        print("未通过:", failed)
        return 1
    print("全部变异精准全红，且还原复绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
