# -*- coding: utf-8 -*-
"""v0.48.0 变异验证：每个改动点改坏必红、字节级还原。

覆盖：续跑按「工具 + 参数」封禁（B14）、可续跑范围、嘴炮检测顺序（B11）、
低置信度交主模型（B12）。

铁律：绝不用 git restore。还原时写回原始字节，并核对 SHA-256 与改动前一致。
用法：python tools/mutation_check_v048.py            # 全量
      python tools/mutation_check_v048.py A. B.      # 只跑指定几轮
"""
import hashlib
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

T = "tests.test_v048_resume_and_intent"
T_IW = "tests.test_chat_intent_worker"
T_IR = "tests.test_intent_recognition"
T_TR = "tests.test_task_resume"

MUTATIONS = [
    # ---- B14：参数指纹 ----
    {
        "name": "A. 参数指纹不看参数（同一工具任何参数都被当成重放）",
        "file": "app/task_resume.py",
        "old": "            arguments, ensure_ascii=False, sort_keys=True,\n",
        "new": "            {}, ensure_ascii=False, sort_keys=True,  # MUTATION\n",
        "tests": [f"{T}.ActionKeyTests.test_different_param_value_or_tool_gives_different_key"],
    },
    {
        "name": "B. 参数指纹不带工具名（不同工具同参数被混为一谈）",
        "file": "app/task_resume.py",
        "old": '    return tool + "#" + digest\n',
        "new": '    return "#" + digest  # MUTATION\n',
        "tests": [f"{T}.ActionKeyTests.test_different_param_value_or_tool_gives_different_key"],
    },
    {
        "name": "C. 参数指纹不排序（同一个调用因键顺序不同算成两次）",
        "file": "app/task_resume.py",
        "old": "            arguments, ensure_ascii=False, sort_keys=True,\n",
        "new": "            arguments, ensure_ascii=False, sort_keys=False,  # MUTATION\n",
        "tests": [f"{T}.ActionKeyTests.test_same_tool_and_params_give_same_key_regardless_of_key_order"],
    },
    {
        "name": "D. 未确认（用户拒绝）的动作也进封禁键",
        "file": "app/task_resume.py",
        "old": '        if str(item.get("status", "") or "") not in REPLAY_BLOCK_STATUSES:\n            continue\n        if not bool(item.get("approved")):\n            continue\n',
        "new": '        if str(item.get("status", "") or "") not in REPLAY_BLOCK_STATUSES:\n            continue\n        if False:  # MUTATION\n            continue\n',
        "tests": [f"{T}.ReplayKeyTests.test_rows_with_fingerprint_are_blocked_by_key_not_by_name"],
    },
    {
        "name": "E. 执行中（崩溃标记）的动作不再封禁",
        "file": "app/task_resume.py",
        "old": 'REPLAY_BLOCK_STATUSES = frozenset({"completed", "started", "unknown"})\n',
        "new": 'REPLAY_BLOCK_STATUSES = frozenset({"completed", "unknown"})  # MUTATION\n',
        "tests": [f"{T}.ReplayKeyTests.test_rows_with_fingerprint_are_blocked_by_key_not_by_name",
                  f"{T_TR}.ResumePromptTests.test_replay_guard_includes_started_and_unknown"],
    },
    {
        "name": "F. 带指纹的行又退回按工具名封禁（点过一次按钮=所有点击被拒）",
        "file": "app/task_resume.py",
        "old": '        if str(item.get("args_key", "") or "").strip():\n            continue\n        name = str(item.get("action", "") or "").strip()\n',
        "new": '        if False:  # MUTATION\n            continue\n        name = str(item.get("action", "") or "").strip()\n',
        "tests": [f"{T}.ReplayKeyTests.test_rows_with_fingerprint_are_blocked_by_key_not_by_name"],
    },
    {
        "name": "G. 日志不落盘参数指纹",
        "file": "app/memory.py",
        "old": '                    str(args_key or "")[:200],\n',
        "new": '                    "",  # MUTATION\n',
        "tests": [f"{T}.JournalArgsKeyTests.test_fingerprint_survives_begin_and_finish"],
    },
    {
        "name": "H. 旧数据库不补 args_key 列",
        "file": "app/memory.py",
        "old": '            if "args_key" not in action_columns:\n',
        "new": '            if False:  # MUTATION\n',
        "tests": [f"{T}.JournalArgsKeyTests.test_old_database_gets_args_key_column_and_old_rows_stay_legacy"],
    },
    {
        "name": "I. main 层执行前不带指纹落盘",
        "file": "main.py",
        "old": '                args_key=str(details.get("args_key") or ""),\n',
        "new": '                args_key="",  # MUTATION\n',
        "tests": [f"{T}.MainPlumbingAnchorTests.test_main_passes_args_key_to_begin_action"],
    },
    {
        "name": "J. 确认请求不带指纹给 main 层",
        "file": "app/chat_panel.py",
        "old": '            "args_key": task_resume.action_key(name, arguments),\n',
        "new": '            "args_key": "",  # MUTATION\n',
        "tests": [f"{T}.FingerprintPlumbingTests.test_proposed_details_carry_key_and_begin_action_stores_it"],
    },
    {
        "name": "K. begin_action 丢掉指纹",
        "file": "app/chat_panel.py",
        "old": '                task_id, name, detail, plan_step=plan_step, args_key=args_key\n',
        "new": '                task_id, name, detail, plan_step=plan_step  # MUTATION\n',
        "tests": [f"{T}.FingerprintPlumbingTests.test_proposed_details_carry_key_and_begin_action_stores_it"],
    },
    {
        "name": "L. 续跑不把封禁键交给模型循环",
        "file": "app/chat_panel.py",
        # 续跑调用后来多了 `task_label=task_id` 一行，原锚末尾的换行位置对不上了。
        # 用三行完整调用做锚（全项目仅此一处），删掉封禁键参数、保留 task_label。
        "old": (
            '            self._start_worker(\n'
            '                messages, resume_blocked=blocked, resume_blocked_keys=blocked_keys,\n'
            '                task_label=task_id,\n'
            '            )'
        ),
        "new": (
            '            self._start_worker(\n'
            '                messages, resume_blocked=blocked,  # MUTATION\n'
            '                task_label=task_id,\n'
            '            )'
        ),
        "tests": [f"{T}.ChatResumeTests.test_stopped_task_resumes_with_keys_and_error"],
    },
    {
        "name": "M. 模型循环只按工具名比对，不看参数指纹",
        "file": "app/ai_client.py",
        "old": '                        if (task_resume.action_key(name, arguments) in self.resume_blocked_keys\n                                or name in self.resume_blocked):\n',
        "new": '                        if name in self.resume_blocked:  # MUTATION\n',
        "tests": [f"{T}.WorkerReplayGuardTests.test_same_tool_same_params_blocked",
                  f"{T}.WorkerReplayGuardTests.test_interrupted_twelve_step_task_resumes_without_replaying_first_five"],
    },
    {
        "name": "N. 模型循环只要有封禁键就拦下所有动作（换参数也不放行）",
        "file": "app/ai_client.py",
        "old": '                        if (task_resume.action_key(name, arguments) in self.resume_blocked_keys\n                                or name in self.resume_blocked):\n',
        "new": '                        if (task_resume.action_key(name, arguments) in self.resume_blocked_keys\n                                or name in self.resume_blocked or bool(self.resume_blocked_keys)):  # MUTATION\n',
        "tests": [f"{T}.WorkerReplayGuardTests.test_same_tool_different_params_allowed"],
    },
    # ---- 可续跑范围 ----
    {
        "name": "O. 可续跑范围退回只有「已中断」",
        "file": "app/memory.py",
        "old": 'RESUMABLE_STATUSES = frozenset({"interrupted", "cancelled", "failed", "incomplete"})\n',
        "new": 'RESUMABLE_STATUSES = frozenset({"interrupted"})  # MUTATION\n',
        "tests": [f"{T}.ResumeStatusTests.test_unfinished_statuses_are_resumable_and_completed_is_not",
                  f"{T}.TaskPanelResumeScopeTests.test_continue_button_enabled_for_cancelled_and_failed"],
    },
    {
        "name": "P. 续跑改状态时只认「已中断」",
        "file": "app/memory.py",
        "old": '                f"WHERE id=? AND status IN ({placeholders})",\n',
        "new": '                "WHERE id=? AND status=\'interrupted\'",  # MUTATION\n',
        "tests": [f"{T}.ResumeStatusTests.test_unfinished_statuses_are_resumable_and_completed_is_not"],
    },
    {
        "name": "Q. 已完成的任务也能被改成续跑",
        "file": "app/memory.py",
        "old": '                (now, task_id, *sorted(RESUMABLE_STATUSES)),\n',
        "new": '                (now, task_id, *sorted(RESUMABLE_STATUSES | {"completed"})),  # MUTATION\n',
        "tests": [f"{T}.ResumeStatusTests.test_unfinished_statuses_are_resumable_and_completed_is_not"],
    },
    {
        "name": "R. 任务面板「继续任务」按钮对已停止/出错置灰",
        "file": "app/task_panel.py",
        "old": '        self.continue_btn.setEnabled(status in RESUMABLE_STATUSES)\n',
        "new": '        self.continue_btn.setEnabled(status == "interrupted")  # MUTATION\n',
        "tests": [f"{T}.TaskPanelResumeScopeTests.test_continue_button_enabled_for_cancelled_and_failed"],
    },
    {
        "name": "S. 任务面板点继续时拦下已停止/出错任务",
        "file": "app/task_panel.py",
        "old": '        if str(item.get("status", "")) not in RESUMABLE_STATUSES:\n            self.status.setText("这条任务不能继续：还在运行，或者已经完成。")\n',
        "new": '        if str(item.get("status", "")) != "interrupted":  # MUTATION\n            self.status.setText("这条任务不能继续：还在运行，或者已经完成。")\n',
        "tests": [f"{T}.TaskPanelResumeScopeTests.test_continue_button_enabled_for_cancelled_and_failed"],
    },
    {
        "name": "T. 对话层拒绝续跑出错任务",
        "file": "app/chat_panel.py",
        "old": '        if str(task.get("status", "")) not in memory.RESUMABLE_STATUSES:\n',
        "new": '        if str(task.get("status", "")) != "interrupted":  # MUTATION\n',
        "tests": [f"{T}.ChatResumeTests.test_failed_task_prompt_carries_error"],
    },
    {
        "name": "U. 续跑提示不带上次结束原因",
        "file": "app/task_resume.py",
        "old": '    if error:\n        parts.append("上次任务结束的原因（系统记录，供参考）：\\n" + error)\n',
        "new": '    if False:  # MUTATION\n        parts.append("上次任务结束的原因（系统记录，供参考）：\\n" + error)\n',
        "tests": [f"{T}.ResumeStatusTests.test_resume_prompt_carries_last_error"],
    },
    # ---- B11：嘴炮检测顺序 ----
    {
        "name": "V. 谎称「请在确认框确认」不再优先判空转",
        "file": "app/brain/hollow_promise.py",
        # v1.0.18 修锚：判定函数早已从 ai_client.py 搬到 app/brain/hollow_promise.py，
        # 且词表扩成三段拼接（_HOLLOW_CLAIM_WORDS + _V1100 + _V1111），
        # 原单行锚 0 命中 → 变异失效。锚换成现在真实的多行形态，意图不变。
        "old": (
            '    if any(c in t for c in (\n'
            '        _HOLLOW_CLAIM_WORDS + _HOLLOW_CLAIM_WORDS_V1100 + _HOLLOW_CLAIM_WORDS_V1111\n'
            '    )):\n'
            '        return True\n'
            '    # v0.75.0 误伤收窄：向用户提问/请用户决定的澄清句不是空转（它在等用户回答），\n'
            '    # 即便含未来时态计划句也放行。放在「谎称已发起」之后——那是真谎言，先拦。\n'
        ),
        "new": (
            '    # MUTATION：删掉「谎称已发起」优先判定\n'
            '    # v0.75.0 误伤收窄：向用户提问/请用户决定的澄清句不是空转（它在等用户回答），\n'
            '    # 即便含未来时态计划句也放行。放在「谎称已发起」之后——那是真谎言，先拦。\n'
        ),
        "tests": [f"{T}.HollowClaimFirstTests.test_claim_with_result_marker_or_path_is_still_hollow",
                  f"{T}.HollowClaimFirstTests.test_fake_pending_confirmation_is_nudged_once"],
    },
    {
        "name": "W. 谎称待确认先过篇幅关（长文本放行）",
        "file": "app/brain/hollow_promise.py",
        # 同 V：函数已搬到 app/brain/hollow_promise.py。本条要把「篇幅关」挪到
        # 「谎称判定」之前，等于让长文本先被放行。
        "old": (
            '    if any(c in t for c in (\n'
            '        _HOLLOW_CLAIM_WORDS + _HOLLOW_CLAIM_WORDS_V1100 + _HOLLOW_CLAIM_WORDS_V1111\n'
            '    )):\n'
            '        return True\n'
            '    # v0.75.0 误伤收窄：向用户提问/请用户决定的澄清句不是空转（它在等用户回答），\n'
            '    # 即便含未来时态计划句也放行。放在「谎称已发起」之后——那是真谎言，先拦。\n'
            '    if _defers_to_user(t):\n'
            '        return False\n'
            '    if len(t) > 400:\n'
            '        return False\n'
        ),
        "new": (
            '    if len(t) > 400:  # MUTATION：篇幅关提到谎称判定之前\n'
            '        return False\n'
            '    if any(c in t for c in (\n'
            '        _HOLLOW_CLAIM_WORDS + _HOLLOW_CLAIM_WORDS_V1100 + _HOLLOW_CLAIM_WORDS_V1111\n'
            '    )):\n'
            '        return True\n'
            '    if _defers_to_user(t):\n'
            '        return False\n'
        ),
        "tests": [f"{T}.HollowClaimFirstTests.test_long_text_with_claim_is_still_hollow"],
    },
    # ---- B12：低置信度交主模型 ----
    {
        "name": "X. 拿不准的分类又直接以追问收尾",
        "file": "app/intent.py",
        "old": '    if value.get("degraded"):\n        return False\n    if is_uncertain(value):\n        return False\n',
        "new": '    if value.get("degraded"):\n        return False\n    if is_uncertain(value):\n        return True  # MUTATION\n',
        "tests": [f"{T}.IntentUncertainTests.test_uncertain_never_short_circuits_to_a_question",
                  f"{T_IW}.ChatIntentWorkerTests.test_low_confidence_goes_to_main_model_with_uncertain_note"],
    },
    {
        "name": "Y. 低置信度不再算「拿不准」",
        "file": "app/intent.py",
        "old": '    return confidence < _threshold_of(value)\n',
        "new": '    return False  # MUTATION\n',
        "tests": [f"{T}.IntentUncertainTests.test_uncertain_cases"],
    },
    {
        "name": "Z. 类型未知不再算「拿不准」",
        "file": "app/intent.py",
        "old": '    if value.get("kind") == "unknown":\n        return True\n    confidence = _confidence_of(value)\n    if confidence is None:\n        return True\n',
        "new": '    confidence = _confidence_of(value)\n    if confidence is None:\n        return True\n',
        "tests": [f"{T}.IntentUncertainTests.test_uncertain_cases",
                  f"{T_IW}.ChatIntentWorkerTests.test_unknown_kind_goes_to_main_model"],
    },
    {
        "name": "AA. 给主模型的提示不说明分类不确定",
        "file": "app/intent.py",
        "old": '    if is_uncertain(value):\n        confidence = _confidence_of(value)\n',
        "new": '    if False:  # MUTATION\n        confidence = _confidence_of(value)\n',
        "tests": [f"{T}.IntentUncertainTests.test_context_names_the_reason",
                  f"{T_IW}.ChatIntentWorkerTests.test_low_confidence_goes_to_main_model_with_uncertain_note"],
    },
    {
        "name": "AB. 有把握的关键缺口也不再直接追问",
        "file": "app/intent.py",
        "old": '    return bool(value.get("needs_clarification")) and bool(\n',
        "new": '    return False and bool(  # MUTATION\n',
        "tests": [f"{T}.IntentUncertainTests.test_confident_gap_still_asks",
                  f"{T_IR}.NaturalClarificationTests.test_only_question_without_slots_still_triggers_clarification",
                  f"{T_IW}.ChatIntentWorkerTests.test_confident_gap_still_asks_directly"],
    },
    {
        "name": "AC. 分类结果不是字典时又直接追问",
        "file": "app/intent.py",
        "old": '    if not isinstance(value, dict):\n        return False\n    if value.get("degraded"):\n        return False\n    if is_uncertain(value):\n        return False\n',
        "new": '    if not isinstance(value, dict):\n        return True  # MUTATION\n    if value.get("degraded"):\n        return False\n    if is_uncertain(value):\n        return False\n',
        "tests": [f"{T}.IntentUncertainTests.test_uncertain_never_short_circuits_to_a_question"],
    },
]


