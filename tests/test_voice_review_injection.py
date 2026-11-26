"""v0.41.0 语音复核提示接线：语音注入、打字不注入、一次性消费。"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.chat_panel import ChatPanel


class VoiceReviewInjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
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

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _send_and_capture(self):
        captured = {}

        def fake_start_worker(messages, **kwargs):
            captured["messages"] = [dict(m) for m in messages]

        with patch.object(self.chat, "_start_worker", side_effect=fake_start_worker), \
             patch.object(cfg, "load", return_value=self.chat.config):
            self.chat.input.setText("转15万给张三")
            self.chat.send()
        return captured.get("messages", [])

    def test_voice_hint_injected_into_system_message(self):
        self.chat._set_voice_review_hint("转15万给张三")
        messages = self._send_and_capture()
        contents = [str(m.get("content", "")) for m in messages]
        self.assertTrue(any("这句话来自语音输入" in c for c in contents))
        self.assertTrue(any("15万" in c for c in contents))

    def test_typed_path_does_not_inject_hint(self):
        # 打字路径不调用 _set_voice_review_hint，提示为空。
        messages = self._send_and_capture()
        contents = [str(m.get("content", "")) for m in messages]
        self.assertFalse(any("这句话来自语音输入" in c for c in contents))

    def test_hint_consumed_once_not_leaked_to_next_message(self):
        self.chat._set_voice_review_hint("11月6日")
        first = self._send_and_capture()
        self.assertTrue(any("这句话来自语音输入" in str(m.get("content", ""))
                            for m in first))
        # 第二条（打字）不应再带提示。
        second = self._send_and_capture()
        self.assertFalse(any("这句话来自语音输入" in str(m.get("content", ""))
                             for m in second))
        self.assertEqual(self.chat._pending_voice_hint, "")

    def test_no_hit_sets_empty_hint(self):
        self.chat._set_voice_review_hint("打开记事本")
        self.assertEqual(self.chat._pending_voice_hint, "")

    def test_queue_branch_clears_hint(self):
        """排队时提示清空，交给补发时按排队文本重算，防悬空提示串味。"""
        self.chat._busy = True
        self.chat._set_voice_review_hint("转15万")
        # submit_transcript 内部对 stop/紧急词之外的普通内容会排队并清提示。
        with patch("app.chat_panel.classify_voice_interrupt", return_value="other"):
            self.chat.submit_transcript("转15万给张三")
        self.assertEqual(self.chat.voice_queue[-1], "转15万给张三")
        self.assertEqual(self.chat._pending_voice_hint, "")


if __name__ == "__main__":
    unittest.main()
