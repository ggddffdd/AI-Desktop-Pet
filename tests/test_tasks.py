import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.chat_panel import ChatPanel
from app.memory import MemoryStore
from app.task_panel import TaskPanel


class FakeChat:
    def __init__(self, memory):
        self.memory = memory


class TaskJournalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_lifecycle_records_plan_actions_and_completion(self):
        task_id = self.store.start_task("打开记事本并写一段介绍")
        self.store.update_task_plan(task_id, "写产品介绍", 2)
        self.store.log_task_action(task_id, "open_app", "记事本", True, "已启动")
        self.assertTrue(self.store.finish_task(task_id, "completed"))

        row = self.store.task_rows()[0]
        self.assertEqual(row["goal"], "打开记事本并写一段介绍")
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["plan_title"], "写产品介绍")
        self.assertEqual(row["planned_steps"], 2)
        self.assertEqual(row["action_count"], 1)
        actions = self.store.task_actions(task_id)
        self.assertEqual(actions[0]["action"], "open_app")
        self.assertTrue(actions[0]["approved"])

    def test_recover_marks_running_task_interrupted(self):
        task_id = self.store.start_task("未完成的任务")
        self.assertEqual(self.store.recover_running_tasks(), 1)
        row = self.store.task_rows()[0]
        self.assertEqual(row["id"], task_id)
        self.assertEqual(row["status"], "interrupted")
        self.assertFalse(self.store.finish_task(task_id, "completed"))

    def test_panel_lists_and_prefills_selected_goal(self):
        task_id = self.store.start_task("找回上周的项目文件")
        self.store.update_task_plan(task_id, "搜索文件", 1)
        panel = TaskPanel(FakeChat(self.store))
        try:
            self.assertEqual(panel.table.rowCount(), 1)
            self.assertIn("找回上周的项目文件", panel.table.item(0, 2).text())
            goals = []
            panel.resume_requested.connect(goals.append)
            panel.table.selectRow(0)
            panel._resume()
            self.assertEqual(goals, ["找回上周的项目文件"])
        finally:
            panel.close()
            panel.deleteLater()

    def test_chat_panel_writes_task_journal(self):
        old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "chat-memory.db")
        chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})
        try:
            task_id = chat.memory.start_task("打开网站")
            chat.current_task_id = task_id
            chat._on_plan_requested("plan-task", {
                "title": "打开网站",
                "steps": [{"tool": "open_website", "label": "打开网站", "risk": "normal"}],
            })
            chat.log_action("open_website", "https://example.com", True, "已打开")
            chat._finish_task("completed")

            row = chat.memory.task_rows()[0]
            self.assertEqual(row["status"], "completed")
            self.assertEqual(row["plan_title"], "打开网站")
            self.assertEqual(row["action_count"], 1)
        finally:
            chat.shutdown()
            self.app.processEvents()
            cfg.MEMORY_DB = old_db


if __name__ == "__main__":
    unittest.main()
