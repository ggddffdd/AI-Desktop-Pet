"""语音交流顺滑度接线：语音短答、编号承接、停止去重、模型错误人话。"""
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app import voice_reply
from app.chat_panel import ChatPanel


class VoiceSmoothnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {"stream": False},
            "agent": {"max_model_rounds": 2},
            "system": {"enable_env_awareness": False},
        })

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _capture_send(self):
        captured = {}

        def fake_start_worker(messages, **kwargs):
            captured["messages"] = [dict(item) for item in messages]

        with patch.object(self.chat, "_start_worker", side_effect=fake_start_worker), \
             patch.object(cfg, "load", return_value=self.chat.config):
            self.chat.send()
        return captured.get("messages", [])

    def test_voice_turn_injects_short_reply_hint_once(self):
        self.chat._voice_input_pending = True
        self.chat.input.setText("帮我看看这个怎么弄")
        messages = self._capture_send()
        contents = [str(item.get("content", "")) for item in messages]
        self.assertTrue(any(voice_reply.VOICE_REPLY_HINT in item for item in contents))
        self.assertFalse(self.chat._voice_input_pending)

        self.chat.input.setText("打字这条")
        messages = self._capture_send()
        contents = [str(item.get("content", "")) for item in messages]
        self.assertFalse(any(voice_reply.VOICE_REPLY_HINT in item for item in contents))

    def test_full_answer_stays_in_history_but_voice_gets_first_paragraph(self):
        answer = "先给结论：叫 SCNet。\n\n1. 打开开始菜单\n2. 双击图标"
        received = []
        self.chat.reply_received.connect(received.append)
        self.chat.worker = MagicMock(
            last_remaining_plan_steps=0,
            last_workflow_has_failure=False,
            last_run_status="completed",
            last_executed_actions=1,
            last_refused_actions=0,
            last_hollow_blocked=False,
            last_actionless_claim=False,
        )
        with patch.object(self.chat, "_persist", return_value=1), \
             patch.object(self.chat, "append"), \
             patch.object(self.chat, "_finish_task"), \
             patch.object(self.chat, "_hide_progress"), \
             patch.object(self.chat, "_finalize_stream"), \
             patch.object(self.chat, "_reset_stream"), \
             patch.object(self.chat, "_maybe_summarize"):
            self.chat._on_ok(answer)
        self.assertEqual(received, ["先给结论：叫 SCNet。"])
        self.assertEqual(self.chat.history[-1]["content"], answer)

    def test_number_reply_resolves_previous_options_before_send(self):
        self.chat._remember_choice_options(
            "你指的是哪种？\n\n1. 系统服务\n2. 本地软件\n3. 网页\n\n你回一个编号。"
        )
        self.chat.input.setText("2")
        messages = self._capture_send()
        user_text = str(messages[-1]["content"])
        self.assertIn("我选第2项：本地软件", user_text)
        self.assertIn("你指的是哪种", user_text)
        self.assertIsNone(self.chat._pending_choice)

    def test_repeated_stop_only_emits_one_signal(self):
        self.chat._busy = True
        self.chat.worker = MagicMock()
        received = []
        self.chat.stop_requested.connect(lambda: received.append("stop"))
        with patch("app.chat_panel.time.monotonic", side_effect=[100.0, 100.2]):
            self.chat.submit_transcript("停下")
            self.chat.submit_transcript("停下")
        self.assertEqual(received, ["stop"])
        self.assertEqual(self.chat.worker.cancel.call_count, 2)

    def test_repeated_stop_button_only_emits_once(self):
        self.chat._busy = True
        self.chat.worker = MagicMock()
        received = []
        self.chat.stop_requested.connect(lambda: received.append("stop"))
        with patch("app.chat_panel.time.monotonic", side_effect=[100.0, 100.1]):
            self.chat._on_send_clicked()
            self.chat._on_send_clicked()
        self.assertEqual(received, ["stop"])

    def test_model_not_found_is_not_spoken_as_raw_json(self):
        friendly = self.chat._friendly_error(
            'HTTP 404: {"error":{"code":"model_not_found",'
            '"message":"Model deepseek-flash is not available"}}'
        )
        self.assertEqual(friendly, "当前模型不可用，请在设置里换一个可用模型后重试。")


if __name__ == "__main__":
    unittest.main()
