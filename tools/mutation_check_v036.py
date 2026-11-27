# -*- coding: utf-8 -*-
"""v0.36.0 变异验证：防重复打开 + 意图不跑偏的 6 个改动点改坏必红，字节级还原。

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
        "name": "A. open_app 不再检测已运行窗口",
        "file": "app/actions.py",
        "old": '            existing = find_running_app_window(title, launcher)\n',
        "new": '            existing = None  # MUTATION\n',
        "tests": ["tests.test_no_duplicate_open.OpenAppNoDuplicateTests.test_already_running_focuses_existing_window"],
    },
    {
        "name": "B. 找到已运行窗口却不聚焦",
        "file": "app/actions.py",
        "old": '            _focus_window(hwnd)\n            return f"{title}已在运行，已切换到它的窗口（没有重复启动）。"',
        "new": '            pass  # MUTATION\n            return f"已启动{title}。"',
        "tests": ["tests.test_no_duplicate_open.OpenAppNoDuplicateTests.test_already_running_focuses_existing_window"],
    },
    {
        "name": "C. 应用已打开铁律被删",
        "file": "app/ai_client.py",
        "old": '    "应用已打开铁律（v0.36.0）：用户说某软件「已打开/已登录/就在桌面上」时，绝不再调 open_app 重复启动它——"',
        "new": '    "某某铁律：用户说某软件「已打开/已登录/就在桌面上」时，绝不再调 open_app 重复启动它——"  # MUTATION',
        "tests": ["tests.test_no_duplicate_open.PromptIronLawTests.test_system_prompt_has_already_open_iron_law"],
    },
    {
        "name": "D. 看画面铁律被删（又要切 Program Manager）",
        "file": "app/ai_client.py",
        "old": '    "看画面铁律：说「截屏/看画面/观察屏幕」就直接调 observe_screen，"',
        "new": '    "某某铁律：说「截屏/看画面/观察屏幕」就直接调 observe_screen，"  # MUTATION',
        "tests": ["tests.test_no_duplicate_open.PromptIronLawTests.test_system_prompt_has_screenshot_intent_law"],
    },
    {
        "name": "E. 用户已说清仍需追问",
        "file": "app/ai_client.py",
        "old": '    "用户已经说清要做什么、发给谁、发什么内容时直接开干，不要再问「你想让我具体做什么」；只有关键信息真的缺失才追问。"',
        "new": '    "用户已经说清要做什么、发给谁、发什么内容时直接开干，还是要先问「你想让我具体做什么」。"  # MUTATION',
        "tests": ["tests.test_no_duplicate_open.PromptIronLawTests.test_system_prompt_no_repeat_clarify"],
    },
    {
        "name": "F. 意图层把「已登录」当成缺槽",
        "file": "app/intent.py",
        "old": '    "用户已说清动作、对象和内容（例如「用微信给媳妇儿发信息，问他吃饭了没」）时必须判 false，"',
        "new": '    "用户已说清动作、对象和内容（例如「用微信给媳妇儿发信息，问他吃饭了没」）时必须判 true，"  # MUTATION',
        "tests": ["tests.test_no_duplicate_open.PromptIronLawTests.test_intent_prompt_does_not_ask_when_slots_clear"],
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
