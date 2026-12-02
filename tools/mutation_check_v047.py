# -*- coding: utf-8 -*-
"""v0.47.0 变异验证：大脑循环护栏的每个改动点改坏必红、字节级还原。

覆盖：轮数/动作数预算与旧键停用、到顶文字收尾记「已中断」、重复调用熔断、
轮内上下文压缩、墙钟排除确认时间、任务状态如实记录。

铁律：绝不用 git restore。还原时写回原始字节，并核对 SHA-256 与改动前一致。
用法：python tools/mutation_check_v047.py            # 全量
      python tools/mutation_check_v047.py A. B.      # 只跑指定几轮
"""
import hashlib
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

T = "tests.test_v047_agent_loop"
T_LT = "tests.test_long_task"
T_P2 = "tests.test_p2_guardrails"

MUTATIONS = [
    # ---- 预算（agent_loop_guard.RoundBudget）----
    {
        "name": "A. 轮数仍读旧键 max_steps（用户配置里的 6 继续生效）",
        "file": "app/agent_loop_guard.py",
        "old": '_positive_int(cfg.get("max_model_rounds"), DEFAULT_MAX_ROUNDS, 1, MAX_ROUNDS_CAP),\n',
        "new": '_positive_int(cfg.get("max_steps"), DEFAULT_MAX_ROUNDS, 1, MAX_ROUNDS_CAP),  # MUTATION\n',
        "tests": [f"{T_LT}.LimitRaiseTests.test_old_max_steps_key_no_longer_limits_rounds"],
    },
    {
        "name": "B. 动作数到顶后还放行一个",
        "file": "app/agent_loop_guard.py",
        "old": "        return int(action_count) >= self.max_actions\n",
        "new": "        return int(action_count) > self.max_actions  # MUTATION\n",
        "tests": [f"{T}.RoundBudgetTests.test_action_exhausted_is_checked_before_the_next_action"],
    },
    {
        "name": "C. 动作数读错键（旧键 max_actions_per_step）",
        "file": "app/agent_loop_guard.py",
        "old": '_positive_int(cfg.get("max_actions"), DEFAULT_MAX_ACTIONS, 1, MAX_ACTIONS_CAP),\n',
        "new": '_positive_int(cfg.get("max_actions_per_step"), DEFAULT_MAX_ACTIONS, 1, MAX_ACTIONS_CAP),  # MUTATION\n',
        "tests": [f"{T_LT}.LimitRaiseTests.test_old_max_steps_key_no_longer_limits_rounds"],
    },
    {
        "name": "D. 只读重复调用不熔断",
        "file": "app/agent_loop_guard.py",
        "old": "        if seen >= self.readonly_limit:\n",
        "new": "        if False:  # MUTATION\n",
        "tests": [f"{T}.RepeatBreakerTests.test_readonly_call_fuses_after_limit_without_executing"],
    },
    {
        "name": "E. 动作反复失败不熔断",
        "file": "app/agent_loop_guard.py",
        "old": "        if fails >= self.fail_limit:\n",
        "new": "        if False:  # MUTATION\n",
        "tests": [f"{T}.RepeatBreakerTests.test_action_fuses_only_after_repeated_failures"],
    },
    {
        "name": "F. 成功的动作也算失败",
        "file": "app/agent_loop_guard.py",
        "old": "        elif not ok:\n            self._fails[key] = self._fails.get(key, 0) + 1\n",
        "new": "        else:  # MUTATION\n            self._fails[key] = self._fails.get(key, 0) + 1\n",
        "tests": [f"{T}.RepeatBreakerTests.test_action_fuses_only_after_repeated_failures"],
    },
    # ---- 上下文压缩 ----
    {
        "name": "G. 所有截图都保留",
        "file": "app/agent_loop_guard.py",
        "old": "    keep_image_set = set(with_images[-keep_images:]) if keep_images else set()\n",
        "new": "    keep_image_set = set(with_images)  # MUTATION\n",
        "tests": [f"{T}.CompactionTests.test_only_latest_screenshot_is_kept"],
    },
    {
        "name": "H. 较早的长结果不折叠",
        "file": "app/agent_loop_guard.py",
        "old": "        if ordinal >= total - keep_tools:\n            continue\n",
        "new": "        if True:  # MUTATION\n            continue\n",
        "tests": [f"{T}.CompactionTests.test_old_long_json_result_is_folded_with_head_and_tail"],
    },
    {
        "name": "I. 最近的结果也被折叠",
        "file": "app/agent_loop_guard.py",
        "old": "        if ordinal >= total - keep_tools:\n            continue\n",
        "new": "        if False:  # MUTATION\n            continue\n",
        "tests": [f"{T}.CompactionTests.test_short_and_recent_results_untouched"],
    },
    {
        "name": "J. 折叠不标记",
        "file": "app/agent_loop_guard.py",
        "old": '                "folded": True,\n',
        "new": '                "folded": False,  # MUTATION\n',
        "tests": [f"{T}.CompactionTests.test_old_long_json_result_is_folded_with_head_and_tail"],
    },
    {
        "name": "K. 收尾文字不报已执行数",
        "file": "app/agent_loop_guard.py",
        "old": '    executed = int(counts.get("executed", 0))\n',
        "new": '    executed = 0  # MUTATION\n',
        "tests": [f"{T}.WrapUpTests.test_fallback_text_when_wrap_up_call_fails"],
    },
    {
        "name": "L. 收尾请求允许调工具",
        "file": "app/agent_loop_guard.py",
        "old": "这一轮不能调用任何工具。",
        "new": "这一轮可以调用工具。  # MUTATION",
        "tests": [f"{T}.WrapUpTests.test_wrap_up_request_states_what_was_done"],
    },
    # ---- 墙钟排除确认时间（workflow.WorkflowRuntime）----
    {
        "name": "M. 计时不扣暂停",
        "file": "app/workflow.py",
        "old": "        return max(0.0, time.monotonic() - self.started_at - paused)\n",
        "new": "        return max(0.0, time.monotonic() - self.started_at)  # MUTATION\n",
        "tests": [f"{T}.WallClockTests.test_time_waiting_for_user_does_not_count"],
    },
    {
        "name": "N. 恢复时不把等待时间扣掉",
        "file": "app/workflow.py",
        "old": "            self.started_at += time.monotonic() - self._paused_at\n",
        "new": "            pass  # MUTATION\n",
        "tests": [f"{T}.WallClockTests.test_time_waiting_for_user_does_not_count"],
    },
    {
        "name": "O. 暂停不记时间点",
        "file": "app/workflow.py",
        "old": "            self._paused_at = time.monotonic()\n",
        "new": "            pass  # MUTATION\n",
        "tests": [f"{T}.WallClockTests.test_time_waiting_for_user_does_not_count",
                  f"{T}.LoopGuardTests.test_plan_clock_pauses_while_confirmation_dialog_is_open"],
    },
    {
        "name": "P. 等确认时不暂停墙钟",
        "file": "app/ai_client.py",
        "old": "            runtime.pause_clock()\n",
        "new": "            pass  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_plan_clock_pauses_while_confirmation_dialog_is_open"],
    },
    {
        "name": "Q. 确认后不恢复墙钟",
        "file": "app/ai_client.py",
        "old": "                runtime.resume_clock()\n",
        "new": "                pass  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_plan_clock_resumes_after_confirmation"],
    },
    # ---- 循环（ai_client.ChatWorker）----
    {
        "name": "R. 轮内不做上下文压缩",
        "file": "app/ai_client.py",
        "old": "                agent_loop_guard.compact_tool_history(\n",
        "new": "                (lambda *a, **k: None)(  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_loop_compacts_older_tool_history"],
    },
    {
        "name": "S. 压缩保留全部工具结果",
        "file": "app/ai_client.py",
        "old": "                    keep_recent_tools=self.keep_recent_tools,\n",
        "new": "                    keep_recent_tools=10 ** 6,  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_loop_compacts_older_tool_history"],
    },
    {
        "name": "T. 只读熔断检查被跳过",
        "file": "app/ai_client.py",
        "old": "                    fused = self.repeat_breaker.check(name, arguments, is_action=False)\n",
        "new": "                    fused = None  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_repeated_readonly_call_is_fused_in_the_loop"],
    },
    {
        "name": "U. 只读调用不计数",
        "file": "app/ai_client.py",
        "old": "                    self.repeat_breaker.record(\n                        name, arguments,\n                        bool(not isinstance(result, dict) or result.get(\"ok\", True)),\n                        is_action=False,\n                    )\n",
        "new": "                    pass  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_repeated_readonly_call_is_fused_in_the_loop"],
    },
    {
        "name": "V. 动作熔断检查被跳过",
        "file": "app/ai_client.py",
        "old": "                        fused = self.repeat_breaker.check(name, arguments, is_action=True)\n",
        "new": "                        fused = None  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_repeated_refused_action_is_fused_without_new_dialog"],
    },
    {
        "name": "W. 动作结果不记入熔断器",
        "file": "app/ai_client.py",
        "old": "                        self.repeat_breaker.record(name, arguments, ok or executed_unverified, is_action=True)\n",
        "new": "                        pass  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_repeated_refused_action_is_fused_without_new_dialog"],
    },
    {
        "name": "X. 被拒绝的动作不计数",
        "file": "app/ai_client.py",
        "old": '                            self._run_counts["refused"] += 1\n',
        "new": "                            pass  # MUTATION\n",
        "tests": [f"{T}.LoopGuardTests.test_repeated_refused_action_is_fused_without_new_dialog"],
    },
    {
        "name": "Y. 动作预算不生效",
        "file": "app/ai_client.py",
        "old": "                        if self.budget.action_exhausted(action_count):\n",
        "new": "                        if False:  # MUTATION\n",
        "tests": [f"{T}.WrapUpTests.test_action_budget_is_separate_from_rounds"],
    },
    {
        "name": "Z. 轮数用尽仍整轮报错",
        "file": "app/ai_client.py",
        "old": "            return self._wrap_up_interrupted(\n                messages, self.max_steps, model_override,\n",
        "new": "            self.finished_err.emit('stopped')  # MUTATION\n            return None  # MUTATION\n            return self._wrap_up_interrupted(\n                messages, self.max_steps, model_override,\n",
        "tests": [f"{T}.WrapUpTests.test_rounds_exhausted_wraps_up_without_tools_and_marks_interrupted"],
    },
    {
        "name": "AA. 预算闸到顶仍整轮报错",
        "file": "app/ai_client.py",
        "old": "                            return self._wrap_up_interrupted(messages, step_no, model_override, str(exc))\n",
        "new": "                            self.finished_err.emit(str(exc))  # MUTATION\n                            return  # MUTATION\n",
        "tests": [f"{T_P2}.BudgetGateTests.test_unplanned_action_subject_to_budget"],
    },
    {
        "name": "AB. 收尾请求带着工具定义",
        "file": "app/ai_client.py",
        # 收尾调用在 v0.47 之后经历了 _call_model 包装改造，原锚里的
        # `cancel_token=...` 已经不在这一行上了。现在的形态是
        # `messages, model_override=..., include_tools=False,`（全项目仅此一处），
        # 断言它的测试读的正是 mock_api.call_args_list[-1].kwargs["include_tools"]。
        "old": "                messages, model_override=model_override, include_tools=False,\n",
        "new": "                messages, model_override=model_override, include_tools=True,  # MUTATION\n",
        "tests": [f"{T}.WrapUpTests.test_rounds_exhausted_wraps_up_without_tools_and_marks_interrupted"],
    },
    {
        "name": "AC. 中断的任务记成已完成",
        "file": "app/ai_client.py",
        "old": '        self.last_run_status = "interrupted"\n',
        "new": '        self.last_run_status = "completed"  # MUTATION\n',
        "tests": [f"{T}.WrapUpTests.test_rounds_exhausted_wraps_up_without_tools_and_marks_interrupted"],
    },
    {
        "name": "AD. 事件日志不记中断原因",
        "file": "app/ai_client.py",
        "old": "            self.agent_runtime.finish(\"interrupted\", reason)\n",
        "new": "            self.agent_runtime.finish(\"completed\", reason)  # MUTATION\n",
        "tests": [f"{T}.WrapUpTests.test_rounds_exhausted_wraps_up_without_tools_and_marks_interrupted"],
    },
    {
        "name": "AE. 收尾失败时不生成兜底文字",
        "file": "app/ai_client.py",
        "old": "        text = text.strip()\n        if not text:\n",
        "new": "        text = text.strip()\n        if False:  # MUTATION\n",
        "tests": [f"{T}.WrapUpTests.test_fallback_text_when_wrap_up_call_fails"],
    },
    # ---- 任务状态（chat_panel._on_ok）----
    {
        "name": "AF. 面板把中断记成已完成",
        "file": "app/chat_panel.py",
        "old": '        if run_status == "interrupted":\n',
        "new": "        if False:  # MUTATION\n",
        "tests": [f"{T}.TaskStatusTests.test_interrupted_run_is_not_recorded_as_completed"],
    },
    {
        "name": "AG. 全被拒绝仍记已完成",
        "file": "app/chat_panel.py",
        "old": '        elif (int(getattr(self.worker, "last_executed_actions", 0) or 0) == 0\n',
        "new": '        elif (int(getattr(self.worker, "last_executed_actions", 0) or 0) == 1  # MUTATION\n',
        "tests": [f"{T}.TaskStatusTests.test_all_actions_refused_is_not_completed"],
    },
    {
        "name": "AH. 执行过的任务因有拒绝被记未完成",
        "file": "app/chat_panel.py",
        "old": '        elif (int(getattr(self.worker, "last_executed_actions", 0) or 0) == 0\n',
        "new": '        elif (int(getattr(self.worker, "last_executed_actions", 0) or 0) >= 0  # MUTATION\n',
        "tests": [f"{T}.TaskStatusTests.test_some_executed_with_refusals_is_completed"],
    },
    # ---- 设置界面 ----
    {
        "name": "AI. 设置页把轮数写回旧键",
        "file": "app/settings_panel.py",
        "old": '"max_model_rounds": int(self.steps_spin.value()),\n',
        "new": '"max_steps": int(self.steps_spin.value()),  # MUTATION\n',
        "tests": [f"{T}.LoopGuardTests.test_settings_spin_ranges_and_keys"],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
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
            print(f"  [SKIP] {mutation['name']}：变异点数量 {count}")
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
                print(f"  [RESTORED GREEN] {mutation['name']} :: {target}")
    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(selected)}/{len(selected)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
