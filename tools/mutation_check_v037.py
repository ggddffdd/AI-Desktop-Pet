# -*- coding: utf-8 -*-
"""v0.37.0 变异验证：不误派单的 5 个改动点改坏必红，字节级还原。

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
        "name": "A. 派单/亲手判别铁律被删",
        "file": "app/ai_client.py",
        "old": '    "派单与亲手操作的判别铁律（v0.37.0）：用户说「用微信/QQ/某软件给某人发消息、填表、点按钮」时，"',
        "new": '    "某某铁律：用户说「用微信/QQ/某软件给某人发消息、填表、点按钮」时，"  # MUTATION',
        "tests": ["tests.test_no_false_delegation.PromptDistinctionTests.test_prompt_has_delegation_vs_hands_on_law"],
    },
    {
        "name": "B. 联系人不算 Agent 被删",
        "file": "app/ai_client.py",
        "old": '    "微信、QQ、浏览器、记事本都是应用软件，联系人（媳妇儿、某人）也不是 Agent，"',
        "new": '    "微信、QQ、浏览器、记事本都是应用软件，联系人也可以是 Agent，"  # MUTATION',
        "tests": ["tests.test_no_false_delegation.PromptDistinctionTests.test_prompt_has_delegation_vs_hands_on_law"],
    },
    {
        "name": "C. 派单被拒一刀切停手（旧规则回潮）",
        "file": "app/ai_client.py",
        "old": '    "被拒后立刻改用亲手工具（read_ui_tree→ui_click/ui_fill）完成，不要再提示开权限，更不要停在手动步骤。"',
        "new": '    "被拒后一律提示开权限、不要改用其它工具变相完成。"  # MUTATION',
        "tests": ["tests.test_no_false_delegation.PromptDistinctionTests.test_prompt_rejection_handling_depends_on_user_intent"],
    },
    {
        "name": "D. 点名 Agent 不顶替的安全内核被删",
        "file": "app/ai_client.py",
        "old": '    "如实告诉用户去设置页开启，不要自己顶替那个 Agent；"',
        "new": '    "如实告诉用户去设置页开启，自己顶替那个 Agent 也没问题；"  # MUTATION',
        "tests": ["tests.test_no_false_delegation.PromptDistinctionTests.test_prompt_keeps_named_agent_no_substitute_safety"],
    },
    {
        "name": "E. 权限报错去掉改道引导",
        "file": "app/capabilities.py",
        # 这段文案在 capabilities.py 里出现两处：`check_toggle` 与 `check`。
        # 目标测试两条路径都跑（subTest），所以两处都得改坏——但**锚必须唯一**，
        # 否则 `resolve_mutation_path` 无法判定该落在哪个文件。
        # 做法：锚带上 `check()` 独有的下一行（`is_open_only(value)`），
        # 再在变异文本里保留它，这样只改文案、不动分支。
        "old": (
            '                    "请改用 read_ui_tree/ui_click/ui_fill 亲手完成，不要提示用户去开 GUI 派单权限。"\n'
            '                )\n'
            '            if not delegate_gui.is_open_only(value) and ('
        ),
        "new": (
            '                    "请去设置页开启 GUI 派单权限后再试。"  # MUTATION\n'
            '                )\n'
            '            if not delegate_gui.is_open_only(value) and ('
        ),
        "tests": ["tests.test_no_false_delegation.PermissionMessageTests.test_gui_rejection_message_guides_to_hands_on"],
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
