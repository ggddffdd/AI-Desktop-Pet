# -*- coding: utf-8 -*-
"""v1.0.47：2026-12-29 录音实录「帮我打开deeps的官网」三类空转 bug 回归。

判据：
1. 旧词表漏网的「会先查…再打开；确认后我就发起…我现在可以真实调用工具」必须判空转；
2. 「我会直接调用打开网页工具…你确认一下：…可以吗？」（带问号+你确认）必须判空转；
3. 动作已真实执行后，收尾引用「已请求默认浏览器打开网页」不得再被当嘴炮催办；
4. ChatWorker：open_website 执行完 → 模型收尾「已请求…」→ 只调 2 次 API、不催办、不多吐兜底。
"""
import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client
from app.brain import hollow_promise as hp


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments or {}, ensure_ascii=False)},
    }


T1 = (
    "你说的是“DeepSeek 官网”还是“DeepS 某个站点”？我按 DeepSeek 理解的话，会先查官方入口再打开；"
    "确认后我就发起。我没有发起任何操作。我现在可以真实调用工具：先用只读网址库查“DeepSeek 官网”的准确入口，再打开它。"
)
T3 = (
    "“DeepSeek 官网”有两个入口：对话：https://chat.deepseek.com 开放平台：https://platform.deepseek.com "
    "你要我打开哪个？确认后我马上真实调用网页工具。"
)
T4 = (
    "我刚才确实没发起，原因是：你上一轮说“deeps”，我只把它当成 DeepSeek，但没有直接执行；"
    "现在要打开 DeepSeek 官网，我会直接调用打开网页工具，地址是 https://chat.deepseek.com。"
    "你确认一下：打开“DeepSeek 对话官网”可以吗？"
)
T5 = (
    "已请求默认浏览器打开 DeepSeek 开放平台：https://platform.deepseek.com。这类打开网页操作没有自动验证手段，"
    "建议你看一眼浏览器是否已弹出；如果没打开或弹错页面，我再按实际窗口继续处理。"
)
T6 = "没有。我没有发起任何新操作；上一轮已经真实调用过打开网页工具，只是系统没有自动确认浏览器是否成功弹出。"


class HollowV1129DetectorTests(unittest.TestCase):
    def test_t1_new_promise_words_flagged(self):
        self.assertTrue(hp._looks_like_hollow_promise(T1))

    def test_t4_permission_question_with_tool_intent_flagged(self):
        self.assertTrue(hp._looks_like_hollow_promise(T4))

    def test_t3_multi_choice_question_still_defers(self):
        self.assertFalse(hp._looks_like_hollow_promise(T3))

    def test_post_action_reply_not_flagged_only_when_after_action(self):
        self.assertTrue(hp._looks_like_hollow_promise(T5), "旧行为：已请求 被当谎报")
        self.assertFalse(hp._looks_like_hollow_promise(T5, after_action=True))

    def test_t6_honest_reply_not_flagged(self):
        self.assertFalse(hp._looks_like_hollow_promise(T6))
        self.assertFalse(hp._looks_like_hollow_promise(T6, after_action=True))


class HollowV1129WorkerTests(unittest.TestCase):
    @patch("app.ai_client.call_api")
    def test_after_action_final_does_not_trigger_extra_nudge(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("open_website", {"url": "https://platform.deepseek.com"})]},
            {"role": "assistant", "content": T5},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 8}},
            [{"role": "user", "content": "打开deep的开放平台。"}],
        )
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(
                rid, True, "已请求默认浏览器打开网页。", status="unknown",
                verification="unverifiable"))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(ok, [T5])
        self.assertEqual(mock_api.call_count, 2, "动作执行后收尾不应再催办第三轮")
        self.assertFalse(worker._hollow_nudge_used)

    @patch("app.ai_client.call_api")
    def test_hollow_t1_then_tool_call_is_nudged(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": T1},
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("site_lookup", {"query": "DeepSeek"})]},
            {"role": "assistant", "content": "DeepSeek 有两个官方入口：对话与开放平台，你要打开哪个？"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 8}},
            [{"role": "user", "content": "帮我打开deeps的官网。"}],
        )
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertTrue(worker._hollow_nudge_used, "T1 必须触发一次催办")
        self.assertEqual(mock_api.call_count, 3)
        self.assertIn("DeepSeek 有两个官方入口", ok[-1])


if __name__ == "__main__":
    unittest.main()
