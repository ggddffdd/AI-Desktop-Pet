# -*- coding: utf-8 -*-
"""v1.0.43 P1：控件编号（显示编号 / 隐藏编号 / 点击编号 N）纯函数、覆盖层与面板接线。"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app import ui_numbers


def _rect(left, top, right, bottom):
    return {"left": left, "top": top, "right": right, "bottom": bottom}


class ParseNumbersCommandTests(unittest.TestCase):
    def test_show_hide_click(self):
        self.assertEqual(ui_numbers.parse_numbers_command("显示编号"), ("show", None))
        self.assertEqual(ui_numbers.parse_numbers_command("帮我显示编号。"), ("show", None))
        self.assertEqual(ui_numbers.parse_numbers_command("隐藏编号"), ("hide", None))
        self.assertEqual(ui_numbers.parse_numbers_command("点击编号 2"), ("click", 2))
        self.assertEqual(ui_numbers.parse_numbers_command("请点击编号12"), ("click", 12))
        self.assertEqual(ui_numbers.parse_numbers_command("点选编号 48"), ("click", 48))

    def test_rejects(self):
        for text in ("点击编号 49", "点击编号 0", "点击编号 abc", "点击编号 2 然后保存",
                     "显示编号吗", "别显示编号", "显示编号和隐藏编号", "打开微信", None, ""):
            self.assertIsNone(ui_numbers.parse_numbers_command(text), repr(text))


class NumberControlsTests(unittest.TestCase):
    def test_filters_and_numbers(self):
        controls = [
            {"index": 0, "type": "Button", "name": "保存", "auto_id": "saveBtn",
             "visible": True, "enabled": True, "rect": _rect(10, 20, 110, 60)},
            {"index": 1, "type": "Button", "name": "隐藏", "auto_id": "",
             "visible": False, "enabled": True, "rect": _rect(0, 0, 10, 10)},
            {"index": 2, "type": "Button", "name": "禁用", "auto_id": "",
             "visible": True, "enabled": False, "rect": _rect(0, 0, 10, 10)},
            {"index": 3, "type": "Button", "name": "", "auto_id": "",
             "visible": True, "enabled": True, "rect": _rect(0, 0, 10, 10)},
            {"index": 4, "type": "Text", "name": "", "auto_id": "",
             "visible": True, "enabled": True, "rect": _rect(0, 0, 10, 10)},
            {"index": 5, "type": "Button", "name": "确定", "auto_id": "",
             "visible": True, "enabled": True, "rect": _rect(5, 5, 5, 9)},
            {"index": 6, "type": "Button", "name": "取消", "auto_id": "",
             "visible": True, "enabled": True, "rect": _rect(20, 80, 100, 120)},
        ]
        items = ui_numbers.number_controls(controls)
        self.assertEqual([it["n"] for it in items], [1, 2])
        self.assertEqual([it["name"] for it in items], ["保存", "取消"])
        self.assertEqual(items[0]["rect"], [10, 20, 110, 60])

    def test_max_items(self):
        controls = [
            {"index": i, "type": "Button", "name": "B%d" % i, "auto_id": "",
             "visible": True, "enabled": True, "rect": _rect(0, 0, 10, 10)}
            for i in range(60)
        ]
        self.assertEqual(len(ui_numbers.number_controls(controls)), ui_numbers.MAX_NUMBERS)

    def test_locator_for(self):
        items = [
            {"n": 1, "name": "保存", "control_type": "Button", "auto_id": "saveBtn", "index": 0},
            {"n": 2, "name": "确定", "control_type": "Button", "auto_id": "", "index": 1},
            {"n": 3, "name": "确定", "control_type": "Button", "auto_id": "", "index": 2},
        ]
        self.assertEqual(ui_numbers.locator_for(items[0], items),
                         {"auto_id": "saveBtn", "control_type": "Button"})
        single = [items[1]]
        self.assertEqual(ui_numbers.locator_for(items[1], single),
                         {"name": "确定", "control_type": "Button"})
        self.assertEqual(ui_numbers.locator_for(items[2], items),
                         {"index": 2, "control_type": "Button"})

    def test_table_valid_and_resolve(self):
        table = {"hwnd": 123, "items": [{"n": 1, "name": "保存"}], "created": 100.0}
        self.assertTrue(ui_numbers.table_valid(table, 123, 100.0))
        self.assertTrue(ui_numbers.table_valid(table, 123, 119.9))
        self.assertFalse(ui_numbers.table_valid(table, 123, 120.1))
        self.assertFalse(ui_numbers.table_valid(table, 999, 101.0))
        self.assertFalse(ui_numbers.table_valid(None, 123, 101.0))
        self.assertEqual(ui_numbers.resolve_number(table, 1)["name"], "保存")
        self.assertIsNone(ui_numbers.resolve_number(table, 2))
        self.assertIsNone(ui_numbers.resolve_number(None, 1))


class OverlayNumbersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def test_show_numbers_and_hide(self):
        from app.point_overlay import PointOverlay
        overlay = PointOverlay()
        try:
            items = [
                {"n": 1, "name": "保存", "rect": [100, 100, 200, 140]},
                {"n": 2, "name": "取消", "rect": [300, 120, 420, 170]},
            ]
            self.assertTrue(overlay.show_numbers(items, duration_ms=5000))
            self.app.processEvents()
            self.assertTrue(overlay.isVisible())
            self.assertEqual(overlay._mode, "numbers")
            self.assertEqual(len(overlay._numbers), 2)
            geo = overlay.geometry()
            self.assertLessEqual(geo.width(), 420 - 100 + 40)
            self.assertGreater(geo.width(), 0)
            pixmap = overlay.grab()
            self.assertFalse(pixmap.isNull())
            overlay.hide_numbers()
            self.app.processEvents()
            self.assertFalse(overlay.isVisible())
            self.assertEqual(overlay._numbers, [])
            # 空列表 / 无效条目返回 False
            self.assertFalse(overlay.show_numbers([], duration_ms=100))
            self.assertFalse(overlay.show_numbers([{"n": 1, "rect": [5, 5, 5, 5]}], duration_ms=100))
        finally:
            overlay.hide_overlay()
            overlay.deleteLater()
            self.app.processEvents()


class NumbersFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        from app.chat_panel import ChatPanel
        self.chat = ChatPanel({
            "ai": {},
            "agent": {"max_model_rounds": 2},
            "system": {"enable_env_awareness": False, "local_ui_numbers": True},
        })
        self.statuses = []
        self.replies = []
        self.commands = []
        self.chat.append_status = self.statuses.append
        self.chat.reply_received.connect(self.replies.append)
        self.chat.ui_numbers_requested.connect(
            lambda rid, kind, arg: self.commands.append((rid, kind, arg)))

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _send(self, text):
        with patch.object(cfg, "load", return_value=self.chat.config), \
             patch.object(self.chat, "_start_worker", side_effect=lambda *a, **k: None) as start, \
             patch.object(self.chat, "_on_action_requested") as action_req, \
             patch("app.voice.correct_asr_app_names", side_effect=lambda value: value), \
             patch("app.local_commands.resolve_open_app", return_value=None):
            self.chat.input.setText(text)
            self.chat.send()
        return start, action_req

    def test_show_numbers_takes_local_readonly_path(self):
        start, action_req = self._send("显示编号")
        start.assert_not_called()
        action_req.assert_not_called()
        self.assertEqual(len(self.commands), 1)
        _rid, kind, arg = self.commands[0]
        self.assertEqual((kind, arg), ("show", ""))
        self.assertTrue(any("显示编号" in t for t in self.statuses), self.statuses)
        self.assertEqual(len(self.chat._local_actions), 1)

    def test_click_number_emits_click_command(self):
        start, action_req = self._send("点击编号 3")
        start.assert_not_called()
        action_req.assert_not_called()
        self.assertEqual(self.commands[0][1:], ("click", "3"))
        rid = self.commands[0][0]
        self.chat.resolve_action(rid, True, "已点击控件「保存」。", status="completed")
        self.assertEqual(self.chat.history[-1]["content"], "已点击控件「保存」。")
        self.assertEqual(self.chat._local_actions, {})

    def test_hide_numbers_emits_hide(self):
        self._send("隐藏编号")
        self.assertEqual(self.commands[0][1:], ("hide", ""))

    def test_switch_off_falls_back_to_model(self):
        self.chat.config["system"]["local_ui_numbers"] = False
        start, _action = self._send("显示编号")
        self.assertEqual(self.commands, [])
        start.assert_called_once()

    def test_attachment_falls_back_to_model(self):
        self.chat.pending_ocr = "屏幕上的文字"
        start, _action = self._send("显示编号")
        self.assertEqual(self.commands, [])
        start.assert_called_once()

    def test_emit_failure_does_not_leave_turn_stuck(self):
        with patch.object(cfg, "load", return_value=self.chat.config), \
             patch.object(self.chat, "_start_worker"), \
             patch("app.voice.correct_asr_app_names", side_effect=lambda value: value), \
             patch("app.local_commands.resolve_open_app", return_value=None), \
             patch.object(self.chat, "ui_numbers_requested") as sig:
            sig.emit.side_effect = RuntimeError("boom")
            self.chat.input.setText("显示编号")
            self.chat.send()
        self.assertEqual(self.chat._local_actions, {})
        self.assertEqual(self.chat.current_task_id, 0)
        self.assertTrue(any("本地直通失败" in t for t in self.statuses), self.statuses)


if __name__ == "__main__":
    unittest.main()
