# -*- coding: utf-8 -*-
"""v0.47.0：大脑循环护栏（阶段 2 第一包）。

- RoundBudget：轮数与动作数分开；旧键 max_steps 不再生效（自检 A5）。
- 到顶文字收尾 + 任务记「已中断」，不再整轮报错丢结论。
- RepeatBreaker：重复调用熔断。
- compact_tool_history：轮内上下文压缩。
- WorkflowRuntime 墙钟排除等用户确认的时间（自检 B13）。
- 任务状态如实记录（自检 B15）。
"""
import json
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import agent_loop_guard as guard
from app import ai_client, workflow
from app.agent_runtime import AgentRuntime

T = "tests.test_v047_agent_loop"


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


def _runtime(max_model_calls=32, max_actions=16, max_seconds=300):
    plan = workflow.build_workflow(
        [{"tool": "open_app", "arguments": {"app": "notepad"}}],
        lambda t, a, policy=None: (t, dict(a)),
    )
    return AgentRuntime(
        "t", plan, max_model_calls=max_model_calls, max_actions=max_actions,
        max_seconds=max_seconds,
    )


def _worker(agent_cfg=None, rounds=6):
    agent = {"max_model_rounds": rounds}
    agent.update(agent_cfg or {})
    return ai_client.ChatWorker(
        {"ai": {"stream": False}, "agent": agent},
        [{"role": "user", "content": "测试"}],
    )


# ---------------------------------------------------------------- 预算 ----
class RoundBudgetTests(unittest.TestCase):
    def test_defaults_are_24_rounds_and_60_actions(self):
        budget = guard.RoundBudget.from_config({})
        self.assertEqual((budget.max_rounds, budget.max_actions), (24, 60))

    def test_caps_and_invalid_values(self):
        self.assertEqual(guard.RoundBudget.from_config({"max_model_rounds": 999}).max_rounds, 64)
        self.assertEqual(guard.RoundBudget.from_config({"max_actions": 99999}).max_actions, 500)
        self.assertEqual(guard.RoundBudget.from_config({"max_model_rounds": 0}).max_rounds, 24)
        self.assertEqual(guard.RoundBudget.from_config({"max_actions": -5}).max_actions, 60)
        self.assertEqual(guard.RoundBudget.from_config({"max_actions": "abc"}).max_actions, 60)
        self.assertEqual(guard.RoundBudget.from_config({"max_model_rounds": True}).max_rounds, 24)
        self.assertEqual(guard.RoundBudget.from_config(None).max_rounds, 24)

    def test_old_keys_are_ignored(self):
        budget = guard.RoundBudget.from_config({"max_steps": 2, "max_actions_per_step": 1})
        self.assertEqual((budget.max_rounds, budget.max_actions), (24, 60))

    def test_action_exhausted_is_checked_before_the_next_action(self):
        budget = guard.RoundBudget(24, 2)
        self.assertFalse(budget.action_exhausted(0))
        self.assertFalse(budget.action_exhausted(1))
        self.assertTrue(budget.action_exhausted(2))


