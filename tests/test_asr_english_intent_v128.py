"""v1.0.23：英文动作词纳入 ASR 打开意图判据。

实证基线（sherpa-onnx 2.0.3 + sense-voice int8 真模型）：
  open Cursor   -> "Open cursor."
  launch Chrome -> "Launch Chrome."
转写把英文原样带出，但旧 _ASR_ACTION_INTENT 只认中文动词 → correct_asr_app_names
在意图处直接 return，英文软件名永远进不了纠错。本组判据验证英文动词放行、
词边界收紧、既有中文路径与误伤边界不回退。
"""
import re
import unittest
from unittest.mock import patch

from app import voice


class EnglishActionIntentTests(unittest.TestCase):
    @staticmethod
    def _pinyin_map(mapping):
        def _fake(text):
            return mapping.get(text)
        return patch("app.voice._pinyin_of", side_effect=_fake)

    def test_regex_accepts_english_open_verbs(self):
        for word in ("open", "Open", "OPEN", "launch", "start", "run"):
            self.assertIsNotNone(voice._ASR_ACTION_INTENT.search(f"{word} something"), word)

    def test_regex_rejects_english_non_actions(self):
        for text in ("what is cursor", "cursor is a code editor", "use cursor to edit",
                     "under the hood", "a runner program"):
            self.assertIsNone(voice._ASR_ACTION_INTENT.search(text), text)

    def test_regex_word_boundary_no_partial_match(self):
        # opened/reopen/runner/under/starting 里的子串不算动词（词边界）。
        for word in ("opened", "opening", "reopen", "runner", "under", "starting"):
            self.assertIsNone(voice._ASR_ACTION_INTENT.search(word), word)

    def test_english_intent_fires_l2_correction(self):
        with self._pinyin_map({"微信": "weixin", "维信": "weixin"}):
            self.assertEqual(
                voice.correct_asr_app_names("open 维信", ["微信"]),
                "open 微信",
            )

    def test_english_launch_intent_fires_l1(self):
        self.assertEqual(
            voice.correct_asr_app_names("launch 小臭文AI", ["小臭玩AI"]),
            "launch 小臭玩AI",
        )

    def test_chinese_intent_still_works(self):
        self.assertEqual(
            voice.correct_asr_app_names("帮我打开小臭文AI", ["小臭玩AI"]),
            "帮我打开小臭玩AI",
        )

    def test_no_intent_english_question_unchanged(self):
        with self._pinyin_map({"微信": "weixin", "维信": "weixin"}):
            self.assertEqual(
                voice.correct_asr_app_names("what is 维信", ["微信"]),
                "what is 维信",
            )

    def test_rename_boundary_still_respected_with_english_verb(self):
        self.assertEqual(
            voice.correct_asr_app_names("open 小臭文AI 改成别的", ["小臭玩AI"]),
            "open 小臭文AI 改成别的",
        )

    def test_quoted_boundary_still_respected_with_english_verb(self):
        quoted = '他说"小臭文AI"，open 小臭文AI'
        self.assertEqual(
            voice.correct_asr_app_names(quoted, ["小臭玩AI"]),
            '他说"小臭文AI"，open 小臭玩AI',
        )

    def test_regex_case_insensitive_compiled(self):
        self.assertTrue(voice._ASR_ACTION_INTENT.flags & re.I)


if __name__ == "__main__":
    unittest.main()
