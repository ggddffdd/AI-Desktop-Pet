"""v0.28.0 派活思路加强：名册只读视图 + 澄清/拆解/拟词/建议流程。

红线：list_agents 只提供建议依据，绝不自动选 Agent、派单或发送；停用/待配置
对象不能当可派对象；命令、路径、工作目录与 GUI locator 不进入模型上下文。
"""
import json
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import ai_client, capabilities, delegate_cli, delegate_gui
from app.agent_registry import AgentRegistry


def _cli(agent_id="zed", name="zed", enabled=True, **overrides):
    record = {
        "id": agent_id,
        "name": name,
        "command": "private-agent.exe",
        "args_template": "--private-flag {{task}}",
        "work_dir": r"C:\private-workdir",
        "category": "命令行 · 通用",
        "capabilities": "通用命令行任务",
        "forbidden": "不要改系统服务",
        "channel": "cli",
        "enabled": enabled,
    }
    record.update(overrides)
    return record


def _gui(agent_id="alpha", name="Alpha", pending=False, enabled=True, **overrides):
    record = {
        "id": agent_id,
        "name": name,
        "app_name": "Alpha Desktop",
        "window_title": "Alpha",
        "input_locator": {} if pending else {"auto_id": "private-input"},
        "response_locator": {"name": "private-response"},
        "category": "GUI · 对话",
        "capabilities": "桌面对话与内容生成",
        "forbidden": "不要自动发送",
        "channel": "gui",
        "pending": pending,
        "enabled": enabled,
    }
    record.update(overrides)
    return record


class DelegationViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "agents.json")
        self.registry = AgentRegistry(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_available_is_sorted_and_marked_available(self):
        self.registry.register(_cli())
        self.registry.register(_gui())
        view = self.registry.delegation_view()
        self.assertEqual([item["name"] for item in view["available"]], ["Alpha", "zed"])
        self.assertTrue(all(item["status"] == "available" for item in view["available"]))

    def test_disabled_and_pending_are_not_available(self):
        self.registry.register(_cli(agent_id="off", name="Off", enabled=False))
        self.registry.register(_gui(agent_id="wait", name="Wait", pending=True))
        view = self.registry.delegation_view()
        self.assertEqual(view["available"], [])
        self.assertEqual(
            {item["name"]: item["status"] for item in view["unavailable"]},
            {"Off": "disabled", "Wait": "pending"},
        )

    def test_channel_permission_filter_marks_other_channel_unavailable(self):
        self.registry.register(_cli())
        self.registry.register(_gui())
        view = self.registry.delegation_view({"cli"})
        self.assertEqual([item["name"] for item in view["available"]], ["zed"])
        self.assertEqual(
            {item["name"]: item["status"] for item in view["unavailable"]},
            {"Alpha": "channel_disabled"},
        )

    def test_view_exposes_only_safe_suggestion_fields(self):
        self.registry.register(_cli())
        self.registry.register(_gui())
        view = self.registry.delegation_view()
        expected = {
            "id", "name", "channel", "category", "capabilities", "forbidden", "status",
        }
        for item in view["available"] + view["unavailable"]:
            self.assertEqual(set(item), expected)
        serialized = json.dumps(view, ensure_ascii=False)
        for private in (
            "private-agent.exe", "--private-flag", "private-workdir",
            "private-input", "private-response",
        ):
            self.assertNotIn(private, serialized)

    def test_editable_text_cannot_smuggle_paths_commands_or_flags(self):
        self.registry.register(_cli(
            name=r"C:\private\agent.exe",
            category="run private-agent.exe",
            capabilities="使用 --private-flag 调用",
            forbidden=r"工作目录 C:\private-workdir",
        ))
        view = self.registry.delegation_view()
        serialized = json.dumps(view, ensure_ascii=False)
        for private in (
            r"C:\private\agent.exe", "private-agent.exe", "--private-flag",
            r"C:\private-workdir",
        ):
            self.assertNotIn(private, serialized)
        item = view["available"][0]
        for field in ("name", "category", "capabilities", "forbidden"):
            self.assertEqual(item[field], "[敏感内容已隐藏]")

    def test_empty_roster_has_explicit_no_selection_contract(self):
        view = self.registry.delegation_view()
        self.assertEqual(view["available"], [])
        self.assertEqual(view["unavailable"], [])
        self.assertTrue(view["suggestion_only"])
        self.assertIsNone(view["auto_selected"])
        self.assertIn("不会自动选 Agent、派单或发送", view["note"])

    def test_reading_view_does_not_mutate_roster_file(self):
        self.registry.register(_cli())
        with open(self.path, "rb") as handle:
            before = handle.read()
        self.registry.delegation_view()
        with open(self.path, "rb") as handle:
            after = handle.read()
        self.assertEqual(before, after)


class ReadonlyListAgentsTests(unittest.TestCase):
    def test_tool_is_readonly_not_action_or_side_effect(self):
        names = {item["function"]["name"] for item in ai_client._READONLY_TOOLS}
        self.assertIn("list_agents", names)
        self.assertIn("list_agents", ai_client.TOOL_LABELS)
        self.assertNotIn("list_agents", capabilities.action_names())
        self.assertNotIn("list_agents", ai_client.SIDE_EFFECT_TOOLS)

    def test_rejects_extra_arguments(self):
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("list_agents", {"agent": "zed"})

    def test_uses_cli_registry_when_ready(self):
        registry = mock.Mock()
        registry.delegation_view.return_value = {"available": []}
        client = mock.Mock(registry=registry)
        with mock.patch.object(delegate_cli, "client", return_value=client), \
             mock.patch.object(delegate_gui, "client", return_value=None):
            result = ai_client.run_readonly_tool("list_agents", {})
        self.assertEqual(result, {"available": []})
        registry.delegation_view.assert_called_once_with(frozenset({"cli"}))

    def test_falls_back_to_gui_registry(self):
        registry = mock.Mock()
        registry.delegation_view.return_value = {"available": [], "unavailable": []}
        client = mock.Mock(registry=registry)
        with mock.patch.object(delegate_cli, "client", return_value=None), \
             mock.patch.object(delegate_gui, "client", return_value=client):
            result = ai_client.run_readonly_tool("list_agents", {})
        self.assertIn("unavailable", result)
        registry.delegation_view.assert_called_once_with(frozenset({"gui"}))

    def test_both_injected_channels_are_reported_available(self):
        registry = mock.Mock()
        registry.delegation_view.return_value = {"available": [], "unavailable": []}
        client = mock.Mock(registry=registry)
        with mock.patch.object(delegate_cli, "client", return_value=client), \
             mock.patch.object(delegate_gui, "client", return_value=client):
            result = ai_client.run_readonly_tool("list_agents", {})
        self.assertIn("available", result)
        registry.delegation_view.assert_called_once_with(frozenset({"cli", "gui"}))

    def test_registry_not_ready_reports_honestly(self):
        with mock.patch.object(delegate_cli, "client", return_value=None), \
             mock.patch.object(delegate_gui, "client", return_value=None):
            with self.assertRaises(ValueError) as ctx:
                ai_client.run_readonly_tool("list_agents", {})
        self.assertIn("通信录未就绪", str(ctx.exception))

    @mock.patch("app.ai_client.run_readonly_tool")
    @mock.patch("app.ai_client.call_api")
    def test_worker_reads_roster_without_action_confirmation(self, mock_api, mock_tool):
        mock_tool.return_value = {
            "available": [{"name": "zed", "channel": "cli"}],
            "unavailable": [], "suggestion_only": True, "auto_selected": None,
        }
        mock_api.side_effect = [
            {
                "role": "assistant", "content": "",
                "tool_calls": [{
                    "id": "call-roster", "type": "function",
                    "function": {"name": "list_agents", "arguments": "{}"},
                }],
            },
            {"role": "assistant", "content": "建议 zed，尚未派单；请点名。"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 4}},
            [{"role": "user", "content": "这个活建议派给谁？"}],
        )
        actions = []
        worker.action_requested.connect(lambda *args: actions.append(args))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(ok, ["建议 zed，尚未派单；请点名。"])
        self.assertEqual(errors, [])
        self.assertEqual(actions, [])
        mock_tool.assert_called_once_with("list_agents", {})


