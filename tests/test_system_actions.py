import os
import sys
import types
import unittest
from unittest.mock import patch

from app import actions, ai_client, capabilities, system_actions


APP = {
    "id": "a1b2c3d4e5f6",
    "name": "Example App",
    "target": "example.exe",
    "source": "user",
    "shortcut": r"C:\Users\me\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Example App.lnk",
    "target_path": r"C:\Program Files\Example\example.exe",
}


class FakeClipboard:
    def __init__(self, text=""):
        self.text = text
        self.opened = 0
        self.closed = 0
        self.writes = []

    def IsClipboardFormatAvailable(self, fmt):
        return fmt == 13 and bool(self.text)

    def GetClipboardData(self, fmt):
        if fmt != 13:
            raise RuntimeError("unexpected format")
        return self.text

    def OpenClipboard(self):
        self.opened += 1

    def CloseClipboard(self):
        self.closed += 1

    def EmptyClipboard(self):
        self.text = ""

    def SetClipboardText(self, text):
        self.text = text
        self.writes.append(text)


class SystemActionHelperTests(unittest.TestCase):
    def test_clipboard_text_validation_is_bounded_and_rejects_control_bytes(self):
        self.assertEqual(system_actions._validate_clipboard_text("a\r\nb\tc"), "a\r\nb\tc")
        with self.assertRaises(ValueError):
            system_actions._validate_clipboard_text("")
        with self.assertRaises(ValueError):
            system_actions._validate_clipboard_text("x" * 12001)
        with self.assertRaises(ValueError):
            system_actions._validate_clipboard_text("a\x00b")

    def test_start_menu_blocks_installers_and_shell_targets(self):
        for name in ("Uninstall Foo", "安装说明", "7-Zip Help", "Update Tool"):
            self.assertTrue(system_actions._blocked_shortcut(name))
        self.assertFalse(system_actions._blocked_shortcut("Canva"))
        self.assertTrue(system_actions._blocked_target("C:/Windows/System32/cmd.exe"))
        self.assertTrue(system_actions._blocked_target(r"C:\Users\me\AppData\Local\Temp\x.exe"))
        self.assertFalse(system_actions._blocked_target(r"C:\Program Files\Example\example.exe"))

    def test_list_filters_without_leaking_paths(self):
        records = [dict(APP), {
            "id": "bbbbbbbbbbbb", "name": "Other", "target": "other.exe",
            "source": "common", "shortcut": r"C:\x.lnk",
            "target_path": r"C:\Other\other.exe",
        }]
        with patch("app.system_actions._scan_start_menu", return_value=records):
            result = system_actions.list_start_menu_apps("example", 10)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["apps"][0]["id"], APP["id"])
        self.assertNotIn("shortcut", result["apps"][0])
        self.assertNotIn("target_path", result["apps"][0])


class ClipboardActionTests(unittest.TestCase):
    def test_read_only_returns_text_and_marks_truncation(self):
        text = "x" * (system_actions.CLIPBOARD_READ_MAX_CHARS + 5)
        fake = FakeClipboard(text)
        with patch.dict(sys.modules, {"win32clipboard": fake}):
            result = system_actions.read_clipboard()
        self.assertTrue(result["truncated"])
        self.assertEqual(result["chars"], len(text))
        self.assertEqual(len(result["text"]), system_actions.CLIPBOARD_READ_MAX_CHARS)
        self.assertEqual(fake.opened, 1)
        self.assertEqual(fake.closed, 1)

    def test_write_then_verify_uses_only_text(self):
        fake = FakeClipboard("old")
        with patch.dict(sys.modules, {"win32clipboard": fake}):
            label, value = system_actions.validate("clipboard_write", {"text": "new text"})
            self.assertIn("剪贴板", label)
            result = system_actions.execute("clipboard_write", value)
            ok, note = system_actions.verify("clipboard_write", value)
        self.assertEqual(fake.writes, ["new text"])
        self.assertIn("写入", result)
        self.assertTrue(ok)
        self.assertIn("一致", note)

    def test_read_clipboard_uses_readonly_runtime_permission(self):
        with patch("app.config.load", return_value={"permissions": {"allow_clipboard": False}}):
            with self.assertRaises(ValueError):
                ai_client.run_readonly_tool("clipboard_read", {})
        with patch("app.config.load", return_value={"permissions": {"allow_clipboard": True}}), patch(
            "app.system_actions.read_clipboard", return_value={"text": "hi"}
        ):
            self.assertEqual(ai_client.run_readonly_tool("clipboard_read", {})["text"], "hi")


