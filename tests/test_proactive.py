"""主动提示逻辑测试（不发通知、不弹窗，只验证判定）。"""
import unittest

from app.proactive import ProactiveAssistant


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make(config=None):
    clock = FakeClock()
    return ProactiveAssistant(config, clock=clock), clock


LONG_TEXT = "这是一段足够长的文字，用来模拟用户复制以后希望得到处理的场景。" * 3


class DefaultOffTests(unittest.TestCase):
    def test_nothing_fires_when_disabled(self):
        assistant, _ = make({})
        self.assertFalse(assistant.enabled())
        self.assertIsNone(assistant.maybe_clipboard(LONG_TEXT))
        self.assertIsNone(assistant.maybe_file_drop([r"D:\a\说明.pdf"]))


class ClipboardRuleTests(unittest.TestCase):
    def setUp(self):
        self.assistant, self.clock = make(
            {"proactive": {"enabled": True, "cooldown_seconds": 90}}
        )

    def test_long_text_triggers(self):
        caption = self.assistant.maybe_clipboard(LONG_TEXT)
        self.assertIsNotNone(caption)
        self.assertIn(str(len(LONG_TEXT)), caption)

    def test_short_text_ignored(self):
        self.assertIsNone(self.assistant.maybe_clipboard("短"))

    def test_same_content_not_repeated(self):
        self.assertIsNotNone(self.assistant.maybe_clipboard(LONG_TEXT))
        self.clock.advance(600)
        self.assertIsNone(self.assistant.maybe_clipboard(LONG_TEXT))

    def test_cooldown_blocks_then_allows(self):
        self.assertIsNotNone(self.assistant.maybe_clipboard(LONG_TEXT))
        self.clock.advance(10)
        self.assertIsNone(self.assistant.maybe_clipboard(LONG_TEXT + "另一段"))
        self.clock.advance(120)
        self.assertIsNotNone(self.assistant.maybe_clipboard(LONG_TEXT + "又一段"))

    def test_suppress_blocks_temporarily(self):
        self.assistant.suppress(5)
        self.assertIsNone(self.assistant.maybe_clipboard(LONG_TEXT))
        self.clock.advance(6)
        self.assertIsNotNone(self.assistant.maybe_clipboard(LONG_TEXT))

    def test_kind_switch_turns_clipboard_off(self):
        assistant, _ = make(
            {"proactive": {"enabled": True, "clipboard": False, "file_drop": True}}
        )
        self.assertIsNone(assistant.maybe_clipboard(LONG_TEXT))
        self.assertIsNotNone(assistant.maybe_file_drop([r"D:\x\报告.docx"]))


class FileDropRuleTests(unittest.TestCase):
    def setUp(self):
        self.assistant, self.clock = make({"proactive": {"enabled": True}})

    def test_document_triggers(self):
        caption = self.assistant.maybe_file_drop([r"D:\工作\报告.docx"])
        self.assertIn("报告.docx", caption)

    def test_binary_ignored(self):
        self.assertIsNone(self.assistant.maybe_file_drop([r"D:\x\setup.exe"]))
        self.assertIsNone(self.assistant.maybe_file_drop([r"D:\x\a.zip"]))

    def test_multiple_files_mention_count(self):
        caption = self.assistant.maybe_file_drop(
            [r"D:\a\一.txt", r"D:\a\二.md", r"D:\a\三.pdf"]
        )
        self.assertIn("3", caption)


class ConfigSanityTests(unittest.TestCase):
    def test_bad_values_are_clamped(self):
        assistant, _ = make(
            {"proactive": {"enabled": True, "cooldown_seconds": 1, "min_chars": 900, "max_chars": 10}}
        )
        cfg = assistant.config()
        self.assertGreaterEqual(cfg["cooldown_seconds"], 10)
        self.assertLessEqual(cfg["min_chars"], 1000)
        self.assertGreaterEqual(cfg["max_chars"], cfg["min_chars"])

    def test_hourly_cap(self):
        assistant, clock = make(
            {"proactive": {"enabled": True, "cooldown_seconds": 10, "max_per_hour": 2}}
        )
        self.assertIsNotNone(assistant.maybe_file_drop([r"D:\a\1.txt"]))
        clock.advance(11)
        self.assertIsNotNone(assistant.maybe_file_drop([r"D:\a\2.txt"]))
        clock.advance(11)
        self.assertIsNone(assistant.maybe_file_drop([r"D:\a\3.txt"]))


if __name__ == "__main__":
    unittest.main()
