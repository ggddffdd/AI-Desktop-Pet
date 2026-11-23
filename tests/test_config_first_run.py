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
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_should_show_only_for_created_config(self):
        self.assertFalse(should_show(None))
        self.assertFalse(should_show(""))
        with tempfile.NamedTemporaryFile() as handle:
            self.assertTrue(should_show(handle.name))

    def test_empty_key_is_skipped_without_writing(self):
        dialog = FirstRunDialog()
        try:
            with patch("app.first_run.cfg.save_protected_key") as save:
                dialog._start()
                save.assert_not_called()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertIn("已跳过", dialog.status.text())
        finally:
            dialog.deleteLater()

    def test_key_is_saved_and_cleared(self):
        dialog = FirstRunDialog()
        try:
            dialog.key_edit.setText("sk-test")
            with patch(
                "app.first_run.cfg.save_protected_key", return_value="key.dat"
            ) as save:
                dialog._start()
                save.assert_called_once_with("sk-test")
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertEqual(dialog.key_edit.text(), "")
            self.assertIn("DPAPI", dialog.status.text())
        finally:
            dialog.deleteLater()

    def test_save_failure_keeps_dialog_open(self):
        dialog = FirstRunDialog()
        try:
            dialog.key_edit.setText("sk-test")
            with patch(
                "app.first_run.cfg.save_protected_key", side_effect=OSError("denied")
            ), patch("app.first_run.QMessageBox.warning") as warning:
                dialog._start()
                warning.assert_called_once()
            self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
        finally:
            dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
