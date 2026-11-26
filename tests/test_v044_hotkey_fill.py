"""v0.44.0 快捷键与填写修复（自检报告 A6 + B4）。

判据（改坏必红）：
1. 键名必须翻译成 pywinauto 的真实按键语法：真库 0.6.9 实测，直接把 "F5"/"escape"
   交给 send_keys 会被当成普通字母逐个打进窗口。
2. 带 Win 键的组合在确认、复核、执行三处一律拒绝。
3. 发送前校验目标窗口在前台：不在前台就不发（绝不打到别的窗口）。
4. ui_fill 键盘回退路径先转义：``%{F4}`` 这类内容只能打出字符，不能触发组合键；
   含回车/换行/Tab 的文本在回退路径直接拒绝。
"""
import os
import sys
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ui_actions  # noqa: E402

HWND = 12345
VALUE = {"hwnd": HWND, "pid": 4321, "process": "notepad.exe", "title": "记事本 - 测试.txt"}


def _fake_win32(foreground=HWND):
    gui = types.SimpleNamespace(
        IsWindow=lambda h: bool(h),
        IsWindowVisible=lambda h: True,
        GetClassName=lambda h: "Notepad",
        GetWindowText=lambda h: "记事本 - 测试.txt",
        EnumWindows=lambda cb, _: (cb(HWND, None), True)[1],
        GetClientRect=lambda h: (0, 0, 100, 100),
        ClientToScreen=lambda h, pt: pt,
        GetWindowRect=lambda h: (0, 0, 100, 100),
        GetForegroundWindow=lambda: foreground,
        IsIconic=lambda h: False,
        ShowWindow=lambda h, cmd: None,
        SetForegroundWindow=lambda h: None,
    )
    proc = types.SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, 4321))
    return gui, proc


def _fake_psutil():
    class _Proc:
        def __init__(self, _pid):
            pass

        def name(self):
            return "notepad.exe"

    mod = types.SimpleNamespace(Process=_Proc)
    mod.NoSuchProcess = type("NoSuchProcess", (Exception,), {})
    mod.AccessDenied = type("AccessDenied", (Exception,), {})
    return mod


class HotkeySequenceTests(unittest.TestCase):
    def test_named_keys_translate_to_real_key_syntax(self):
        cases = {
            "F5": "{F5}",
            "ctrl+F5": "^{F5}",
            "Ctrl+S": "^s",
            "ctrl+shift+s": "^+s",
            "Alt+E": "%e",
            "Escape": "{ESC}",
            "esc": "{ESC}",
            "Delete": "{DEL}",
            "ctrl+a": "^a",
            "Enter": "{ENTER}",
            "Tab": "{TAB}",
            "PageUp": "{PGUP}",
            "ctrl+home": "^{HOME}",
            "shift+end": "+{END}",
            "Backspace": "{BACKSPACE}",
            "F12": "{F12}",
            "ctrl+-": "^-",
        }
        for keys, expected in cases.items():
            with self.subTest(keys=keys):
                _normalized, sequence = ui_actions._hotkey_sequence(keys)
                self.assertEqual(sequence, expected)

    def test_win_combinations_refused(self):
        for keys in ("win+e", "Win+E", "windows+d", "ctrl+win+left"):
            with self.subTest(keys=keys):
                with self.assertRaises(ValueError) as ctx:
                    ui_actions._hotkey_sequence(keys)
                self.assertIn("Win", str(ctx.exception))

    def test_modifier_characters_cannot_be_main_key(self):
        for keys in ("%", "^", "~", "{", "}", "(", "你"):
            with self.subTest(keys=keys):
                with self.assertRaises(ValueError):
                    ui_actions._hotkey_sequence(keys)