def run_test(target):
    try:
        return _run_test(target)
    except subprocess.TimeoutExpired:
        # 判据挂起（例如 worker 在等一个永远不会来的确认）：算失败，写明原因。
        return -1, "判据 120 秒没跑完（挂起），不算变红"


def _run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    return result.returncode, (result.stderr or result.stdout)[-600:]


def main():
    failed = []
    only = tuple(arg.upper() for arg in sys.argv[1:])
    selected = [m for m in MUTATIONS if not only or m["name"].upper().startswith(only)]
    if not selected:
        print("没有匹配的变异：", only)
        return 1
    for mutation in selected:
        print(f"\n=== {mutation['name']} ===")
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
        with open(path, "rb") as fh:
            original = fh.read()
        before = hashlib.sha256(original).hexdigest()
        bom = original.startswith(b"\xef\xbb\xbf")
        text = original.decode("utf-8-sig" if bom else "utf-8")
        crlf = "\r\n" in text
        normalized = text.replace("\r\n", "\n")
        count = normalized.count(mutation["old"])
        if count != 1:
            failed.append((mutation["name"], f"变异点数量异常：{count}（预期 1）"))
            print(f"  [SKIP] 变异点数量 {count}")
            continue
        mutated = normalized.replace(mutation["old"], mutation["new"], 1)
        if crlf:
            mutated = mutated.replace("\n", "\r\n")
        payload = (b"\xef\xbb\xbf" if bom else b"") + mutated.encode("utf-8")
        try:
            with open(path, "wb") as fh:
                fh.write(payload)
            for target in mutation["tests"]:
                code, output = run_test(target)
                if code == 0:
                    failed.append((mutation["name"], f"判据没变红：{target}"))
                    print(f"  [FAIL] {target}")
                elif code == -1:
                    failed.append((mutation["name"], f"判据挂起而非变红：{target}"))
                    print(f"  [HANG] {target}")
                else:
                    print(f"  [RED OK] {target}")
        finally:
            with open(path, "wb") as fh:
                fh.write(original)
        if hashlib.sha256(open(path, "rb").read()).hexdigest() != before:
            failed.append((mutation["name"], "还原后字节不一致"))
            print("  [RESTORE FAIL] 字节不一致")
        for target in mutation["tests"]:
            code, output = run_test(target)
            if code != 0:
                failed.append((mutation["name"], f"还原后判据仍红：{target}"))
                print(f"  [RESTORE FAIL] {target}\n{output}")
            else:
                print(f"  [RESTORED GREEN] {target}")
    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(selected)}/{len(selected)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
