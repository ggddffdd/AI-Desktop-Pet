# -*- coding: utf-8 -*-
"""v0.33.0 变异验证：系统级 AI 解封的 4 个核心改动点改坏必红，字节级还原。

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
        "name": "A. 收回集合恢复成 27 项（能力又被锁回去）",
        "file": "app/capabilities.py",
        "old": "_BRAIN_DISABLED_ACTIONS = frozenset()",
        "new": '_BRAIN_DISABLED_ACTIONS = frozenset({"open_app", "ui_click", "mouse_click", "create_text_file", "open_website"})  # MUTATION',
        "tests": [
            "tests.test_brain_only_cut.BrainSubsetTests.test_disabled_set_is_empty",
            # 原来这里还挂着 test_tools_count_is_65，这个用例名早已随工具数增长改成了
            # test_tools_count_is_70（每加一个工具就得改一次名字），pytest 收到不存在的
            # 节点会直接 exit=4 —— 于是这条变异在很长时间里"看起来跑过了"，
            # 实际一个用例都没执行。改用不随工具数漂移的判据：
            "tests.test_brain_only_cut.BrainSubsetTests.test_brain_action_names_is_full_registry",
        ],
    },
    {
        "name": "B. 硬拒守卫装回去（解封动作又被拦）",
        "file": "app/ai_client.py",
        "old": "                    if name in capabilities.action_names():",
        "new": '                    if name == "open_app":  # MUTATION: 硬拒守卫回归\n                        continue\n                    if name in capabilities.action_names():',
        "tests": [
            "tests.test_brain_only_cut.BrainDisabledGuardTests.test_unlocked_action_goes_to_confirmation",
        ],
    },
    {
        "name": "C. 提示词退回纯大脑定位（模型又不敢动手）",
        # 提示词 v0.56 拆到 app/brain/prompts.py，登记路径已过时
        "file": "app/brain/prompts.py",
        "old": '"系统级 AI 定位（v0.33.0）：你就是这台电脑的大脑兼手脚，能直接控制电脑上的一切——"',
        "new": '"纯大脑定位（v0.27.0）：你只负责思考、点名派活、收执验收、反馈，以及系统维护（电脑管家本职）。"  # MUTATION',
        "tests": [
            "tests.test_brain_only_cut.PureBrainPromptTests.test_system_level_ai_positioning",
            "tests.test_prompt.AntiHollowPromiseTests.test_browser_opening_is_self_done",
        ],
    },
    {
        "name": "D. 亲手干活优先铁律改回优先派单（定位回退）",
        # 同上，提示词已搬到 app/brain/prompts.py
        "file": "app/brain/prompts.py",
        "old": '"亲手干活优先铁律（v0.33.0 系统级 AI）：你是这台电脑的大脑兼手脚，普通电脑操作优先自己用工具直接做——"',
        "new": '"优先派单铁律（G1，v0.23.2）：你是整台电脑的大脑，只负责思考、派活、验收，"  # MUTATION',
        "tests": [
            "tests.test_prompt.DelegationOptionalTests.test_hands_on_first_clause",
        ],
    },
    {
        "name": "E. 高危闸门判定被拆（删文件不再算高危）",
        "file": "app/capabilities.py",
        "old": '    "delete_path": ("high", "file", False),',
        "new": '    "delete_path": ("normal", "file", False),  # MUTATION',
        "tests": [
            "tests.test_brain_only_cut.BrainToolSurfaceTests.test_high_risk_gate_independent_of_unlock",
        ],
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
            failed.append((mutation["name"], f"变异点不唯一：{count} 处"))
            continue
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original.replace(mutation["old"], mutation["new"], 1))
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
        code, output = run_test(mutation["tests"][0])
        if code != 0:
            failed.append((mutation["name"], "还原后判据仍红"))
            print(f"  [RESTORE FAIL]\n{output}")
        else:
            print(f"  [RESTORED GREEN] {mutation['name']}")

    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(MUTATIONS)}/{len(MUTATIONS)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
