"""P3 鲁棒性/一致性/文档回归判据（v0.23.4，改坏必红）。

P3-12 normalize 执行态如实：execution_status 入参生效；执行前失败（failed）→
      recover() 走 pending（可重新执行），已执行验证失败仍 reobserve（禁止重放）。
P3-13 流式 tool_calls 鲁棒性：缺 index 续片归入末槽；截断流丢弃半成品 call；
      标准流行为不变。
P3-14 派单默认值一致：config/dataclass/policy_from_config 三处默认开（v0.21.1）。
P3-15 名册通道字段 + forbidden 变活：channel/capabilities 字段；plan 把禁区注入
      确认文案。
P3-17 杂项清理：screen_ocr 去 f 前缀后归一化行为不变。
"""
import json
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client, workflow, capabilities, config as cfg
from app import agent_registry, delegate_cli
from app.action_result import normalize_action_result
from app.agent_runtime import AgentRuntime


def sse(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


def make_plan():
    steps = [
        {"tool": "open_app", "arguments": {"app": "notepad"}, "value": {"app": "notepad"},
         "label": "打开记事本", "source_index": 1, "depends_on": (), "on_fail": "continue",
         "value_key": "app:notepad", "risk": "normal", "reason": "", "undoable": False},
    ]
    return workflow.WorkflowPlan(steps, "low_only", len(steps))


class P312ExecutionStatusTests(unittest.TestCase):
    def test_normalize_default_executed(self):
        ar = normalize_action_result("open_app", "已打开", verified=True)
        self.assertEqual(ar.execution_status, "executed")

    def test_normalize_honors_failed_param(self):
        ar = normalize_action_result("open_app", "被拒绝", verified=False,
                                     execution_status="failed")
        self.assertEqual(ar.execution_status, "failed")
        self.assertFalse(ar.ok)
        self.assertEqual(ar.to_legacy()[1], "failed")

    def test_normalize_invalid_execution_status_raises(self):
        with self.assertRaises(ValueError):
            normalize_action_result("open_app", "x", execution_status="bogus")

    def test_recover_not_executed_goes_pending(self):
        rt = AgentRuntime("t", make_plan())
        rt.claim(1)
        rt.complete(1, normalize_action_result("open_app", "用户拒绝", verified=False,
                                               execution_status="failed"))
        advice = rt.recover()["steps"][0]
        self.assertEqual(advice["action"], "pending",
                         "执行前失败（未产生副作用）应可重新执行，而非 reobserve")

    def test_recover_executed_verification_failed_stays_reobserve(self):
        rt = AgentRuntime("t", make_plan())
        rt.claim(1)
        # 已执行但验证失败：副作用可能已发生，禁止重放 → reobserve（不变）。
        rt.complete(1, normalize_action_result("open_app", "读回不一致", verified=False))
        advice = rt.recover()["steps"][0]
        self.assertEqual(advice["action"], "reobserve")

    def test_recover_verified_still_skip(self):
        rt = AgentRuntime("t", make_plan())
        rt.claim(1)
        rt.complete(1, normalize_action_result("open_app", "已打开", verified=True))
        self.assertEqual(rt.recover()["steps"][0]["action"], "skip")


class P313StreamRobustnessTests(unittest.TestCase):
    def test_missing_index_fragments_join_last_slot(self):
        # 非标准网关：首片带 index=0，续片缺 index → 应归入 0 号槽而非新开槽。
        lines = [
            sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "c1", "function": {"name": "open_app", "arguments": '{"app":'},
            }]}}]}),
            sse({"choices": [{"delta": {"tool_calls": [{
                "function": {"arguments": '"notepad"}'},
            }]}}]}),
            sse({"choices": [{"finish_reason": "tool_calls"}]}),
            b"data: [DONE]\n",
        ]
        _, calls = ai_client._consume_sse(lines)
        self.assertEqual(len(calls), 1, "缺 index 续片不得新开槽位")
        self.assertEqual(calls[0]["id"], "c1")
        self.assertEqual(calls[0]["function"]["arguments"], '{"app":"notepad"}')

    def test_truncated_stream_drops_half_baked_call(self):
        # finish_reason=length 截断：arguments 拼到一半不是合法 JSON → 丢弃。
        lines = [
            sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "c1", "function": {"name": "open_app", "arguments": '{"app":'},
            }]}}]}),
            sse({"choices": [{"finish_reason": "length"}]}),
            b"data: [DONE]\n",
        ]
        _, calls = ai_client._consume_sse(lines)
        self.assertEqual(calls, [], "截断的半成品 call 必须丢弃")

    def test_truncated_stream_keeps_complete_call(self):
        lines = [
            sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "c1", "function": {"name": "open_app", "arguments": '{"app":"notepad"}'},
            }]}}]}),
            sse({"choices": [{"finish_reason": "length"}]}),
            b"data: [DONE]\n",
        ]
        _, calls = ai_client._consume_sse(lines)
        self.assertEqual(len(calls), 1, "完整的 call 即便截断也保留")

    def test_no_done_no_finish_reason_drops_incomplete(self):
        lines = [
            sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "c1", "function": {"name": "open_app", "arguments": '{"app":'},
            }]}}]}),
        ]
        _, calls = ai_client._consume_sse(lines)
        self.assertEqual(calls, [], "无 [DONE] 无 finish_reason 视为截断")

    def test_standard_stream_unchanged(self):
        lines = [
            sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "c1", "function": {"name": "open_app", "arguments": '{"app":'},
            }]}}]}),
            sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0, "function": {"arguments": '"notepad"}'},
            }]}}]}),
            sse({"choices": [{"finish_reason": "tool_calls"}]}),
            b"data: [DONE]\n",
        ]
        _, calls = ai_client._consume_sse(lines)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["function"]["arguments"], '{"app":"notepad"}')

    def test_is_complete_tool_call_helper(self):
        self.assertTrue(ai_client._is_complete_tool_call(
            {"function": {"name": "x", "arguments": "{}"}}))
        self.assertTrue(ai_client._is_complete_tool_call(
            {"function": {"name": "x", "arguments": ""}}))
        self.assertFalse(ai_client._is_complete_tool_call(
            {"function": {"name": "", "arguments": "{}"}}))
        self.assertFalse(ai_client._is_complete_tool_call(
            {"function": {"name": "x", "arguments": '{"a":'}}))


