"""定时任务页的真 GUI 判据：不伪造执行，只验证展示与管理入口。"""
import os
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import QApplication, QDialog

from app import memory as memory_mod
from app import task_scheduler as ts
from app.task_panel import ScheduleDialog, TaskPanel


class FakeChat:
    def __init__(self, store):
        self.memory = store


class TaskPanelScheduledTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xiaoban-sched-ui-")
        self.store = memory_mod.MemoryStore(path=os.path.join(self.tmp, "memory.db"))
        self.addCleanup(self.store.close)
        self.now = time.mktime((2026, 11, 25, 8, 0, 0, 0, 0, -1))
        self.sched = ts.TaskScheduler(self.store, clock=lambda: self.now)
        task = self.store.start_task("写周报")
        self.store.finish_task(task, "interrupted")
        self.task_id = task
        self.panel = TaskPanel(FakeChat(self.store), scheduler=self.sched)
        self.addCleanup(self.panel.close)

    def test_history_page_controls_remain_intact(self):
        self.assertEqual(self.panel.table.columnCount(), 7)
        self.assertIsNotNone(self.panel.batch_detail)
        self.assertIsNotNone(self.panel.continue_btn)
        self.assertEqual(self.panel.tabs.count(), 2)
        self.assertEqual(self.panel.tabs.tabText(1), "定时任务")

    def test_schedule_dialog_rejects_bad_input(self):
        d = ScheduleDialog()
        self.assertIsNone(d.payload())
        d.goal_edit.setText("测试")
        d.kind_combo.setCurrentIndex(1)
        d.daily_edit.setText("99:99")
        self.assertIsNone(d.payload())
        d.daily_edit.setText("09:00")
        payload = d.payload()
        self.assertEqual(payload["schedule_kind"], "daily")
        self.assertEqual(payload["schedule_value"], "09:00")
        d.kind_combo.setCurrentIndex(2)
        self.assertEqual(d.payload()["schedule_value"], 3600)
        d.kind_combo.setCurrentIndex(0)
        d.when_edit.setDateTime(QDateTime.fromSecsSinceEpoch(int(self.now) + 10))
        self.assertIsNone(d.payload())

    def test_schedule_dialog_requires_task_number_for_resume(self):
        d = ScheduleDialog()
        d.goal_edit.setText("到点续跑")
        d.mode_combo.setCurrentIndex(1)
        self.assertIsNone(d.payload())
        d.ref_edit.setText(str(self.task_id))
        payload = d.payload()
        self.assertEqual(payload["mode"], "resume")
        self.assertEqual(payload["task_id"], self.task_id)

    def test_panel_lists_real_queue_and_shows_never_execute_wording(self):
        job = self.sched.add("每天九点检查计划", "daily", "09:00", note="只提醒")
        self.panel.refresh_scheduled()
        self.assertEqual(self.panel.sched_table.rowCount(), 1)
        row = [self.panel.sched_table.item(0, col).text() for col in range(6)]
        self.assertEqual(row[0], str(job["id"]))
        self.assertEqual(row[1], "每天九点检查计划")
        self.assertIn("每天 09:00", row[2])
        self.assertEqual(row[3], "只提醒")
        self.assertIn("不自动放行副作用", self.panel.sched_status.text())

    def test_panel_shows_downgrade_reason_not_silent_auto_run(self):
        job = self.sched.add("定时续跑周报", "once", int(self.now) + 300,
                             mode="resume", task_id=self.task_id)
        events = self.sched.due(now=self.now + 400)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "notify")
        self.assertIn("未开启", events[0]["reason"])
        self.panel.refresh_scheduled()
        self.assertIn("已降级", self.panel.sched_table.item(0, 3).text())
        self.assertIn("未开启", self.panel.sched_table.item(0, 3).toolTip())
        self.sched.mark_fired(job["id"], events[0]["slot"], now=self.now + 400)
        self.panel.refresh_scheduled()
        self.assertIn("上次已触发", self.panel.sched_table.item(0, 5).text())

    def test_pause_resume_and_start_emit_real_signal(self):
        job = self.sched.add("十点交电费", "once", int(self.now) + 600)
        self.panel.refresh_scheduled()
        self.panel.sched_table.selectRow(0)
        self.panel._toggle_scheduled()
        self.assertEqual(self.store.scheduled_task(job["id"])["status"], "paused")
        self.assertEqual(self.panel.sched_toggle_btn.text(), "恢复")
        self.panel._toggle_scheduled()
        self.assertEqual(self.store.scheduled_task(job["id"])["status"], "active")

        received = []
        self.panel.scheduled_start_requested.connect(
            lambda goal, ref: received.append((goal, ref))
        )
        self.panel.sched_table.selectRow(0)
        self.panel._start_scheduled()
        self.assertEqual(received, [("十点交电费", 0)])

    def test_delete_removes_real_row(self):
        job = self.sched.add("删掉我", "once", int(self.now) + 600)
        self.panel.refresh_scheduled()
        self.panel.sched_table.selectRow(0)
        self.panel._delete_scheduled()
        self.assertIsNone(self.store.scheduled_task(job["id"]))
        self.assertEqual(self.panel.sched_table.rowCount(), 0)

    def test_no_scheduler_shows_honest_status(self):
        panel = TaskPanel(FakeChat(self.store), scheduler=None)
        self.addCleanup(panel.close)
        self.assertEqual(panel.sched_table.rowCount(), 0)
        self.assertIn("尚未就绪", panel.sched_status.text())


if __name__ == "__main__":
    unittest.main()