class StartMenuActionTests(unittest.TestCase):
    def test_validate_and_revalidate_keep_shortcut_binding(self):
        with patch("app.system_actions._scan_start_menu", return_value=[dict(APP)]):
            label, value = system_actions.validate("start_menu_open", {"app_id": APP["id"]})
            self.assertIn(APP["target_path"], label)
            self.assertEqual(value["target_path"], APP["target_path"])
            label2, value2 = system_actions.revalidate("start_menu_open", value)
        self.assertEqual(value, value2)
        self.assertIn(APP["name"], label2)
        with patch("app.system_actions._scan_start_menu", return_value=[dict(APP)]):
            with self.assertRaises(ValueError):
                system_actions.revalidate(
                    "start_menu_open", dict(value, shortcut=r"C:\changed.lnk")
                )
            with self.assertRaises(ValueError):
                system_actions.revalidate(
                    "start_menu_open",
                    dict(value, target_path=r"C:\Program Files\Other\other.exe"),
                )

    def test_execute_requires_unchanged_shortcut_and_does_not_launch_in_test(self):
        with patch("app.system_actions._resolve_start_menu_app", return_value=dict(APP)), patch(
            "app.system_actions.os.startfile"
        ) as startfile:
            result = system_actions.execute(
                "start_menu_open", {"app_id": APP["id"], "shortcut": APP["shortcut"]}
            )
            startfile.assert_called_once_with(APP["shortcut"])
        self.assertIn(APP["name"], result)
        with patch("app.system_actions._resolve_start_menu_app", return_value=dict(APP)), patch(
            "app.system_actions.os.startfile"
        ) as startfile:
            with self.assertRaises(ValueError):
                system_actions.execute(
                    "start_menu_open", {"app_id": APP["id"], "shortcut": r"C:\changed.lnk"}
                )
            startfile.assert_not_called()
        with patch("app.system_actions._resolve_start_menu_app", return_value=dict(APP)), patch(
            "app.system_actions.os.startfile"
        ) as startfile:
            with self.assertRaises(ValueError):
                system_actions.execute(
                    "start_menu_open", {
                        "app_id": APP["id"],
                        "shortcut": APP["shortcut"],
                        "target_path": r"C:\Program Files\Other\other.exe",
                    },
                )
            startfile.assert_not_called()

    def test_list_runtime_permission_is_enforced(self):
        with patch(
            "app.config.load",
            return_value={"permissions": {"allow_start_menu_apps": False}},
        ):
            with self.assertRaises(ValueError):
                ai_client.run_readonly_tool("list_start_menu_apps", {})


