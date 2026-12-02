"""v0.98.0 短承接词锚定判据（改坏必红）。

事故复盘：用户回「查」承接上一轮「要我查 14 项自启吗」，小伴却串到
「小臭玩AI 是否登记进名册」——根因是 system prompt 自带真实 Agent 名做示例，
叠加单字「查」无话题锚定、意图分类器降级放手。本判据锁定三处修复：
1. system prompt 不再硬编码真实 Agent 名；agent_scan 触发收紧、短承接词铁律存在；
2. 短承接词纯函数识别与上一轮目标锚定；
3. 分类器调用把锚定注入 user prompt。
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import intent
from app.brain import prompts, transport

REAL_AGENT_NAME = "小臭玩AI"


class PromptHygieneTests(unittest.TestCase):
    """system prompt 不再自带真实 Agent 名这个'记忆锚'。"""

    def test_system_prompt_has_no_real_agent_name(self):
        self.assertNotIn(REAL_AGENT_NAME, prompts.SYSTEM_PROMPT)

    def test_tool_descriptions_have_no_real_agent_name(self):
        blob = "".join(
            json_text(tool) for tool in prompts.TOOLS
        )
        self.assertNotIn(REAL_AGENT_NAME, blob)
        self.assertNotIn("小臭文AI", blob)

    def test_short_ack_rule_present(self):
        self.assertIn("短承接词铁律", prompts.SYSTEM_PROMPT)
        self.assertIn("继承你上一轮", prompts.SYSTEM_PROMPT)
        self.assertIn("绝不从长期记忆", prompts.SYSTEM_PROMPT)

    def test_agent_scan_trigger_tightened(self):
        self.assertIn("v0.98.0 收紧触发", prompts.SYSTEM_PROMPT)
        self.assertIn("单字「查」不算", prompts.SYSTEM_PROMPT)


def json_text(obj):
    import json
    return json.dumps(obj, ensure_ascii=False)


class ShortAckPureTests(unittest.TestCase):
    def test_single_char_and_short_confirmations(self):
        for text in ("查", "好", "嗯", "对", "行", "是", "继续", "查一下", "看看", "好的"):
            with self.subTest(text=text):
                self.assertTrue(intent.is_short_ack(text))

    def test_normal_requests_are_not_short_acks(self):
        for text in ("查下那 14 项自启", "查一下内存", "打开记事本", "你好啊", "查看磁盘空间"):
            with self.subTest(text=text):
                self.assertFalse(intent.is_short_ack(text))

    def test_empty_is_not_short_ack(self):
        self.assertFalse(intent.is_short_ack(""))
        self.assertFalse(intent.is_short_ack("   "))

    def test_anchor_takes_last_question_not_first_sentence(self):
        history = [{
            "role": "assistant",
            "content": "刚开机 5 分钟内存 78% 偏高。要我帮你查下那 14 项自启里有啥可以关的吗？",
        }]
        anchor = intent.previous_turn_anchor(history)
        self.assertIn("14 项自启", anchor)
        self.assertNotIn("78% 偏高", anchor)

    def test_anchor_ignores_user_messages(self):
        history = [
            {"role": "user", "content": "要我查 14 项自启吗？"},
            {"role": "assistant", "content": "系统状态正常。"},
        ]
        self.assertEqual(intent.previous_turn_anchor(history), "系统状态正常。")

    def test_anchor_empty_without_history(self):
        self.assertEqual(intent.previous_turn_anchor([]), "")

    def test_short_ack_anchor_with_history_forbids_delegate(self):
        history = [{
            "role": "assistant",
            "content": "要我帮你查下那 14 项自启里有啥可以关的吗？",
        }]
        text = intent.short_ack_anchor("查", history)
        self.assertIn("14 项自启", text)
        self.assertIn("不得判为 delegate", text)
        self.assertIn("禁止从长期记忆", text)

    def test_short_ack_anchor_without_history_asks_back(self):
        text = intent.short_ack_anchor("查", [])
        self.assertIn("未找到明确上一轮目标", text)
        self.assertIn("needs_clarification=true", text)
        self.assertIn("反问", text)

    def test_non_short_ack_has_no_anchor(self):
        history = [{"role": "assistant", "content": "要我查 14 项自启吗？"}]
        self.assertEqual(intent.short_ack_anchor("查下那 14 项自启", history), "")


class ClassifierInjectionTests(unittest.TestCase):
    """分类器拿到的 user prompt 里带上一轮锚定。"""

    def _captured_prompt(self, user_text, history):
        captured = {}

        def fake_post(url, payload, api_key, timeout, config=None):
            captured["messages"] = payload["messages"]
            return {"choices": [{"message": {"content": '{"kind":"chat","confidence":0.9}'}}]}

        config = {"ai": {"api_key": "test", "provider": "deepseek"}}
        with mock.patch.object(transport, "_post_json", side_effect=fake_post):
            transport.classify_user_intent(config, user_text, history)
        return captured["messages"][-1]["content"]

    def test_short_ack_injects_previous_turn_anchor(self):
        history = [{
            "role": "assistant",
            "content": "要我帮你查下那 14 项自启里有啥可以关的吗？",
        }]
        prompt = self._captured_prompt("查", history)
        self.assertIn("短承接词规则", prompt)
        self.assertIn("14 项自启", prompt)
        self.assertIn("禁止从长期记忆", prompt)

    def test_normal_text_has_no_anchor_injection(self):
        history = [{"role": "assistant", "content": "要我查 14 项自启吗？"}]
        prompt = self._captured_prompt("查下那 14 项自启", history)
        self.assertNotIn("短承接词规则", prompt)


if __name__ == "__main__":
    unittest.main()
