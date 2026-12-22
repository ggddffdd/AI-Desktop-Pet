# -*- coding: utf-8 -*-
"""v1.0.34 S1：本地即时命令解析矩阵（纯函数，无 Qt）。

判据：
1. 白名单整句（翻页/缩放/按键/打开网址）能解析成 send_hotkey/open_website；
2. 疑问/否定/改名/复合/多目标/带附件语义一律 None（交回模型）；
3. resolve_local_action 先 open_app 后即时命令；快捷键类要权限开启 + 前台窗口
   标题 + 校验通过，任一不满足都返回 None，不在本地直通里制造权限拒绝。
"""
import time
import unittest
from unittest.mock import patch

from app import local_commands


class ParseInstantTests(unittest.TestCase):
    def test_whitelisted_commands(self):
        cases = [
            ("下一页", "send_hotkey", "ctrl+tab"),
            ("上一页", "send_hotkey", "ctrl+shift+tab"),
            ("帮我下一页", "send_hotkey", "ctrl+tab"),
            ("请帮我下一页", "send_hotkey", "ctrl+tab"),
            ("下一页。", "send_hotkey", "ctrl+tab"),
            ("放大", "send_hotkey", "ctrl+="),
            ("缩小", "send_hotkey", "ctrl+-"),
            ("放大一点", "send_hotkey", "ctrl+="),
            ("缩小一点", "send_hotkey", "ctrl+-"),
            ("按回车", "send_hotkey", "enter"),
            ("按回车键", "send_hotkey", "enter"),
            ("按一下回车", "send_hotkey", "enter"),
            ("按 Esc", "send_hotkey", "escape"),
            ("按ESC", "send_hotkey", "escape"),
            ("按 Esc 键", "send_hotkey", "escape"),
            ("按 Ctrl+S", "send_hotkey", "ctrl+s"),
            ("按ctrl+c", "send_hotkey", "ctrl+c"),
            ("按 Ctrl+=", "send_hotkey", "ctrl+="),
            ("按 Ctrl+-", "send_hotkey", "ctrl+-"),
            ("按 F5", "send_hotkey", "f5"),
            ("按 Tab", "send_hotkey", "tab"),
            ("按 空格", "send_hotkey", "space"),
        ]
        for text, tool, extra in cases:
            with self.subTest(text=text):
                action = local_commands.parse_instant(text)
                self.assertIsNotNone(action, text)
                self.assertEqual(action["tool"], tool)
                self.assertEqual(action["args"]["keys"], extra)

    def test_website_commands(self):
        cases = [
            ("打开 example.com", "https://example.com"),
            ("打开 https://example.com/a?b=1", "https://example.com/a?b=1"),
            ("访问 example.com", "https://example.com"),
            ("打开网站 example.com", "https://example.com"),
            ("open example.com", "https://example.com"),
        ]
        for text, url in cases:
            with self.subTest(text=text):
                action = local_commands.parse_instant(text)
                self.assertIsNotNone(action, text)
                self.assertEqual(action["tool"], "open_website")
                self.assertEqual(action["args"]["url"], url)
                self.assertIn("打开网站", action["label"])

    def test_rejected_sentences_are_none(self):
        cases = [
            "下一页PPT", "下一页吗", "能不能下一页", "别下一页",
            "不要按回车", "按回车吗", "按回车然后打开微信", "按回车和空格",
            "打开微信", "打开 example", "打开 example.com 并保存",
            "按 Ctrl+Q", "按 Win+R", "按 Ctrl+Shift+Esc", "按 F13",
            "按 删除键", "下一页 打开微信", "放大再缩小",
            "微信怎么打开？", "", "   ", None,
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertIsNone(local_commands.parse_instant(text))

    def test_alias_commands(self):
        cases = [
            ("新建标签页", "ctrl+t"), ("关闭标签页", "ctrl+w"), ("后退", "alt+left"),
            ("返回上一页", "alt+left"), ("前进", "alt+right"), ("重置缩放", "ctrl+0"),
            ("地址栏", "ctrl+l"), ("全选", "ctrl+a"), ("复制", "ctrl+c"),
            ("粘贴", "ctrl+v"), ("撤销", "ctrl+z"), ("重做", "ctrl+shift+z"),
            ("保存", "ctrl+s"), ("查找", "ctrl+f"), ("页内查找", "ctrl+f"),
            ("加粗", "ctrl+b"), ("帮我保存", "ctrl+s"),
        ]
        for text, keys in cases:
            with self.subTest(text=text):
                action = local_commands.parse_instant(text)
                self.assertIsNotNone(action, text)
                self.assertEqual(action["tool"], "send_hotkey")
                self.assertEqual(action["args"]["keys"], keys)

    def test_alias_boundaries_are_none(self):
        for text in ("复制这个文件", "保存到桌面", "后退一步", "前进吗",
                     "全选和删除", "新建标签页然后保存"):
            with self.subTest(text=text):
                self.assertIsNone(local_commands.parse_instant(text))

    def test_new_combos_are_valid_for_hotkey_sequence(self):
        from app import ui_actions
        for keys in ("alt+left", "alt+right", "ctrl+b", "ctrl+l"):
            with self.subTest(keys=keys):
                self.assertEqual(local_commands._instant_key(keys), keys)
                normalized, sequence = ui_actions._hotkey_sequence(keys)
                self.assertTrue(normalized)
                self.assertTrue(sequence)

    def test_parse_is_fast(self):
        start = time.perf_counter()
        for _ in range(500):
            local_commands.parse_instant("按 Ctrl+S")
            local_commands.parse_instant("下一页")
            local_commands.parse_instant("打开 example.com")
        avg_ms = (time.perf_counter() - start) * 1000.0 / 1500.0
        self.assertLess(avg_ms, 5.0, "解析单句应远小于 5ms，实测 %.3fms" % avg_ms)


HOTKEY_CONFIG = {
    "permissions": {"allow_send_hotkey": True, "ui_mode": "confirmed"},
}


class ResolveLocalActionTests(unittest.TestCase):
    def setUp(self):
        local_commands.reset_foreground_memory()

    def tearDown(self):
        local_commands.reset_foreground_memory()

    def test_own_window_foreground_uses_remembered_title(self):
        import os
        local_commands.remember_foreground("文档 - 记事本", 4242)
        with patch("app.environment.foreground_app",
                   return_value=("小伴 · AI 对话", "AI-Desktop-Pet.exe", os.getpid())), \
             patch.object(local_commands, "_instant_valid", return_value=True) as valid:
            action = local_commands.resolve_local_action("下一页", config=HOTKEY_CONFIG)
        self.assertIsNotNone(action, "前台是小伴自己时用最近一个外部前台窗口作目标")
        self.assertEqual(action["args"]["title"], "文档 - 记事本")
        valid.assert_called_once()

    def test_other_window_foreground_uses_live_title(self):
        local_commands.remember_foreground("旧窗口 - 记事本", 4242)
        with patch("app.environment.foreground_app",
                   return_value=("新窗口 - 记事本", "notepad.exe", 999999)):
            self.assertEqual(local_commands._foreground_title(), "新窗口 - 记事本")

    def test_own_process_is_not_remembered(self):
        import os
        local_commands.remember_foreground("小伴 · AI 对话", os.getpid())
        self.assertEqual(local_commands.remembered_foreground(), "")
        local_commands.remember_foreground("文档 - 记事本", 4242)
        local_commands.remember_foreground("", 0)
        self.assertEqual(local_commands.remembered_foreground(), "文档 - 记事本")

    def test_own_window_without_memory_has_no_title(self):
        import os
        with patch("app.environment.foreground_app",
                   return_value=("小伴 · AI 对话", "AI-Desktop-Pet.exe", os.getpid())):
            self.assertEqual(local_commands._foreground_title(), "")

    def test_open_app_takes_precedence(self):
        opened = {"name": "微信", "query": "维信", "note": "按读音把「维信」理解为「微信」"}
        with patch.object(local_commands, "resolve_open_app", return_value=opened):
            action = local_commands.resolve_local_action("打开微信", config={})
        self.assertEqual(action["tool"], "open_app")
        self.assertEqual(action["args"], {"app": "微信"})
        self.assertEqual(action["note"], opened["note"])

    def test_hotkey_requires_permission_on(self):
        with patch.object(local_commands, "_foreground_title", return_value="文档"):
            action = local_commands.resolve_local_action(
                "下一页", config={"permissions": {"allow_send_hotkey": False}}
            )
        self.assertIsNone(action, "权限没开就不接管，交回模型")
        with patch.object(local_commands, "_foreground_title", return_value="文档"):
            action = local_commands.resolve_local_action(
                "下一页", config={"permissions": {"allow_send_hotkey": True, "ui_mode": "off"}}
            )
        self.assertIsNone(action, "ui_mode=off 也不接管")

    def test_hotkey_needs_foreground_title(self):
        with patch.object(local_commands, "_foreground_title", return_value=""):
            action = local_commands.resolve_local_action("下一页", config=HOTKEY_CONFIG)
        self.assertIsNone(action)

    def test_hotkey_validated_and_carries_title(self):
        with patch.object(local_commands, "_foreground_title", return_value="文档 - 记事本"), \
             patch.object(local_commands, "_instant_valid", return_value=True) as valid:
            action = local_commands.resolve_local_action("下一页", config=HOTKEY_CONFIG)
        self.assertIsNotNone(action)
        self.assertEqual(action["tool"], "send_hotkey")
        self.assertEqual(action["args"], {"keys": "ctrl+tab", "title": "文档 - 记事本"})
        self.assertIn("文档 - 记事本", action["label"])
        valid.assert_called_once()

    def test_hotkey_validation_failure_returns_none(self):
        with patch.object(local_commands, "_foreground_title", return_value="文档"), \
             patch.object(local_commands, "_instant_valid", return_value=False):
            action = local_commands.resolve_local_action("下一页", config=HOTKEY_CONFIG)
        self.assertIsNone(action)

    def test_website_does_not_need_hotkey_permission(self):
        with patch.object(local_commands, "_instant_valid", return_value=True):
            action = local_commands.resolve_local_action("打开 example.com", config={})
        self.assertIsNotNone(action)
        self.assertEqual(action["tool"], "open_website")
        self.assertEqual(action["args"], {"url": "https://example.com"})

    def test_instant_switch_off(self):
        with patch.object(local_commands, "_foreground_title", return_value="文档"), \
             patch.object(local_commands, "_instant_valid", return_value=True):
            action = local_commands.resolve_local_action(
                "下一页", config=HOTKEY_CONFIG, allow_instant=False
            )
        self.assertIsNone(action)


if __name__ == "__main__":
    unittest.main()