class WindowActionTests(unittest.TestCase):
    def fake_gui(self, hwnd=123, visible=True, title="Test Window"):
        return types.SimpleNamespace(
            IsWindow=lambda handle: bool(handle),
            IsWindowVisible=lambda handle: visible,
            GetWindowText=lambda handle: title,
            GetClassName=lambda handle: "Chrome_WidgetWin_1",
        )

    def test_validate_uses_foreground_window_and_returns_bound_handle(self):
        with patch(
            "app.system_actions._window_info", return_value=(123, "Test Window")
        ):
            label, value = system_actions.validate(
                "window_control", {"target": "active", "action": "minimize"}
            )
        self.assertIn("Test Window", label)
        self.assertEqual(value["hwnd"], 123)

    def test_revalidate_keeps_handle_even_when_confirm_dialog_takes_focus(self):
        with patch.dict(sys.modules, {"win32gui": self.fake_gui()}), patch(
            "app.system_actions._window_info", return_value=(999, "确认对话框")
        ):
            _label, current = system_actions.revalidate(
                "window_control",
                {"target": "active", "action": "minimize", "hwnd": 123, "title": "Test"},
            )
        self.assertEqual(current["hwnd"], 123)

    def test_revalidate_and_execute_keep_confirmed_handle(self):
        value = {
            "target": "active", "action": "minimize", "hwnd": 123, "title": "Test Window",
        }
        with patch.dict(sys.modules, {"win32gui": self.fake_gui()}), patch(
            "app.system_actions._window_info", return_value=(123, "Test Window")
        ):
            label, current = system_actions.revalidate("window_control", value)
        self.assertIn("最小化", label)
        self.assertEqual(current["hwnd"], 123)
        with patch("app.system_actions._apply_window") as apply:
            result = system_actions.execute("window_control", current)
        apply.assert_called_once_with(123, "minimize")
        self.assertIn("最小化", result)

    def test_unknown_window_target_is_rejected(self):
        with self.assertRaises(ValueError):
            system_actions.validate(
                "window_control", {"target": "notepad.exe", "action": "minimize"}
            )


class MediaActionTests(unittest.TestCase):
    def test_validate_and_execute_success(self):
        label, value = system_actions.validate("media_control", {"action": "play_pause"})
        self.assertIn("播放", label)
        with patch("app.system_actions._media_session_call", return_value=True) as call:
            result = system_actions.execute("media_control", value)
        call.assert_called_once_with("play_pause")
        self.assertIn("播放", result)
        self.assertEqual(system_actions.verify("media_control", value)[0], True)

    def test_no_session_is_reported_not_faked(self):
        with patch("app.system_actions._media_session_call", return_value=False):
            with self.assertRaises(system_actions.SystemActionError):
                system_actions.execute("media_control", "next")

    def test_unknown_media_action_is_rejected(self):
        with self.assertRaises(ValueError):
            system_actions.validate("media_control", {"action": "stop"})


class SystemCapabilityTests(unittest.TestCase):
    def test_actions_are_registered_with_expected_risk(self):
        for name in ("clipboard_write", "start_menu_open", "window_control", "media_control"):
            self.assertIn(name, capabilities.action_names())
            self.assertIn(name, actions.ACTION_NAMES)
        self.assertTrue(capabilities.is_high_risk("clipboard_write"))
        self.assertTrue(capabilities.is_high_risk("start_menu_open"))
        self.assertFalse(capabilities.is_high_risk("window_control"))
        self.assertFalse(capabilities.is_high_risk("media_control"))
        names = {item["function"]["name"] for item in ai_client.TOOLS}
        self.assertIn("clipboard_read", names)
        self.assertIn("list_start_menu_apps", names)

    def test_each_system_permission_toggle_denies_its_action(self):
        cases = (
            ("clipboard_write", {"text": "hi"}, "allow_clipboard"),
            ("window_control", {"target": "active", "action": "minimize"}, "allow_window_control"),
            ("media_control", {"action": "play_pause"}, "allow_media_control"),
        )
        for name, arguments, key in cases:
            policy = capabilities.policy_from_config({"permissions": {key: False}})
            with self.assertRaises(capabilities.PermissionDenied):
                capabilities.validate(name, arguments, policy=policy)
        policy = capabilities.policy_from_config(
            {"permissions": {"allow_start_menu_apps": False}}
        )
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate("start_menu_open", {"app_id": APP["id"]}, policy=policy)

    def test_scope_labels_describe_system_targets(self):
        self.assertEqual(
            capabilities.scope_label("clipboard_write", {"text": "x"}), "clipboard:text"
        )
        self.assertEqual(
            capabilities.scope_label("start_menu_open", {"app_id": APP["id"]}),
            "app:start-menu",
        )
        self.assertEqual(
            capabilities.scope_label("window_control", {"action": "snap_left"}),
            "window:snap_left",
        )
        self.assertEqual(
            capabilities.scope_label("media_control", "play_pause"), "media:current"
        )


if __name__ == "__main__":
    unittest.main()
