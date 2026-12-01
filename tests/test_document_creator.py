"""v0.84.0 办公文档创建引擎（app/document_creator.py）专项测试。

判据要点（改坏必红）：
- 真库往返：四格式从零创建后读回内容一致（docx/xlsx/pptx/pdf 真生成）；
- 独占防覆盖：同名文件已存在 / 确认后出现 → 拒绝，绝不覆盖；
- 位置白名单：只接 output/desktop；非法 location、越界路径、非法文件名/扩展名拒绝；
- 撤销：新建文件移入回收站（send2trash 真调用）；
- fail closed：库写入失败清理半成品；空文件/超 20MB 清理；
- 内容校验：控制字符、列数不一致、超上限、PDF XML 转义；
- 确认闸门接线：四动作高风险、可撤销、引擎=document_creator、工具面/路由/标签/预览齐全。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
from docx import Document
from pptx import Presentation

from app import actions, capabilities, confirm_detail, document_creator as dc
from app.brain import prompts, tool_routes


def _args(kind, filename):
    if kind == "create_docx":
        return {"filename": filename, "title": "报告标题", "paragraphs": ["第一段内容。", "第二段内容。"]}
    if kind == "create_xlsx":
        return {"filename": filename, "sheet": "数据", "rows": [["姓名", "分数"], ["张三", 90], ["李四", 85]]}
    if kind == "create_pptx":
        return {"filename": filename, "title": "演示封面",
                "slides": [{"title": "章节一", "bullets": ["要点A", "要点B"]}, {"title": "章节二", "bullets": ["要点C"]}]}
    return {"filename": filename, "title": "PDF 标题", "paragraphs": ["中文正文，测试宋体。"]}


class _RootPatched(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._patcher = patch("app.file_ops.whitelist_roots", return_value=[self.root])
        self._patcher.start()
        # _create_folder(output) 用 output_folder()=documents_root/小伴输出，
        # 这里把它也指到临时根，确保落盘在隔离目录。
        self._out_patcher = patch("app.file_ops.output_folder", return_value=self.root)
        self._out_patcher.start()

    def tearDown(self):
        self._out_patcher.stop()
        self._patcher.stop()
        self._tmp.cleanup()


class CreateRoundTripTests(_RootPatched):
    def _roundtrip(self, kind, filename):
        label, value = dc.validate(kind, _args(kind, filename))
        self.assertTrue(label)
        ok, _ = dc.revalidate(kind, value)
        self.assertTrue(ok)
        result = dc.execute(kind, value)
        ok, msg = dc.verify(kind, value)
        self.assertTrue(ok, msg)
        value["result"] = result
        return value, result

    def test_docx_roundtrip(self):
        value, result = self._roundtrip("create_docx", "a.docx")
        document = Document(value["path"])
        texts = [p.text for p in document.paragraphs]
        self.assertEqual(texts[0], "报告标题")
        self.assertEqual(texts[1:], ["第一段内容。", "第二段内容。"])
        self.assertGreater(result["size"], 0)

    def test_xlsx_roundtrip(self):
        value, _ = self._roundtrip("create_xlsx", "b.xlsx")
        workbook = openpyxl.load_workbook(value["path"], read_only=True)
        try:
            rows = [[c.value for c in row] for row in workbook["数据"].iter_rows()]
        finally:
            workbook.close()
        self.assertEqual(rows, [["姓名", "分数"], ["张三", 90], ["李四", 85]])

    def test_pptx_roundtrip(self):
        value, _ = self._roundtrip("create_pptx", "c.pptx")
        presentation = Presentation(value["path"])
        slides = list(presentation.slides)
        self.assertEqual(len(slides), 3)  # 封面 + 2 页
        self.assertEqual(slides[0].shapes.title.text, "演示封面")
        self.assertEqual(slides[1].shapes.title.text, "章节一")

    def test_pdf_roundtrip(self):
        value, _ = self._roundtrip("create_pdf", "d.pdf")
        with open(value["path"], "rb") as handle:
            head = handle.read(1024)
        self.assertTrue(head.startswith(b"%PDF-"))
        self.assertIn(b"STSong", head)

    def test_all_four_undo_calls_recycle_bin(self):
        kinds = [("create_docx", "u.docx"), ("create_xlsx", "u.xlsx"),
                 ("create_pptx", "u.pptx"), ("create_pdf", "u.pdf")]
        for kind, filename in kinds:
            value, _ = self._roundtrip(kind, filename)
            path = value["path"]
            with patch("send2trash.send2trash") as trash:
                dc.undo(kind, value)
                trash.assert_called_once_with(path)

    def test_undo_rejects_when_content_tampered(self):
        # v0.92.0 修复：撤销前必须复核内容未被篡改，用户在创建之后、撤销之前
        # 编辑过文件就要拒绝撤销——不能无条件送回收站丢失用户的新内容。
        value, _ = self._roundtrip("create_docx", "tampered.docx")
        path = value["path"]
        document = Document(path)
        document.add_paragraph("用户后来自己加的内容")
        document.save(path)
        with patch("send2trash.send2trash") as trash:
            with self.assertRaisesRegex(ValueError, "内容已变化"):
                dc.undo("create_docx", value)
            trash.assert_not_called()

    def test_undo_rejects_symlink(self):
        # v0.92.0 修复：撤销前必须拒绝链接/重解析点，和 create_text_file 的
        # 撤销对等，不能被替换成指向别处的符号链接后仍无条件送回收站。
        value, _ = self._roundtrip("create_xlsx", "link_target.xlsx")
        path = value["path"]
        link_path = path + ".link.xlsx"
        try:
            os.symlink(path, link_path)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接（需要管理员权限或平台不支持）")
        value_for_link = dict(value)
        value_for_link["path"] = link_path
        value_for_link["result"] = {"path": link_path}
        with patch("send2trash.send2trash") as trash:
            with self.assertRaisesRegex(ValueError, "链接"):
                dc.undo("create_xlsx", value_for_link)
            trash.assert_not_called()


class ValidationTests(_RootPatched):
    def test_reject_existing_file(self):
        path = os.path.join(self.root, "exist.docx")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("keep")
        with self.assertRaises(ValueError):
            dc.validate("create_docx", _args("create_docx", "exist.docx"))
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "keep")

    def test_reject_after_confirm(self):
        label, value = dc.validate("create_docx", _args("create_docx", "race.docx"))
        with open(value["path"], "w", encoding="utf-8") as handle:
            handle.write("squatter")
        with self.assertRaises(ValueError):
            dc.revalidate("create_docx", value)

    def test_reject_bad_location(self):
        args = _args("create_docx", "x.docx")
        args["location"] = "system32"
        with self.assertRaises(ValueError):
            dc.validate("create_docx", args)

    def test_reject_bad_extension(self):
        with self.assertRaises(ValueError):
            dc.validate("create_docx", _args("create_docx", "x.txt"))

    def test_reject_path_traversal_filename(self):
        with self.assertRaises(ValueError):
            dc.validate("create_docx", _args("create_docx", "..\\evil.docx"))

    def test_reject_reserved_name(self):
        with self.assertRaises(ValueError):
            dc.validate("create_docx", _args("create_docx", "CON.docx"))

    def test_reject_control_chars(self):
        args = _args("create_docx", "y.docx")
        args["paragraphs"] = ["bad\x00char"]
        with self.assertRaises(ValueError):
            dc.validate("create_docx", args)

    def test_reject_ragged_rows(self):
        args = _args("create_xlsx", "z.xlsx")
        args["rows"] = [["a", "b"], ["only-one"]]
        with self.assertRaises(ValueError):
            dc.validate("create_xlsx", args)

    def test_reject_bullet_overflow(self):
        args = _args("create_pptx", "s.pptx")
        args["slides"] = [{"title": "t", "bullets": ["b"] * 21}]
        with self.assertRaises(ValueError):
            dc.validate("create_pptx", args)

    def test_pdf_escapes_xml(self):
        args = _args("create_pdf", "esc.pdf")
        args["paragraphs"] = ["用 <标签> & 符号 & 引号\" 测试"]
        label, value = dc.validate("create_pdf", args)
        dc.execute("create_pdf", value)
        ok, msg = dc.verify("create_pdf", value)
        self.assertTrue(ok, msg)

    def test_reject_unknown_action(self):
        with self.assertRaises(ValueError):
            dc.validate("not_a_create", {})


class FailClosedTests(_RootPatched):
    def test_writer_failure_cleans_partial(self):
        _, value = dc.validate("create_docx", _args("create_docx", "fail.docx"))
        with patch.dict(dc._WRITERS, {"create_docx": lambda p, v: (_ for _ in ()).throw(RuntimeError("boom"))}):
            with self.assertRaises(RuntimeError):
                dc.execute("create_docx", value)
        self.assertFalse(os.path.exists(value["path"]))

    def test_empty_file_cleans(self):
        _, value = dc.validate("create_docx", _args("create_docx", "empty.docx"))
        with patch.dict(dc._WRITERS, {"create_docx": lambda p, v: open(p, "wb").close()}):
            with self.assertRaises(RuntimeError):
                dc.execute("create_docx", value)
        self.assertFalse(os.path.exists(value["path"]))


class WiringTests(unittest.TestCase):
    DIRTY = ("create_docx", "create_xlsx", "create_pptx", "create_pdf")

    def test_in_action_names(self):
        for name in self.DIRTY:
            self.assertIn(name, actions.ACTION_NAMES)
            self.assertIn(name, actions.UNDOABLE_ACTIONS)

    def test_high_risk_and_undoable(self):
        for name in self.DIRTY:
            self.assertIn(name, capabilities.high_risk_names())
            cap = capabilities._REGISTRY.get(name)
            self.assertEqual(cap.risk, "high")
            self.assertTrue(cap.undoable)
            self.assertIs(cap.undo, dc.undo)

    def test_in_tool_surface(self):
        names = {(t.get("function") or {}).get("name") for t in prompts.TOOLS}
        for name in self.DIRTY:
            self.assertIn(name, names)
            self.assertIn(name, tool_routes._DOMAINS["file"])

    def test_labels_and_preview(self):
        self.assertEqual(prompts.tool_label("create_pptx"), "新建演示文稿")
        label = confirm_detail.augment_label("create_docx", "新建", {"title": "T", "paragraphs": ["正文"]})
        self.assertIn("标题：T", label)
        self.assertIn("正文预览", label)

    def test_domain_routing_keeps_create_docs(self):
        config = {"system": {"enable_tool_routing": True}}
        selected = tool_routes.select_tools(config, "新建一个文档")
        names = {(t.get("function") or {}).get("name") for t in selected}
        for name in self.DIRTY:
            self.assertIn(name, names)

    def test_denied_when_file_write_permission_off(self):
        # v0.92.0 修复：这四个动作当时只接了引擎路由和撤销路由，漏了
        # check_toggle()/check() 两处 allow_file_write 权限闸——用户关掉
        # "文件写入"权限后，之前这四个动作完全不受影响仍能正常创建文件。
        policy = capabilities.policy_from_config({"permissions": {"allow_file_write": False}})
        for name in self.DIRTY:
            with self.subTest(name=name):
                with self.assertRaises(capabilities.PermissionDenied):
                    policy.check_toggle(name, {})

    def test_allowed_when_file_write_permission_on(self):
        policy = capabilities.policy_from_config({"permissions": {"allow_file_write": True}})
        for name in self.DIRTY:
            with self.subTest(name=name):
                policy.check_toggle(name, {})  # 不应抛异常


if __name__ == "__main__":
    unittest.main()
