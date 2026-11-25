"""任务面板批量可视化判据：真 SQLite + 真 QTableWidget。"""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.memory import MemoryStore
from app.task_panel import TaskPanel


class FakeChat:
    def __init__(self, memory):
        self.memory = memory


class TaskPanelBatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))
        self.panel = None

    def tearDown(self):
        if self.panel is not None:
            self.panel.close()
            self.panel.deleteLater()
            self.app.processEvents()
        self.store.close()
        self.tmp.cleanup()

    def _show(self):
        self.panel = TaskPanel(FakeChat(self.store))
        return self.panel

    def _finish_action(self, task_id, step, name, detail, result, status="completed"):
        action_id = self.store.begin_task_action(task_id, name, detail, plan_step=step)
        self.store.finish_task_action(
            action_id, task_id, name, detail, True, result, status
        )

    def test_table_has_execution_mode_column(self):
        panel = self._show()
        self.assertEqual(panel.table.columnCount(), 7)
        self.assertIn("执行方式", [
            panel.table.horizontalHeaderItem(i).text() for i in range(7)
        ])

    def test_all_once_task_shows_batch_authorization_and_step_detail(self):
        task_id = self.store.start_task("在记事本写产品介绍并保存")
        plan = {
            "title": "写产品介绍",
            "approval_scope": "all_once",
            "steps": [
                {"label": "打开记事本", "tool": "open_app", "risk": "normal"},
                {"label": "写入 200 字", "tool": "type_text", "risk": "high"},
            ],
        }
        self.store.update_task_plan(task_id, "写产品介绍", 2, plan=plan)
        self._finish_action(task_id, 1, "open_app", "打开记事本", "计划内批量执行：已启动")
        self._finish_action(task_id, 2, "type_text", "写入 200 字", "计划内批量执行：已输入")
        self.store.finish_task(task_id, "completed")

        panel = self._show()
        self.assertEqual(panel.table.item(0, 4).text(), "整条授权 2")
        progress = panel.table.cellWidget(0, 5)
        self.assertEqual(progress.format(), "整条授权 2/2")
        self.assertIn("执行前仍复核目标", progress.toolTip())
        self.assertIn("#7C5AA6", progress.styleSheet())
        panel.table.selectRow(0)
        detail = panel.batch_detail.toPlainText()
        self.assertIn("① 打开记事本 — 整条授权", detail)
        self.assertIn("② 写入 200 字 — 整条授权", detail)

    def test_t3_three_files_without_plan_show_three_individual(self):
        task_id = self.store.start_task("新建 3 个文件")
        for name in ("fangliang-a.md", "fangliang-b.md", "fangliang-c.md"):
            self.store.log_task_action(
                task_id, "create_text_file", f"新建 {name}", True, f"已创建 {name}",
                status="completed",
            )
        self.store.finish_task(task_id, "completed")

        panel = self._show()
        self.assertEqual(panel.table.item(0, 4).text(), "单项 3")
        progress = panel.table.cellWidget(0, 5)
        self.assertEqual(progress.format(), "单项 3/3")
        self.assertIn("#9AA0A6", progress.styleSheet())
        panel.table.selectRow(0)
        self.assertIn("计划外单步请求", panel.batch_detail.toPlainText())
        self.assertEqual(panel.batch_detail.toPlainText().count("单项"), 3)

    def test_plan_approval_event_is_hidden_from_execution_mode(self):
        task_id = self.store.start_task("批准计划")
        self.store.update_task_plan(task_id, "单步计划", 1, plan={
            "title": "单步计划", "approval_scope": "low_only",
            "steps": [{"label": "打开记事本", "tool": "open_app", "risk": "normal"}],
        })
        self.store.log_task_action(task_id, "plan", "单步计划", True, "用户批准计划")
        self.store.finish_task(task_id, "completed")
        panel = self._show()
        self.assertEqual(panel.table.item(0, 4).text(), "跳过 1")

    def test_running_task_pending_step_is_visible(self):
        task_id = self.store.start_task("正在打开应用")
        plan = {"title": "打开应用", "approval_scope": "low_only",
                "steps": [{"label": "打开记事本", "tool": "open_app", "risk": "normal"}]}
        self.store.update_task_plan(task_id, "打开应用", 1, plan=plan)
        self.store.begin_task_action(task_id, "open_app", "打开记事本", plan_step=1)
        panel = self._show()
        self.assertEqual(panel.table.item(0, 4).text(), "待执行 1")
        self.assertIn("#B7C6D6", panel.table.cellWidget(0, 5).styleSheet())

    def test_refresh_keeps_selection_detail_in_sync(self):
        task_id = self.store.start_task("整条授权任务")
        plan = {
            "title": "写说明", "approval_scope": "all_once",
            "steps": [{"label": "写说明", "tool": "type_text", "risk": "high"}],
        }
        self.store.update_task_plan(task_id, "写说明", 1, plan=plan)
        self._finish_action(task_id, 1, "type_text", "写说明", "计划内批量执行：已输入")
        panel = self._show()
        panel.table.selectRow(0)
        before = panel.batch_detail.toPlainText()
        self.assertIn("整条授权", before)
        panel.refresh()
        self.assertEqual(panel.batch_detail.toPlainText(), before)


if __name__ == "__main__":
    unittest.main()
