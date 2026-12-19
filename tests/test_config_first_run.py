import json
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from app import config as cfg
from app.first_run import FirstRunDialog, should_show


class ConfigMigrationTests(unittest.TestCase):
    def test_migrate_config_adds_version_without_dropping_unknown_keys(self):
        old = {
            "schema_version": 1,
            "ai": {"model": "old-model"},
            "custom_section": {"keep": True},
        }
        migrated = cfg.migrate_config(old)
        self.assertEqual(migrated["schema_version"], cfg.CONFIG_SCHEMA_VERSION)
        self.assertEqual(migrated["custom_section"], {"keep": True})
        self.assertEqual(old["schema_version"], 1)

    def test_load_merges_new_defaults_into_old_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"ai": {"model": "legacy"}, "reminders": {"enabled": True}}, f)
            with patch.object(cfg, "CONFIG_PATH", path):
                loaded = cfg.load()
            self.assertEqual(loaded["schema_version"], cfg.CONFIG_SCHEMA_VERSION)
            self.assertFalse(loaded["reminders"]["daily_enabled"])
            self.assertEqual(loaded["reminders"]["daily_time"], "09:00")
            self.assertEqual(loaded["ai"]["model"], "legacy")

    def test_ensure_config_creates_once_and_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = os.path.join(tmp, "config.json")
            example_path = os.path.join(tmp, "config.example.json")
            with open(example_path, "w", encoding="utf-8") as f:
                json.dump({"schema_version": 2, "ai": {"model": "example"}}, f)
            with patch.object(cfg, "CONFIG_PATH", config_path), patch.object(
                cfg, "EXAMPLE_PATH", example_path
            ):
                first = cfg.ensure_config()
                self.assertEqual(first, config_path)
                with open(config_path, "w", encoding="utf-8") as f:
                    json.dump({"ai": {"model": "user"}}, f)
                second = cfg.ensure_config()
            self.assertIsNone(second)
            with open(config_path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["ai"]["model"], "user")

    def test_resource_resolves_pets(self):
        path = cfg.resource(os.path.join("pets", "xuegao", "pet.svg"))
        self.assertTrue(os.path.isfile(path))