# ---------------------------------------------------------------- 熔断 ----
class RepeatBreakerTests(unittest.TestCase):
    def test_readonly_call_fuses_after_limit_without_executing(self):
        breaker = guard.RepeatBreaker(readonly_limit=3, fail_limit=3)
        for _ in range(3):
            self.assertIsNone(breaker.check("get_system_status", {"a": 1}, is_action=False))
            breaker.record("get_system_status", {"a": 1}, True, is_action=False)
        fused = breaker.check("get_system_status", {"a": 1}, is_action=False)
        self.assertEqual(fused["status"], guard.FUSED_STATUS)
        self.assertFalse(fused["ok"])
        self.assertFalse(fused["side_effect"])
        self.assertIn("已熔断", fused["error"])
        self.assertEqual(breaker.fused, 1)

    def test_key_ignores_argument_order(self):
        breaker = guard.RepeatBreaker(readonly_limit=2, fail_limit=3)
        breaker.record("t", {"a": 1, "b": 2}, True, is_action=False)
        breaker.record("t", {"b": 2, "a": 1}, True, is_action=False)
        self.assertIsNotNone(breaker.check("t", {"b": 2, "a": 1}, is_action=False))

    def test_different_arguments_do_not_accumulate(self):
        breaker = guard.RepeatBreaker(readonly_limit=2, fail_limit=3)
        breaker.record("t", {"n": 1}, True, is_action=False)
        breaker.record("t", {"n": 2}, True, is_action=False)
        self.assertIsNone(breaker.check("t", {"n": 3}, is_action=False))

    def test_action_fuses_only_after_repeated_failures(self):
        breaker = guard.RepeatBreaker(readonly_limit=4, fail_limit=3)
        args = {"app": "notepad"}
        for _ in range(5):  # 成功的重复动作不熔断
            self.assertIsNone(breaker.check("open_app", args, is_action=True))
            breaker.record("open_app", args, True, is_action=True)
        breaker.record("open_app", args, False, is_action=True)
        breaker.record("open_app", args, False, is_action=True)
        self.assertIsNone(breaker.check("open_app", args, is_action=True))
        breaker.record("open_app", args, False, is_action=True)
        fused = breaker.check("open_app", args, is_action=True)
        self.assertEqual(fused["status"], guard.FUSED_STATUS)
        self.assertIn("3 次", fused["error"])
        self.assertFalse(fused["side_effect"])

    def test_from_config_reads_limits_with_defaults(self):
        self.assertEqual(guard.RepeatBreaker.from_config({}).readonly_limit, 4)
        self.assertEqual(guard.RepeatBreaker.from_config({}).fail_limit, 3)
        tight = guard.RepeatBreaker.from_config({"repeat_readonly_limit": 2, "repeat_fail_limit": 2})
        self.assertEqual((tight.readonly_limit, tight.fail_limit), (2, 2))


# ---------------------------------------------------------------- 压缩 ----
class CompactionTests(unittest.TestCase):
    def _image_message(self, call_id, text="{}"):
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
            ],
        }

    def test_only_latest_screenshot_is_kept(self):
        messages = [
            {"role": "user", "content": "看屏幕"},
            {"role": "assistant", "content": None, "tool_calls": [tool_call("observe_screen")]},
            self._image_message("call-1", "第一张"),
            {"role": "assistant", "content": None, "tool_calls": [tool_call("observe_screen")]},
            self._image_message("call-2", "第二张"),
        ]
        stats = guard.compact_tool_history(messages, keep_recent_images=1, keep_recent_tools=12)
        self.assertEqual(stats["images_dropped"], 1)
        self.assertEqual(messages[2]["content"], "第一张\n" + guard.IMAGE_DROPPED_MARK)
        self.assertIsInstance(messages[4]["content"], list)
        self.assertEqual(messages[4]["content"][1]["type"], "image_url")
        self.assertEqual(len(messages), 5, "不删消息")
        self.assertEqual(messages[1]["tool_calls"][0]["id"], "call-1", "不动 tool_calls")

    def test_idempotent(self):
        messages = [self._image_message("a"), self._image_message("b"), self._image_message("c")]
        first = guard.compact_tool_history(messages, keep_recent_images=1, keep_recent_tools=1)
        snapshot = json.dumps(messages, ensure_ascii=False)
        second = guard.compact_tool_history(messages, keep_recent_images=1, keep_recent_tools=1)
        self.assertEqual(second, {"images_dropped": 0, "results_folded": 0})
        self.assertEqual(json.dumps(messages, ensure_ascii=False), snapshot)
        self.assertEqual(first["images_dropped"], 2)

    def test_old_long_json_result_is_folded_with_head_and_tail(self):
        payload = json.dumps({"ok": True, "result": "甲" * 3000 + "结尾"}, ensure_ascii=False)
        messages = [{"role": "tool", "tool_call_id": "x", "content": payload}]
        stats = guard.compact_tool_history(messages, keep_recent_tools=1)
        # 最近 1 条不折叠
        self.assertEqual(stats["results_folded"], 0)
        messages.append({"role": "tool", "tool_call_id": "y", "content": "{}"})
        stats = guard.compact_tool_history(messages, keep_recent_tools=1)
        self.assertEqual(stats["results_folded"], 1)
        folded = json.loads(messages[0]["content"])
        self.assertTrue(folded["folded"])
        self.assertEqual(folded["original_chars"], len(payload))
        self.assertIn("甲" * 50, folded["head"])
        self.assertIn("结尾", folded["tail"])

    def test_short_and_recent_results_untouched(self):
        messages = [
            {"role": "tool", "tool_call_id": "a", "content": "短结果"},
            {"role": "tool", "tool_call_id": "b", "content": "长" * 5000},
            {"role": "tool", "tool_call_id": "c", "content": "最近的长结果" * 500},
        ]
        stats = guard.compact_tool_history(messages, keep_recent_tools=1)
        self.assertEqual(stats["results_folded"], 1)
        self.assertEqual(messages[0]["content"], "短结果")
        self.assertIn(guard.FOLD_MARK, messages[1]["content"])
        self.assertNotIn(guard.FOLD_MARK, messages[2]["content"])