class RealPywinautoParseTests(unittest.TestCase):
    """真库测试：翻译后的序列交给 pywinauto 自己的解析器，必须是真实的那个键。"""

    def _parse(self, sequence):
        from pywinauto import keyboard

        return [a for a in keyboard.parse_keys(sequence) if not isinstance(a, bool)]

    def test_named_keys_are_virtual_keys_not_letters(self):
        for keys, expected_key in (
            ("F5", "VK_F5"), ("ctrl+F5", "VK_F5"), ("Escape", "VK_ESCAPE"),
            ("Delete", "VK_DELETE"), ("Enter", "VK_RETURN"), ("Tab", "VK_TAB"),
            ("PageUp", "VK_PRIOR"), ("Home", "VK_HOME"), ("End", "VK_END"),
            ("Backspace", "VK_BACK"),
        ):
            with self.subTest(keys=keys):
                _normalized, sequence = ui_actions._hotkey_sequence(keys)
                actions = self._parse(sequence)
                names = [str(a).strip("<>").split()[0] for a in actions]
                self.assertIn(expected_key, names, f"{keys} 没有翻译成真实的 {expected_key}")
                # 不允许出现任何「打字」动作（那是把键名当字母敲进窗口）
                self.assertTrue(
                    all(type(a).__name__ == "VirtualKeyAction" for a in actions),
                    f"{keys} 含打字动作：{names}",
                )
                # 对照：旧写法（直接把键名交给 send_keys）确实是逐字母打字
                legacy = self._parse(keys.lower().replace("ctrl+", "^").replace("alt+", "%"))
                self.assertTrue(
                    any(type(a).__name__ != "VirtualKeyAction" for a in legacy),
                    "对照失效：本机 pywinauto 行为已变，需重新评估本用例",
                )

    def test_letter_shortcuts_press_exactly_one_character(self):
        for keys, letter in (("ctrl+s", "s"), ("Ctrl+Shift+S", "s"), ("Alt+E", "e")):
            with self.subTest(keys=keys):
                _normalized, sequence = ui_actions._hotkey_sequence(keys)
                actions = self._parse(sequence)
                typed = [str(a).strip("<>").split()[-1] for a in actions
                         if type(a).__name__ != "VirtualKeyAction"]
                self.assertEqual(typed, [letter])

    def test_escaped_fill_text_types_only_characters(self):
        samples = [
            "a b", "100%", "%{F4}", "^a", "x~y", "(a)", "c+d", "a{b}", "{ }",
            "{}+^%~() 混合", "路径 C:\\Users\\测试 用户\\50%{done}.txt",
        ]
        for text in samples:
            with self.subTest(text=text):
                actions = self._parse(ui_actions._escape_for_keys(text))
                kinds = {type(a).__name__ for a in actions}
                self.assertNotIn("VirtualKeyAction", kinds, f"{text!r} 转义后仍触发组合键/回车")
                # 每个字符正好一个打字动作（空格、花括号都不能丢）
                self.assertEqual(len(actions), len(text))
        # 对照：不转义时确实会触发 Alt+F4 / 回车 / 丢空格
        self.assertTrue(
            any(type(a).__name__ == "VirtualKeyAction" and "F4" in str(a) for a in self._parse("%{F4}"))
        )
        self.assertEqual(
            len([a for a in self._parse("a b") if not isinstance(a, bool)]), 2, "对照失效：空格未丢"
        )


