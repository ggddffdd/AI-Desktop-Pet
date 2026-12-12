# -*- coding: utf-8 -*-
"""v1.0.30：摘要顺带沉淀候选记忆（transport 提示 + ChatPanel 落库）。

判据：
1. 摘要请求里真的带上了「候选记忆」要求；
2. 摘要很长时，候选块不会被 max_chars 截掉；
3. ChatPanel 只把正文存进摘要，候选以 candidate 身份写进 facts；
4. 候选写入失败不影响摘要保存。
"""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.brain import memory_candidates as mc
from app.brain import transport


class SummaryPromptTests(unittest.TestCase):
    def _call(self, content, max_chars=200):
        captured = {}

        def fake_parts(config, messages, stream=False, include_tools=False):
            captured["messages"] = messages
            return "http://x", {"messages": messages}, "key", 10

        with patch.object(transport, "_request_parts", side_effect=fake_parts), \
             patch.object(transport, "_post_json",
                          return_value={"choices": [{"message": {"content": content}}]}):
            text = transport.summarize_history(
                {"ai": {"model": "m"}}, "", [{"role": "user", "content": "你好"}],
                max_chars=max_chars)
        return text, captured

    def test_prompt_asks_for_candidates(self):
        _text, captured = self._call("摘要。")
        prompt = captured["messages"][-1]["content"]
        self.assertIn(mc.PROMPT_SUFFIX, prompt)

    def test_candidate_block_survives_a_long_summary(self):
        long_summary = "很长的摘要内容。" * 40   # 280 字，超过 max_chars=200
        content = long_summary + "\n\n【候选记忆】\n- 用户偏好中文回答\n- 项目在 D 盘"
        text, _captured = self._call(content, max_chars=200)
        self.assertIn("【候选记忆】", text)
        self.assertIn("用户偏好中文回答", text)
        self.assertLessEqual(len(text.split("【候选记忆】")[0]), 200 + 2)

    def test_plain_summary_is_still_truncated(self):
        # max_chars 的下限是 200（摘要提示本身要求至少 200 字）。
        text, _captured = self._call("摘要。" * 200, max_chars=200)
        self.assertLessEqual(len(text), 200)
        self.assertNotIn("候选记忆", text)


class _FakeMemory:
    def __init__(self):
        self.session_id = 7
        self.summary = ""
        self.until_id = 0
        self.facts = []

    def set_summary(self, summary, until_id):
        self.summary = summary
        self.until_id = until_id

    def get_summary(self):
        return {"summary": self.summary, "until_id": self.until_id}

    def set_fact(self, key, value, confidence="confirmed"):
        self.facts.append((key, value, confidence))
        return len(self.facts)


class SummaryHandlerTests(unittest.TestCase):
    def _panel(self, memory):
        return SimpleNamespace(
            memory=memory, current_summary={"summary": "", "until_id": 0},
            history=[], statuses=[],
            append_status=lambda text: None,
        )

    def _call(self, panel, summary, until_id=5, session_id=7):
        from app.chat_panel import ChatPanel

        statuses = []
        panel.append_status = statuses.append
        ChatPanel._on_summary_ready(panel, summary, until_id, session_id)
        return statuses

    def test_candidates_are_saved_as_candidates_and_summary_stays_clean(self):
        memory = _FakeMemory()
        panel = self._panel(memory)
        statuses = self._call(
            panel, "用户在做桌宠项目。\n【候选记忆】\n- 用户偏好中文回答\n- 用户在 16GB 轻薄本上开发")
        self.assertEqual(memory.summary, "用户在做桌宠项目。")
        self.assertEqual(memory.until_id, 5)
        self.assertEqual([item[2] for item in memory.facts], ["candidate", "candidate"])
        self.assertEqual([item[1] for item in memory.facts],
                         ["用户偏好中文回答", "用户在 16GB 轻薄本上开发"])
        self.assertTrue(all(item[0].startswith("candidate:") for item in memory.facts))
        self.assertTrue(any("2 条候选记忆" in text for text in statuses), statuses)

    def test_summary_without_block_saves_nothing_extra(self):
        memory = _FakeMemory()
        panel = self._panel(memory)
        self._call(panel, "普通摘要。")
        self.assertEqual(memory.summary, "普通摘要。")
        self.assertEqual(memory.facts, [])

    def test_wrong_session_is_ignored(self):
        memory = _FakeMemory()
        panel = self._panel(memory)
        self._call(panel, "摘要。\n【候选记忆】\n- 用户偏好 X", session_id=99)
        self.assertEqual(memory.summary, "")
        self.assertEqual(memory.facts, [])

    def test_candidate_write_failure_does_not_undo_the_summary(self):
        memory = _FakeMemory()
        memory.set_fact = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db busy"))
        panel = self._panel(memory)
        statuses = self._call(panel, "摘要。\n【候选记忆】\n- 用户偏好 X")
        self.assertEqual(memory.summary, "摘要。")
        self.assertFalse(any("候选记忆" in text for text in statuses), statuses)


if __name__ == "__main__":
    unittest.main()