class DelegationThinkingPromptTests(unittest.TestCase):
    def setUp(self):
        self.prompt = ai_client.SYSTEM_PROMPT

    def test_five_step_workflow_is_explicit(self):
        self.assertIn("派活思路工作流（v0.28.0）", self.prompt)
        for token in (
            "① 意图澄清", "② 任务拆解", "③ 拟可派提示词",
            "④ 建议派给谁", "⑤ 等点名",
        ):
            self.assertIn(token, self.prompt)

    def test_tool_surface_summary_includes_roster_reader(self):
        summary = self.prompt.split("用户有些活", 1)[0]
        self.assertIn("agent_register/agent_scan/list_agents", summary)

    def test_clarification_is_bounded_and_uses_assumptions(self):
        self.assertIn("只问会改变执行结果的关键缺口", self.prompt)
        self.assertIn("一次最多问 3 个问题", self.prompt)
        self.assertIn("写明假设继续，不要连续盘问", self.prompt)

    def test_decomposition_tracks_dependencies_and_conflicts(self):
        self.assertIn("标出先后依赖", self.prompt)
        self.assertIn("有依赖的串行", self.prompt)
        self.assertIn("避免多个 Agent 同时改同一文件", self.prompt)

    def test_dispatch_prompt_has_deliverable_acceptance_and_secret_ban(self):
        for token in (
            "目标、上下文/输入、执行步骤", "边界与禁止事项",
            "交付物及格式/路径", "验收方式", "失败时如实报告",
            "绝不把密码、API Key 或令牌写进提示词",
        ):
            self.assertIn(token, self.prompt)

    def test_recommendation_uses_roster_and_never_auto_dispatches(self):
        for token in (
            "建议前先调用只读 list_agents", "停用、pending 或通道未开启的 Agent",
            "建议，尚未派单", "只有用户点名后才调用 delegate_cli/delegate_gui",
            "绝不自己换人",
            "list_agents 只提供名册数据，不是自动路由",
            "绝不自动发送",
        ):
            self.assertIn(token, self.prompt)
        self.assertIn("task 填按派活思路工作流拟好的提示词", self.prompt)


if __name__ == "__main__":
    unittest.main()
