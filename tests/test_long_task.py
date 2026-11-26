"""v0.12.0 长任务扩展回归判据（改坏必红）。

判据：
1. resolve_action 必须接受 image_url 关键字参数并透传给 worker
   （P0：main.on_ok 传了它，签名缺它所有成功动作 TypeError 断链）。
2. execute_verified 返回 4 元组，第 4 项是 undo 凭据（backup 路径）；
   文件/Office 写入动作的凭据进 value["result"]["backup"]。
3. fill_verified=False 时结果文本必须带「读回验证不一致」警告，不得静默丢弃。
4. verified=None（无法自动断言）不得映射为 completed（保持 unknown）。
5. 上限提升：agent.max_steps 默认 12 上限 32；workflow MAX_STEPS=32；
   workflow_max_side_effects 默认 16 上限 32。
6. 视觉模型可配置：ai.vision_model 配置后覆盖硬编码 deepseek-flash；
   未配置时保持 deepseek-flash。
7. 收尾催办：计划有可执行步骤时模型收尾前收到一次 [系统] 提示（只一次）。
8. 任务完成判定：工作流有失败步骤时 ChatPanel 记 incomplete 不记 completed。
"""
import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client, workflow


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


class ResolveActionSignatureTests(unittest.TestCase):
    """P0：resolve_action 必须接受 image_url（main.on_ok 会传）。"""

    def test_resolve_action_accepts_image_url_kwarg(self):
        import inspect
        sig = inspect.signature(ai_client.ChatWorker.resolve_action)
        self.assertIn("image_url", sig.parameters)

    def test_chat_panel_resolve_action_passes_image_url_through(self):
        # chat_panel.resolve_action 签名必须含 image_url 并透传。
        import inspect
        from app import chat_panel
        src = inspect.getsource(chat_panel.ChatPanel.resolve_action)
        self.assertIn("image_url", src)
        # 透传断言：worker.resolve_action 调用必须带 image_url=。
        self.assertIn("image_url=image_url", src)


class ExecuteVerifiedCredentialTests(unittest.TestCase):
    """undo 凭据链：execute 返回的 backup 必须进 value["result"]["backup"]。"""

    def _load_main(self):
        import importlib.util
        if "pet_main_mod" not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                "pet_main_mod",
                os.path.join(
                    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "main.py",
                ),
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            sys.modules["pet_main_mod"] = mod
        return sys.modules["pet_main_mod"]

    def test_executor_returns_backup_as_fourth_item(self):
        main = self._load_main()
        from PySide6.QtCore import QCoreApplication
        self._app = QCoreApplication.instance() or QCoreApplication([])
        with patch("app.capabilities.revalidate") as rv:
            rv.return_value = ("覆盖文件", {"path": "C:/x/a.txt"})
            worker = main.ActionWorker(
                "overwrite_text_file",
                {"label": "覆盖文件", "value": {"path": "C:/x/a.txt", "content": "hi"}},
                policy=None,
                executor=lambda n, v: ("已覆盖", "completed", None, "C:/x/a.txt.bak-1"),
            )
            results = []
            worker.ok.connect(lambda *a: results.append(a))
            worker.run()
        label, text, status, batch, image_url, undo_backup = results[0]
        self.assertEqual(undo_backup, "C:/x/a.txt.bak-1")

    def test_file_ops_undo_reads_result_backup(self):
        # file_ops.undo 的凭据读取路径：value["result"]["backup"]。
        from app import file_ops
        import inspect
        src = inspect.getsource(file_ops.undo)
        self.assertIn('value.get("result")', src)
        self.assertIn('"backup"', src)

    def test_office_ops_undo_reads_result_backup(self):
        from app import office_ops
        import inspect
        src = inspect.getsource(office_ops.undo)
        self.assertIn('value.get("result")', src)
        self.assertIn('"backup"', src)


class FillVerifiedNotDroppedTests(unittest.TestCase):
    """fill_verified=False 必须进结果文本（此前被静默丢弃）。

    v0.13.0：归一化逻辑从 main.py 源码挪进 app.action_result 统一契约，
    判据从「源码含字符串」升级为「行为真实验证」——防劣化更强。
    """

    def test_fill_verified_false_warns_in_summary(self):
        from app.action_result import normalize_action_result
        result = normalize_action_result(
            "ui_fill",
            {"summary": "已填写控件", "fill_verified": False},
            verified=True,
        )
        self.assertIn("读回验证不一致", result.text)
        self.assertEqual(result.verification, "failed")
        self.assertEqual(result.to_legacy()[1], "unknown")


