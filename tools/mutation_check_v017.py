# -*- coding: utf-8 -*-
"""v0.17.0 变异验证：改坏 L2 逐类放量的判据 → 必须变红 → 精确还原。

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
        "name": "A. ui_select 不再校验真实控件类型（按钮可被当菜单项选）",
        "file": "app/ui_actions.py",
        "old": '        if expected_action == "ui_select" and not uia_guidance.type_allowed(',
        "new": '        if False and expected_action == "ui_select" and not uia_guidance.type_allowed(',
        "tests": [
            "tests.test_uia_guidance.TypeWhitelistTests.test_select_refuses_real_button_even_without_type_hint",
        ],
    },
    {
        "name": "B. UIA 残缺提示不再给四条用户退路",
        "file": "app/uia_guidance.py",
        "old": "        + guidance_text(suspected, empty_tree)",
        "new": '        + ""',
        "tests": [
            "tests.test_uia_guidance.UiaDiagnosticTests.test_unavailable_message_mentions_no_action_and_manual_path",
        ],
    },
    {
        "name": "C. 定位后的控件类型漂移不再拒绝",
        "file": "app/ui_actions.py",
        "old": "        if requested and actual != requested:",
        "new": "        if False and requested and actual != requested:",
        "tests": [
            "tests.test_uia_guidance.TypeWhitelistTests.test_find_control_refuses_type_drift",
        ],
    },
    {
        "name": "D. 只读控件不再拒绝密码框",
        "file": "app/ui_actions.py",
        "old": '        if _is_password_control(control):\n            raise ValueError("拒绝读取密码/验证码/支付类输入框")',
        "new": '        if False:\n            raise ValueError("拒绝读取密码/验证码/支付类输入框")',
        "tests": [
            "tests.test_uia_guidance.ReadOnlyControlTests.test_refuses_password_control",
        ],
    },
    {
        "name": "E. iface_value 只按老版方法处理（新版属性读写全废）",
        "file": "app/ui_actions.py",
        "old": "        return raw() if callable(raw) else raw",
        "new": "        return raw() if callable(raw) else None",
        "tests": [
            "tests.test_uia_guidance.ValuePatternCompatTests.test_read_uses_value_property_not_label",
            "tests.test_uia_guidance.ValuePatternCompatTests.test_fill_uses_value_property_without_keyboard",
        ],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, timeout=180,
    )
    return result.returncode, (result.stderr or result.stdout)[-1500:]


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
