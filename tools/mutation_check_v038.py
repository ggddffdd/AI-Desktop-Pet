# -*- coding: utf-8 -*-
"""v0.38.0 变异验证：「我会先…」空转不再漏检的 4 个改动点改坏必红，字节级还原。

铁律：绝不用 git restore；每轮按字节替换并在 finally 还原原文。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

MUTATIONS = [
    {
        "name": "A. 承诺词「我会先/我会」被删（实录绕过旧词表）",
        "file": "app/ai_client.py",
        "old": '    "我会先", "我会", "我先来", "接下来我会", "然后我", "接着我", "我来帮你",\n',
        "new": "",  # MUTATION
        "tests": [
            "tests.test_hollow_promise.HollowDetectorBidirectionalTests.test_stall_replies_all_detected",
            "tests.test_hollow_promise.HollowV038RegressionTests.test_real_stall_text_triggers_nudge",
        ],
    },
    {
        "name": "B. 动作词「定位/发送/确认」被删",
        "file": "app/ai_client.py",
        "old": '    "定位", "发送", "确认", "找到", "筛选", "选中", "填写", "传给",\n',
        "new": "",  # MUTATION
        "tests": [
            "tests.test_hollow_promise.HollowDetectorBidirectionalTests.test_stall_replies_all_detected",
            "tests.test_hollow_promise.HollowV038RegressionTests.test_real_stall_text_triggers_nudge",
        ],
    },
    {
        "name": "C. 计划铁律（真调 propose_plan 而非文字复述）被删",
        "file": "app/ai_client.py",
        "old": '    "计划铁律（v0.38.0）：「先做计划」指真的调用 propose_plan 工具，不是用文字复述一遍步骤；"\n',
        "new": '    "计划提示已删除。"  # MUTATION\n',
        "tests": ["tests.test_hollow_promise.HollowV038RegressionTests.test_prompt_has_plan_law"],
    },
    {
        "name": "D. 未来时态复述算空转的铁律被删",
        "file": "app/ai_client.py",
        "old": '    "「我会先…再…」「我准备…」「接下来我将…」这类未来时态的步骤复述也算空转，"\n',
        "new": '    "未来时态复述不再算空转。"  # MUTATION\n',
        "tests": ["tests.test_hollow_promise.HollowV038RegressionTests.test_prompt_has_future_tense_hollow_law"],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, timeout=180,
    )
    return result.returncode, (result.stderr or result.stdout)[-1200:]


def main():
    failed = []
    for mutation in MUTATIONS:
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
        with open(path, "r", encoding="utf-8") as fh:
            original = fh.read()
        count = original.count(mutation["old"])
        if count != 1:
            failed.append((mutation["name"], f"变异点数量异常：{count}（预期 1）"))
            continue
        try:
            mutated = original.replace(mutation["old"], mutation["new"], 1)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(mutated)
            for target in mutation["tests"]:
                code, output = run_test(target)
                if code == 0:
                    failed.append((mutation["name"], f"判据没变红：{target}"))
                    print(f"  [FAIL] {target}\n{output}")
                else:
                    print(f"  [RED OK] {target}")
        finally:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
        for target in mutation["tests"]:
            code, output = run_test(target)
            if code != 0:
                failed.append((mutation["name"], f"还原后判据仍红：{target}"))
                print(f"  [RESTORE FAIL] {target}\n{output}")
            else:
                print(f"  [RESTORED GREEN] {mutation['name']} :: {target}")

    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(MUTATIONS)}/{len(MUTATIONS)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