# ---------------------------------------------------------------- 墙钟 ----
class WallClockTests(unittest.TestCase):
    def _runtime(self, max_seconds=30):
        return workflow.build_workflow(
            [{"tool": "open_app", "arguments": {"app": "notepad"}}],
            lambda t, a, policy=None: (t, dict(a)),
        ).runtime(max_side_effects=5, max_seconds=max_seconds)

    def test_time_waiting_for_user_does_not_count(self):
        rt = self._runtime()
        now = [0.0]
        with patch("app.workflow.time.monotonic", side_effect=lambda: now[0]):
            rt.start()                 # started_at = 0
            now[0] = 5.0
            rt.pause_clock()           # 用户开始看确认框（已实际运行 5 秒）
            now[0] = 400.0             # 用户看了 395 秒
            self.assertEqual(rt.elapsed_seconds(), 5.0)
            rt.check_limits()          # 等了 395 秒也不该超时
            rt.resume_clock()          # 用户点了允许
            now[0] = 401.0
            rt.check_limits()          # 实际只跑了 6 秒
            self.assertEqual(rt.elapsed_seconds(), 6.0)

    def test_real_running_time_still_times_out(self):
        rt = self._runtime()
        now = [0.0]
        with patch("app.workflow.time.monotonic", side_effect=lambda: now[0]):
            rt.start()
            now[0] = 100.0
            with self.assertRaises(workflow.WorkflowError):
                rt.check_limits()

    def test_real_overrun_still_times_out_even_while_paused(self):
        # 暂停只扣掉「等用户」的时间；暂停前真的跑超了，照样超时。
        rt = self._runtime()
        now = [0.0]
        with patch("app.workflow.time.monotonic", side_effect=lambda: now[0]):
            rt.start()
            now[0] = 31.0
            rt.pause_clock()
            now[0] = 999.0
            with self.assertRaises(workflow.WorkflowError):
                rt.check_limits()

    def test_pause_resume_are_idempotent(self):
        rt = workflow.build_workflow(
            [{"tool": "open_app", "arguments": {"app": "notepad"}}],
            lambda t, a, policy=None: (t, dict(a)),
        ).runtime()
        rt.resume_clock()   # 未暂停：无操作
        self.assertEqual(rt.elapsed_seconds(), 0.0)
        now = [10.0]
        with patch("app.workflow.time.monotonic", side_effect=lambda: now[0]):
            rt.start()
            now[0] = 20.0
            rt.pause_clock()
            rt.pause_clock()
            now[0] = 30.0
            rt.resume_clock()
            rt.resume_clock()
            self.assertEqual(rt.elapsed_seconds(), 10.0)


