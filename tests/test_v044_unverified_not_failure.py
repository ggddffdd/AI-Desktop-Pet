"""v0.44.0「成功被判失败」修复（自检报告 A4）+ B3 结束进程跨盘 + A3 刹车幂等。

背景：打开软件/设置/文件/网址这类动作执行成功，但 verify 返回「无法验证」，
status=unknown 被上层当成失败：计划里后面的步骤全部中止、任务记「部分失败」，
模型被告知失败还会重复打开；更严重的是 on_ok 把 unknown 当成「没执行」，
有副作用的动作被记成可重新执行。

判据（改坏必红）：
1. open_app / open_settings 等到窗口出现算验证通过；等不到如实报「已执行、未验证」。
2. 已执行 + 无法验证：不中止计划、不阻塞依赖步骤、不算工作流失败；
   给模型的结果是「已执行、未验证、不要重复执行」，不是「失败」。
3. 已执行 + 无法验证 的步骤记账仍是 unverifiable/executed：续跑时「重新观察」，
   绝不记成「未执行、可重来」。
4. 验证没通过（verified=False）仍然是失败：照旧中止、照旧阻塞依赖。
5. main 层把「确实执行了」和「验证通过」分开传：unknown 也算已执行；
   验证结论随结果第 5 项传到大脑。
"""
import ast
import json
import os
import queue
import sys
import threading
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import actions, maintenance, workflow  # noqa: E402
from app import ai_client  # noqa: E402
from app.action_result import normalize_action_result  # noqa: E402
from app.agent_runtime import AgentRuntime  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------- 1. 启动类动作的验证 ----------

class LaunchVerifyTests(unittest.TestCase):
    def test_open_app_verified_when_window_appears(self):
        with patch.object(actions, "find_running_app_window",
                          return_value=(77, "无标题 - 记事本")):
            verified, note = actions.verify("open_app", "notepad")
        self.assertIs(verified, True)
        self.assertIn("验证通过", note)
        self.assertIn("无标题 - 记事本", note)

    def test_open_app_unverifiable_when_no_window(self):
        with patch.object(actions, "find_running_app_window", return_value=None), \
                patch.object(actions, "_LAUNCH_VERIFY_SECONDS", 0):
            verified, note = actions.verify("open_app", "notepad")
        self.assertIsNone(verified, "没看到窗口不能报验证通过，也不能报失败")
        self.assertIn("已执行", note)
        self.assertIn("不要重复打开", note)

    def test_open_settings_verified_when_settings_window_exists(self):
        with patch.object(actions, "_find_window_of_processes",
                          return_value=(88, "设置")):
            verified, note = actions.verify("open_settings", {"page": "display"})
        self.assertIs(verified, True)
        self.assertIn("设置", note)

    def test_open_settings_unverifiable_when_no_window(self):
        with patch.object(actions, "_find_window_of_processes", return_value=None), \
                patch.object(actions, "_LAUNCH_VERIFY_SECONDS", 0):
            verified, note = actions.verify("open_settings", {"page": "display"})
        self.assertIsNone(verified)
        self.assertIn("已执行", note)

    def test_launch_verify_exception_is_unverifiable_not_failed(self):
        # 动作已经执行过了：验证阶段出异常不能反过来报「失败」
        with patch.object(actions, "find_running_app_window",
                          side_effect=RuntimeError("枚举窗口失败")):
            verified, note = actions.verify("open_app", "notepad")
        self.assertIsNone(verified)
        self.assertIn("验证未完成", note)

    def test_unverifiable_actions_explain_they_ran(self):
        for name, value in (
            ("open_website", "https://example.com"),
            ("open_file", {"path": "C:/Users/x/a.txt"}),
            ("adjust_volume", "up"),
            ("type_text", {"text": "a"}),
        ):
            with self.subTest(name=name):
                verified, note = actions.verify(name, value)
                self.assertIsNone(verified)
                self.assertIn("已执行", note)

    def test_normalization_keeps_unverifiable_distinct(self):
        ran = normalize_action_result("open_file", "已请求打开", verified=None)
        failed = normalize_action_result("open_file", "x", verified=False)
        self.assertEqual(ran.verification, "unverifiable")
        self.assertEqual(failed.verification, "failed")
        # 旧 4 元组里两者都是 unknown——这正是必须把验证结论单独传出去的原因
        self.assertEqual(ran.to_legacy()[1], failed.to_legacy()[1])