class FirstRunDialogTests(unittest.TestCase):
    """v1.0.28：向导现在会写配置（能力档案），所有测试必须隔离到临时目录。

    以前这组测试只用临时文件测 should_show，`_start` 不写配置，所以没做隔离；
    现在 `_start` 会 cfg.save()，不隔离就会改到开发机上的真实 config.json。
    """

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_paths = (cfg.CONFIG_PATH, cfg.EXAMPLE_PATH, cfg.APP_DATA_DIR,
                          cfg.KEY_FILE, cfg.MEMORY_DB)
        cfg.CONFIG_PATH = os.path.join(self.tmp.name, "config.json")
        cfg.EXAMPLE_PATH = os.path.join(self.tmp.name, "config.example.json")
        cfg.APP_DATA_DIR = self.tmp.name
        cfg.KEY_FILE = os.path.join(self.tmp.name, "key.dat")
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        # 从一份空白配置起步，避免读到项目里的真实示例。
        with open(cfg.CONFIG_PATH, "w", encoding="utf-8") as handle:
            json.dump({}, handle)

    def tearDown(self):
        (cfg.CONFIG_PATH, cfg.EXAMPLE_PATH, cfg.APP_DATA_DIR,
         cfg.KEY_FILE, cfg.MEMORY_DB) = self.old_paths
        self.tmp.cleanup()

    def _dialog(self, audit=None):
        dialog = FirstRunDialog(audit=audit)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def _saved_config(self):
        with open(cfg.CONFIG_PATH, encoding="utf-8") as handle:
            return json.load(handle)

    def test_should_show_only_for_created_config(self):
        self.assertFalse(should_show(None))
        self.assertFalse(should_show(""))
        with tempfile.NamedTemporaryFile() as handle:
            self.assertTrue(should_show(handle.name))

    def test_default_profile_is_assistant(self):
        dialog = self._dialog()
        self.assertEqual(dialog.selected_profile(), "assistant")
        self.assertEqual(dialog.suggested_task(), "打开记事本")

    def test_empty_key_is_skipped_but_the_profile_is_saved(self):
        dialog = self._dialog()
        with patch("app.first_run.cfg.save_protected_key") as save:
            dialog._start()
            save.assert_not_called()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertIn("档案已应用", dialog.status.text())
        saved = self._saved_config()
        self.assertTrue(saved["system"]["enable_voice_input"])
        self.assertTrue(saved["permissions"]["allow_ui_click"])
        self.assertFalse(saved["permissions"]["allow_mouse_click"])

    def test_key_is_saved_and_cleared(self):
        dialog = self._dialog()
        dialog.key_edit.setText("sk-test")
        with patch(
            "app.first_run.cfg.save_protected_key", return_value="key.dat"
        ) as save, patch("app.data_notice.confirm_notice", return_value=True) as notice:
            dialog._start()
            notice.assert_called_once()
            save.assert_called_once_with("sk-test")
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.key_edit.text(), "")
        self.assertIn("DPAPI", dialog.status.text())
        # v1.0.37：确认后写入数据去向确认标记
        self.assertEqual(self._saved_config()["ai"]["data_notice_ack"], "deepseek")

    def test_key_not_saved_when_data_notice_declined(self):
        dialog = self._dialog()
        dialog.key_edit.setText("sk-test")
        with patch("app.first_run.cfg.save_protected_key") as save, \
             patch("app.data_notice.confirm_notice", return_value=False):
            dialog._start()
            save.assert_not_called()
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertIn("未确认数据去向", dialog.status.text())

    def test_key_save_failure_keeps_dialog_open(self):
        dialog = self._dialog()
        dialog.key_edit.setText("sk-test")
        with patch(
            "app.first_run.cfg.save_protected_key", side_effect=OSError("denied")
        ), patch("app.data_notice.confirm_notice", return_value=True), \
             patch("app.first_run.QMessageBox.warning") as warning:
            dialog._start()
            warning.assert_called_once()
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_config_save_failure_keeps_dialog_open(self):
        dialog = self._dialog()
        with patch.object(cfg, "save", side_effect=OSError("disk full")), \
             patch("app.first_run.QMessageBox.warning") as warning:
            dialog._start()
            warning.assert_called_once()
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_full_profile_is_written_and_audited(self):
        audited = []
        dialog = self._dialog(audit=audited.append)
        index = dialog.profile_combo.findData("full")
        dialog.profile_combo.setCurrentIndex(index)
        with patch("app.first_run.cfg.save_protected_key") as save:
            dialog._start()
            save.assert_not_called()
        saved = self._saved_config()["permissions"]
        self.assertTrue(saved["allow_ui_click"])
        self.assertTrue(saved["allow_ui_fill"])
        self.assertTrue(saved["allow_send_hotkey"])
        self.assertTrue(saved["allow_mouse_click"])
        self.assertTrue(saved["allow_delegate_gui"])
        # 三档都不碰的高风险项保持原样（空白配置的缺省）。
        self.assertFalse(saved["allow_browser"])
        self.assertFalse(saved["allow_all_once"])
        self.assertFalse(saved["allow_qq_mail"])
        self.assertTrue(audited and "允许坐标点击" in audited[0], audited)
        self.assertEqual(dialog.suggested_task(), "打开记事本")

    def test_ask_profile_keeps_voice_and_ui_off(self):
        dialog = self._dialog()
        dialog.profile_combo.setCurrentIndex(dialog.profile_combo.findData("ask"))
        dialog._start()
        saved = self._saved_config()
        self.assertFalse(saved["system"]["enable_voice_input"])
        for key in ("allow_ui_click", "allow_ui_select", "allow_ui_fill",
                    "allow_send_hotkey", "allow_mouse_click", "allow_delegate_gui"):
            self.assertFalse(saved["permissions"][key], key)
        self.assertEqual(dialog.suggested_task(), "")

    def test_audit_failure_does_not_block_a_saved_profile(self):
        def boom(_detail):
            raise RuntimeError("memory db locked")

        dialog = self._dialog(audit=boom)
        dialog._start()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertTrue(self._saved_config()["permissions"]["allow_ui_click"])

    def test_unchanged_profile_writes_no_audit(self):
        # 已经是助手档时再点一次「开始使用」：没有权限变化，不该记一条空审计。
        dialog = self._dialog(audit=[])
        dialog._start()
        dialog2 = self._dialog(audit=[])
        audited = dialog2.audit
        dialog2._start()
        self.assertEqual(audited, [])


class FirstRunWiringTests(unittest.TestCase):
    """v1.0.28：向导选完档位后，主程序要立刻让各组件用上新配置。"""

    def test_main_applies_the_profile_after_the_wizard(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "main.py")
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("FirstRunDialog(pet, audit=", source)
        self.assertIn("chat.apply_config(fresh)", source)
        self.assertIn("voice_bar.set_enabled(", source)
        self.assertIn("trust.new_session_store(fresh)", source)
        self.assertIn("chat.prefill(task)", source)
        self.assertIn('chat.log_audit_event("permission_change"', source)


if __name__ == "__main__":
    unittest.main()
