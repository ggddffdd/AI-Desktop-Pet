import json
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog
from PySide6.QtCore import QTime

from app import autostart, config as cfg
from app.settings_panel import SettingsPanel, parse_web_domains


class _Pet:
    pet_size = 136
    opacity = 0.92
    always_on_top = True
    hotkey_ok = True
    pet_name = "xuegao"

    def apply_hotkey(self, value):
        self.hotkey = value
        return True, "已注册"

    def apply_appearance(self, **kwargs):
        self.appearance = kwargs

    def apply_skin(self, name):
        self.pet_name = name
        return True


class _Chat:
    def __init__(self):
        self.audit_events = []

    def apply_config(self, value):
        self.config = value

    def log_audit_event(self, action, detail="", approved=False, result=""):
        self.audit_events.append((action, detail, approved, result))
        return True


class _Voice:
    def set_enabled(self, value):
        self.enabled = value

    def set_always_on_top(self, value):
        self.always_on_top = bool(value)


class _Watcher:
    def __init__(self):
        self.enabled = True

    def set_enabled(self, value):
        self.enabled = bool(value)


class SettingsPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_paths = (cfg.CONFIG_PATH, cfg.APP_DATA_DIR, cfg.KEY_FILE, cfg.MEMORY_DB)
        cfg.CONFIG_PATH = os.path.join(self.tmp.name, "config.json")
        cfg.APP_DATA_DIR = self.tmp.name
        cfg.KEY_FILE = os.path.join(self.tmp.name, "key.dat")
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.pet = _Pet()
        self.chat = _Chat()
        self.voice = _Voice()
        self.watcher = _Watcher()
        # Registry state is covered separately; keep this test independent of
        # whatever is currently installed on the developer's machine.
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel = SettingsPanel(
                self.pet, self.chat, self.voice, fullscreen_watcher=self.watcher
            )

    def _reload_panel_with_config(self):
        """先落盘当前面板配置，再重开面板（_load 会 cfg.load() 重读），返回新面板。"""
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel._save()
        self.panel.deleteLater()
        self.app.processEvents()
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel2 = SettingsPanel(
                self.pet, self.chat, self.voice, fullscreen_watcher=self.watcher
            )
        return panel2

    def test_managed_browser_switch_roundtrip(self):
        """v0.50.1：勾选 → 落盘 → 重开面板 → 控件仍显示勾上（防 _load 失明）。"""
        self.panel.allow_browser_check.setChecked(True)
        panel2 = self._reload_panel_with_config()
        try:
            self.assertTrue(panel2.allow_browser_check.isChecked())
        finally:
            panel2.deleteLater()
            self.app.processEvents()

    def tearDown(self):
        self.panel.deleteLater()
        self.app.processEvents()
        cfg.CONFIG_PATH, cfg.APP_DATA_DIR, cfg.KEY_FILE, cfg.MEMORY_DB = self.old_paths
        self.tmp.cleanup()

    def test_loads_current_values(self):
        self.assertEqual(self.panel.tabs.count(), 6)
        self.assertEqual(self.panel.model_combo.currentText(), "deepseek-chat")
        self.assertEqual(self.panel.size_spin.value(), 136)
        self.assertTrue(self.panel.stream_check.isChecked())
        self.assertEqual(self.panel.proxy_edit.text(), "")
        self.assertEqual(self.panel.hotkey_edit.text(), "ctrl+alt+q")
        self.assertTrue(self.panel.auto_hide_fullscreen_check.isChecked())

    def test_save_applies_and_never_writes_api_key(self):
        self.panel.opacity_spin.setValue(0.88)
        self.panel.size_spin.setValue(144)
        self.panel.always_on_top_check.setChecked(False)
        self.panel.voice_check.setChecked(True)
        self.panel.env_check.setChecked(False)
        self.panel.proxy_edit.setText("system")
        self.panel.auto_hide_fullscreen_check.setChecked(False)
        self.panel.currency_combo.setCurrentText("CNY")
        self.panel.price_hit_spin.setValue(0.02)
        self.panel.price_miss_spin.setValue(1.0)
        self.panel.price_output_spin.setValue(4.0)
        self.panel.request_budget_spin.setValue(0.1)
        self.panel.session_budget_spin.setValue(2.0)
        # Do not touch the real registry from a unit test.
        self.panel.autostart_check.setChecked(autostart.is_enabled())
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel._save()

        self.assertEqual(self.panel.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(self.pet.appearance["size"], 144)
        self.assertAlmostEqual(self.pet.appearance["opacity"], 0.88, places=2)
        self.assertFalse(self.pet.appearance["always_on_top"])
        self.assertTrue(self.voice.enabled)
        self.assertFalse(self.voice.always_on_top)
        self.assertEqual(self.chat.config["pet"]["size"], 144)
        self.assertFalse(
            any(event[0] == "permission_change" for event in self.chat.audit_events)
        )

        with open(cfg.CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["ai"]["api_key"], "")
        self.assertEqual(saved["pet"]["size"], 144)
        self.assertAlmostEqual(saved["pet"]["opacity"], 0.88, places=2)
        self.assertFalse(saved["pet"]["always_on_top"])
        self.assertTrue(saved["system"]["enable_voice_input"])
        self.assertEqual(saved["system"]["tts_voice"], "tide")
        self.assertFalse(saved["system"]["enable_env_awareness"])
        self.assertEqual(saved["ai"]["proxy"], "system")
        self.assertEqual(saved["ai"]["pricing"]["currency"], "CNY")
        self.assertAlmostEqual(saved["ai"]["pricing"]["input_cache_miss"], 1.0)
        self.assertAlmostEqual(saved["ai"]["request_budget"], 0.1)
        self.assertIn("stream", saved["ai"])
        self.assertFalse(saved["system"]["auto_hide_fullscreen"])
        self.assertFalse(saved["system"]["explorer_context_menu"])
        self.assertFalse(self.watcher.enabled)

    def test_reminder_settings_save_and_control_enabled_state(self):
        self.panel.reminders_check.setChecked(True)
        self.panel.battery_threshold_spin.setValue(25)
        self.panel.disk_reminder_check.setChecked(False)
        self.panel.disk_threshold_spin.setValue(20)
        self.panel.reminder_cooldown_spin.setValue(45)
        self.assertFalse(self.panel.disk_threshold_spin.isEnabled())
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel._save()
        with open(cfg.CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertTrue(saved["reminders"]["enabled"])
        self.assertEqual(saved["reminders"]["battery_threshold"], 25)
        self.assertFalse(saved["reminders"]["disk_enabled"])
        self.assertEqual(saved["reminders"]["disk_threshold_gb"], 20)
        self.assertEqual(saved["reminders"]["cooldown_minutes"], 45)

    def test_explorer_toggle_registers_and_saves(self):
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            with patch(
                "app.settings_panel.explorer_menu.enable", return_value=(True, "ok")
            ) as enable:
                self.panel.explorer_check.setChecked(True)
                self.panel._save()
        enable.assert_called_once()
        with open(cfg.CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertTrue(saved["system"]["explorer_context_menu"])

    def test_permissions_load_and_save(self):
        self.assertEqual(self.panel.tabs.count(), 6)
        self.assertTrue(self.panel.allow_temp_cleanup_check.isChecked())
        self.assertFalse(self.panel.allow_end_process_check.isChecked())
        self.assertFalse(self.panel.allow_toggle_startup_check.isChecked())
        self.assertFalse(self.panel.allow_network_repair_check.isChecked())
        self.assertTrue(self.panel.allow_rebuild_index_check.isChecked())
        self.assertTrue(self.panel.allow_read_ui_tree_check.isChecked())
        self.assertTrue(self.panel.allow_diagnose_uia_check.isChecked())
        self.assertTrue(self.panel.allow_ui_read_control_check.isChecked())
        self.assertFalse(self.panel.allow_ui_fill_check.isChecked())
        self.assertTrue(self.panel.allow_delegate_cli_check.isChecked())
        self.assertFalse(self.panel.allow_delegate_gui_check.isChecked())
        # v0.50.1：受管 Edge 开关回归权限页，默认关、可开启。
        self.assertFalse(self.panel.allow_browser_check.isChecked())
        self.assertFalse(self.panel.daily_reminder_check.isChecked())
        self.assertEqual(self.panel.daily_time_edit.time().toString("HH:mm"), "09:00")

        self.panel.allow_temp_cleanup_check.setChecked(False)
        self.panel.allow_end_process_check.setChecked(True)
        self.panel.allow_network_repair_check.setChecked(True)
        self.panel.allow_ui_fill_check.setChecked(True)
        self.panel.allow_delegate_gui_check.setChecked(True)
        self.panel.allow_browser_check.setChecked(True)
        self.panel.daily_reminder_check.setChecked(True)
        self.panel.daily_time_edit.setTime(QTime(8, 30))
        self.panel.daily_message_edit.setText("查看今日计划")
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel._save()

        with open(cfg.CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertFalse(saved["permissions"]["allow_temp_cleanup"])
        self.assertTrue(saved["permissions"]["allow_end_process"])
        self.assertTrue(saved["permissions"]["allow_network_repair"])
        self.assertTrue(saved["permissions"]["allow_ui_fill"])
        self.assertTrue(saved["permissions"]["allow_delegate_gui"])
        # v0.50.1：受管 Edge 开关回权限页，勾上保存为开。
        self.assertTrue(saved["permissions"]["allow_browser"])
        self.assertTrue(saved["reminders"]["daily_enabled"])
        self.assertEqual(saved["reminders"]["daily_time"], "08:30")
        self.assertEqual(saved["reminders"]["daily_message"], "查看今日计划")
        self.assertEqual(self.chat.config["permissions"], saved["permissions"])
        permission_events = [
            event for event in self.chat.audit_events
            if event[0] == "permission_change"
        ]
        self.assertEqual(len(permission_events), 1)
        self.assertIn("允许清理临时文件：关", permission_events[0][1])
        self.assertIn("允许结束占用进程：开", permission_events[0][1])
        self.assertIn("允许修复网络：开", permission_events[0][1])
        self.assertIn("允许填写软件输入框：开", permission_events[0][1])

    def test_managed_browser_switch_wired_to_gate(self):
        """v0.50.1 回归锁：受管 Edge 开关回权限页且真的喂进能力闸门。

        病灶：v0.30.0 收口撤了 allow_browser_check，但 v0.44 起受管 Edge
        能力回归——「打开网页」在界面上永远开不了，小伴只能报权限不允许。
        """
        import inspect
        from app import capabilities
        # 控件存在且加载了配置值
        self.panel.allow_browser_check.setChecked(True)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel._save()
        with open(cfg.CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertTrue(saved["permissions"]["allow_browser"])
        # 闸门真的吃这个配置：开 → browser_navigate 过闸；关 → 抛权限拒绝
        from app.capabilities import PermissionDenied
        policy = capabilities.policy_from_config(saved)
        policy.check_toggle("browser_navigate")  # 不抛即通过
        policy.check("browser_click", {})  # check() 闸也必须吃配置（不抛即通过）
        denied = capabilities.policy_from_config(
            {"permissions": {"allow_browser": False}}
        )
        with self.assertRaises(PermissionDenied):
            denied.check_toggle("browser_navigate")
        with self.assertRaises(PermissionDenied):
            denied.check("browser_click", {})

    def test_parse_web_domains_rejects_urls_and_paths(self):
        self.assertEqual(
            parse_web_domains("Example.com, *.docs.example.com；foo.example.com"),
            ["example.com", "docs.example.com", "foo.example.com"],
        )
        for invalid in ("https://example.com", "example.com/path", "example.com:443", "bad..com"):
            with self.assertRaises(ValueError):
                parse_web_domains(invalid)

    def test_hotkey_conflict_does_not_save_partial_settings(self):
        old_hotkey = self.panel.hotkey_edit.text()
        self.panel.hotkey_edit.setText("ctrl+alt+w")
        self.pet.apply_hotkey = lambda value: (False, "已被其他软件占用")

        with patch("app.settings_panel.QMessageBox.warning") as warning:
            self.panel._save()

        warning.assert_called_once()
        self.assertEqual(self.panel.hotkey_edit.text(), old_hotkey)
        self.assertFalse(os.path.exists(cfg.CONFIG_PATH))


    def test_proactive_controls_follow_master_switch(self):
        self.panel.proactive_check.setChecked(False)
        self.assertFalse(self.panel.proactive_clipboard_check.isEnabled())
        self.assertFalse(self.panel.proactive_drop_check.isEnabled())
        self.panel.proactive_check.setChecked(True)
        self.assertTrue(self.panel.proactive_clipboard_check.isEnabled())
        self.assertTrue(self.panel.proactive_drop_check.isEnabled())

    def test_proactive_settings_roundtrip(self):
        self.panel.proactive_check.setChecked(True)
        self.panel.proactive_clipboard_check.setChecked(False)
        self.panel.proactive_cooldown_spin.setValue(120)
        self.panel.autostart_check.setChecked(autostart.is_enabled())
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel._save()
        with open(cfg.CONFIG_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertTrue(data["proactive"]["enabled"])
        self.assertFalse(data["proactive"]["clipboard"])
        self.assertTrue(data["proactive"]["file_drop"])
        self.assertEqual(data["proactive"]["cooldown_seconds"], 120)

    def test_all_once_lesson_is_visible_in_permissions_tab(self):
        text = self.panel.all_once_lesson_label.text()
        self.assertIn("设置 → 权限 → 工作流", text)
        self.assertIn("默认关闭", text)
        self.assertIn("整条授权，执行前仍复核目标", text)
        self.assertIn("执行方式", text)
        self.assertIn("T3", text)
        self.assertIn("low_only", text)
        self.assertIn("紧急刹车", text)

    def test_all_once_lesson_survives_save_and_toggle(self):
        lesson = self.panel.all_once_lesson_label.text()
        self.assertFalse(self.panel.allow_all_once_check.isChecked())
        self.panel.allow_all_once_check.setChecked(True)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel._save()
        with open(cfg.CONFIG_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertTrue(data["permissions"]["allow_all_once"])
        self.assertEqual(self.panel.all_once_lesson_label.text(), lesson)

    def test_background_queue_lesson_is_visible_and_honest(self):
        text = self.panel.background_lesson_label.text()
        self.assertIn("① 开启", text)
        self.assertIn("② 添加", text)
        self.assertIn("③ 验证", text)
        self.assertIn("任务记录 → 定时任务", text)
        guard = self.panel.background_guard_label.text()
        self.assertIn("默认只提醒", guard)
        self.assertIn("不自动点确认", guard)
        self.assertIn("高风险步骤仍逐项确认", guard)
        self.assertIn("错过时间默认不补跑", guard)
        self.assertFalse(self.panel.background_resume_check.isChecked())

    def test_background_queue_settings_roundtrip_and_apply(self):
        class _Scheduler:
            def __init__(self):
                self.applied = []

            def apply_config(self, config):
                self.applied.append(config)

        scheduler = _Scheduler()
        panel = SettingsPanel(
            self.pet, self.chat, self.voice, fullscreen_watcher=self.watcher,
            scheduler=scheduler,
        )
        self.addCleanup(panel.close)
        panel.background_check.setChecked(True)
        panel.background_resume_check.setChecked(True)
        panel.background_interval_spin.setValue(45)
        panel.background_missed_combo.setCurrentIndex(1)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel._save()
        with open(cfg.CONFIG_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        bg = data["background"]
        self.assertTrue(bg["enabled"])
        self.assertTrue(bg["allow_resume"])
        self.assertEqual(bg["check_interval_seconds"], 45)
        self.assertEqual(bg["missed_policy"], "latest")
        self.assertEqual(len(scheduler.applied), 1)
        self.assertTrue(scheduler.applied[0]["background"]["enabled"])

    def test_delegate_cli_setting_roundtrip_and_reconfigure(self):
        reconfigured = []
        panel = SettingsPanel(
            self.pet, self.chat, self.voice, fullscreen_watcher=self.watcher,
            delegate_reconfigure=lambda config: reconfigured.append(config),
        )
        self.addCleanup(panel.close)
        self.assertTrue(panel.allow_delegate_cli_check.isChecked())
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel._save()
        with open(cfg.CONFIG_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertTrue(data["permissions"]["allow_delegate_cli"])
        self.assertEqual(len(reconfigured), 1)
        self.assertTrue(reconfigured[0]["permissions"]["allow_delegate_cli"])
        # 再存一次"关"：开关的两个方向都要真实落盘，不能被硬编码值遮蔽。
        panel.allow_delegate_cli_check.setChecked(False)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel._save()
        with open(cfg.CONFIG_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertFalse(data["permissions"]["allow_delegate_cli"])
        self.assertEqual(len(reconfigured), 2)
        self.assertFalse(reconfigured[1]["permissions"]["allow_delegate_cli"])

    def test_delegate_lesson_is_visible(self):
        panel = SettingsPanel(
            self.pet, self.chat, self.voice, fullscreen_watcher=self.watcher,
        )
        self.addCleanup(panel.close)
        text = panel.delegate_lesson_label.text()
        self.assertIn("dsh", text)
        self.assertIn("叫停", text)
        self.assertIn("自动从 PATH 发现", text)


if __name__ == "__main__":
    unittest.main()
