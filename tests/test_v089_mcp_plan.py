"""v0.89.0：MCP 外部工具能进计划，且整条链路与内置动作同等待遇。

背景：v0.88.2 真机 4 轮对话（任务 361-364）全程走 MCP 外部工具，
planned_steps 恒为 0 → 根本不创建 AgentRuntime → 没有事件日志 → 崩溃无法续跑。
提示词改了（外部工具进计划铁律），本文件验证**技术侧真的接得住**：

1. MCP 工具注册后在 action_names() 里 → 能过 _prepare_plan 的 _validate
2. workflow.build_workflow 能构造含 MCP 工具的计划（不被拒绝、不降级）
3. MCP 工具 risk=high → 计划批准只覆盖低风险，外部工具仍逐项确认（安全闸门不放宽）
4. 这类计划能创建 AgentRuntime → 有事件日志 → 崩溃后可续跑
5. 高风险的 MCP 工具不会因 all_once 授权绕过确认
"""
import os
import shutil
import tempfile
import unittest

from app import agent_runtime, capabilities, mcp_bridge, mcp_client, workflow
from app.brain import prompts

_ISOLATED_DIR = tempfile.mkdtemp(prefix="pet_v089_import_")
os.environ["PET_JOURNAL_DIR"] = _ISOLATED_DIR


class _FakeTool:
    def __init__(self, name, description="ping"):
        self.name = name
        self.description = description
        self.inputSchema = {"type": "object", "properties": {"a": {"type": "string"}}}


def _cfg():
    return {
        "mcp": {
            "enabled": True,
            "servers": {
                "srv": {"transport": "stdio", "command": "npx",
                        "args": ["-y", "fake"], "cwd": ".", "timeout": 5}
            },
        }
    }


def _factory():
    def factory(name, spec, op, payload):
        if op == "discover":
            return [mcp_client.sanitize_tool_schema("srv", _FakeTool("ping"))]
        return {"ok": True, "tool": payload["tool"], "text": "pong", "isError": False}
    return factory


class MCPPlanTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pet_v089_")
        self._saved = os.environ.get("PET_JOURNAL_DIR")
        os.environ["PET_JOURNAL_DIR"] = self.dir
        mcp_bridge.enable_mcp(_cfg(), transport_factory=_factory())

    def tearDown(self):
        mcp_bridge.unregister_mcp_tools()
        if self._saved is None:
            os.environ.pop("PET_JOURNAL_DIR", None)
        else:
            os.environ["PET_JOURNAL_DIR"] = self._saved
        shutil.rmtree(self.dir, True)

    def test_mcp_tool_passes_action_name_gate(self):
        """_prepare_plan._validate 第一关是 `tool not in capabilities.action_names()`。
        MCP 工具必须在这个集合里，否则模型写进计划也会被「不是允许的电脑操作」挡回。
        """
        self.assertIn("mcp__srv__ping", capabilities.action_names())

    def test_build_workflow_accepts_mcp_steps(self):
        """计划构造必须接受 mcp__ 工具，且保持 high risk 标记。"""
        plan = workflow.build_workflow(
            [
                {"tool": "mcp__srv__ping", "arguments": {"a": "1"}, "label": "列目录"},
                {"tool": "create_text_file", "arguments": {"filename": "x.txt", "content": "hi"},
                 "label": "写文件"},
            ],
            lambda tool, args, policy=None: capabilities.validate(tool, args, policy=policy),
            policy=capabilities.policy_from_config(_cfg()),
        )
        self.assertEqual(len(plan.steps), 2)
        self.assertEqual(plan.steps[0]["tool"], "mcp__srv__ping")
        self.assertTrue(capabilities.is_high_risk(plan.steps[0]["tool"]))

    def test_plan_can_create_agent_runtime_and_journal(self):
        """同样的计划能创建 AgentRuntime —— 事件日志从这一刻开始落盘。"""
        plan = workflow.build_workflow(
            [{"tool": "mcp__srv__ping", "arguments": {"a": "1"}, "label": "列目录"}],
            lambda tool, args, policy=None: capabilities.validate(tool, args, policy=policy),
            policy=capabilities.policy_from_config(_cfg()),
        )
        path = agent_runtime.journal_path_for("88", "run1")
        rt = agent_runtime.AgentRuntime(
            "run1", plan, journal=agent_runtime.EventJournal("run1", path=path),
            task_label="88",
        )
        rt.bind_task("88")
        rt.claim(1)
        self.assertTrue(os.path.exists(path), "含 MCP 步骤的计划应当产生事件日志")
        kinds = [e["kind"] for e in rt.journal.events()]
        self.assertIn("claim", kinds)
        self.assertIn("run_attach", kinds)
        self.assertTrue(any(e.get("payload", {}).get("task_label") == "88" for e in rt.journal.events()))

    def test_mcp_tool_stays_high_risk_under_all_once(self):
        """安全闸门：MCP 工具 risk=high，即使设置允许 all_once，也必须逐项确认。
        防止「把 MCP 塞进计划」被当成「一次批准绕过确认」。
        """
        cfg = _cfg()
        cfg.setdefault("permissions", {})["allow_all_once"] = True
        mcp_bridge.unregister_mcp_tools()
        mcp_bridge.enable_mcp(cfg, transport_factory=_factory())
        self.assertTrue(capabilities.is_high_risk("mcp__srv__ping"))
        # 高风险清单必须包含它（main.py 逐项确认认的就是这份清单）
        self.assertIn("mcp__srv__ping", capabilities.high_risk_names())

    def test_prompt_mentions_external_tool_in_plan(self):
        """提示词与技术侧必须同向：说了能进计划，技术也真能进。"""
        self.assertIn("外部工具进计划铁律", prompts.SYSTEM_PROMPT)
        self.assertIn("mcp__ 外部工具", prompts.SYSTEM_PROMPT)

    def test_v109_timeout_change_did_not_relax_mcp_safety(self):
        """大哥拍板「全部高风险逐项确认不变」——v1.0.9 只改文案和状态传递。"""
        mcp_bridge.unregister_mcp_tools()
        mcp_bridge.enable_mcp(_cfg(), transport_factory=_factory())
        self.assertTrue(capabilities.is_high_risk("mcp__srv__ping"))
        try:
            cap = capabilities.registry().get("mcp__srv__ping")
            self.assertEqual(cap.risk, "high")
            self.assertFalse(cap.undoable)  # 外部无统一撤销语义，绝不谎报
            verified, note = cap.verify("mcp__srv__ping", {})
            self.assertIsNone(verified)    # 没有本地验证器，不谎报 verified
            self.assertIn("无本地验证手段", note)
        finally:
            mcp_bridge.unregister_mcp_tools()


if __name__ == "__main__":
    unittest.main()