# ---------------------------------------------------------------- 循环 ----
class WrapUpTests(unittest.TestCase):
    @patch("app.ai_client.call_api")
    def test_rounds_exhausted_wraps_up_without_tools_and_marks_interrupted(self, mock_api):
        mock_api.side_effect = lambda *a, **k: {
            "role": "assistant",
            "content": "", "tool_calls": [tool_call("get_system_status", {}, "c")],
        }
        worker = _worker(rounds=3)
        rt = _runtime()
        worker.agent_runtime = rt
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        with patch("app.ai_client.run_readonly_tool", return_value={"ok": True, "cpu": 1}):
            worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(len(ok), 1)
        self.assertIn("任务已中断：模型轮数达到上限（3 轮）", ok[0])
        self.assertEqual(worker.last_run_status, "interrupted")
        self.assertEqual(worker.last_interrupt_reason, "模型轮数达到上限（3 轮）")
        self.assertEqual(mock_api.call_count, 4, "3 轮 + 1 轮收尾")
        self.assertFalse(mock_api.call_args_list[3].kwargs.get("include_tools", True))
        self.assertTrue(mock_api.call_args_list[2].kwargs.get("include_tools", True))
        kinds = [e["kind"] for e in rt.journal.events()]
        self.assertIn("interrupted", kinds)
        self.assertEqual(kinds[-1], "task_end")
        self.assertEqual(rt.journal.events()[-1]["payload"]["status"], "interrupted")

    @patch("app.ai_client.call_api")
    def test_wrap_up_request_states_what_was_done(self, mock_api):
        mock_api.side_effect = lambda *a, **k: {
            "role": "assistant", "content": "", "tool_calls": [tool_call("get_system_status", {}, "c")],
        }
        worker = _worker(rounds=1)
        ok = []
        worker.finished_ok.connect(ok.append)
        with patch("app.ai_client.run_readonly_tool", return_value={"ok": True}):
            worker.run()
        request = mock_api.call_args_list[1].args[1][-1]
        self.assertEqual(request["role"], "user")
        self.assertIn("模型轮数达到上限", request["content"])
        self.assertIn("不能调用任何工具", request["content"])

    @patch("app.ai_client.call_api")
    def test_fallback_text_when_wrap_up_call_fails(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {}, "c1")]},
            RuntimeError("网断了"),
        ]
        worker = _worker(rounds=1)
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(rid, True, "已重建", status="completed"))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertIn("任务已中断", ok[0])
        self.assertIn("已执行成功 1 个动作", ok[0])
        self.assertEqual(worker.last_run_counts(), {"executed": 1, "refused": 0, "failed": 0, "unverified": 0})

    @patch("app.ai_client.call_api")
    def test_action_budget_is_separate_from_rounds(self, mock_api):
        # 轮数够（6），但动作上限 1：第二个动作发起前就收尾，只派发 1 个动作。
        mock_api.side_effect = lambda *a, **k: {
            "role": "assistant",
            "content": "", "tool_calls": [tool_call("rebuild_index", {"n": 2}, "c")],
        }
        worker = _worker({"max_actions": 1}, rounds=6)
        requested = []

        def on_action(rid, name, args):
            requested.append(name)
            worker.resolve_action(rid, True, "已重建", status="completed")

        worker.action_requested.connect(on_action)
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(requested, ["rebuild_index"])
        self.assertEqual(errors, [])
        self.assertIn("动作次数达到上限（1 个）", ok[0])
        self.assertEqual(mock_api.call_count, 2 + 1)

    @patch("app.ai_client.call_api")
    def test_cancel_during_wrap_up_is_cancelled(self, mock_api):
        mock_api.side_effect = lambda *a, **k: {
            "role": "assistant", "content": "", "tool_calls": [tool_call("get_system_status", {}, "c")],
        }

        def on_progress(info):
            if "收尾" in str(info.get("label", "")):
                worker.cancel()

        worker = _worker(rounds=1)
        worker.progress_changed.connect(on_progress)
        ok, errors, cancelled = [], [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.cancelled.connect(lambda: cancelled.append(True))
        with patch("app.ai_client.run_readonly_tool", return_value={"ok": True}):
            worker.run()
        self.assertEqual((ok, errors), ([], []))
        self.assertEqual(cancelled, [True])


class LoopGuardTests(unittest.TestCase):
    @patch("app.ai_client.run_readonly_tool", return_value={"ok": True, "cpu": 1})
    @patch("app.ai_client.call_api")
    def test_repeated_readonly_call_is_fused_in_the_loop(self, mock_api, mock_tool):
        snapshots = []

        def respond(config, messages, **kwargs):
            import copy
            snapshots.append(copy.deepcopy(messages))
            return {"role": "assistant", "content": "",
                    "tool_calls": [tool_call("get_system_status", {}, "c")]}

        mock_api.side_effect = respond
        worker = _worker(rounds=7)
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()
        # 4 次真执行（默认上限 4）；第 5、6、7 轮各拿到一条熔断回执，不再执行。
        self.assertEqual(mock_tool.call_count, 4)
        final = snapshots[6]
        tool_messages = [m for m in final if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 6)
        fused = [m for m in tool_messages if guard.FUSED_STATUS in str(m.get("content"))]
        self.assertEqual(len(fused), 2, "第 5、6 轮拿到的是熔断回执")
        real = [m for m in tool_messages if '"cpu"' in str(m.get("content"))]
        self.assertEqual(len(real), 4)

    @patch("app.ai_client.call_api")
    def test_repeated_refused_action_is_fused_without_new_dialog(self, mock_api):
        mock_api.side_effect = lambda *a, **k: {
            "role": "assistant",
            "content": "", "tool_calls": [tool_call("rebuild_index", {"n": 1}, "c")],
        }
        worker = _worker(rounds=6)
        requested = []

        def on_action(rid, name, args):
            requested.append(name)
            worker.resolve_action(rid, False, "用户拒绝", status="failed")

        worker.action_requested.connect(on_action)
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()
        self.assertEqual(len(requested), 3, "失败 3 次后不再弹确认框")
        self.assertEqual(worker.last_run_counts()["refused"], 3)
        self.assertEqual(worker.last_run_counts()["executed"], 0)

    @patch("app.ai_client.run_readonly_tool")
    @patch("app.ai_client.call_api")
    def test_loop_compacts_older_tool_history(self, mock_api, mock_tool):
        big = {"ok": True, "result": "内" * 3000, "_vision_image_url": "data:image/png;base64,AAA"}
        mock_tool.return_value = big
        state = {"n": 0}

        snapshots = []

        def respond(config, messages, **kwargs):
            import copy
            snapshots.append(copy.deepcopy(messages))
            state["n"] += 1
            if state["n"] <= 4:
                return {"role": "assistant", "content": "", "tool_calls": [tool_call("get_system_status", {}, "c")]}
            return {"role": "assistant", "content": "完成"}

        mock_api.side_effect = respond
        worker = _worker({"keep_recent_tools": 1}, rounds=4)
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()
        self.assertIn("完成", ok[0])
        self.assertEqual(len(snapshots), 5, "4 轮 + 1 轮收尾")
        second = snapshots[1]
        older = [m for m in second if m.get("role") == "tool"][0]
        self.assertIsInstance(older["content"], list, "压缩前：较早的截图还在")
        fourth = snapshots[3]
        tool_messages = [m for m in fourth if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 3)
        self.assertIsInstance(tool_messages[0]["content"], str)
        self.assertIn(guard.FOLD_MARK, tool_messages[0]["content"])
        self.assertNotIn("image_url", tool_messages[0]["content"])
        self.assertIsInstance(tool_messages[2]["content"], list, "最近一条保留截图")
        self.assertEqual(tool_messages[2]["content"][1]["type"], "image_url")
        # 压缩不改变每轮请求里的消息条数（不删消息）。
        self.assertEqual(len(fourth), 1 + 3 * 2)

    @patch("app.ai_client.call_api")
    def test_plan_clock_pauses_while_confirmation_dialog_is_open(self, mock_api):
        calls = iter([
            {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {"n": 1}, "c1")]},
            {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {"n": 2}, "c2")]},
            # 运行时里那条 open_app 计划步骤没执行，模型宣告完成时会被催办一次。
            {"role": "assistant", "content": "两步都做完了"},
            {"role": "assistant", "content": "两步都做完了"},
        ])
        mock_api.side_effect = lambda *a, **k: next(calls)
        worker = _worker(rounds=6)
        rt = _runtime(max_seconds=30)
        worker.agent_runtime = rt
        worker._workflow_runtime = rt.workflow
        seen = []
        pause_calls = []
        problems = []
        shifted = threading.Event()
        original_pause = workflow.WorkflowRuntime.pause_clock

        def spy_pause(runtime):
            # 只旁观不改行为：确认等待入口确实调用了 pause_clock。
            original_pause(runtime)
            pause_calls.append(1)

        def user_sits_400_seconds():
            # 真实时序：确认框已弹出（时钟已暂停）→ 用户看了 400 秒 → 点允许。
            try:
                if rt.workflow._paused_at is None:
                    raise AssertionError("等待确认期间墙钟必须处于暂停")
                rt.workflow.started_at -= 400.0
                rt.workflow._paused_at -= 400.0
                rt.workflow.check_limits()  # 等了 400 秒也不该超时
            except Exception as exc:  # 记下来，由主线程断言
                problems.append(exc)
            finally:
                shifted.set()

        def click_allow_later(rid):
            def click_allow():
                user_sits_400_seconds()
                worker.resolve_action(rid, True, "已重建", status="completed")
            return click_allow

        def on_action(rid, name, args):
            seen.append(args["n"])
            if args["n"] == 1:
                # 不在这里阻塞：真实界面是排队到界面线程，工作线程会立刻进入等待。
                threading.Timer(0.15, click_allow_later(rid)).start()
                return
            worker.resolve_action(rid, True, "已重建", status="completed")

        worker.action_requested.connect(on_action)

        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        with patch.object(workflow.WorkflowRuntime, "pause_clock", spy_pause):
            worker.run()
        self.assertEqual(pause_calls, [1, 1], "每次等待确认都暂停一次墙钟")
        self.assertEqual([str(p) for p in problems], [])
        self.assertTrue(shifted.is_set())
        self.assertEqual(errors, [])
        self.assertEqual(seen, [1, 2])
        self.assertEqual(ok, ["两步都做完了"])
        self.assertEqual(worker.last_run_status, "completed")

    @patch("app.ai_client.call_api")
    def test_plan_clock_resumes_after_confirmation(self, mock_api):
        # 确认结束后墙钟必须继续走：之后真实跑了 100 秒（上限 30）→ 下一个动作前超时收尾。
        mock_api.side_effect = lambda *a, **k: {
            "role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {}, "c")],
        }
        worker = _worker(rounds=6)
        rt = _runtime(max_seconds=30)
        worker.agent_runtime = rt
        worker._workflow_runtime = rt.workflow
        requested = []

        def on_action(rid, name, args):
            requested.append(name)
            worker.resolve_action(rid, True, "已重建", status="completed")

        worker.action_requested.connect(on_action)
        original_resume = workflow.WorkflowRuntime.resume_clock
        resumed = []

        def resume_then_run_100_real_seconds(runtime):
            original_resume(runtime)
            resumed.append(runtime._paused_at is None)
            runtime.started_at -= 100.0   # 确认之后的真实工作时间

        ok = []
        worker.finished_ok.connect(ok.append)
        with patch.object(workflow.WorkflowRuntime, "resume_clock", resume_then_run_100_real_seconds):
            worker.run()
        self.assertEqual(resumed, [True])
        self.assertEqual(requested, ["rebuild_index"], "恢复后真实超时，第二个动作不再派发")
        self.assertIn("工作流运行超过 30 秒上限", ok[0])
        self.assertEqual(worker.last_run_status, "interrupted")

    def test_settings_spin_ranges_and_keys(self):
        from pathlib import Path

        src = (Path(__file__).resolve().parents[1] / "app" / "settings_panel.py").read_text(encoding="utf-8")
        self.assertIn("self.steps_spin.setRange(1, 64)", src)
        self.assertIn("self.workflow_max_effects_spin.setRange(1, 40)", src)
        self.assertIn('"max_model_rounds": int(self.steps_spin.value())', src)
        self.assertIn('"max_actions": int(self.actions_spin.value())', src)
        self.assertNotIn('"max_steps": int(', src)


