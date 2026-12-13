# -*- coding: utf-8 -*-
"""v1.0.32：本地直通在对话面板里的接线（ChatPanel.send / resolve_action）。

判据：
1. 单一「打开某应用」命令：不起模型 worker，直接请求确认；用户消息照常落库；
2. 解析不确定 / 开关关闭 / 带附件：照旧走模型；
3. 本地动作的结果落成一条 assistant 消息、任务台账收尾、语音条会朗读结果；
4. 本地直通失败（请求确认抛异常）不会把界面卡在半路。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app import voice_reply
from app.chat_panel import ChatPanel

ACTION = {"name": "微信", "query": "维信", "note": "按读音把「维信」理解为「微信」"}


class LocalOpenFlowTests(unittest.TestCase):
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
            "system": {"enable_env_awareness": False},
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

    def _send(self, text, action=ACTION, worker=None):
        requested = []

        def fake_request(request_id, name, arguments):
            requested.append((request_id, name, arguments))

        with patch.object(cfg, "load", return_value=self.chat.config), \
             patch.object(self.chat, "_start_worker", side_effect=worker) as start, \
             patch.object(self.chat, "_on_action_requested", side_effect=fake_request), \
             patch("app.voice.correct_asr_app_names", side_effect=lambda value: value), \
             patch("app.local_commands.resolve_open_app", return_value=action):
            self.chat.input.setText(text)
            self.chat.send()
        return requested, start

    def test_simple_command_takes_the_local_path_without_a_model_worker(self):
        requested, start = self._send("帮我打开维信")
        start.assert_not_called()
        self.assertIsNone(self.chat.worker)
        self.assertEqual(len(requested), 1)
        _rid, name, arguments = requested[0]
        self.assertEqual(name, "open_app")
        self.assertEqual(arguments, {"app": "微信"})
        self.assertEqual(self.chat.history[-1]["content"], "帮我打开维信")
        self.assertTrue(any("本机直接处理" in text and "维信" in text for text in self.statuses),
                        self.statuses)
        self.assertGreater(self.chat.current_task_id, 0)
        self.assertEqual(len(self.chat._local_actions), 1)

    def test_second_command_is_not_stacked_while_a_confirmation_is_open(self):
        requested, _start = self._send("打开微信")
        self.assertEqual(len(requested), 1)
        second_requested, second_start = self._send("打开 QQ")
        self.assertEqual(second_requested, [], "确认框没处理完，不叠第二个")
        second_start.assert_not_called()
        self.assertTrue(any("还在确认中" in text for text in self.statuses), self.statuses)

    def test_result_becomes_an_assistant_message_and_finishes_the_task(self):
        requested, _start = self._send("打开维信")
        rid = requested[0][0]
        task_id = self.chat.current_task_id
        self.chat.resolve_action(rid, True, "已启动微信。", status="completed")
        self.assertEqual(self.chat.history[-1]["role"], "assistant")
        self.assertEqual(self.chat.history[-1]["content"], "已启动微信。")
        self.assertIn("已启动微信。", self.replies)
        self.assertEqual(self.chat.current_task_id, 0)
        self.assertEqual(self.chat.memory.task_row(task_id)["status"], "completed")
        self.assertEqual(self.chat._local_actions, {})

    def test_cancel_is_recorded_and_spoken(self):
        requested, _start = self._send("打开维信")
        rid = requested[0][0]
        self.chat.resolve_action(rid, False, "用户取消了确认，这项操作没有执行。",
                                 status="cancelled")
        self.assertEqual(self.chat.history[-1]["content"], "用户取消了确认，这项操作没有执行。")
        self.assertTrue(self.replies)
        self.assertEqual(self.chat._local_actions, {})

    def test_unknown_sentence_falls_back_to_the_model(self):
        requested, start = self._send("微信怎么打开？", action=None)
        self.assertEqual(requested, [])
        start.assert_called_once()

    def test_switch_off_falls_back_to_the_model(self):
        self.chat.config["system"]["local_open_app"] = False
        with patch("app.local_commands.resolve_open_app") as resolver:
            requested, start = self._send("打开微信", action=ACTION)
        resolver.assert_not_called()
        self.assertEqual(requested, [])
        start.assert_called_once()

    def test_attachments_fall_back_to_the_model(self):
        self.chat.pending_ocr = "屏幕上的文字"
        requested, start = self._send("打开微信")
        self.assertEqual(requested, [])
        start.assert_called_once()

    def test_request_failure_does_not_leave_the_turn_stuck(self):
        def boom(*_args, **_kwargs):
            raise RuntimeError("dialog failed")

        with patch.object(cfg, "load", return_value=self.chat.config), \
             patch.object(self.chat, "_start_worker") as start, \
             patch.object(self.chat, "_on_action_requested", side_effect=boom), \
             patch("app.voice.correct_asr_app_names", side_effect=lambda value: value), \
             patch("app.local_commands.resolve_open_app", return_value=ACTION):
            self.chat.input.setText("打开微信")
            self.chat.send()
        start.assert_not_called()
        self.assertEqual(self.chat._local_actions, {})
        self.assertEqual(self.chat.current_task_id, 0)
        self.assertTrue(any("本地直通失败" in text for text in self.statuses), self.statuses)


if __name__ == "__main__":
    unittest.main()
