"""回归测试：2026-11-23 自检问题修复。

覆盖三处修复：
1. 任务状态新增 incomplete，且计划没走完时不再写成 completed（任务 32）。
2. 撤销日志可跨进程持久化（任务 22）：app_state 读写与清理。
3. type_text 上限从 4000 放宽到 20000（任务 45）。
"""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import actions
from app import config as cfg
from app import capabilities
from app.chat_panel import ChatPanel
from app.memory import MemoryStore


class FakeWorker:
    """只提供 _on_ok 需要的字段。"""

    def __init__(self, remaining):
        self.last_remaining_plan_steps = remaining


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_app_state_roundtrip_and_clear(self):
        self.assertEqual(self.store.get_state("last_undo"), "")
        self.store.set_state("last_undo", '{"name": "create_text_file"}')
        self.assertEqual(
            self.store.get_state("last_undo"), '{"name": "create_text_file"}'
        )
        self.assertTrue(self.store.clear_state("last_undo"))
        self.assertEqual(self.store.get_state("last_undo"), "")

    def test_incomplete_is_a_valid_finish_status(self):
        task_id = self.store.start_task("写产品介绍")
        self.assertTrue(self.store.finish_task(task_id, "incomplete", "计划还有 1 步未执行"))
        row = self.store.task_rows()[0]
        self.assertEqual(row["status"], "incomplete")
        self.assertIn("未执行", row["error"])

    def test_completed_still_works(self):
        task_id = self.store.start_task("打开记事本")
        self.assertTrue(self.store.finish_task(task_id, "completed"))
        self.assertEqual(self.store.task_rows()[0]["status"], "completed")


class TaskCompletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        # Windows 上 SQLite 的连接释放有延迟，清理失败不影响断言结果。
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "chat-memory.db")
        self.chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})

    def tearDown(self):
        try:
            self.chat.worker = None  # FakeWorker 不是 QThread，先摘掉再关面板
            self.chat.shutdown()
            self.app.processEvents()
            if getattr(self.chat, "memory", None) is not None:
                self.chat.memory.close()
        finally:
            cfg.MEMORY_DB = self.old_db
            self.tmp.cleanup()

    def test_remaining_plan_steps_marks_task_incomplete(self):
        task_id = self.chat.memory.start_task("写产品介绍并存盘")
        self.chat.current_task_id = task_id
        self.chat.worker = FakeWorker(remaining=1)
        self.chat._on_ok("已经写好了一部分")
        row = self.chat.memory.task_rows()[0]
        self.assertEqual(row["status"], "incomplete")

    def test_no_remaining_steps_marks_task_completed(self):
        task_id = self.chat.memory.start_task("打开记事本")
        self.chat.current_task_id = task_id
        self.chat.worker = FakeWorker(remaining=0)
        self.chat._on_ok("已打开记事本")
        row = self.chat.memory.task_rows()[0]
        self.assertEqual(row["status"], "completed")


class TypeTextLimitTests(unittest.TestCase):
    def test_limit_is_raised_to_20000(self):
        text = "字" * 12001
        _label, value = capabilities.validate("type_text", {"app": "notepad", "text": text})
        self.assertEqual(len(value["text"]), 12001)

    def test_over_limit_still_rejected(self):
        with self.assertRaises(ValueError):
            capabilities.validate("type_text", {"app": "notepad", "text": "字" * 20001})


class BrowserDefaultTests(unittest.TestCase):
    def test_browser_permission_defaults_to_off(self):
        policy = capabilities.policy_from_config({})
        self.assertFalse(policy.allow_browser)


if __name__ == "__main__":
    unittest.main()