class HotkeyGateTests(unittest.TestCase):
    def test_validate_refuses_win_combo(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), patch.object(ui_actions, "win32process", proc), \
                patch.object(ui_actions, "psutil", _fake_psutil()):
            with self.assertRaises(ValueError) as ctx:
                ui_actions.validate("send_hotkey", {"keys": "win+e", "title": "记事本 - 测试.txt"})
        self.assertIn("Win", str(ctx.exception))

    def test_validate_passes_function_key_with_normalized_value(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), patch.object(ui_actions, "win32process", proc), \
                patch.object(ui_actions, "psutil", _fake_psutil()):
            label, value = ui_actions.validate("send_hotkey", {"keys": "Ctrl+F5", "title": "记事本 - 测试.txt"})
        self.assertEqual(value["normalized"], "ctrl+f5")
        self.assertIn("Ctrl+F5", label)

    def test_revalidate_refuses_tampered_normalized(self):
        # 确认数据里的规范化串与 keys 不一致 → 视为被改动，拒绝
        bad = {**VALUE, "keys": "Ctrl+S", "normalized": "ctrl+shift+s"}
        with self.assertRaises(ValueError) as ctx:
            self._revalidate_hotkey(bad)
        self.assertIn("不一致", str(ctx.exception))

    def _revalidate_hotkey(self, value):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), patch.object(ui_actions, "win32process", proc), \
                patch.object(ui_actions, "psutil", _fake_psutil()):
            return ui_actions.revalidate("send_hotkey", value)

    def test_revalidate_refuses_win_combo(self):
        with self.assertRaises(ValueError) as ctx:
            self._revalidate_hotkey({**VALUE, "keys": "win+r", "normalized": "r+win"})
        self.assertIn("黑名单", str(ctx.exception))

    def _execute(self, foreground, keys="Ctrl+F5", normalized="ctrl+f5"):
        gui, proc = _fake_win32(foreground=foreground)
        sent = []
        with patch.object(ui_actions, "win32gui", gui), patch.object(ui_actions, "win32process", proc), \
                patch.object(ui_actions, "psutil", _fake_psutil()), \
                patch("pywinauto.keyboard.send_keys", lambda seq: sent.append(seq)), \
                patch.object(ui_actions, "_capture_evidence", return_value={"ok": False}), \
                patch.object(ui_actions.time, "sleep", lambda _s: None), \
                patch.object(ui_actions.time, "monotonic", side_effect=[0.0, 99.0, 99.0, 99.0]):
            result = ui_actions.execute("send_hotkey", {**VALUE, "keys": keys, "normalized": normalized})
        return result, sent

    def test_execute_sends_real_sequence_when_target_is_foreground(self):
        result, sent = self._execute(foreground=HWND)
        self.assertEqual(sent, ["^{F5}"])
        self.assertIn("Ctrl+F5", result["summary"])

    def test_execute_refuses_when_another_window_is_foreground(self):
        with self.assertRaises(ValueError) as ctx:
            self._execute(foreground=99999)
        self.assertIn("不在前台", str(ctx.exception))

    def test_execute_refuses_win_combo_even_if_validation_was_bypassed(self):
        with self.assertRaises(ValueError) as ctx:
            self._execute(foreground=HWND, keys="win+e", normalized="e+win")
        self.assertIn("Win", str(ctx.exception))


class FillEscapeTests(unittest.TestCase):
    def _control(self):
        calls = []
        control = types.SimpleNamespace(
            iface_value=lambda: None,  # 无 ValuePattern → 走键盘回退
            set_focus=lambda: calls.append(("set_focus",)),
            type_keys=lambda text: calls.append(("type_keys", text)),
        )
        return control, calls

    def test_escape_for_keys(self):
        self.assertEqual(ui_actions._escape_for_keys("a b%{F4}"), "a{ }b{%}{{}F4{}}")
        self.assertEqual(ui_actions._escape_for_keys("^~()+"), "{^}{~}{(}{)}{+}")

    def test_fallback_types_escaped_text(self):
        control, calls = self._control()
        ui_actions._uia_fill_text(control, "50% {done} a+b")
        self.assertEqual(calls[0], ("set_focus",))
        self.assertEqual(calls[1], ("type_keys", "50{%}{ }{{}done{}}{ }a{+}b"))

    def test_fallback_refuses_enter_newline_tab_before_typing(self):
        for text in ("第一行\n第二行", "第一行\r\n第二行", "a\tb"):
            with self.subTest(text=text):
                control, calls = self._control()
                with self.assertRaises(ValueError) as ctx:
                    ui_actions._uia_fill_text(control, text)
                self.assertIn("已拒绝", str(ctx.exception))
                self.assertEqual(calls, [], "拒绝前不能有任何按键或聚焦动作")

    def test_value_pattern_path_still_accepts_multiline(self):
        calls = []

        class _Pattern:
            def SetValue(self, text):
                calls.append(("SetValue", text))

        control = types.SimpleNamespace(iface_value=lambda: _Pattern())
        ui_actions._uia_fill_text(control, "第一行\n第二行")
        self.assertEqual(calls, [("SetValue", "第一行\n第二行")])

    def test_readback_treats_line_break_variants_as_equal(self):
        # 真机实测（Win11 记事本）：写入 \n，读回是 \r。按字面比较会把所有
        # 多行填写判成「读回不一致」。
        for readback in ("第一行\n第二行", "第一行\r\n第二行", "第一行\r第二行", "  第一行\n第二行 \r\n"):
            with self.subTest(readback=readback):
                self.assertTrue(ui_actions._same_edit_text(readback, "第一行\n第二行"))
        self.assertFalse(ui_actions._same_edit_text("第一行第二行", "第一行\n第二行"),
                         "少了换行就是不一致")
        self.assertFalse(ui_actions._same_edit_text("第一行\n第三行", "第一行\n第二行"))


if __name__ == "__main__":
    unittest.main()
