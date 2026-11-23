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


if __name__ == "__main__":
    unittest.main()
