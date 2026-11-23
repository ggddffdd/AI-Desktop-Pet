import os
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.chat_panel import ChatPanel


class ChatSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {"api_key": "sk-test"},
            "agent": {
                "summary_after_messages": 2,
                "summary_keep_recent": 1,
                "summary_max_messages": 10,
                "summary_max_chars": 500,
            },
        })
        for i in range(6):
            message_id = self.chat.memory.add_message("user", f"message {i}")
            self.chat.history.append({
                "role": "user", "content": f"message {i}", "id": message_id,
            })

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    @patch("app.chat_panel.ai_client.summarize_history", return_value="较早对话摘要")
    def test_background_summary_is_saved_and_old_turns_drop_out(self, mock_summary):
        self.chat._maybe_summarize()
        worker = self.chat.summary_worker
        self.assertIsNotNone(worker)
        self.assertTrue(worker.wait(3000))

        deadline = time.monotonic() + 2
        while self.chat.summary_worker is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertIsNone(self.chat.summary_worker)

        self.assertEqual(self.chat.current_summary["summary"], "较早对话摘要")
        self.assertEqual(self.chat.current_summary["until_id"], 5)
        self.assertEqual([m["content"] for m in self.chat.history], ["message 5"])
        self.assertTrue(mock_summary.called)


if __name__ == "__main__":
    unittest.main()
