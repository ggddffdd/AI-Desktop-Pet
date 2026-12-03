import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.memory import MemoryStore
from app.memory_panel import MemoryPanel


class _Chat:
    def __init__(self, store):
        self.memory = store


class MemoryPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.store = MemoryStore()
        self.chat = _Chat(self.store)
        self.panel = MemoryPanel(self.chat)

    def tearDown(self):
        self.panel.deleteLater()
        self.app.processEvents()
        self.store.close()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def test_shows_summary_and_facts(self):
        self.store.set_summary("用户在做电力项目。", 8)
        self.store.set_fact("称呼", "老张")
        self.panel.refresh()

        self.assertIn("电力项目", self.panel.summary_edit.toPlainText())
        self.assertEqual(self.panel.table.rowCount(), 1)
        self.assertEqual(self.panel.table.item(0, 0).text(), "称呼")

    def test_manual_add_writes_to_memory(self):
        self.panel.key_edit.setText("项目")
        self.panel.value_edit.setText("AI 桌宠")
        self.panel._add_fact()

        self.assertEqual(self.store.get_facts()["项目"], "AI 桌宠")
        self.assertEqual(self.panel.table.rowCount(), 1)

    def test_missing_store_is_handled_without_crashing(self):
        self.chat.memory = None
        self.panel.refresh()
        self.assertFalse(self.panel.table.isEnabled())
        self.assertIn("不可用", self.panel.summary_edit.toPlainText())

    def _select_row_of(self, key):
        for row in range(self.panel.table.rowCount()):
            if self.panel.table.item(row, 0).text() == key:
                self.panel.table.selectRow(row)
                return row
        self.fail("表格里找不到 %s 这一行" % key)

    def test_candidate_row_is_marked_and_confirm_upgrades_it(self):
        """候选记忆在表格里要看得出是候选，点「确认选中」要真的落库升级。

        v1.0.7 的 M7 变异（把 `store.confirm_fact(key)` 改成 `False`）原来只能
        靠「源码里还有没有这个字符串」判断，不走真实调用。这条改成走面板真实
        路径：变异后状态列不会从「候选·待确认」变成「已确认」，必红。
        """
        self.store.set_fact("偏好", "喜欢简短", confidence="candidate")
        self.panel.refresh()

        row = self._select_row_of("偏好")
        self.assertEqual(row, 0)
        self.assertIn("候选", self.panel.table.item(0, 2).text())
        self.assertNotIn("偏好", self.store.get_facts())

        self.panel._confirm_selected()

        self.assertIn("偏好", self.store.get_facts(), "确认后必须进已确认集合")
        self.assertEqual(self.store.get_facts()["偏好"], "喜欢简短")
        self.assertIn("已确认", self.panel.table.item(0, 2).text())
        self.assertIn("已确认", self.panel.status.text())

    def test_confirm_without_selection_does_not_claim_success(self):
        self.store.set_fact("称呼", "老王")
        self.panel.refresh()
        self.panel.table.clearSelection()
        self.panel._confirm_selected()
        self.assertIn("请先选中", self.panel.status.text())


if __name__ == "__main__":
    unittest.main()
