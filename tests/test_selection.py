import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import hotkey, selection_reader
from app.selection import SelectionBar


class HotkeyParseTests(unittest.TestCase):
    def test_parse_space_hotkey(self):
        mod, vk = hotkey.parse("ctrl+alt+space")
        self.assertTrue(mod)
        self.assertEqual(vk, 0x20)

    def test_windows_native_event_variants(self):
        from PySide6.QtCore import QByteArray

        self.assertTrue(hotkey.is_windows_native_event("windows"))
        self.assertTrue(
            hotkey.is_windows_native_event(QByteArray(b"windows_generic_MSG"))
        )
        self.assertTrue(hotkey.is_windows_native_event(b"windows_dispatcher_MSG"))
        self.assertFalse(hotkey.is_windows_native_event("xcb_generic_event_t"))

    @unittest.skipUnless(hotkey._WIN, "Windows only")
    def test_hotkey_message_matches_id(self):
        import win32con

        class Msg:
            message = win32con.WM_HOTKEY
            wParam = hotkey.SELECTION_HOTKEY_ID

        self.assertTrue(hotkey.is_hotkey_message(Msg(), hotkey.SELECTION_HOTKEY_ID))
        self.assertFalse(hotkey.is_hotkey_message(Msg(), hotkey.HOTKEY_ID))


class HotkeyFallbackTests(unittest.TestCase):
    def test_preferred_is_used_when_free(self):
        with patch("app.hotkey.register", return_value=(True, "已注册")):
            used, ok, info = hotkey.register_with_fallback(
                1, "ctrl+alt+space", "ctrl+alt+s", 99
            )
        self.assertEqual(used, "ctrl+alt+space")
        self.assertTrue(ok)
        self.assertIn("已注册", info)

    def test_busy_preferred_falls_back(self):
        with patch(
            "app.hotkey.register",
            side_effect=[(False, "已注册"), (True, "已注册")],
        ) as register:
            used, ok, info = hotkey.register_with_fallback(
                1, "ctrl+alt+space", "ctrl+alt+s", 99
            )
        self.assertEqual(register.call_count, 2)
        self.assertEqual(used, "ctrl+alt+s")
        self.assertTrue(ok)
        self.assertIn("已改用 ctrl+alt+s", info)


class SelectionBarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_button_emits_prompt_and_text(self):
        bar = SelectionBar()
        seen = []
        bar.action_requested.connect(lambda prompt, text: seen.append((prompt, text)))
        try:
            bar._text = "选中的文字"
            bar.buttons["总结"].click()
            self.assertEqual(len(seen), 1)
            self.assertIn("总结", seen[0][0])
            self.assertEqual(seen[0][1], "选中的文字")
            self.assertEqual(bar._text, "")
        finally:
            bar.close()
            bar.deleteLater()
            self.app.processEvents()


class SelectionReaderTests(unittest.TestCase):
    def test_uses_uia_first(self):
        with patch("app.selection_reader._uia_selection", return_value="UIA 选中"):
            text, source = selection_reader.read_selected_text()
        self.assertEqual(text, "UIA 选中")
        self.assertEqual(source, "uia")

    def test_falls_back_to_clipboard(self):
        with patch("app.selection_reader._uia_selection", return_value=""):
            with patch("app.selection_reader._clipboard_selection", return_value="剪贴板选中"):
                text, source = selection_reader.read_selected_text()
        self.assertEqual(text, "剪贴板选中")
        self.assertEqual(source, "clipboard")

    def test_raises_when_nothing_selected(self):
        with patch("app.selection_reader._uia_selection", return_value=""):
            with patch("app.selection_reader._clipboard_selection", return_value=""):
                with self.assertRaises(RuntimeError):
                    selection_reader.read_selected_text()


if __name__ == "__main__":
    unittest.main()