# ---------------------------------------------------------------- 任务状态 ----
try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app import config as cfg
    from app.chat_panel import ChatPanel

    _QT = True
except Exception:  # pragma: no cover - 无显示环境时跳过
    _QT = False


@unittest.skipUnless(_QT, "需要 Qt 离屏环境")
class TaskStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _finish_with(self, **attrs):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(tmp.name, "memory.db")
        chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})
        try:
            task_id = chat.memory.start_task("做点事")
            chat.current_task_id = task_id
            defaults = {
                "last_remaining_plan_steps": 0, "last_workflow_has_failure": False,
                "last_run_status": "completed", "last_interrupt_reason": "",
                "last_refused_actions": 0, "last_executed_actions": 0,
                "isRunning": lambda: False,
            }
            defaults.update(attrs)
            chat.worker = SimpleNamespace(**defaults)
            chat._on_ok("做完了")
            self.app.processEvents()
            return chat.memory.task_rows()[0]
        finally:
            chat.shutdown()
            self.app.processEvents()
            cfg.MEMORY_DB = old_db

    def test_interrupted_run_is_not_recorded_as_completed(self):
        row = self._finish_with(last_run_status="interrupted", last_interrupt_reason="模型轮数达到上限（24 轮）",
                                last_executed_actions=9)
        self.assertEqual(row["status"], "interrupted")
        self.assertIn("模型轮数达到上限", row["error"])

    def test_all_actions_refused_is_not_completed(self):
        row = self._finish_with(last_refused_actions=2, last_executed_actions=0)
        self.assertEqual(row["status"], "incomplete")
        self.assertIn("拒绝了 2 项", row["error"])

    def test_some_executed_with_refusals_is_completed(self):
        row = self._finish_with(last_refused_actions=1, last_executed_actions=3)
        self.assertEqual(row["status"], "completed")

    def test_pure_text_answer_is_completed(self):
        row = self._finish_with()
        self.assertEqual(row["status"], "completed")


if __name__ == "__main__":
    unittest.main()