class LimitRaiseTests(unittest.TestCase):
    """上限提升判据。"""

    def test_workflow_max_steps_raised(self):
        self.assertEqual(workflow.MAX_STEPS, 32)
        self.assertEqual(workflow.DEFAULT_MAX_SIDE_EFFECTS, 16)

    def test_worker_default_rounds_is_24_cap_64(self):
        # v0.47.0（自检 A5）：轮数默认 24、上限 64；旧默认 12 会把长任务卡死。
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}}, [{"role": "user", "content": "x"}]
        )
        self.assertEqual(worker.max_steps, 24)
        self.assertEqual(worker.budget.max_actions, 60)

    def test_worker_config_rounds_cap_64(self):
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 99}},
            [{"role": "user", "content": "x"}],
        )
        self.assertEqual(worker.max_steps, 64, "配置 99 应被钳到上限 64")

    def test_worker_config_rounds_zero_falls_back_to_default(self):
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 0}},
            [{"role": "user", "content": "x"}],
        )
        self.assertEqual(
            worker.max_steps, 24,
            "配置 0/无效值应回落到默认 24",
        )

    def test_old_max_steps_key_no_longer_limits_rounds(self):
        # 旧键 max_steps 留在用户配置里（等于旧默认 6）不能继续把任务卡在第 6 轮。
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_steps": 6, "max_actions_per_step": 2}},
            [{"role": "user", "content": "x"}],
        )
        self.assertEqual(worker.max_steps, 24)
        self.assertEqual(worker.budget.max_actions, 60)


class VisionModelConfigTests(unittest.TestCase):
    """视觉模型可配置：ai.vision_model 覆盖硬编码。"""

    def test_default_vision_model_is_deepseek_flash(self):
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}}, [{"role": "user", "content": "x"}]
        )
        self.assertEqual(worker._vision_model_override(), "deepseek-flash")

    def test_configured_vision_model_overrides(self):
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False, "vision_model": "qwen-vl-max"}},
            [{"role": "user", "content": "x"}],
        )
        self.assertEqual(worker._vision_model_override(), "qwen-vl-max")

    def test_blank_vision_model_falls_back(self):
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False, "vision_model": "  "}},
            [{"role": "user", "content": "x"}],
        )
        self.assertEqual(worker._vision_model_override(), "deepseek-flash")


class PlanNudgeTests(unittest.TestCase):
    """收尾催办：计划有可执行步骤时注入一次 [系统] 提示。"""

    @patch("app.ai_client.call_api")
    def test_nudge_injected_once_when_plan_steps_pending(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call(
                    "propose_plan",
                    {"title": "两步计划", "steps": [
                        {"tool": "rebuild_index", "arguments": {}},
                        {"tool": "open_settings", "arguments": {"page": "display"}},
                    ]},
                )],
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("rebuild_index", {})],
            },
            # 模型宣告完成 → 收到催办
            {"role": "assistant", "content": "完成了"},
            # 第二次宣告 → 真正收尾
            {"role": "assistant", "content": "完成了"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 8, "max_actions_per_step": 2}},
            [{"role": "user", "content": "测试"}],
        )

        def on_plan(request_id, plan):
            worker.resolve_plan(request_id, True, "批准")

        def on_action(request_id, name, arguments):
            worker.resolve_action(request_id, True, "已执行")

        worker.plan_requested.connect(on_plan)
        worker.action_requested.connect(on_action)
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(ok, ["完成了"], errors)
        self.assertEqual(mock_api.call_count, 4)
        # 催办消息进入第 4 轮上下文
        last_messages = mock_api.call_args_list[3].args[1]
        nudges = [
            m for m in last_messages
            if m.get("role") == "user" and str(m.get("content", "")).startswith("[系统]")
        ]
        self.assertEqual(len(nudges), 1, "催办必须恰好一次")
        # v0.13.0：AgentRuntime 接线生效——精确步骤规格 + 事件日志
        self.assertIn("运行时指定的下一步", str(nudges[0]["content"]))
        self.assertIn("open_settings", str(nudges[0]["content"]))
        runtime = worker.agent_runtime
        self.assertIsNotNone(runtime, "计划批准后必须建立 AgentRuntime")
        kinds = [e["kind"] for e in runtime.journal.events()]
        self.assertIn("plan", kinds)
        self.assertIn("replan", kinds)
        self.assertIn("task_end", kinds)

    @patch("app.ai_client.call_api")
    def test_no_nudge_when_plan_fully_executed(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call(
                    "propose_plan",
                    {"title": "单步计划", "steps": [
                        {"tool": "rebuild_index", "arguments": {}},
                    ]},
                )],
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("rebuild_index", {})],
            },
            {"role": "assistant", "content": "全部完成"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 8, "max_actions_per_step": 2}},
            [{"role": "user", "content": "测试"}],
        )

        def on_plan(request_id, plan):
            worker.resolve_plan(request_id, True, "批准")

        def on_action(request_id, name, arguments):
            worker.resolve_action(request_id, True, "已执行")

        worker.plan_requested.connect(on_plan)
        worker.action_requested.connect(on_action)
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(ok, ["全部完成"], errors)
        self.assertEqual(mock_api.call_count, 3, "计划走完时不催办、不多发一轮")
        last_messages = mock_api.call_args_list[2].args[1]
        nudges = [
            m for m in last_messages
            if m.get("role") == "user" and str(m.get("content", "")).startswith("[系统]")
        ]
        self.assertEqual(len(nudges), 0)


