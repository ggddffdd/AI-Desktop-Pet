# -*- coding: utf-8 -*-
"""v0.15.0 变异验证：改坏生产代码 → 判据必须变红 → 精确还原。

铁律：绝不用 git restore（会冲掉未提交改动）；每轮按字节精确替换并还原。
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
        "name": "A. 播报中关闭打断检测",
        "file": "app/voice.py",
        "old": "if self._progress_mode and self._announce_audio_active:",
        "new": "if False:",
        "tests": [
            "tests.test_voice_full_duplex.VoiceFullDuplexTests.test_barge_in_stops_announcement_and_enters_listening",
            "tools/e2e_smoke_v015.py::FullDuplexE2E.test_progress_barge_in_interrupt_full_chain",
        ],
    },
    {
        "name": "B. 打断检测少一帧也触发",
        "file": "app/full_duplex.py",
        "old": "if self._streak < self.streak:",
        "new": "if self._streak < self.streak + 1:",
        "tests": [
            "tests.test_full_duplex.BargeInDetectorTests.test_requires_consecutive_frames",
        ],
    },
    {
        "name": "C. 断开 ChatPanel→VoiceBar 进度接线",
        "file": "main.py",
        "old": "chat.progress_announce.connect(voice_bar.announce_progress)",
        "new": "pass  # mutated: wiring removed",
        "tests": [
            "tests.test_voice_full_duplex.FullDuplexWiringTests.test_chat_progress_is_wired_to_voice_bar_in_main",
        ],
    },
    {
        "name": "D. 不再丢弃打断前的旧识别结果",
        "file": "app/voice.py",
        "old": "if not self.turns.is_current(self._asr_turn):",
        "new": "if False:",
        "tests": [
            "tests.test_voice_full_duplex.VoiceFullDuplexTests.test_stale_asr_result_is_discarded_after_interrupt",
        ],
    },
    {
        "name": "E. 无效进度也被念出来",
        "file": "app/full_duplex.py",
        "old": "if step <= 0 or total <= 0 or step > total or not label:",
        "new": "if False:",
        "tests": [
            "tests.test_full_duplex.ProgressAnnouncerTests.test_invalid_progress_is_not_spoken",
        ],
    },
]


def run_test(target):
    if "::" in target:
        module, case = target.split("::", 1)
        cmd = [PY, os.path.join(ROOT, module), case]
    else:
        cmd = [PY, "-m", "unittest", target]
    result = subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True, timeout=120
    )
    return result.returncode, (result.stderr or result.stdout)[-1500:]


def main():
    failed = []
    for mutation in MUTATIONS:
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
        with open(path, "r", encoding="utf-8") as fh:
            original = fh.read()
        if original.count(mutation["old"]) != 1:
            failed.append((mutation["name"], f"变异点不唯一：{original.count(mutation['old'])} 处"))
            continue
        mutated = original.replace(mutation["old"], mutation["new"], 1)
        try:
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
        # 还原后必须重新变绿，确认红来自变异而非环境。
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