# ---------- 2/4. 工作流：未验证不是失败 ----------

def _plan():
    return workflow.build_workflow(
        [
            {"tool": "open_settings", "arguments": {"page": "display"}},
            {"tool": "open_settings", "arguments": {"page": "sound"}, "depends_on": [1]},
            {"tool": "rebuild_index", "arguments": {}, "depends_on": [1]},
        ],
        lambda tool, args, policy=None: (f"做 {tool}", args),
    )


class WorkflowUnverifiedTests(unittest.TestCase):
    def test_unverified_step_does_not_abort_or_block(self):
        runtime = _plan().runtime()
        runtime.record(1, False, "unknown", unverified=True)
        self.assertFalse(runtime.is_aborted())
        self.assertFalse(runtime.has_failure())
        self.assertFalse(runtime.is_blocked(2))
        self.assertEqual([s["source_index"] for s in runtime.actionable_steps()], [2, 3])
        # 但也不算成功：完成数不计、撤销清单不含
        self.assertEqual(runtime.completed_count(), 0)
        self.assertEqual(runtime.undo_order(), [])

    def test_verification_failure_still_aborts_and_blocks(self):
        runtime = _plan().runtime()
        runtime.record(1, False, "unknown")
        self.assertTrue(runtime.is_aborted())
        self.assertTrue(runtime.has_failure())
        self.assertTrue(runtime.is_blocked(2))
        self.assertEqual(runtime.actionable_steps(), [])

    def test_dependency_on_unverified_prereq_is_satisfied(self):
        runtime = _plan().runtime()
        runtime.record(1, False, "unknown", unverified=True)
        self.assertFalse(runtime.is_blocked(3))
        runtime.record(2, True, "completed")
        self.assertEqual(runtime.completed_count(), 1)


class AgentRuntimeUnverifiedTests(unittest.TestCase):
    def _runtime(self):
        return AgentRuntime("t1", _plan())

    def test_complete_unverified_is_not_failure_and_recovers_as_reobserve(self):
        runtime = self._runtime()
        result = normalize_action_result(
            "open_settings", "已打开", verified=None, execution_status="executed"
        )
        runtime.complete(1, result, unverified=True)
        self.assertFalse(runtime.has_failure)
        self.assertFalse(runtime.workflow.is_blocked(2))
        self.assertEqual([s["source_index"] for s in runtime.actionable()], [2, 3])
        advice = {row["source_index"]: row["action"] for row in runtime.recover()["steps"]}
        # 执行过但没验证：续跑时重新观察，绝不重放、也不当成功跳过
        self.assertEqual(advice[1], "reobserve")
        self.assertEqual(advice[2], "pending")

    def test_complete_verified_failure_is_failure(self):
        runtime = self._runtime()
        result = normalize_action_result(
            "open_settings", "x", verified=False, execution_status="executed"
        )
        runtime.complete(1, result)
        self.assertTrue(runtime.has_failure)


# ---------- 2/3/5. 大脑回路：真实 ChatWorker 跑一遍 ----------

def _tool_call(name, arguments=None, call_id="call-1"):
    return {"id": call_id, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}


def _assistant(*calls, content=""):
    return {"role": "assistant", "content": content, "tool_calls": list(calls)}


def _run_worker(response_for_first_step):
    worker = ai_client.ChatWorker(
        {"ai": {"stream": False}, "agent": {"max_model_rounds": 6, "max_actions_per_step": 3},
         "permissions": {"allow_all_once": True}},
        [{"role": "user", "content": "打开设置"}],
    )
    with patch("app.ai_client.call_api") as mock_api:
        mock_api.side_effect = [
            _assistant(_tool_call("propose_plan", {
                "title": "两步", "approval_scope": "all_once",
                "steps": [
                    {"tool": "open_settings", "arguments": {"page": "display"}},
                    {"tool": "open_settings", "arguments": {"page": "sound"}, "depends_on": [1]},
                ],
            })),
            _assistant(_tool_call("open_settings", {"page": "display"}, "c1")),
            _assistant(_tool_call("open_settings", {"page": "sound"}, "c2")),
            _assistant(content="完成"),
        ]
        requested = []

        def on_plan(rid, _plan_obj):
            worker.resolve_plan(rid, True, "批准")

        def on_action(rid, name, _args):
            requested.append(name)
            if len(requested) == 1:
                response = dict(response_for_first_step)
                approved = response.pop("approved")
                worker.resolve_action(rid, approved, "已打开设置", **response)
            else:
                worker.resolve_action(rid, True, "已打开设置")

        worker.plan_requested.connect(on_plan)
        worker.action_requested.connect(on_action)
        worker.run()
        # 第 3 次模型调用收到的工具结果：第 1 步（或其阻塞回执）的 payload
        third = mock_api.call_args_list[2].args[1]
        payloads = [
            json.loads(m["content"]) for m in third
            if m.get("role") == "tool" and isinstance(m.get("content"), str)
        ]
    return worker, requested, payloads


