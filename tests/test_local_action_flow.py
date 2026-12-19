# -*- coding: utf-8 -*-
"""v1.0.34 S1：本地即时命令在对话面板里的接线（扩展 v1.0.32 的打开应用直通）。

判据：
1. 任一白名单即时命令：不起模型 worker，直接请求确认（send_hotkey / open_website）；
2. 权限没开 / 开关关 / 带附件 / 缺前台窗口标题：落回模型；
3. 结果落成 assistant 消息、任务台账收尾、语音条朗读；取消如实记录；
4. 上一个本地动作确认框未处理完时不叠第二个。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.chat_panel import ChatPanel


class LocalInstantFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {},
            "agent": {"max_model_rounds": 2},
            "system": {"enable_env_awareness": False, "local_instant_commands": True},
            "permissions": {"allow_send_hotkey": True, "ui_mode": "confirmed"},
        })
        self.statuses = []
        self.replies = []
        self.chat.append_status = self.statuses.append
        self.chat.reply_received.connect(self.replies.append)

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _send(self, text, opened=None, title="文档 - 记事本", valid=True, worker=None):
        requested = []

        def fake_request(request_id, name, arguments):
            requested.append((request_id, name, arguments))

        with patch.object(cfg, "load", return_value=self.chat.config), \
             patch.object(self.chat, "_start_worker", side_effect=worker) as start, \
             patch.object(self.chat, "_on_action_requested", side_effect=fake_request), \
             patch("app.voice.correct_asr_app_names", side_effect=lambda value: value), \
             patch("app.local_commands.resolve_open_app", return_value=opened), \
             patch("app.local_commands._foreground_title", return_value=title), \
             patch("app.local_commands._instant_valid", return_value=valid):
            self.chat.input.setText(text)
            self.chat.send()
        return requested, start

    def test_page_hotkey_takes_local_path(self):
        requested, start = self._send("下一页")
        start.assert_not_called()
        self.assertIsNone(self.chat.worker)
        self.assertEqual(len(requested), 1)
        _rid, name, arguments = requested[0]
        self.assertEqual(name, "send_hotkey")
        self.assertEqual(arguments, {"keys": "ctrl+tab", "title": "文档 - 记事本"})
        self.assertEqual(self.chat.history[-1]["content"], "下一页")
        self.assertTrue(any("本机直接处理" in text and "ctrl+tab" in text
                            for text in self.statuses), self.statuses)
        self.assertEqual(len(self.chat._local_actions), 1)

    def test_website_takes_local_path(self):
        requested, start = self._send("打开 example.com")
        start.assert_not_called()
        self.assertEqual(len(requested), 1)
        _rid, name, arguments = requested[0]
        self.assertEqual(name, "open_website")
        self.assertEqual(arguments, {"url": "https://example.com"})

    def test_result_becomes_assistant_message_and_finishes_task(self):
        requested, _start = self._send("上一页")
        rid = requested[0][0]
        task_id = self.chat.current_task_id
        self.chat.resolve_action(rid, True, "已发送快捷键。", status="completed")
        self.assertEqual(self.chat.history[-1]["role"], "assistant")
        self.assertEqual(self.chat.history[-1]["content"], "已发送快捷键。")
        self.assertIn("已发送快捷键。", self.replies)
        self.assertEqual(self.chat.memory.task_row(task_id)["status"], "completed")
        self.assertEqual(self.chat._local_actions, {})

    def test_cancel_is_recorded_and_spoken(self):
        requested, _start = self._send("下一页")
        rid = requested[0][0]
        self.chat.resolve_action(rid, False, "用户取消了确认，这项操作没有执行。",
                                 status="cancelled")
        self.assertEqual(self.chat.history[-1]["content"], "用户取消了确认，这项操作没有执行。")
        self.assertTrue(self.replies)
        self.assertEqual(self.chat._local_actions, {})

    def test_second_command_is_not_stacked(self):
        first_requested, _start = self._send("下一页")
        self.assertEqual(len(first_requested), 1)
        second_requested, second_start = self._send("上一页")
        self.assertEqual(second_requested, [])
        second_start.assert_not_called()
        self.assertTrue(any("还在确认中" in text for text in self.statuses), self.statuses)

    def test_switch_off_falls_back_to_model(self):
        self.chat.config["system"]["local_instant_commands"] = False
        requested, start = self._send("下一页")
        self.assertEqual(requested, [])
        start.assert_called_once()

    def test_permission_off_falls_back_to_model(self):
        self.chat.config["permissions"]["allow_send_hotkey"] = False
        requested, start = self._send("下一页")
        self.assertEqual(requested, [])
        start.assert_called_once()
        self.assertFalse(any("操作请求未通过安全检查" in t for t in self.statuses))

    def test_missing_foreground_title_falls_back_to_model(self):
        requested, start = self._send("按回车", title="")
        self.assertEqual(requested, [])
        start.assert_called_once()

    def test_violation_falls_back_to_model(self):
        requested, start = self._send("下一页", valid=False)
        self.assertEqual(requested, [])
        start.assert_called_once()

    def test_attachments_fall_back_to_model(self):
        self.chat.pending_ocr = "屏幕上的文字"
        requested, start = self._send("下一页")
        self.assertEqual(requested, [])
        start.assert_called_once()

    def test_request_failure_does_not_leave_the_turn_stuck(self):
        def boom(*_args, **_kwargs):
            raise RuntimeError("dialog failed")

        with patch.object(cfg, "load", return_value=self.chat.config), \
             patch.object(self.chat, "_start_worker") as start, \
             patch.object(self.chat, "_on_action_requested", side_effect=boom), \
             patch("app.voice.correct_asr_app_names", side_effect=lambda value: value), \
             patch("app.local_commands.resolve_open_app", return_value=None), \
             patch("app.local_commands._foreground_title", return_value="文档"), \
             patch("app.local_commands._instant_valid", return_value=True):
            self.chat.input.setText("下一页")
            self.chat.send()
        start.assert_not_called()
        self.assertEqual(self.chat._local_actions, {})
        self.assertEqual(self.chat.current_task_id, 0)
        self.assertTrue(any("本地直通失败" in text for text in self.statuses), self.statuses)


if __name__ == "__main__":
    unittest.main()
