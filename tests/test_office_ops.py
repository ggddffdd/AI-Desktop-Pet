"""v0.9.0 办公文档编辑引擎（app/office_ops.py）专项测试。

判据要点（改坏必红）：
- 真库往返：openpyxl 写入后读回原值保留、docx 追加段落不破坏原文档；
- 只改现有文件：xlsx/docx 不存在一律拒绝（模型不能新建办公文档）；
- TOCTOU：确认后文件变化 → revalidate 拒绝；
- 备份 fail closed + undo 从备份恢复；
- 越界拒绝：非白名单路径、错误扩展名、不存在的工作表/样式、超上限。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
from docx import Document

from app import office_ops


class XlsxWriteTests(unittest.TestCase):
    def _make_workbook(self, folder, name="book.xlsx"):
        path = os.path.join(folder, name)
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "数据"
        sheet["A1"] = "原始标题"
        sheet["A2"] = 7
        workbook.save(path)
        workbook.close()
        return path

    def test_roundtrip_preserves_existing_cells(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_workbook(folder)
                label, value = office_ops.validate("xlsx_write_cells", {
                    "path": path, "sheet": "数据",
                    "cells": {"B1": "新列", "C1": 42, "C2": 3.14}})
                self.assertIn("book.xlsx", label)
                label2, value2 = office_ops.revalidate("xlsx_write_cells", value)
                result = office_ops.execute("xlsx_write_cells", value2)
                ok, msg = office_ops.verify("xlsx_write_cells", value2)
                self.assertTrue(ok, msg)
                workbook = openpyxl.load_workbook(path)
                sheet = workbook["数据"]
                self.assertEqual(sheet["A1"].value, "原始标题")  # 原数据保留
                self.assertEqual(sheet["A2"].value, 7)
                self.assertEqual(sheet["B1"].value, "新列")
                self.assertEqual(sheet["C1"].value, 42)
                self.assertEqual(sheet["C2"].value, 3.14)
                workbook.close()
                # undo 恢复
                office_ops.undo("xlsx_write_cells", {**value2, "result": result})
                workbook = openpyxl.load_workbook(path)
                sheet = workbook["数据"]
                self.assertIsNone(sheet["B1"].value)
                self.assertEqual(sheet["A1"].value, "原始标题")
                workbook.close()

    def test_default_sheet_is_first(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_workbook(folder)
                label, value = office_ops.validate("xlsx_write_cells", {
                    "path": path, "cells": {"A3": "默认表"}})
                self.assertIn("数据", label)
                file_ops_reval = office_ops.revalidate("xlsx_write_cells", value)
                office_ops.execute("xlsx_write_cells", file_ops_reval[1])
                workbook = openpyxl.load_workbook(path)
                self.assertEqual(workbook["数据"]["A3"].value, "默认表")
                workbook.close()

    def test_reject_missing_file_wrong_ext_bad_sheet(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                with self.assertRaises(ValueError):
                    office_ops.validate("xlsx_write_cells", {
                        "path": os.path.join(folder, "ghost.xlsx"), "cells": {"A1": 1}})
                txt = os.path.join(folder, "note.txt")
                with open(txt, "w", encoding="utf-8") as handle:
                    handle.write("x")
                with self.assertRaises(ValueError):
                    office_ops.validate("xlsx_write_cells", {"path": txt, "cells": {"A1": 1}})
                path = self._make_workbook(folder)
                with self.assertRaises(ValueError):
                    office_ops.validate("xlsx_write_cells", {
                        "path": path, "sheet": "不存在", "cells": {"A1": 1}})

    def test_reject_oversize_cells_and_outside_whitelist(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                cells = {f"A{i}": i for i in range(1, 202)}
                with self.assertRaises(ValueError):
                    office_ops.validate("xlsx_write_cells", {
                        "path": os.path.join(folder, "book.xlsx"), "cells": cells})
                with self.assertRaises(ValueError):
                    office_ops.validate("xlsx_write_cells", {
                        "path": os.path.join(other, "evil.xlsx"), "cells": {"A1": 1}})

    def test_toctou_rejects_changed_file(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_workbook(folder)
                label, value = office_ops.validate("xlsx_write_cells", {
                    "path": path, "cells": {"B1": "x"}})
                # 确认后外部重写文件
                workbook = openpyxl.Workbook()
                workbook.save(path)
                workbook.close()
                with self.assertRaises(ValueError):
                    office_ops.revalidate("xlsx_write_cells", value)

    def test_backup_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]), \
                 patch("app.office_ops._make_backup", side_effect=RuntimeError("备份失败")):
                path = self._make_workbook(folder)
                label, value = office_ops.validate("xlsx_write_cells", {
                    "path": path, "cells": {"B1": "x"}})
                with self.assertRaises(RuntimeError):
                    office_ops.execute("xlsx_write_cells", value)
                workbook = openpyxl.load_workbook(path)
                self.assertIsNone(workbook["数据"]["B1"].value)
                workbook.close()


class DocxWriteTests(unittest.TestCase):
    def _make_document(self, folder, name="doc.docx"):
        path = os.path.join(folder, name)
        document = Document()
        document.add_paragraph("原有段落")
        document.save(path)
        return path

    def test_roundtrip_preserves_paragraphs_with_undo(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_document(folder)
                label, value = office_ops.validate("docx_write_text", {
                    "path": path, "text": "第一段\n\n第二段"})
                self.assertIn("doc.docx", label)
                label2, value2 = office_ops.revalidate("docx_write_text", value)
                result = office_ops.execute("docx_write_text", value2)
                ok, msg = office_ops.verify("docx_write_text", value2)
                self.assertTrue(ok, msg)
                document = Document(path)
                texts = [p.text for p in document.paragraphs]
                self.assertEqual(texts[0], "原有段落")  # 原段落保留
                self.assertEqual(texts[1], "第一段")
                self.assertEqual(texts[2], "第二段")
                office_ops.undo("docx_write_text", {**value2, "result": result})
                document = Document(path)
                texts = [p.text for p in document.paragraphs]
                self.assertEqual(texts, ["原有段落"])

    def test_style_applied_and_unknown_style_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_document(folder)
                label, value = office_ops.validate("docx_write_text", {
                    "path": path, "text": "标题内容", "style": "Title"})
                label2, value2 = office_ops.revalidate("docx_write_text", value)
                office_ops.execute("docx_write_text", value2)
                document = Document(path)
                self.assertEqual(document.paragraphs[-1].style.name, "Title")
                with self.assertRaises(ValueError):
                    office_ops.validate("docx_write_text", {
                        "path": path, "text": "x", "style": "NoSuchStyleXYZ"})

    def test_reject_missing_file_wrong_ext_and_outside(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                with self.assertRaises(ValueError):
                    office_ops.validate("docx_write_text", {
                        "path": os.path.join(folder, "ghost.docx"), "text": "x"})
                xlsx = os.path.join(folder, "book.xlsx")
                workbook = openpyxl.Workbook()
                workbook.save(xlsx)
                workbook.close()
                with self.assertRaises(ValueError):
                    office_ops.validate("docx_write_text", {"path": xlsx, "text": "x"})
                with self.assertRaises(ValueError):
                    office_ops.validate("docx_write_text", {
                        "path": os.path.join(other, "evil.docx"), "text": "x"})

    def test_toctou_and_backup_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_document(folder)
                label, value = office_ops.validate("docx_write_text", {
                    "path": path, "text": "x"})
                Document(path).save(path)  # 确认后重写
                with self.assertRaises(ValueError):
                    office_ops.revalidate("docx_write_text", value)
            with patch("app.file_ops.whitelist_roots", return_value=[folder]), \
                 patch("app.office_ops._make_backup", side_effect=RuntimeError("备份失败")):
                label, value = office_ops.validate("docx_write_text", {
                    "path": path, "text": "y"})
                with self.assertRaises(RuntimeError):
                    office_ops.execute("docx_write_text", value)
                document = Document(path)
                self.assertEqual([p.text for p in document.paragraphs], ["原有段落"])


class RegistryConsistencyTests(unittest.TestCase):
    def test_office_actions_route_to_office_engine(self):
        from app import capabilities
        reg = capabilities._REGISTRY
        for name in ("xlsx_write_cells", "docx_write_text"):
            cap = reg.get(name)
            self.assertEqual(cap.execute.__module__, "app.office_ops", name)
            self.assertTrue(cap.undoable, name)
            self.assertTrue(reg.has_undo(name), name)

    def test_validate_via_registry_end_to_end(self):
        """从 registry 入口走完整权限链（check_toggle → validate → check）。"""
        from app import capabilities
        reg = capabilities._REGISTRY
        with tempfile.TemporaryDirectory() as folder:
            with patch("app.file_ops.whitelist_roots", return_value=[folder]):
                path = self._make_workbook_static(folder)
                policy = capabilities.policy_from_config({"permissions": {}})
                label, value = reg.validate("xlsx_write_cells", {
                    "path": path, "cells": {"B1": 1}}, policy=policy)
                self.assertIn("book.xlsx", label)
                # 关闸后应被拒
                denied_policy = capabilities.policy_from_config({
                    "permissions": {"allow_file_write": False}})
                with self.assertRaises(capabilities.PermissionDenied):
                    reg.validate("xlsx_write_cells", {
                        "path": path, "cells": {"B1": 1}}, policy=denied_policy)

    @staticmethod
    def _make_workbook_static(folder):
        path = os.path.join(folder, "book.xlsx")
        workbook = openpyxl.Workbook()
        workbook.active["A1"] = "x"
        workbook.save(path)
        workbook.close()
        return path


if __name__ == "__main__":
    unittest.main()