class BrainLoopTests(unittest.TestCase):
    def test_unverified_result_continues_plan_and_is_not_reported_as_failure(self):
        worker, requested, payloads = _run_worker(
            {"approved": True, "status": "unknown", "verification": "unverifiable"})
        # 第 2 步（依赖第 1 步）照常发起
        self.assertEqual(requested, ["open_settings", "open_settings"])
        first = next(p for p in payloads if p.get("status") == "unknown")
        self.assertTrue(first["ok"], "已执行未验证不能告诉模型「失败」")
        self.assertFalse(first["verified"], "也不能冒充验证通过")
        self.assertIn("不要重复执行", first["note"])
        self.assertFalse(worker.last_workflow_has_failure, "未验证不是工作流失败")

    def test_verification_failure_still_blocks_dependent_step(self):
        _worker, requested, payloads = _run_worker(
            {"approved": True, "status": "unknown", "verification": "failed"})
        self.assertEqual(requested, ["open_settings"], "验证没通过：依赖步骤必须拦下")
        self.assertTrue(any(p.get("status") == "blocked_dependency" for p in payloads))

    def test_legacy_call_without_verification_keeps_old_behaviour(self):
        _worker, requested, _payloads = _run_worker({"approved": True, "status": "unknown"})
        self.assertEqual(requested, ["open_settings"], "没有验证结论时按老规矩：当失败处理")

    def test_resolve_action_carries_verification_in_queue(self):
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 6, "max_actions_per_step": 3},
             "permissions": {}},
            [{"role": "user", "content": "x"}])
        worker.cancel_token.cancel()  # 兜底：断言失败时别让等待挂住
        result_queue = queue.Queue(maxsize=1)
        with worker._pending_lock:
            worker._pending["r1"] = result_queue
        worker.resolve_action("r1", True, "已执行", status="unknown", verification="unverifiable")
        self.assertEqual(
            result_queue.get_nowait(),
            (True, "已执行", "unknown", None, "unverifiable"),
        )


# ---------- 5. main.py：已执行 ≠ 验证通过 ----------

def _main_function(name):
    source = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    tree = ast.parse(source)
    node = next(node for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name == name)
    return node, ast.get_source_segment(source, node)


class MainWiringTests(unittest.TestCase):
    def test_execute_verified_returns_verification_as_fifth_item(self):
        node, _seg = _main_function("execute_verified")
        # 只看函数体顶层的 return（不进嵌套函数 _undo_prompt）
        top_returns = [stmt for stmt in node.body if isinstance(stmt, ast.Return)]
        self.assertEqual(len(top_returns), 1, "execute_verified 应只有一条顶层返回")
        last = top_returns[0].value
        # 旧 4 元组展开 + 验证结论 = 运行时 5 项
        self.assertIsInstance(last, ast.Tuple)
        self.assertEqual(len(last.elts), 2, "执行结果必须带上验证结论（第 5 项）")
        self.assertIsInstance(last.elts[0], ast.Starred)

    def test_on_ok_treats_unknown_as_executed(self):
        _node, segment = _main_function("on_ok")
        self.assertIn('status in ("completed", "unknown")', segment,
                      "status=unknown 代表已执行只是没验证，不能当成没执行")
        self.assertIn('getattr(worker, "_verification", "")', segment,
                      "验证结论必须传给大脑")

    def test_action_worker_stashes_verification(self):
        source = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        self.assertIn('self._verification = str(outcome[4]) if len(outcome) > 4 else ""', source)


# ---------- 自检报告 B3：结束进程跨盘 ----------

