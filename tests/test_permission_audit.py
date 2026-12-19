import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import capabilities, config as cfg, permission_audit
from app.chat_panel import ChatPanel

_TIMING_TMP = None
_OLD_TIMING_ENV = None


def setUpModule():
    """v1.0.35：本模块会触发 _on_action_requested 的拒绝路径 → resolve_action 收尾计时；
    把 PET_TIMINGS_DIR 指到临时目录，避免往真实 %LOCALAPPDATA% 写计时记录。"""
    global _TIMING_TMP, _OLD_TIMING_ENV
    _OLD_TIMING_ENV = os.environ.get("PET_TIMINGS_DIR")
    _TIMING_TMP = tempfile.TemporaryDirectory(prefix="pet_timing_test_")
    os.environ["PET_TIMINGS_DIR"] = _TIMING_TMP.name


def tearDownModule():
    global _TIMING_TMP, _OLD_TIMING_ENV
    if _OLD_TIMING_ENV is None:
        os.environ.pop("PET_TIMINGS_DIR", None)
    else:
        os.environ["PET_TIMINGS_DIR"] = _OLD_TIMING_ENV
    if _TIMING_TMP is not None:
        _TIMING_TMP.cleanup()
        _TIMING_TMP = None


class PermissionAuditHelperTests(unittest.TestCase):
    def test_diff_reports_scope_changes(self):
        old = {
            "apps": ["notepad", "paint"],
            "web_domains": ["example.com"],
            "allow_open_file": True,
            "allow_file_write": True,
            "allow_temp_cleanup": True,
            "allow_browser": True,
        }
        new = {
            "apps": ["notepad", "calculator"],
            "web_domains": ["docs.example.com"],
            "allow_open_file": False,
            "allow_file_write": True,
            "allow_temp_cleanup": False,
            "allow_browser": False,
        }
        changes = permission_audit.diff(old, new)
        text = permission_audit.format_change(changes)
        self.assertIn("应用新增：calculator", text)
        self.assertIn("应用移除：paint", text)
        self.assertIn("网站新增：docs.example.com", text)
        self.assertIn("网站移除：example.com", text)
        self.assertIn("允许打开本地文件：关", text)
        self.assertIn("允许清理临时文件：关", text)
        self.assertIn("允许操作独立 Edge 浏览器：关", text)

    def test_system_action_toggles_are_audited(self):
        old = {
            "allow_clipboard": True,
            "allow_start_menu_apps": True,
            "allow_window_control": True,
            "allow_media_control": True,
        }
        new = {
            "allow_clipboard": False,
            "allow_start_menu_apps": False,
            "allow_window_control": False,
            "allow_media_control": False,
        }
        text = permission_audit.format_change(permission_audit.diff(old, new))
        self.assertIn("允许读写剪贴板：关", text)
        self.assertIn("允许列出并启动开始菜单应用：关", text)
        self.assertIn("允许控制窗口：关", text)
        self.assertIn("允许控制媒体播放：关", text)

    def test_identical_permissions_have_no_change(self):
        permissions = {
            "apps": ["notepad"],
            "web_domains": ["example.com"],
            "allow_open_file": True,
            "allow_file_write": True,
            "allow_temp_cleanup": True,
            "allow_browser": True,
        }
        self.assertEqual(permission_audit.diff(permissions, permissions), [])

    def test_scope_rejections_are_distinct_from_parameter_errors(self):
        policy = capabilities.policy_from_config({
            "permissions": {"apps": ["notepad"], "web_domains": ["example.com"]}
        })
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate("open_app", {"app": "calculator"}, policy=policy)
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.validate(
                "open_website", {"url": "https://other.example"}, policy=policy
            )
        with self.assertRaises(ValueError) as context:
            capabilities.validate("not_a_tool", {}, policy=policy)
        self.assertNotIsInstance(context.exception, capabilities.PermissionDenied)


class ChatPermissionDenialAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_scope_denial_is_written_to_audit(self):
        with tempfile.TemporaryDirectory() as folder:
            old_db = cfg.MEMORY_DB
            cfg.MEMORY_DB = os.path.join(folder, "memory.db")
            chat = ChatPanel({
                "ai": {},
                "agent": {},
                "permissions": {"apps": ["notepad"], "web_domains": []},
                "system": {"enable_env_awareness": False},
            })
            try:
                chat._on_action_requested("req-1", "open_app", {"app": "calculator"})
                rows = chat.memory.audit_rows()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["action"], "permission_denied")
                self.assertIn("calculator", rows[0]["detail"])
                self.assertFalse(rows[0]["approved"])
                self.assertEqual(rows[0]["result"], "请求未进入确认")
            finally:
                chat.shutdown()
                self.app.processEvents()
                cfg.MEMORY_DB = old_db

    def test_bad_arguments_are_written_as_action_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            old_db = cfg.MEMORY_DB
            cfg.MEMORY_DB = os.path.join(folder, "memory.db")
            chat = ChatPanel({
                "ai": {},
                "agent": {},
                "permissions": {},
                "system": {"enable_env_awareness": False},
            })
            try:
                chat._on_action_requested("req-2", "not_a_tool", {})
                rows = chat.memory.audit_rows()
                self.assertEqual(rows[0]["action"], "action_rejected")
                self.assertIn("不支持此操作", rows[0]["detail"])
            finally:
                chat.shutdown()
                self.app.processEvents()
                cfg.MEMORY_DB = old_db


if __name__ == "__main__":
    unittest.main()
