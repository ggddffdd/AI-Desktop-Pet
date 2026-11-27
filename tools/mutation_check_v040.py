# -*- coding: utf-8 -*-
"""v0.40.0 变异验证：沟通方式自然反问 + 文件进剪贴板，各改动点改坏必红、字节级还原。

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
        "name": "A. needs_clarification 只认 question 的兜底被删（说话快漏填槽位就放行）",
        "file": "app/intent.py",
        "old": '    return bool(value.get("needs_clarification")) and bool(\n        value.get("missing_slots") or value.get("question")\n    )\n',
        "new": '    return bool(value.get("needs_clarification") and value.get("missing_slots"))  # MUTATION\n',
        "tests": [
            "tests.test_intent_recognition.NaturalClarificationTests.test_only_question_without_slots_still_triggers_clarification",
        ],
    },
    {
        "name": "B. 文件/收件人自然追问槽位标签被删",
        "file": "app/intent.py",
        "old": '        "file": "你想发送或处理哪个文件？请给我文件名或路径。",\n        "content": "你想发什么内容？把要说的文字告诉我。",\n        "recipient": "你想发给谁？给我联系人或会话名。",\n',
        "new": '        "file": "请补充关键信息。",  # MUTATION\n',
        "tests": [
            "tests.test_intent_recognition.NaturalClarificationTests.test_missing_file_slot_asks_which_file_naturally",
            "tests.test_intent_recognition.NaturalClarificationTests.test_missing_recipient_slot_asks_whom_naturally",
        ],
    },
    {
        "name": "C. 机械前缀「我先确认一个关键点：」被加回去",
        "file": "app/ai_client.py",
        "old": '                            self.finished_ok.emit(question)\n                            return',
        "new": '                            self.finished_ok.emit("我先确认一个关键点：" + question)  # MUTATION\n                            return',
        "tests": [
            "tests.test_intent_recognition.NaturalClarificationTests.test_no_mechanical_prefix_in_emit_and_no_vague_fallback",
        ],
    },
    {
        "name": "D. 剪贴板文件白名单校验被拆掉",
        "file": "app/system_actions.py",
        "old": '        path = file_ops.check_in_whitelist(raw)  # 越界即抛，白名单四根\n',
        "new": '        path = os.path.abspath(raw)  # MUTATION\n',
        "tests": [
            "tests.test_clipboard_files.ValidateClipboardFilesTests.test_rejects_path_outside_whitelist",
        ],
    },
    {
        "name": "E. 剪贴板文件数量上限 20 被放宽",
        "file": "app/system_actions.py",
        "old": '    if len(paths) > 20:\n        raise ValueError("一次最多放 20 个文件到剪贴板")\n',
        "new": '    if len(paths) > 2000:  # MUTATION\n        raise ValueError("一次最多放 20 个文件到剪贴板")\n',
        "tests": [
            "tests.test_clipboard_files.ValidateClipboardFilesTests.test_rejects_empty_and_too_many",
        ],
    },
    {
        "name": "F. 剪贴板文件动作权限闸门被拆掉",
        "file": "app/capabilities.py",
        "old": '        if name in ("clipboard_write", "clipboard_write_files") and not self.allow_clipboard:\n',
        "new": '        if name == "clipboard_write" and not self.allow_clipboard:  # MUTATION\n',
        "tests": [
            "tests.test_clipboard_files.ClipboardFilesCapabilityTests.test_permission_gate_denies_when_clipboard_off",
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
