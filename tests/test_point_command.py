# -*- coding: utf-8 -*-
"""v1.0.42 P4：只读「指出 / 标出 X」口令、控件快照与对话面板接线。"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app import local_commands, ui_snapshot


class ParsePointTests(unittest.TestCase):
    def test_matches(self):
        cases = {
            "指出 点击": "点击",
            "标出「保存」": "保存",
            "请指出 发送按钮。": "发送按钮",
            "帮我标出 关闭": "关闭",
            "指给我看 搜索框": "搜索框",
        }
        for text, name in cases.items():
            self.assertEqual(local_commands.parse_point(text), name, text)

    def test_rejects(self):
        for text in ("指出 点击 好吗", "指出", "别标出 保存", "打开 微信",
                     "指出 A 和 B", "指出 点击 然后保存", None, "", "   "):
            self.assertIsNone(local_commands.parse_point(text), repr(text))


class SnapshotTests(unittest.TestCase):
    def _rect(self, left, top, right, bottom):
        return {"left": left, "top": top, "right": right, "bottom": bottom}

    def test_match_by_name_filters_and_casefolds(self):
        controls = [
            {"name": " 点击 ", "visible": True, "enabled": True, "rect": self._rect(10, 20, 110, 60)},
            {"name": "保存", "visible": False, "enabled": True, "rect": self._rect(0, 0, 10, 10)},
            {"name": "取消", "visible": True, "enabled": False, "rect": self._rect(0, 0, 10, 10)},
            {"name": "空框", "visible": True, "enabled": True, "rect": self._rect(5, 5, 5, 5)},
            {"name": "OK", "visible": True, "enabled": True, "rect": self._rect(0, 0, 20, 20)},
        ]
        self.assertEqual(len(ui_snapshot.match_by_name(controls, "点击")), 1)
        self.assertEqual(len(ui_snapshot.match_by_name(controls, "ok")), 1)
        self.assertEqual(ui_snapshot.match_by_name(controls, "保存"), [])
        self.assertEqual(ui_snapshot.match_by_name(controls, "取消"), [])
        self.assertEqual(ui_snapshot.match_by_name(controls, "空框"), [])
        self.assertEqual(ui_snapshot.match_by_name(controls, ""), [])
        self.assertEqual(len(ui_snapshot.match_by_name(controls, "点击")), 1)

    def test_rect_center(self):
        item = {"rect": self._rect(10, 20, 110, 60)}
        self.assertEqual(ui_snapshot.rect_center(item), (60, 40, 100, 40))
        self.assertIsNone(ui_snapshot.rect_center({"rect": self._rect(5, 5, 5, 9)}))
        self.assertIsNone(ui_snapshot.rect_center({}))
        self.assertIsNone(ui_snapshot.rect_center(None))


class PointFlowTests(unittest.TestCase):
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
            "system": {"enable_env_awareness": False, "local_point_command": True},
        })
        self.statuses = []
        self.replies = []
        self.points = []
        self.chat.append_status = self.statuses.append
        self.chat.reply_received.connect(self.replies.append)
        self.chat.point_requested.connect(lambda rid, name: self.points.append((rid, name)))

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

    def test_point_takes_local_readonly_path(self):
        start, action_req = self._send("指出 点击")
        start.assert_not_called()
        action_req.assert_not_called()
        self.assertEqual(len(self.points), 1)
        _rid, name = self.points[0]
        self.assertEqual(name, "点击")
        self.assertEqual(self.chat.history[-1]["content"], "指出 点击")
        self.assertTrue(any("正在定位控件「点击」" in t for t in self.statuses), self.statuses)
        self.assertEqual(len(self.chat._local_actions), 1)

    def test_point_result_becomes_assistant_message_and_finishes_task(self):
        self._send("指出 点击")
        rid = self.points[0][0]
        task_id = self.chat.current_task_id
        self.chat.resolve_action(rid, True, "已标出窗口【小伴夹具窗口】里的控件「点击」（只读，未点击）。",
                                 status="completed")
        self.assertEqual(self.chat.history[-1]["role"], "assistant")
        self.assertIn("只读，未点击", self.chat.history[-1]["content"])
        self.assertTrue(self.replies)
        self.assertEqual(self.chat.memory.task_row(task_id)["status"], "completed")
        self.assertEqual(self.chat._local_actions, {})

    def test_point_not_found_marks_failed(self):
        self._send("指出 不存在")
        rid = self.points[0][0]
        task_id = self.chat.current_task_id
        self.chat.resolve_action(rid, False, "没有找到「不存在」；没有标出位置（不猜）。", status="failed")
        self.assertEqual(self.chat.memory.task_row(task_id)["status"], "failed")
        self.assertEqual(self.chat._local_actions, {})

    def test_point_switch_off_falls_back_to_model(self):
        self.chat.config["system"]["local_point_command"] = False
        start, _action_req = self._send("指出 点击")
        self.assertEqual(self.points, [])
        start.assert_called_once()

    def test_point_with_attachment_falls_back_to_model(self):
        self.chat.pending_ocr = "屏幕上的文字"
        start, _action_req = self._send("指出 点击")
        self.assertEqual(self.points, [])
        start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
