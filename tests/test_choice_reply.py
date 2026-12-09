"""编号选项承接：回答「2」不应被再次追问「你说的是哪个」。"""
import unittest

from app import choice_reply


ASSISTANT = """「计算服务」你指的是哪种？

1. **Windows 系统服务**：想查它在不在跑
2. **某个本地软件**：名字里带计算或服务
3. **一个网页**：在线计算工具

你回一个编号。"""


class ChoiceReplyTests(unittest.TestCase):
    def test_parses_numbered_options(self):
        options = choice_reply.parse_numbered_options(ASSISTANT)
        self.assertEqual(len(options), 3)
        self.assertIn("某个本地软件", options[1])
        self.assertEqual(choice_reply.last_question(ASSISTANT),
                         "「计算服务」你指的是哪种？")

    def test_requires_two_consecutive_options(self):
        self.assertEqual(
            choice_reply.parse_numbered_options("1. 只有一个选项"), [])
        self.assertEqual(
            choice_reply.parse_numbered_options("1. 一\n3. 三"), [])

    def test_resolves_common_voice_forms(self):
        for text in ("2", "第二个", "第2项", "选2", "就第二个", "二"):
            with self.subTest(text=text):
                self.assertEqual(choice_reply.choice_index(text, 3), 2)

    def test_rejects_unrelated_text_and_out_of_range(self):
        for text in ("", "2个文件", "第二个文件", "0", "9", "打开计算服务"):
            with self.subTest(text=text):
                self.assertEqual(choice_reply.choice_index(text, 3), 0)

    def test_resolves_to_full_option_with_question_context(self):
        resolved = choice_reply.resolve_choice_reply(
            "2", choice_reply.parse_numbered_options(ASSISTANT),
            choice_reply.last_question(ASSISTANT),
        )
        self.assertIn("我选第2项", resolved)
        self.assertIn("某个本地软件", resolved)
        self.assertIn("你指的是哪种", resolved)


if __name__ == "__main__":
    unittest.main()
