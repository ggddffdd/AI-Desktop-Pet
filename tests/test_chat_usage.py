import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.chat_panel import ChatPanel


class ChatUsageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {
                "pricing": {
                    "currency": "CNY",
                    "input_cache_hit": 0.02,
                    "input_cache_miss": 1.0,
                    "output": 4.0,
                },
                "request_budget": 0.05,
                "session_budget": 0.15,
            },
            "agent": {"max_model_rounds": 2},
        })

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _report(self, prompt=1000, completion=250, cost=0.1):
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "cache_hit_tokens": 200,
            "cache_miss_tokens": 800,
            "requests": 1,
            "model": "deepseek-flash",
            "cost": cost,
            "currency": "CNY",
            "has_usage": True,
        }

    def test_usage_label_shows_tokens_and_estimated_cost(self):
        self.chat._on_usage(self._report())
        text = self.chat.usage_label.text()
        self.assertIn("1,000", text)
        self.assertIn("250", text)
        self.assertIn("¥", text)
        self.assertIn("会话", text)
        self.assertIn("超过单次预算", self.chat.browser.toPlainText())

    def test_session_budget_warns_only_once(self):
        self.chat._on_usage(self._report())
        self.chat._on_usage(self._report())
        text = self.chat.browser.toPlainText()
        self.assertEqual(text.count("超过预算"), 1)
        self.assertGreater(self.chat.session_cost, 0.15)

    def test_new_session_clears_usage(self):
        self.chat._on_usage(self._report())
        self.chat.start_new_session()
        self.assertEqual(self.chat.session_usage["total_tokens"], 0)
        self.assertEqual(self.chat.usage_label.text(), "")


if __name__ == "__main__":
    unittest.main()
