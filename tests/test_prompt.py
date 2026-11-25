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
        merged = cfg._deep_merge(base, {"agent": {"max_steps": 4}})
        self.assertEqual(merged["ai"]["model"], "deepseek-chat")
        self.assertEqual(merged["agent"]["max_steps"], 4)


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

    def test_browser_opening_is_dispatched_not_self_done(self):
        # v0.27.0 纯大脑：打开网站/操作网页这类手脚活已收回，派给 Agent；
        # 大脑只保留 browser_read 只读感知，不再亲自 open_website。
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("纯大脑定位（v0.27.0）", p)
        self.assertIn("打开网站、导航、点击、填表这类手脚活已收回，派给 Agent", p)
        self.assertIn("browser_read", p)
        self.assertNotIn("必须调用 open_website 发起真实请求", p)


class DelegationFirstTests(unittest.TestCase):
    """G1（v0.23.2）优先派单通用化 + v0.27.0 纯大脑收口：未点名的一般任务也
    优先派单，绝不自己挑 Agent（先问派给谁）；亲自干活的手脚工具已收回，
    无可用 Agent 时帮用户想清楚再派，只读感知与系统维护仍直接做。"""

    def test_general_delegation_first_clause(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("优先派单铁律", p)
        self.assertIn("凡是有已启用 CLI Agent 能胜任的任务", p)
        self.assertIn("优先用 delegate_cli 派单完成", p)
        self.assertIn("重复造车轮", p)

    def test_never_auto_pick_ask_who(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("用户没点名时绝不自己挑 Agent", p)
        self.assertIn("要不要派、派给谁", p)
        self.assertIn("等用户点名再派", p)

    def test_pure_brain_fallback_thinks_and_dispatches(self):
        # v0.27.0 纯大脑收口：亲自干活的手脚工具已收回；无可用 Agent 或用户
        # 说「你直接做」时，维护类仍直接做，其余干活任务帮用户想清楚再派，
        # 绝不亲自兜底干活。安全闸门一条都不放宽。
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("亲自干活的手脚工具已收回", p)
        self.assertIn("系统维护类仍由你直接做", p)
        self.assertIn("帮用户把需求想清楚", p)
        self.assertIn("安全闸门一条都不放宽", p)
        self.assertNotIn("才用自己的工具兜底完成", p)

    def test_readonly_sensing_stays_direct(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("大脑的感知", p)
        self.assertIn("仍由你直接做，不必派单", p)

    def test_named_delegation_and_stop_intact(self):
        # 既有 named 派单/叫停/回执如实铁律不被 G1 削弱。
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("派单铁律（v0.21.1）", p)
        self.assertIn("只用 delegate_cli 把任务派给用户点名的那个 Agent", p)
        self.assertIn("立刻用 delegate_stop 叫停", p)
        self.assertIn("timed_out=true、cancelled=true 或 exit_code 非 0 就是失败", p)


if __name__ == "__main__":
    unittest.main()
