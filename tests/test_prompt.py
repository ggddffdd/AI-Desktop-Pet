import unittest

from app import ai_client
from app import config as cfg


class PromptTests(unittest.TestCase):
    def test_system_prompt_stays_static_when_env_changes(self):
        history = [
            {"role": "user", "content": "第一轮"},
            {"role": "assistant", "content": "第一轮回答"},
        ]
        messages = ai_client.build_messages(
            {}, "第二轮", history=history, env_text="CPU 占用：10%"
        )
        self.assertEqual(messages[0]["content"], ai_client.SYSTEM_PROMPT)
        self.assertNotIn("CPU 占用", messages[0]["content"])
        self.assertEqual(messages[1]["role"], "user")
        self.assertEqual(messages[2]["role"], "assistant")
        self.assertIn("CPU 占用：10%", messages[-1]["content"])
        self.assertIn("第二轮", messages[-1]["content"])

    def test_trim_history_keeps_newest_within_budget(self):
        history = [
            {"role": "user", "content": "a" * 10},
            {"role": "assistant", "content": "b" * 10},
            {"role": "user", "content": "c" * 10},
        ]
        trimmed = ai_client.trim_history(history, max_chars=25)
        self.assertEqual([m["content"][0] for m in trimmed], ["b", "c"])

    def test_trim_history_keeps_single_oversized_message(self):
        history = [{"role": "user", "content": "x" * 100}]
        self.assertEqual(len(ai_client.trim_history(history, max_chars=10)), 1)

    def test_trim_history_ignores_system_and_tool_roles(self):
        history = [
            {"role": "system", "content": "ignored"},
            {"role": "tool", "content": "ignored"},
            {"role": "user", "content": "kept"},
        ]
        trimmed = ai_client.trim_history(history)
        self.assertEqual(trimmed, [{"role": "user", "content": "kept"}])

    def test_build_messages_accepts_in_memory_image(self):
        image = "data:image/jpeg;base64,ZmFrZQ=="
        messages = ai_client.build_messages(
            {}, "请分析截图", image_url=image
        )
        content = messages[-1]["content"]
        self.assertEqual(messages[-1]["role"], "user")
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertEqual(content[1]["image_url"]["url"], image)

    def test_build_messages_rejects_non_image_attachment(self):
        with self.assertRaises(ValueError):
            ai_client.build_messages({}, "text", image_url="file://x")

    def test_defaults_merge_into_old_config(self):
        base = {"ai": {"model": "deepseek-chat"}}
        merged = cfg._deep_merge(base, {"agent": {"max_model_rounds": 4}})
        self.assertEqual(merged["ai"]["model"], "deepseek-chat")
        self.assertEqual(merged["agent"]["max_model_rounds"], 4)


class AntiHollowPromiseTests(unittest.TestCase):
    """v0.22.1 防嘴炮铁律：DeepSeek 网页版那轮模型没调工具却嘴上说
    「已发起请求，请在确认框确认」，用户干等一个永远不弹的窗口。"""

    def test_prompt_contains_hollow_promise_ban(self):
        self.assertIn("嘴炮铁律", ai_client.SYSTEM_PROMPT)
        self.assertIn("绝不在没有调用对应工具的情况下", ai_client.SYSTEM_PROMPT)
        self.assertIn("不存在任何待确认的请求", ai_client.SYSTEM_PROMPT)

    def test_prompt_contains_tool_call_recovery_rule(self):
        # 用户报告"没弹窗"时：怀疑上一轮没调工具，立即补调，不重复口头承诺。
        self.assertIn("优先怀疑你上一轮根本没调工具", ai_client.SYSTEM_PROMPT)
        self.assertIn("立即补调", ai_client.SYSTEM_PROMPT)

    def test_browser_opening_is_self_done(self):
        # v0.33.0 系统级 AI：打开网站用 open_website，网页操作用 browser_* 全家桶；
        # browser_read 只读感知仍在，不再把网页手脚活强制转派。
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("系统级 AI 定位（v0.33.0）", p)
        self.assertIn("就用 open_website", p)
        self.assertIn("browser_read/browser_click/browser_fill", p)
        self.assertNotIn("打开网站、导航、点击、填表这类手脚活已收回，派给 Agent", p)


class DelegationOptionalTests(unittest.TestCase):
    """v0.33.0：亲手干活优先，派单降级为可选（点名或需专门 Agent 时才用）。"""

    def test_hands_on_first_clause(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("亲手干活优先铁律（v0.33.0 系统级 AI）", p)
        self.assertIn("普通电脑操作优先自己用工具直接做", p)
        self.assertIn("动不动就转派", p)

    def test_delegation_is_optional(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("派单是可选手段", p)
        self.assertIn("用户明确点名", p)
        self.assertIn("需要专门 Agent 的能力", p)

    def test_never_auto_pick_agent(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("用户没点名时不要自作主张挑 Agent 派单", p)
        self.assertIn("不要停在", p)

    def test_self_do_fallback_with_safety(self):
        # 系统级 AI：能做的直接做，不做「只给建议让用户干等」；安全闸门不放宽。
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("能做的直接做", p)
        self.assertIn("安全闸门一条都不放宽", p)
        self.assertIn("高危动作", p)
        self.assertNotIn("亲自干活的手脚工具已收回", p)

    def test_readonly_sensing_stays_direct(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("只读诊断", p)
        self.assertIn("由你直接做", p)

    def test_external_tools_join_plan_instead_of_scattered_calls(self):
        """v0.89.0：外部工具曾抢占「可直接调用」那条路，导致多步 MCP 任务
        一轮一个散着弹确认框，而且完全绕过 propose_plan → 没有 AgentRuntime、
        没有事件日志、崩溃后无法续跑（真机任务 361-364 实测 4 轮都没生成
        journal）。判据：提示词必须明确「外部工具能进计划」+「两个以上先做计划」
        +「计划批准不免除逐项确认」三条，缺一条都可能被人改回老路。
        """
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("外部工具进计划铁律", p)
        self.assertIn("mcp__ 工具也是电脑操作", p)
        self.assertIn("是否进计划只看有无副作用", p)
        self.assertIn("必须先 propose_plan", p)
        self.assertIn("计划批准不免除高风险逐项确认", p)
        self.assertIn("外部工具不是计划盲区", p)

    def test_single_readonly_external_tool_stays_direct(self):
        """不能矫枉过正：纯只读调用（含只读 mcp__ 工具）仍可直接调用。
        否则「列一下 docs」这种一步活也要先弹一次计划批准，体验变差。
        """
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("纯只读调用", p)
        self.assertIn("按既有规则直接调用，不需要放进计划", p)
        self.assertIn("只读工具不需要放进计划", p)

    def test_named_delegation_and_stop_intact(self):
        # 既有 named 派单/叫停/回执如实铁律不被 G1 削弱。
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("派单铁律（v0.21.1）", p)
        self.assertIn("只用 delegate_cli 把任务派给用户点名的那个 Agent", p)
        self.assertIn("立刻用 delegate_stop 叫停", p)
        self.assertIn("timed_out=true、cancelled=true 或 exit_code 非 0 就是失败", p)


if __name__ == "__main__":
    unittest.main()
