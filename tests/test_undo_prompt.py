"""B6：托盘「撤销」必须覆盖文件引擎与办公引擎所有可撤销动作。"""
import unittest

from app import actions
from app.undo_prompt import undo_prompt


class UndoPromptTests(unittest.TestCase):
    def test_every_undoable_action_has_prompt(self):
        """改坏必红：UNDOABLE_ACTIONS 新增动作却没有托盘文案就会失败。"""
        samples = {
            "create_text_file": {"path": "C:/x.txt"},
            "append_text_file": {"path": "C:/x.txt", "result": {"backup": "C:/x.bak"}},
            "overwrite_text_file": {"path": "C:/x.txt", "result": {"backup": "C:/x.bak"}},
            "make_dir": {"path": "C:/d"},
            "copy_file": {"src": "C:/a", "dst": "C:/b"},
            "move_path": {"src": "C:/a", "dst": "C:/b"},
            "xlsx_write_cells": {"path": "C:/x.xlsx", "result": {"backup": "C:/x.bak"}},
            "docx_write_text": {"path": "C:/x.docx", "result": {"backup": "C:/x.bak"}},
            "create_docx": {"path": "C:/new.docx"},
            "create_xlsx": {"path": "C:/new.xlsx"},
            "create_pptx": {"path": "C:/new.pptx"},
            "create_pdf": {"path": "C:/new.pdf"},
            "set_volume": {"level": 30, "result": {"backup": "49"}},
        }
        for name in actions.UNDOABLE_ACTIONS:
            self.assertIn(name, samples, f"测试缺样例：{name}")
            prompt = undo_prompt(name, samples[name])
            self.assertIsNotNone(prompt, name)
            title, text = prompt
            self.assertTrue(title.startswith("撤销"), name)
            self.assertTrue(text.strip(), name)

    def test_backup_required_for_restore_actions(self):
        for name in ("append_text_file", "overwrite_text_file", "xlsx_write_cells", "docx_write_text"):
            self.assertIsNone(undo_prompt(name, {"path": "C:/x"}), name)
            self.assertIsNone(undo_prompt(name, {"path": "C:/x", "result": "已写入"}), name)

    def test_missing_fields_return_none(self):
        self.assertIsNone(undo_prompt("make_dir", {}))
        self.assertIsNone(undo_prompt("copy_file", {"src": "C:/a"}))
        self.assertIsNone(undo_prompt("move_path", {"dst": "C:/b"}))
        self.assertIsNone(undo_prompt("copy_file", "not a dict"))

    def test_copy_prompt_mentions_recycle_bin(self):
        _title, text = undo_prompt("copy_file", {"src": "C:/a", "dst": "C:/b"})
        self.assertIn("回收站", text)
        self.assertIn("C:/b", text)

    def test_unknown_action_returns_none(self):
        self.assertIsNone(undo_prompt("delete_path", {"path": "C:/x"}))
        self.assertIsNone(undo_prompt("open_app", {"app": "notepad"}))


if __name__ == "__main__":
    unittest.main()
