import os
import tempfile
import unittest

from app.memory import MemoryStore


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "memory.db")
        self.store = MemoryStore(path=self.path)

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()

    def test_messages_round_trip(self):
        self.store.add_message("user", "你好")
        self.store.add_message("assistant", "你好，我是小伴")
        messages = self.store.recent_messages()
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertEqual(messages[1]["content"], "你好，我是小伴")

    def test_recent_messages_limit_keeps_newest(self):
        for i in range(6):
            self.store.add_message("user", f"m{i}")
        messages = self.store.recent_messages(limit=2)
        self.assertEqual([m["content"] for m in messages], ["m4", "m5"])

    def test_new_session_starts_empty(self):
        self.store.add_message("user", "旧会话")
        self.store.start_new_session()
        self.assertEqual(self.store.recent_messages(), [])
        self.assertEqual(self.store.message_count(), 0)

    def test_facts_round_trip_and_format(self):
        self.store.set_fact("称呼", "叫我老张")
        self.store.set_fact("常用目录", r"D:\项目")
        facts = self.store.get_facts()
        self.assertEqual(facts["称呼"], "叫我老张")
        text = self.store.format_facts()
        self.assertIn("长期记忆", text)
        self.assertIn("叫我老张", text)
        self.store.delete_fact("称呼")
        self.assertNotIn("称呼", self.store.get_facts())

    def test_audit_round_trip(self):
        self.store.log_audit("open_app", "打开记事本", True, "已启动记事本")
        rows = self.store.recent_audit()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "open_app")
        self.assertEqual(rows[0]["approved"], 1)
        self.assertIn("已启动", rows[0]["result"])

    def test_rolling_summary_candidates_keep_recent_messages(self):
        for i in range(10):
            self.store.add_message("user", f"m{i}")
        candidates = self.store.summary_candidates(keep_recent=3, max_messages=10)
        self.assertEqual([m["content"] for m in candidates], [f"m{i}" for i in range(7)])
        self.store.set_summary("前七条", candidates[-1]["id"])
        self.assertEqual(self.store.get_summary()["summary"], "前七条")
        self.assertEqual(self.store.summary_candidates(keep_recent=3), [])
        self.store.clear_summary()
        self.assertEqual(self.store.get_summary()["summary"], "")

    def test_recent_messages_can_skip_summarized_prefix(self):
        self.store.add_message("user", "old")
        self.store.add_message("assistant", "old answer")
        cutoff = self.store.add_message("user", "new")
        messages = self.store.recent_messages(after_id=cutoff - 1)
        self.assertEqual([m["content"] for m in messages], ["new"])

    def test_fact_rows_include_timestamp_and_can_be_cleared(self):
        self.store.set_fact("称呼", "老张")
        rows = self.store.fact_rows()
        self.assertEqual(rows[0]["key"], "称呼")
        self.assertGreater(rows[0]["updated_at"], 0)
        self.store.clear_facts()
        self.assertEqual(self.store.get_facts(), {})

    def test_prune_keeps_newest_messages(self):
        for i in range(150):
            self.store.add_message("user", f"m{i}")
        self.store.prune_messages(keep=100)
        self.assertEqual(self.store.message_count(), 100)
        self.assertEqual(self.store.recent_messages(1)[0]["content"], "m149")


if __name__ == "__main__":
    unittest.main()
