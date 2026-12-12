# -*- coding: utf-8 -*-
"""v1.0.30：摘要里的候选记忆解析（app/brain/memory_candidates.py）——纯函数。

判据：
1. 有「【候选记忆】」块时：摘要只保留块前内容，候选逐条切出；
2. 没有块时摘要原样返回，候选为空；
3. 敏感条目（密码/密钥/证件号/银行卡/验证码/账号）一条都不进候选池；
4. 去重、限长、最多 5 条；空行、纯标点、标题行都不算候选；
5. 提示后缀真的写进了摘要请求（由 transport 的测试守）。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.brain import memory_candidates as mc


class SplitCandidatesTests(unittest.TestCase):
    def test_no_header_keeps_the_summary_verbatim(self):
        summary, candidates = mc.split_candidates("用户在做一个桌宠项目。\n偏好简短回答。")
        self.assertEqual(candidates, [])
        self.assertEqual(summary, "用户在做一个桌宠项目。\n偏好简短回答。")

    def test_header_with_bullets(self):
        text = (
            "用户在做桌宠项目，偏好中文回答。\n\n"
            "【候选记忆】\n"
            "- 用户偏好中文、简短的回答\n"
            "- 项目根目录是 D:\\AI-Desktop-Pet\n"
            "- 用户在用 16GB 的轻薄本\n"
        )
        summary, candidates = mc.split_candidates(text)
        self.assertNotIn("【候选记忆】", summary)
        self.assertEqual(summary, "用户在做桌宠项目，偏好中文回答。")
        self.assertEqual(candidates, [
            "用户偏好中文、简短的回答",
            "项目根目录是 D:\\AI-Desktop-Pet",
            "用户在用 16GB 的轻薄本",
        ])

    def test_numbered_and_starred_bullets(self):
        summary, candidates = mc.split_candidates(
            "摘要。\n【候选记忆】\n1. 用户喜欢深色主题\n2) 用户通常晚上工作")
        self.assertEqual(summary, "摘要。")
        self.assertEqual(candidates, ["用户喜欢深色主题", "用户通常晚上工作"])

    def test_sensitive_entries_are_dropped(self):
        _summary, candidates = mc.split_candidates(
            "摘要。\n【候选记忆】\n"
            "- 用户的密码是 abc123\n"
            "- API Key 是 sk-xxx\n"
            "- 身份证号 110101199001011234\n"
            "- 银行卡尾号 1234\n"
            "- 验证码 6 位\n"
            "- 用户喜欢简洁的回复")
        self.assertEqual(candidates, ["用户喜欢简洁的回复"])

    def test_duplicates_and_noise_are_dropped(self):
        _summary, candidates = mc.split_candidates(
            "摘要。\n【候选记忆】\n"
            "- 用户喜欢简洁的回复\n"
            "- 用户喜欢简洁的回复\n"
            "-\n"
            "- 。\n"
            "- **用户喜欢简洁的回复**")
        self.assertEqual(candidates, ["用户喜欢简洁的回复"])

    def test_at_most_five(self):
        lines = "".join(f"- 第{index}条长期偏好内容\n" for index in range(1, 9))
        _summary, candidates = mc.split_candidates("摘要。\n【候选记忆】\n" + lines)
        self.assertEqual(len(candidates), mc.MAX_ITEMS)
        self.assertEqual(candidates[0], "第1条长期偏好内容")

    def test_long_entry_is_truncated(self):
        _summary, candidates = mc.split_candidates(
            "摘要。\n【候选记忆】\n- " + "很长的偏好" * 40)
        self.assertEqual(len(candidates[0]), mc.MAX_CHARS)

    def test_bold_header_still_works(self):
        summary, candidates = mc.split_candidates(
            "摘要正文。\n\n**候选记忆**\n- 用户偏好中文")
        self.assertEqual(summary, "摘要正文。")
        self.assertEqual(candidates, ["用户偏好中文"])

    def test_only_header_gives_no_candidates_but_keeps_text(self):
        summary, candidates = mc.split_candidates("摘要正文。\n【候选记忆】")
        self.assertEqual(summary, "摘要正文。")
        self.assertEqual(candidates, [])

    def test_prompt_suffix_mentions_header_and_privacy(self):
        self.assertIn(mc.HEADER, mc.PROMPT_SUFFIX)
        self.assertIn("敏感", mc.PROMPT_SUFFIX)
        self.assertIn("1–5", mc.PROMPT_SUFFIX)
        self.assertIn(str(mc.MAX_CHARS), mc.PROMPT_SUFFIX)


if __name__ == "__main__":
    unittest.main()
