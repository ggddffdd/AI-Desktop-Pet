import csv
import os
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.audit_panel import AuditPanel
from app.memory import MemoryStore


class FakeChat:
    def __init__(self, memory):
        self.memory = memory


class AuditPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))
        self.panel = AuditPanel(FakeChat(self.store))

    def tearDown(self):
        self.panel.close()
        self.store.close()
        self.tmp.cleanup()

    def test_filters_by_action_and_displays_rows(self):
        self.store.log_audit("open_app", "打开记事本", True, "已启动记事本")
        self.store.log_audit("type_text", "输入文字", False, "用户取消")
        self.panel.refresh()

        self.assertEqual(self.panel.table.rowCount(), 2)
        index = self.panel.action_combo.findData("open_app")
        self.assertGreaterEqual(index, 0)
        self.panel.action_combo.setCurrentIndex(index)
        self.panel.refresh()
        self.assertEqual(self.panel.table.rowCount(), 1)
        self.assertIn("打开记事本", self.panel.table.item(0, 2).text())

    def test_permission_events_have_distinct_status_labels(self):
        self.store.log_audit(
            "permission_change",
            "应用新增：calculator；允许创建文件：关",
            True,
            "设置已保存并应用",
        )
        self.store.log_audit(
            "permission_denied",
            "open_app [app:calculator]: 该应用不在当前权限范围内",
            False,
            "请求未进入确认",
        )
        self.store.log_audit("browser_click", "点击网页：#go", True, "已点击")
        self.panel.refresh()
        statuses = {
            self.panel.table.item(row, 1).text(): self.panel.table.item(row, 4).text()
            for row in range(self.panel.table.rowCount())
        }
        self.assertEqual(statuses["权限变更"], "已应用")
        self.assertEqual(statuses["权限拒绝"], "拒绝")
        self.assertEqual(statuses["点击网页"], "批准")

    def test_time_filter_can_hide_old_rows(self):
        with self.store._lock:
            self.store._conn.execute(
                "INSERT INTO audit(created_at, action, detail, approved, result) VALUES (?, ?, ?, ?, ?)",
                (time.time() - 40 * 24 * 60 * 60, "open_app", "旧记录", 1, "ok"),
            )
            self.store._conn.commit()
        self.store.log_audit("open_app", "新记录", True, "ok")
        self.panel.time_combo.setCurrentIndex(2)  # 最近 7 天
        self.panel.refresh()

        self.assertEqual(self.panel.table.rowCount(), 1)
        self.assertIn("新记录", self.panel.table.item(0, 2).text())

    def test_export_rows_writes_csv_and_guards_formulas(self):
        rows = [
            {
                "created_at": 1700000000.0,
                "action": "plan",
                "detail": "=危险公式",
                "approved": 1,
                "result": "已批准",
            }
        ]
        target = os.path.join(self.tmp.name, "audit.csv")
        AuditPanel.export_rows(target, rows)
        with open(target, "r", encoding="utf-8-sig", newline="") as f:
            content = list(csv.reader(f))
        self.assertEqual(content[0][0], "时间")
        self.assertEqual(content[1][4], "批准")
        self.assertTrue(content[1][2].startswith("'="))


if __name__ == "__main__":
    unittest.main()