class P314DelegateDefaultTests(unittest.TestCase):
    def test_config_default_delegate_on(self):
        self.assertTrue(cfg.DEFAULTS["permissions"]["allow_delegate_cli"])

    def test_dataclass_default_delegate_on(self):
        import dataclasses
        fields = {f.name: f for f in dataclasses.fields(capabilities.PermissionPolicy)}
        self.assertIs(fields["allow_delegate_cli"].default, True)

    def test_policy_from_config_default_delegate_on(self):
        self.assertTrue(capabilities.policy_from_config({}).allow_delegate_cli)

    def test_config_comment_no_longer_says_default_off(self):
        import inspect
        src = inspect.getsource(cfg)
        # 注释与值一致：默认开（v0.21.1），不再写「默认关闭，需显式开启」。
        self.assertIn("默认开（点名就派）", src)


class P315RegistryChannelForbiddenTests(unittest.TestCase):
    def _record(self, **extra):
        base = {"id": "dsh", "name": "dsh", "command": "dsh.cmd",
                "args_template": "--profile headless " + agent_registry.TASK_PLACEHOLDER}
        base.update(extra)
        return agent_registry.validate_agent(base)

    def test_channel_defaults_cli(self):
        self.assertEqual(self._record()["channel"], "cli")

    def test_channel_and_capabilities_preserved(self):
        rec = self._record(channel="cli", capabilities="通用命令行任务")
        self.assertEqual(rec["channel"], "cli")
        self.assertEqual(rec["capabilities"], "通用命令行任务")

    def test_default_registry_has_channel(self):
        for rec in agent_registry.default_registry():
            self.assertIn("channel", rec)
            self.assertEqual(rec["channel"], "cli")

    def test_plan_surfaces_forbidden_in_label(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            reg = agent_registry.AgentRegistry(os.path.join(d, "agents.json"))
            reg.register(self._record(forbidden="不要删除系统文件"))
            client = delegate_cli.DelegateClient(reg, runner=lambda *a: (0, "", "", 0, 1))
            label, value = client.plan("dsh", "整理文件")
            self.assertIn("不要删除系统文件", label, "禁区必须注入确认文案（变活字段）")
            self.assertEqual(value["forbidden"], "不要删除系统文件")

    def test_plan_without_forbidden_label_clean(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            reg = agent_registry.AgentRegistry(os.path.join(d, "agents.json"))
            reg.register(self._record())
            client = delegate_cli.DelegateClient(reg, runner=lambda *a: (0, "", "", 0, 1))
            label, value = client.plan("dsh", "整理文件")
            self.assertNotIn("禁区", label)
            self.assertEqual(value["forbidden"], "")


class P317OcrNormalizeTests(unittest.TestCase):
    def test_ocr_space_normalize_still_works(self):
        from app import screen_ocr
        # 去 f 前缀后行为不变：line 57 去除「（【《“‘」之后的空格。
        out = screen_ocr.normalize_ocr_text("（ 测试）")
        self.assertNotIn("（ ", out)
        self.assertIn("（测试）", out)


if __name__ == "__main__":
    unittest.main()