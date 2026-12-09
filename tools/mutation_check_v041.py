# -*- coding: utf-8 -*-
"""v0.41.0 变异验证：语音关键信息复核，各改动点改坏必红、字节级还原。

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
        "name": "A. 金额大数位规则被拆掉（15万 不再命中）",
        "file": "app/critical_utterance.py",
        "old": '    ("amount", _AMOUNT_BIG),\n',
        "new": '    # MUTATION: amount big unit removed\n',
        "tests": [
            "tests.test_critical_utterance.FlagSegmentsTests.test_amount_big_unit",
        ],
    },
    {
        "name": "B. 日期月日规则被拆掉（11月6日 不再命中）",
        "file": "app/critical_utterance.py",
        "old": '    ("datetime", _DATE_MD),\n',
        "new": '    # MUTATION: date month-day removed\n',
        "tests": [
            "tests.test_critical_utterance.FlagSegmentsTests.test_date_month_day",
        ],
    },
    {
        "name": "C. 否定词+动作规则被拆掉（不要发 不再命中）",
        "file": "app/critical_utterance.py",
        "old": '    ("negation_action", _NEG_ACTION),\n',
        "new": '    # MUTATION: negation-action removed\n',
        "tests": [
            "tests.test_critical_utterance.FlagSegmentsTests.test_negation_action",
        ],
    },
    {
        "name": "D. 复核提示不再要求确认一处（退化成空泛提示）",
        "file": "app/critical_utterance.py",
        "old": '        "确认其中最关键的一处（例如「是15万还是50万？」「是11月6日吗？」"\n',
        "new": '        "请留意这些数字，必要时处理一下。"\n',  # MUTATION: 语法完整，只去铁律语义
        "tests": [
            "tests.test_critical_utterance.ReviewHintTests.test_hint_asks_one_confirmation_not_autofix",
        ],
    },
    {
        "name": "E. send() 进入时不再清空提示（会串味到下一条打字消息）",
        "file": "app/chat_panel.py",
        "old": '        voice_hint = self._pending_voice_hint\n        self._pending_voice_hint = ""\n        voice_turn = self._voice_input_pending\n        self._voice_input_pending = False\n        # 每次发送前重新读配置',
        "new": '        voice_hint = self._pending_voice_hint\n        # MUTATION: not cleared\n        voice_turn = self._voice_input_pending\n        self._voice_input_pending = False\n        # 每次发送前重新读配置',
        "tests": [
            "tests.test_voice_review_injection.VoiceReviewInjectionTests.test_hint_consumed_once_not_leaked_to_next_message",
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
