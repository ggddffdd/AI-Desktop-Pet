"""项目记忆（Step 1）测试：项目表、路径匹配、上下文注入格式、工具接线。"""
import os
import tempfile
import unittest

from app import ai_client
from app.memory import MemoryStore


class ProjectStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_remember_and_list(self):
        self.store.remember_project("桌宠AI电脑", r"D:\AI-Desktop-Pet", "在做能力层")
        rows = self.store.list_projects()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "桌宠AI电脑")
        self.assertEqual(rows[0]["root_path"], r"D:\AI-Desktop-Pet")
        self.assertEqual(rows[0]["note"], "在做能力层")

    def test_blank_fields_do_not_erase_existing_values(self):
        self.store.remember_project("A", r"D:\A", "第一版进度", r"D:\A\main.py")
        self.store.remember_project("A", note="第二版进度")
        row = self.store.project("A")
        self.assertEqual(row["note"], "第二版进度")
        self.assertEqual(row["root_path"], r"D:\A")
        self.assertEqual(row["last_file"], r"D:\A\main.py")

    def test_empty_name_rejected(self):
        with self.assertRaises(ValueError):
            self.store.remember_project("   ")

    def test_find_project_by_path_prefers_longest_prefix(self):
        self.store.remember_project("父目录", r"D:\Work")
        self.store.remember_project("子项目", r"D:\Work\pet")
        hit = self.store.find_project_by_path(r"D:\Work\pet\app\main.py")
        self.assertEqual(hit["name"], "子项目")
        hit2 = self.store.find_project_by_path(r"D:\Work\other\x.txt")
        self.assertEqual(hit2["name"], "父目录")
        self.assertIsNone(self.store.find_project_by_path(r"C:\Windows"))

    def test_update_progress_requires_something(self):
        self.store.remember_project("B", r"D:\B")
        with self.assertRaises(ValueError):
            self.store.update_project_progress("B")
        self.assertTrue(self.store.update_project_progress("B", last_file=r"D:\B\x.py"))
        self.assertEqual(self.store.project("B")["last_file"], r"D:\B\x.py")

    def test_format_projects_is_bounded_and_labels_itself(self):
        for index in range(30):
            self.store.remember_project(f"项目{index}", f"D:\\p{index}", "进度" * 50)
        text = self.store.format_projects(max_chars=300)
        self.assertIn("已知项目", text)
        self.assertIn("省略", text)
        self.assertLessEqual(len(text), 400)

    def test_delete_project(self):
        self.store.remember_project("C")
        self.assertTrue(self.store.delete_project("C"))
        self.assertEqual(self.store.list_projects(), [])


class ProjectTaskLinkTests(unittest.TestCase):
    """任务按项目归档 + 当前项目。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_current_project_roundtrip(self):
        self.assertEqual(self.store.get_current_project(), "")
        self.store.set_current_project("桌宠AI电脑")
        self.assertEqual(self.store.get_current_project(), "桌宠AI电脑")
        self.store.set_current_project("")
        self.assertEqual(self.store.get_current_project(), "")

    def test_tasks_carry_project_and_can_be_filtered(self):
        a = self.store.start_task("做 A", project="项目A")
        b = self.store.start_task("做 B", project="项目B")
        self.store.finish_task(a, "completed")
        self.store.finish_task(b, "failed", "炸了")

        only_a = self.store.task_rows(project="项目A")
        self.assertEqual(len(only_a), 1)
        self.assertEqual(only_a[0]["goal"], "做 A")
        self.assertEqual(only_a[0]["project"], "项目A")
        self.assertEqual(len(self.store.task_rows()), 2)
        self.assertEqual(
            self.store.project_task_counts(), {"项目A": 1, "项目B": 1}
        )

    def test_task_without_project_still_works(self):
        task_id = self.store.start_task("随便做点啥")
        self.store.finish_task(task_id, "completed")
        row = self.store.task_rows()[0]
        self.assertEqual(row["project"], "")


class ProjectPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from app import project_panel as pp

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))
        self.store.remember_project("桌宠AI电脑", r"D:\AI-Desktop-Pet", "在做能力层")

        class FakeChat:
            memory = self.store

        self.panel = pp.ProjectPanel(FakeChat())

    def tearDown(self):
        try:
            self.panel.close()
            self.panel.deleteLater()
            self.store.close()
        finally:
            self.tmp.cleanup()

    def test_lists_projects(self):
        self.assertEqual(self.panel.table.rowCount(), 1)
        self.assertIn("桌宠AI电脑", self.panel.table.item(0, 0).text())

    def test_set_current_project_from_panel(self):
        self.panel.table.selectRow(0)
        self.panel._set_current()
        self.assertEqual(self.store.get_current_project(), "桌宠AI电脑")
        self.assertIn("★", self.panel.table.item(0, 0).text())


class ProjectToolWiringTests(unittest.TestCase):
    def test_tool_specs_are_registered(self):
        names = {
            item["function"]["name"]
            for item in ai_client.TOOLS
            if isinstance(item, dict) and "function" in item
        }
        self.assertIn("remember_project", names)
        self.assertIn("list_projects", names)

    def test_remember_project_is_a_side_effect_tool(self):
        self.assertIn("remember_project", ai_client.SIDE_EFFECT_TOOLS)
        self.assertNotIn("list_projects", ai_client.SIDE_EFFECT_TOOLS)

    def test_labels_exist(self):
        self.assertEqual(ai_client.tool_label("remember_project"), "记录项目")
        self.assertEqual(ai_client.tool_label("list_projects"), "读取项目清单")


if __name__ == "__main__":
    unittest.main()