class WorkflowFailureJudgementTests(unittest.TestCase):
    """任务完成判定：工作流有失败步骤时 worker 必须如实上报。"""

    def test_last_workflow_has_failure_defaults_false(self):
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}}, [{"role": "user", "content": "x"}]
        )
        self.assertFalse(worker.last_workflow_has_failure)

    def test_runtime_has_failure_detected(self):
        plan = workflow.build_workflow(
            [{"tool": "open_app", "arguments": {"app": "notepad"}}],
            lambda t, a, policy=None: (t, dict(a)),
        )
        rt = plan.runtime()
        rt.start()
        rt.record(1, False, "failed")
        self.assertTrue(rt.has_failure())

    def test_runtime_abort_detected(self):
        steps = [
            {"tool": "open_app", "arguments": {"app": "notepad"}, "on_fail": "abort"},
        ]
        plan = workflow.build_workflow(
            steps, lambda t, a, policy=None: (t, dict(a))
        )
        rt = plan.runtime()
        rt.start()
        rt.record(1, False, "failed")
        self.assertTrue(rt.is_aborted())
        self.assertEqual(rt.actionable_steps(), [], "abort 后不得再有可执行步骤")

    @patch("app.ai_client.call_api")
    def test_failure_flag_survives_nudge(self, mock_api):
        """P1-4：催办用过一次后，工作流失败标志仍须如实上报，不被 _plan_nudge_used 遮蔽。"""
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call(
                "propose_plan",
                {"title": "两步计划", "steps": [
                    {"tool": "rebuild_index", "arguments": {},
                     "on_fail": "continue"},
                    {"tool": "open_settings", "arguments": {"page": "display"}},
                ]},
            )]},
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("rebuild_index", {}, "c1")]},
            {"role": "assistant", "content": "完成了"},
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("open_settings", {"page": "display"}, "c2")]},
            {"role": "assistant", "content": "完成了"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False},
             "agent": {"max_model_rounds": 8, "max_actions_per_step": 2}},
            [{"role": "user", "content": "测试"}],
        )
        worker.plan_requested.connect(
            lambda rid, plan: worker.resolve_plan(rid, True, "批准"))

        def on_action(rid, name, arguments):
            if name == "open_settings":
                worker.resolve_action(rid, False, "执行失败", status="failed")
            else:
                worker.resolve_action(rid, True, "已执行", status="completed")

        worker.action_requested.connect(on_action)
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(ok, ["完成了"], errors)
        self.assertTrue(worker._plan_nudge_used, "本场景必须触发过催办")
        self.assertTrue(worker.last_workflow_has_failure,
                        "催办用过之后失败标志仍须为 True（P1-4 去遮蔽）")


if __name__ == "__main__":
    unittest.main()
