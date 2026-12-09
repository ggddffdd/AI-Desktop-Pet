"""v1.0.22：通用 ASR 同音纠错——多音字误听（质朴青言→智谱清言）。

根因：原 L2 用 ``_pinyin_of`` 对整词调 lazy_pinyin，多音字按常见词组定音
（「质朴」→ zhi piao），ASR 把「智谱」听成「质朴」时拼音对不上；而 L1 只认
硬编码的文/玩，打字入口又要求句子含文/玩才纠错——换个不含文/玩的软件名就
彻底识别不了。修法是新增逐字全读音集合判定，并去掉打字入口的硬编码门槛。
"""

import ast
import pathlib
import unittest

from app import text_utils, voice

ROOT = pathlib.Path(__file__).resolve().parent.parent


class CharReadingSetsTests(unittest.TestCase):
    """逐字读音集合：字典全读音 + 无声调。"""

    def test_polyphone_has_all_readings(self):
        sets = text_utils._char_reading_sets("质朴青言")
        self.assertIsNotNone(sets, "pypinyin 可用时应返回读音集合")
        self.assertIn("pu", sets[1], "「朴」必须含 pu，否则抓不住智谱→质朴")
        self.assertIn("piao", sets[1], "「朴」也应保留 piao，不丢原音")

    def test_normal_has_no_tone(self):
        sets = text_utils._char_reading_sets("智谱清言")
        for reading_set in sets:
            for reading in reading_set:
                self.assertTrue(reading.isascii() and reading.isalpha(),
                                "读音须是无声调 ASCII：%r" % reading)

    def test_bad_input_returns_none(self):
        self.assertIsNone(text_utils._char_reading_sets(""))
        self.assertIsNone(text_utils._char_reading_sets(None))
        self.assertIsNone(text_utils._char_reading_sets(123))

    def test_reading_sets_match_by_position(self):
        seg = text_utils._char_reading_sets("质朴青言")
        name = text_utils._char_reading_sets("智谱清言")
        self.assertTrue(voice._reading_sets_match(seg, name, limit=0),
                        "逐字有交集（朴 pu/piao ∩ 谱 pu）应命中")

    def test_reading_sets_reject_wrong_word(self):
        seg = text_utils._char_reading_sets("灰信")
        name = text_utils._char_reading_sets("微信")
        self.assertFalse(voice._reading_sets_match(seg, name, limit=0),
                         "灰(hui)≠微(wei) 不该命中")

    def test_reading_sets_limit_zero_strict(self):
        seg = text_utils._char_reading_sets("质朴轻盈")
        name = text_utils._char_reading_sets("智谱清言")
        self.assertFalse(voice._reading_sets_match(seg, name, limit=0),
                         "末字盈(ying)≠言(yan/yin)，limit=0 应拒绝")


class GeneralCorrectionTests(unittest.TestCase):
    """端到端：真实 pypinyin 下多音字误听的纠错与边界。"""

    def test_polyphone_name_corrected(self):
        self.assertEqual(
            voice.correct_asr_app_names("帮我打开质朴青言", ["智谱清言"]),
            "帮我打开智谱清言",
        )

    def test_already_correct_name_unchanged(self):
        self.assertEqual(
            voice.correct_asr_app_names("帮我打开智谱清言", ["智谱清言"]),
            "帮我打开智谱清言",
        )

    def test_unrelated_names_not_corrected(self):
        for typed in ("灰信", "抖音", "质朴轻盈"):
            with self.subTest(typed=typed):
                self.assertEqual(
                    voice.correct_asr_app_names("帮我打开" + typed, ["微信", "智谱清言"]),
                    "帮我打开" + typed,
                )

    def test_no_intent_not_corrected(self):
        self.assertEqual(
            voice.correct_asr_app_names("质朴青言是什么", ["智谱清言"]),
            "质朴青言是什么",
        )

    def test_rename_context_not_corrected(self):
        self.assertEqual(
            voice.correct_asr_app_names("把质朴青言改成智谱清言", ["智谱清言"]),
            "把质朴青言改成智谱清言",
        )

    def test_quoted_context_not_corrected(self):
        text = '他说“质朴青言”，帮我打开质朴青言'
        self.assertEqual(
            voice.correct_asr_app_names(text, ["智谱清言"]),
            '他说“质朴青言”，帮我打开智谱清言',
        )

    def test_ambiguous_candidates_not_corrected(self):
        # 两个候选都在多音字容忍范围内——有歧义不猜。
        self.assertEqual(
            voice.correct_asr_app_names("帮我打开质朴青言", ["智谱清言", "质朴青盐"]),
            "帮我打开质朴青言",
        )


class TypingEntryTests(unittest.TestCase):
    """打字入口：不得再有「含文/玩才纠错」的硬编码门槛。"""

    def test_no_hardcoded_wen_wan_gate(self):
        src = (ROOT / "app" / "chat_panel.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        # 找发送分支里对 text 的条件：不应存在 any(... in ("文","玩")) 的门槛。
        found_gate = False
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id != "any" or not node.args:
                continue
            gen = node.args[0]
            dump = ast.dump(gen)
            if "文" in dump and "玩" in dump:
                found_gate = True
        self.assertFalse(found_gate, "打字入口不得再按 文/玩 过滤才纠错")

    def test_entry_calls_correction_on_plain_text(self):
        src = (ROOT / "app" / "chat_panel.py").read_text(encoding="utf-8")
        # 无条件 if text: 后应紧跟 correct_asr_app_names 调用（静态确认路径存在）。
        self.assertIn("correct_asr_app_names(text)", src)
        self.assertIn("if text:", src)


if __name__ == "__main__":
    unittest.main()
