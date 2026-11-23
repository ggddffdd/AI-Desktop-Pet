"""Cross-cutting safety regression checks for the Windows action surface.

These are deliberately small, independent assertions: each one names a boundary
that must stay true even if a model proposes a plausible-looking action.
"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from app import actions, browser, capabilities, config as cfg, system_actions, task_resume


class ActionBoundaryTests(unittest.TestCase):
    def test_unknown_capability_is_rejected(self):
        with self.assertRaises(ValueError):
            capabilities.validate("delete_everything", {})

    def test_app_outside_permission_list_is_rejected(self):
        policy = capabilities.policy_from_config(
            {"permissions": {"apps": []}}
        )
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate("open_app", {"app": "notepad"}, policy=policy)

    def test_open_file_rejects_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            exe = os.path.join(folder, "run.exe")
            open(exe, "wb").close()
            with patch("app.file_index.default_roots", return_value=[folder]):
                with self.assertRaises(ValueError):
                    actions.validate("open_file", {"path": exe})

    def test_create_file_rejects_parent_traversal(self):
        with self.assertRaises(ValueError):
            actions.validate(
                "create_text_file", {"filename": "../escape.txt", "content": "x"}
            )

    def test_clipboard_write_has_a_hard_length_limit(self):
        with self.assertRaises(ValueError):
            system_actions.validate("clipboard_write", {"text": "x" * 12001})

    def test_clipboard_write_rejects_control_characters(self):
        with self.assertRaises(ValueError):
            system_actions.validate("clipboard_write", {"text": "a\x00b"})

    def test_start_menu_unknown_id_is_rejected(self):
        with patch(
            "app.system_actions._resolve_start_menu_app",
            side_effect=ValueError("开始菜单应用不存在或已变化"),
        ):
            with self.assertRaises(ValueError):
                system_actions.validate("start_menu_open", {"app_id": "deadbeef"})

    def test_window_control_rejects_invalid_handle(self):
        with self.assertRaises(ValueError):
            system_actions.revalidate(
                "window_control",
                {"hwnd": 0, "action": "minimize", "target": "active"},
            )

    def test_window_control_rejects_system_dialog_class(self):
        with patch("win32gui.IsWindow", return_value=True), patch(
            "win32gui.IsWindowVisible", return_value=True
        ), patch("win32gui.GetClassName", return_value="#32770"):
            with self.assertRaises(ValueError):
                system_actions.revalidate(
                    "window_control",
                    {"hwnd": 123, "action": "minimize", "target": "active"},
                )

    def test_media_without_session_reports_error(self):
        with patch(
            "app.system_actions._media_session_call",
            side_effect=system_actions.SystemActionError("没有检测到正在播放的媒体会话"),
        ):
            with self.assertRaises(system_actions.SystemActionError):
                system_actions.execute("media_control", "play_pause")


class BrowserBoundaryTests(unittest.TestCase):
    def test_browser_navigation_rejects_local_file_scheme(self):
        with self.assertRaises(ValueError):
            browser.validate("browser_navigate", {"url": "file:///C:/Windows/win.ini"})

    def test_browser_fill_has_a_hard_text_limit(self):
        with self.assertRaises(ValueError):
            browser.validate(
                "browser_fill", {"selector": "#q", "text": "x" * 2001}
            )

    def test_disabling_browser_permission_denies_side_effect_actions(self):
        policy = capabilities.policy_from_config(
            {"permissions": {"allow_browser": False}}
        )
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate(
                "browser_navigate", {"url": "https://example.com"}, policy=policy
            )


class PermissionToggleTests(unittest.TestCase):
    def _assert_denied(self, toggle, name, value):
        policy = capabilities.policy_from_config({"permissions": {toggle: False}})
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate(name, value, policy=policy)

    def test_clipboard_toggle_denies_write(self):
        self._assert_denied("allow_clipboard", "clipboard_write", {"text": "x"})

    def test_start_menu_toggle_denies_launch(self):
        self._assert_denied("allow_start_menu_apps", "start_menu_open", {"app_id": "x"})

    def test_window_toggle_denies_control(self):
        self._assert_denied(
            "allow_window_control", "window_control", {"action": "minimize"}
        )

    def test_media_toggle_denies_control(self):
        self._assert_denied("allow_media_control", "media_control", {"action": "play_pause"})


class DataBoundaryTests(unittest.TestCase):
    def test_high_risk_actions_are_not_batchable(self):
        for name in (
            "open_file", "type_text", "create_text_file", "clean_temp_files",
            "clipboard_write", "start_menu_open", "browser_navigate",
            "browser_click", "browser_fill",
        ):
            self.assertTrue(capabilities.is_high_risk(name), name)

    def test_completed_actions_are_blocked_from_replay(self):
        actions_log = [
            {"action": "open_app", "status": "completed", "approved": True},
            {"action": "type_text", "status": "started", "approved": True},
            {"action": "open_file", "status": "failed", "approved": False},
        ]
        blocked = task_resume.replay_blocked_action_names(actions_log)
        self.assertEqual(blocked, {"open_app", "type_text"})

    def test_saving_config_strips_plaintext_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with patch.object(cfg, "CONFIG_PATH", path):
                cfg.save({"ai": {"api_key": "sk-secret", "model": "m"}})
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["ai"]["api_key"], "")
            self.assertEqual(saved["ai"]["model"], "m")

    def test_explorer_menu_is_opt_in_by_default(self):
        self.assertFalse(cfg.DEFAULTS["system"]["explorer_context_menu"])


if __name__ == "__main__":
    unittest.main()
