# -*- coding: utf-8 -*-
"""v0.30.0 纯大脑 UI 收口：权限页与电脑管家卡片（改坏必红）。"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel

from app import capabilities, config as cfg
from app.card_panel import CARDS, Card, CardPanel
from app.settings_panel import SettingsPanel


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


RETIRED_WIDGET_NAMES = (
    "app_checks",
    "web_domains_edit",
    # v0.50.1：allow_browser_check 已随受管 Edge 能力回归补回权限页，
    # 不再属于退休名单（受管 Edge 窗口通道默认关、逐项确认）。
    # v1.0.28：剪贴板/开始菜单/窗口/媒体/打开文件/写文件/快捷键/点击/选择/坐标点击
    # 九个开关也补回了权限页（能力早已回归，只是此前没有界面）。
)
RETIRED_UI_TEXT = (
    "允许打开/切换的应用",
    "允许的网站",
    # v0.50.1：「独立 Edge 浏览器」旧文案已随受管 Edge 开关回归更新，
    # 新文案见权限页「受管浏览器（独立 Edge 窗口）」段。
    # v1.0.28：本机操作与软件操作写权限的文案回到权限页，见 RESTORED_* 断言。
)

# v1.0.28：从「退休」回归的 10 个开关（名字、缺省值、动作名）。
RESTORED_SWITCHES = (
    ("allow_open_file_check", "allow_open_file", True),
    ("allow_file_write_check", "allow_file_write", True),
    ("allow_clipboard_check", "allow_clipboard", True),
    ("allow_start_menu_apps_check", "allow_start_menu_apps", True),
    ("allow_window_control_check", "allow_window_control", True),
    ("allow_media_control_check", "allow_media_control", True),
    ("allow_send_hotkey_check", "allow_send_hotkey", False),
    ("allow_ui_click_check", "allow_ui_click", False),
    ("allow_ui_select_check", "allow_ui_select", False),
    ("allow_mouse_click_check", "allow_mouse_click", False),
)


class BrainOnlySettingsUiTests(unittest.TestCase):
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
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel = SettingsPanel(self.pet, self.chat, _Voice())

    def tearDown(self):
        self.panel.deleteLater()
        self.app.processEvents()
        cfg.CONFIG_PATH, cfg.APP_DATA_DIR, cfg.KEY_FILE, cfg.MEMORY_DB = self.old_paths
        self.tmp.cleanup()

    def _save(self):
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            self.panel._save()
        self.assertEqual(self.panel.result(), QDialog.DialogCode.Accepted)
        with open(cfg.CONFIG_PATH, encoding="utf-8") as handle:
            return json.load(handle)

    def test_retired_work_permission_controls_are_not_constructed(self):
        for name in RETIRED_WIDGET_NAMES:
            with self.subTest(name=name):
                self.assertFalse(hasattr(self.panel, name))

    def test_retired_work_permission_text_is_not_visible(self):
        labels = self.panel.findChildren(QLabel)
        checks = self.panel.findChildren(QCheckBox)
        visible_text = [item.text() for item in labels + checks]
        for text in RETIRED_UI_TEXT:
            with self.subTest(text=text):
                self.assertFalse(any(text in value for value in visible_text))

    def test_maintenance_readonly_and_delegation_controls_remain_visible(self):
        for name in (
            "allow_temp_cleanup_check",
            "allow_end_process_check",
            "allow_toggle_startup_check",
            "allow_network_repair_check",
            "allow_rebuild_index_check",
            "allow_read_ui_tree_check",
            "allow_diagnose_uia_check",
            "allow_ui_read_control_check",
            "allow_ui_fill_check",
            "allow_delegate_cli_check",
            "allow_delegate_gui_check",
            "roster_watch_check",
        ):
            with self.subTest(name=name):
                control = getattr(self.panel, name)
                self.assertFalse(control.isHidden())

    def test_ui_fill_is_explicitly_scoped_to_gui_delegation(self):
        text = self.panel.allow_ui_fill_check.text()
        self.assertIn("GUI 派单", text)
        self.assertIn("人工发送", self.panel.allow_delegate_gui_check.text())
        self.assertIn("需同时开启", self.panel.allow_delegate_gui_check.toolTip())

    def test_restored_switches_are_visible_and_default_to_the_config_values(self):
        for name, _key, default in RESTORED_SWITCHES:
            with self.subTest(name=name):
                control = getattr(self.panel, name)
                self.assertFalse(control.isHidden())
                self.assertIs(control.isChecked(), default)

    def test_restored_switches_roundtrip_both_directions(self):
        for name, key, default in RESTORED_SWITCHES:
            with self.subTest(name=name):
                getattr(self.panel, name).setChecked(not default)
        saved = self._save()["permissions"]
        for name, key, default in RESTORED_SWITCHES:
            self.assertIs(saved[key], not default, key)
        # 再写回默认值也能落盘（不是只写一次就锁死）。
        self.panel._load()
        for name, key, default in RESTORED_SWITCHES:
            self.assertIs(getattr(self.panel, name).isChecked(), not default)
            getattr(self.panel, name).setChecked(default)
        saved = self._save()["permissions"]
        for name, key, default in RESTORED_SWITCHES:
            self.assertIs(saved[key], default, key)

    def test_restored_switches_really_gate_their_actions(self):
        # 开关不是摆设：写进配置后，capabilities 的闸门必须据此拒绝或放行。
        self.panel.allow_ui_click_check.setChecked(False)
        self.panel.allow_start_menu_apps_check.setChecked(False)
        self.panel.allow_open_file_check.setChecked(False)
        saved = self._save()["permissions"]
        policy = capabilities.policy_from_config({"permissions": saved})
        for action in ("ui_click", "start_menu_open", "open_file"):
            with self.subTest(action=action):
                with self.assertRaises(capabilities.PermissionDenied):
                    policy.check_toggle(action)
        self.panel.allow_ui_click_check.setChecked(True)
        self.panel.allow_start_menu_apps_check.setChecked(True)
        self.panel.allow_open_file_check.setChecked(True)
        saved = self._save()["permissions"]
        policy = capabilities.policy_from_config({"permissions": saved})
        for action in ("ui_click", "start_menu_open", "open_file"):
            with self.subTest(action=action):
                policy.check_toggle(action)   # 不抛异常即放行

    def test_permissions_tab_explains_retired_work_is_delegated(self):
        text = "\n".join(
            item.text() for item in self.panel.findChildren(QLabel)
        )
        self.assertIn("系统级 AI 权限", text)
        self.assertIn("雪糕可直接操作电脑", text)
        self.assertIn("高危动作永远逐项弹窗", text)

    def test_retired_permission_values_survive_save_unchanged(self):
        legacy = {
            "apps": ["notepad"],
            "web_domains": ["https://legacy.invalid/path"],
            "allow_open_file": False,
            "allow_file_write": False,
            "allow_browser": True,
            "allow_clipboard": False,
            "allow_start_menu_apps": False,
            "allow_window_control": False,
            "allow_media_control": False,
            "allow_send_hotkey": True,
            "allow_ui_click": True,
            "allow_ui_select": True,
            "allow_mouse_click": True,
            "future_engine_option": {"keep": True},
        }
        cfg.save({"permissions": legacy})
        self.panel._load()
        self.assertEqual(self.panel.config["permissions"]["apps"], ["notepad"])
        with patch("app.settings_panel.QMessageBox.warning") as warning:
            saved = self._save()
        warning.assert_not_called()
        for key, value in legacy.items():
            with self.subTest(key=key):
                self.assertEqual(saved["permissions"][key], value)

    def test_invalid_legacy_domain_does_not_block_unrelated_settings_save(self):
        cfg.save({
            "permissions": {"web_domains": ["https://legacy.invalid/path"]},
            "pet": {"size": 150},
        })
        self.panel._load()
        self.panel.size_spin.setValue(150)
        with patch("app.settings_panel.QMessageBox.warning") as warning:
            saved = self._save()
        warning.assert_not_called()
        self.assertEqual(saved["pet"]["size"], 150)
        self.assertEqual(
            saved["permissions"]["web_domains"],
            ["https://legacy.invalid/path"],
        )

    def test_visible_maintenance_permissions_still_roundtrip_both_directions(self):
        self.panel.allow_temp_cleanup_check.setChecked(False)
        self.panel.allow_end_process_check.setChecked(True)
        self.panel.allow_toggle_startup_check.setChecked(True)
        self.panel.allow_network_repair_check.setChecked(True)
        self.panel.allow_rebuild_index_check.setChecked(False)
        self.panel.allow_read_ui_tree_check.setChecked(False)
        self.panel.allow_diagnose_uia_check.setChecked(False)
        self.panel.allow_ui_read_control_check.setChecked(False)
        saved = self._save()["permissions"]
        self.assertFalse(saved["allow_temp_cleanup"])
        self.assertTrue(saved["allow_end_process"])
        self.assertTrue(saved["allow_toggle_startup"])
        self.assertTrue(saved["allow_network_repair"])
        self.assertFalse(saved["allow_rebuild_index"])
        self.assertFalse(saved["allow_read_ui_tree"])
        self.assertFalse(saved["allow_diagnose_uia"])
        self.assertFalse(saved["allow_ui_read_control"])

    def test_gui_delegation_fill_permission_roundtrip_and_gate_unchanged(self):
        self.panel.allow_ui_fill_check.setChecked(True)
        self.panel.allow_delegate_gui_check.setChecked(True)
        saved = self._save()["permissions"]
        self.assertTrue(saved["allow_ui_fill"])
        self.assertTrue(saved["allow_delegate_gui"])
        policy = capabilities.policy_from_config({"permissions": saved})
        policy.check_toggle("delegate_gui")
        policy.check("delegate_gui", {})

        saved["allow_ui_fill"] = False
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.policy_from_config({"permissions": saved}).check_toggle("delegate_gui")

    def test_unlocked_tools_visible_and_gated_by_permissions(self):
        # v0.33.0 系统级 AI：27 项能力已解封回到工具面；开权限后动作可见，
        # 但仍受各自权限闸门约束（不是「藏起来」，而是「可见 + 闸门放行」）。
        saved = self._save()["permissions"]
        saved.update({
            "allow_open_file": True,
            "allow_file_write": True,
            "allow_browser": True,
            "allow_ui_fill": True,
            "allow_ui_click": True,
            "allow_mouse_click": True,
        })
        enabled = capabilities.brain_action_names()
        for name in (
            "open_file", "create_text_file", "browser_navigate",
            "ui_fill", "ui_click", "mouse_click",
        ):
            with self.subTest(name=name):
                self.assertFalse(capabilities.is_brain_disabled(name))
                self.assertIn(name, enabled)


class BrainOnlyCardUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_cards_are_only_readonly_perception_and_maintenance(self):
        self.assertEqual(
            [card[1] for card in CARDS],
            ["系统体检", "谁在吃资源", "磁盘空间", "网络状态", "开机自启",
             "清理垃圾", "系统设置", "故障排查"],
        )
        self.assertEqual([card[4] for card in CARDS].count("green"), 6)
        self.assertEqual([card[4] for card in CARDS].count("amber"), 2)

    def test_card_prompts_do_not_offer_retired_direct_work(self):
        forbidden = (
            "创建文件", "写入文件", "编辑 Office", "操作网页", "填写网页",
            "点击按钮", "发送快捷键", "坐标点击",
        )
        for card in CARDS:
            with self.subTest(title=card[1]):
                self.assertFalse(any(word in card[3] for word in forbidden))

    def test_cleanup_and_settings_cards_keep_confirmation_boundaries(self):
        cleanup = next(card for card in CARDS if card[1] == "清理垃圾")
        settings = next(card for card in CARDS if card[1] == "系统设置")
        self.assertIn("不要删除", cleanup[3])
        self.assertIn("单独决定", cleanup[3])
        self.assertIn("明确让你打开", settings[3])
        self.assertIn("不要替我修改", settings[3])

    def test_panel_copy_does_not_promise_direct_repair(self):
        panel = CardPanel()
        self.addCleanup(panel.deleteLater)
        text = "\n".join(item.text() for item in panel.findChildren(QLabel))
        self.assertIn("只读感知与系统维护", text)
        self.assertIn("点名的 Agent", text)
        self.assertNotIn("我来定位原因帮你修", text)
        self.assertIn("仍需你发送", text)

    def test_card_click_only_emits_prefill_without_dispatch(self):
        panel = CardPanel()
        self.addCleanup(panel.deleteLater)
        received = []
        panel.card_clicked.connect(received.append)
        panel.show()
        QApplication.processEvents()
        card = next(card for card in panel.findChildren(Card)
                    if card.prompt == CARDS[0][3])
        with patch("app.card_panel.env.card_snapshot") as snapshot:
            QTest.mouseClick(card, Qt.MouseButton.LeftButton)
            QApplication.processEvents()
        snapshot.assert_not_called()
        self.assertEqual(received, [CARDS[0][3]])


if __name__ == "__main__":
    unittest.main()
