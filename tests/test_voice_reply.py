"""语音短答渲染：屏幕保留全文，TTS 只朗读第一段结论。"""
import unittest

from app import voice_reply


class SpeakableReplyTests(unittest.TestCase):
    def test_uses_first_paragraph_not_numbered_options(self):
        answer = (
            "先给结论：这个快捷方式叫 SCNet。\n\n"
            "1. 打开设置\n2. 点击服务\n3. 重启电脑"
        )
        self.assertEqual(
            voice_reply.speakable_reply(answer),
            "先给结论：这个快捷方式叫 SCNet。",
        )

    def test_keeps_at_most_two_sentences(self):
        answer = "第一句。第二句。第三句。\n\n补充材料"
        self.assertEqual(
            voice_reply.speakable_reply(answer),
            "第一句。第二句。",
        )

    def test_caps_long_sentence(self):
        answer = "这是一段非常长的解释，" * 20
        spoken = voice_reply.speakable_reply(answer, max_chars=60)
        self.assertLessEqual(len(spoken), 61)
        self.assertTrue(spoken.endswith(("…", "。", "，")))

    def test_strips_markdown_links_and_code(self):
        answer = "结论：看 [文档](https://example.com)。\n\n```python\nprint(1)\n```"
        self.assertEqual(voice_reply.speakable_reply(answer), "结论：看 文档。")

    def test_skips_list_only_first_block(self):
        answer = "1. 第一步\n2. 第二步\n\n结论：已经完成。"
        self.assertEqual(voice_reply.speakable_reply(answer), "结论：已经完成。")

    def test_empty_returns_empty(self):
        self.assertEqual(voice_reply.speakable_reply(""), "")
        self.assertEqual(voice_reply.speakable_reply(None), "")

    def test_voice_hint_requires_one_question_and_first_paragraph(self):
        hint = voice_reply.VOICE_REPLY_HINT
        self.assertIn("第一段", hint)
        self.assertIn("最多一个追问", hint)
        self.assertIn("不要复述编号选项", hint)


if __name__ == "__main__":
    unittest.main()