class EndProcessDriveTests(unittest.TestCase):
    def test_other_drive_exe_is_allowed(self):
        with patch.dict(os.environ, {"WINDIR": r"C:\Windows"}):
            self.assertTrue(maintenance._exe_allowed(r"Z:\Apps\foo\foo.exe"))
            self.assertTrue(maintenance._exe_allowed(r"C:\Program Files\App\app.exe"))
            self.assertFalse(maintenance._exe_allowed(r"C:\Windows\System32\cmd.exe"))
            self.assertFalse(maintenance._exe_allowed(r"C:\Windows\explorer.exe"))

    def test_commonpath_value_error_means_outside_windows(self):
        with patch.object(os.path, "commonpath",
                          side_effect=ValueError("Paths don't have the same drive")):
            self.assertTrue(maintenance._exe_allowed(r"D:\Tools\a.exe"))

    def test_unreadable_exe_still_refused(self):
        self.assertFalse(maintenance._exe_allowed(""))
        self.assertFalse(maintenance._exe_allowed(None))


# ---------- 自检报告 A3：紧急刹车幂等（行为测试，直接执行 main 里的函数体） ----------

class BrakeIdempotentTests(unittest.TestCase):
    def _run_brake(self, *, stopped_before, rollback_plan, times=1):
        handler, _seg = _main_function("_interrupt_all")
        module = ast.Module(body=[handler], type_ignores=[])
        state = {"rolled": [], "cancelled": [], "stopped_delegate": 0, "statuses": []}
        plan_items = list(rollback_plan)

        class _Batch:
            def rollback_plan(self):
                return list(plan_items)

            def clear(self):
                plan_items.clear()

        class _Delegate:
            def client(self):
                return self

            def stop(self, _who):
                state["stopped_delegate"] += 1

        class _Chat:
            def append_status(self, text):
                state["statuses"].append(text)

            def log_action(self, *_args, **_kwargs):
                pass

        class _Worker:
            def cancel(self):
                state["cancelled"].append(1)

        class _Tray:
            def showMessage(self, *_a, **_k):
                pass

        def _undo(name, _value):
            state["rolled"].append(name)
            return "已撤销"

        class _VoiceBar:
            listening_mode = False
            spoken = []

            def speak_reply(self, text):
                self.spoken.append(text)

        stop_flag = threading.Event()
        if stopped_before:
            stop_flag.set()  # 先说过「停下」
        # v0.45.0：刹车还要关掉开着的确认框、出声确认。
        from app import voice_control
        gate = voice_control.ConfirmGate()
        state["dialog_closed"] = []
        gate.begin("打开记事本", lambda approved: state["dialog_closed"].append(approved))
        namespace = {
            "interrupt_stop": stop_flag,
            "_active_action_workers": [_Worker()],
            "delegate_cli": _Delegate(),
            "workflow_undo_batch": _Batch(),
            "capabilities": types.SimpleNamespace(undo=_undo),
            "chat": _Chat(),
            "tray": _Tray(),
            "confirm_gate": gate,
            "voice_bar": _VoiceBar(),
        }
        exec(compile(module, "main.py", "exec"), namespace)
        for _ in range(times):
            namespace["_interrupt_all"]()
        return state

    def test_brake_after_plain_stop_still_cancels_and_rolls_back(self):
        state = self._run_brake(stopped_before=True, rollback_plan=[("create_text_file", {})])
        self.assertEqual(state["rolled"], ["create_text_file"], "先停下再按刹车：必须照样回滚")
        self.assertEqual(state["cancelled"], [1], "必须照样取消未执行的动作")
        self.assertEqual(state["stopped_delegate"], 1, "必须照样叫停派单")
        self.assertEqual(
            state["dialog_closed"], [False],
            "v0.45.0：刹车必须把开着的确认框按拒绝关闭",
        )

    def test_second_brake_does_not_roll_back_twice(self):
        state = self._run_brake(
            stopped_before=True, rollback_plan=[("create_text_file", {})], times=2)
        self.assertEqual(len(state["rolled"]), 1, "重复按刹车不能重复撤销")

    def test_brake_with_nothing_to_undo_reports_it(self):
        state = self._run_brake(stopped_before=True, rollback_plan=[])
        self.assertEqual(state["rolled"], [])
        self.assertTrue(any("没有可撤销" in s for s in state["statuses"]))


if __name__ == "__main__":
    unittest.main()
