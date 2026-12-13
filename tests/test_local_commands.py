# -*- coding: utf-8 -*-
"""v1.0.32：本地直通的解析与解析名（app/local_commands.py）——纯函数，无 Qt。

判据：
1. 只认单一打开命令：打开/启动/运行/开个/把X打开/open X；
2. 疑问、否定、改名、网页/文件/路径、复合句、多个应用名一律不接（交回模型）；
3. 解析名只接受「已能直接打开」或「唯一同音应用」，拿不准不猜；
4. 只命中应用类，站点/文件类候选不参与。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import local_commands

ROSTER = [
    {"name": "微信", "kind": "app"},
    {"name": "微信开发者工具", "kind": "app"},
    {"name": "豆包", "kind": "app"},
    {"name": "豆包", "kind": "site", "url": "https://www.doubao.com"},
    {"name": "剪映", "kind": "app"},
    {"name": "知乎", "kind": "site", "url": "https://www.zhihu.com"},
]


def _openable(names):
    allowed = set(names)
    return lambda name: name in allowed


class ParseOpenAppTests(unittest.TestCase):
    def test_common_commands(self):
        cases = {
            "打开微信": "微信",
            "帮我打开扣子": "扣子",
            "请打开微信。": "微信",
            "启动记事本": "记事本",
            "运行计算器": "计算器",
            "开个微信": "微信",
            "打开一下微信": "微信",
            "把微信打开": "微信",
            "帮我把微信打开": "微信",
            "打开「微信」": "微信",
            "打开微信吧": "微信",
            "open WeChat": "WeChat",
            "launch Chrome": "Chrome",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(local_commands.parse_open_app(text), expected)

    def test_questions_are_not_commands(self):
        for text in ("微信怎么打开？", "怎么打开微信", "能打开微信吗", "打开微信吗？",
                     "如何打开微信", "打开微信要多久"):
            with self.subTest(text=text):
                self.assertIsNone(local_commands.parse_open_app(text))

    def test_negation_and_rename_are_not_commands(self):
        for text in ("别打开微信", "不要打开微信", "先别打开微信", "关闭微信",
                     "把微信改成 QQ", "把微信重命名为 WeChat"):
            with self.subTest(text=text):
                self.assertIsNone(local_commands.parse_open_app(text))

    def test_websites_files_and_paths_are_left_to_the_model(self):
        for text in ("打开网页", "打开网站", "打开浏览器", "打开桌面上的文件",
                     "打开 D:\\docs\\a.docx", "打开 https://example.com", "打开文件夹"):
            with self.subTest(text=text):
                self.assertIsNone(local_commands.parse_open_app(text))

    def test_compound_or_multi_target_is_left_to_the_model(self):
        for text in ("打开微信然后发消息给张三", "打开微信和 QQ", "打开微信、QQ",
                     "打开微信再顺便看看邮件", "打开它", "微信打开"):
            with self.subTest(text=text):
                self.assertIsNone(local_commands.parse_open_app(text))

    def test_empty_and_noise(self):
        for text in ("", "   ", "。", "打开", "打开。", None):
            with self.subTest(text=text):
                self.assertIsNone(local_commands.parse_open_app(text))


class ResolveOpenAppTests(unittest.TestCase):
    def test_exact_name_passes_without_a_note(self):
        result = local_commands.resolve_open_app(
            "打开微信", roster=ROSTER, openable=_openable({"微信"}))
        self.assertEqual(result["name"], "微信")
        self.assertEqual(result["note"], "")

    def test_homophone_resolves_to_the_unique_app(self):
        result = local_commands.resolve_open_app(
            "帮我打开维信", roster=ROSTER, openable=_openable({"微信"}))
        self.assertEqual(result["name"], "微信")
        self.assertIn("维信", result["note"])
        self.assertIn("微信", result["note"])

    def test_ambiguous_names_are_not_guessed(self):
        # 豆包应用 + 豆包站点：同名算一个目标；但两个不同的强候选就不接。
        result = local_commands.resolve_open_app(
            "打开豆包", roster=ROSTER, openable=_openable({"豆包"}))
        self.assertEqual(result["name"], "豆包")
        ambiguous = local_commands.resolve_open_app(
            "打开维信", roster=[
                {"name": "微信", "kind": "app"}, {"name": "威信", "kind": "app"}],
            openable=_openable({"微信", "威信"}))
        self.assertIsNone(ambiguous)

    def test_site_only_candidates_are_not_opened_as_apps(self):
        self.assertIsNone(local_commands.resolve_open_app(
            "打开知乎", roster=ROSTER, openable=_openable(set())))

    def test_candidate_that_cannot_open_is_rejected(self):
        # 解析出唯一候选，但候选本身过不了 open_app 的检查（名册过期）→ 不接。
        self.assertIsNone(local_commands.resolve_open_app(
            "打开维信", roster=ROSTER, openable=lambda name: False))

    def test_not_a_command_returns_none(self):
        self.assertIsNone(local_commands.resolve_open_app(
            "微信怎么打开？", roster=ROSTER, openable=lambda name: True))

    def test_openable_failure_is_safe(self):
        def boom(_name):
            raise OSError("catalog unreadable")

        self.assertIsNone(local_commands.resolve_open_app(
            "打开微信", roster=ROSTER, openable=boom))


if __name__ == "__main__":
    unittest.main()
