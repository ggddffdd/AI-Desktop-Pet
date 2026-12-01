import importlib.util
import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from app import ai_client, document_reader


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"


class DocumentReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "user")
        os.makedirs(self.root)
        self.roots_patch = patch("app.file_index.default_roots", return_value=[self.root])
        self.roots_patch.start()
        self.addCleanup(self.roots_patch.stop)

        self.txt = os.path.join(self.root, "notes.txt")
        with open(self.txt, "w", encoding="utf-8") as f:
            f.write("第一行\n" + "第二行" * 300)

        self.docx = os.path.join(self.root, "方案.docx")
        self._zip(self.docx, {
            "word/document.xml": (
                '<w:document xmlns:w="%s"><w:body>'
                '<w:p><w:r><w:t>第一段</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>第二段</w:t></w:r><w:r><w:tab/><w:t>末尾</w:t></w:r></w:p>'
                '</w:body></w:document>' % W
            ),
        })

        self.pptx = os.path.join(self.root, "汇报.pptx")
        self._zip(self.pptx, {
            "ppt/slides/slide1.xml": self._slide(A, P, "第一页标题"),
            "ppt/slides/slide2.xml": self._slide(A, P, "第二页内容"),
            "ppt/slides/slide3.xml": self._slide(A, P, "第三页总结"),
        })

        self.xlsx = os.path.join(self.root, "预算.xlsx")
        self.pdf = os.path.join(self.root, "说明.pdf")
        self._zip(self.xlsx, {
            "xl/workbook.xml": (
                '<workbook xmlns="%s" xmlns:r="%s"><sheets>'
                '<sheet name="预算" sheetId="1" r:id="rId1"/>'
                '</sheets></workbook>' % (S, R)
            ),
            "xl/_rels/workbook.xml.rels": (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="%s/worksheet" Target="worksheets/sheet1.xml"/>'
                '</Relationships>' % R
            ),
            "xl/sharedStrings.xml": (
                '<sst xmlns="%s"><si><t>项目</t></si><si><t>金额</t></si>'
                '<si><t>服务器</t></si></sst>' % S
            ),
            "xl/worksheets/sheet1.xml": (
                '<worksheet xmlns="%s"><sheetData>'
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="n"><v>1200</v></c></row>'
                '</sheetData></worksheet>' % S
            ),
        })

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _slide(a_ns, p_ns, text):
        return (
            '<p:sld xmlns:p="%s" xmlns:a="%s"><p:cSld><p:spTree><p:sp><p:txBody>'
            '<a:p><a:r><a:t>%s</a:t></a:r></a:p>'
            '</p:txBody></p:sp></p:spTree></p:cSld></p:sld>' % (p_ns, a_ns, text)
        )

    @staticmethod
    def _zip(path, members):
        with zipfile.ZipFile(path, "w") as zf:
            for name, content in members.items():
                zf.writestr(name, content)

    def test_reads_text_and_truncates(self):
        result = document_reader.read(self.txt, max_chars=500)
        self.assertEqual(result["extension"], ".txt")
        self.assertIn("第一行", result["text"])
        self.assertTrue(result["truncated"])
        self.assertIn("已截断", result["text"])
        self.assertLessEqual(len(result["text"]), 500)

    def test_reads_docx_paragraphs(self):
        result = document_reader.read(self.docx)
        self.assertIn("第一段", result["text"])
        self.assertIn("第二段", result["text"])
        self.assertIn("末尾", result["text"])

    def test_reads_docx_table_preserves_rows_and_columns(self):
        # v0.97.0 核心判据：表格结构必须还原成行列关系，不能被拍扁成一串
        # 毫无关系的独立段落行（旧实现的真实缺陷，实测验证过）。
        docx_with_table = os.path.join(self.root, "表格.docx")
        self._zip(docx_with_table, {
            "word/document.xml": (
                '<w:document xmlns:w="%s"><w:body>'
                '<w:p><w:r><w:t>标题段落</w:t></w:r></w:p>'
                '<w:tbl>'
                '<w:tr>'
                '<w:tc><w:p><w:r><w:t>姓名</w:t></w:r></w:p></w:tc>'
                '<w:tc><w:p><w:r><w:t>部门</w:t></w:r></w:p></w:tc>'
                '</w:tr>'
                '<w:tr>'
                '<w:tc><w:p><w:r><w:t>张三</w:t></w:r></w:p></w:tc>'
                '<w:tc><w:p><w:r><w:t>销售部</w:t></w:r></w:p></w:tc>'
                '</w:tr>'
                '</w:tbl>'
                '<w:p><w:r><w:t>结尾段落</w:t></w:r></w:p>'
                '</w:body></w:document>' % W
            ),
        })
        result = document_reader.read(docx_with_table)
        text = result["text"]
        # 核心判据：姓名和张三在同一行（用 	 分隔），不是分散的独立行。
        self.assertIn("姓名	部门", text)
        self.assertIn("张三	销售部", text)
        # 文档顺序必须保留：标题在表格前，结尾在表格后。
        self.assertLess(text.index("标题段落"), text.index("姓名"))
        self.assertLess(text.index("张三"), text.index("结尾段落"))
        # 核心判据：表格单元格内容不能被重复提取（旧实现用 root.iter(w:p)
        # 递归整棵树，单元格内的 <w:p> 会被当成普通段落再抓一次）。
        self.assertEqual(text.count("张三"), 1)
        self.assertEqual(text.count("销售部"), 1)
        self.assertEqual(result.get("table_count"), 1)

    def test_reads_docx_table_cell_with_multiple_paragraphs(self):
        # 单元格内多段落（单元格内换行）要连接保留，不丢内容。
        docx_multi = os.path.join(self.root, "多段单元格.docx")
        self._zip(docx_multi, {
            "word/document.xml": (
                '<w:document xmlns:w="%s"><w:body>'
                '<w:tbl>'
                '<w:tr>'
                '<w:tc>'
                '<w:p><w:r><w:t>第一行</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>第二行</w:t></w:r></w:p>'
                '</w:tc>'
                '<w:tc><w:p><w:r><w:t>备注</w:t></w:r></w:p></w:tc>'
                '</w:tr>'
                '</w:tbl>'
                '</w:body></w:document>' % W
            ),
        })
        result = document_reader.read(docx_multi)
        self.assertIn("第一行 / 第二行", result["text"])
        self.assertIn("备注", result["text"])

    def test_docx_without_table_has_no_table_count(self):
        # 没有表格的文档不该带 table_count 字段（之前旧格式就没有这个字段，
        # 保持兼容，不是每份 docx 结果都多一个没用的 0 值字段）。
        result = document_reader.read(self.docx)
        self.assertNotIn("table_count", result)

    def test_reads_pptx_selected_slide(self):
        result = document_reader.read(self.pptx, page_start=3, page_end=3)
        self.assertIn("[幻灯片 3]", result["text"])
        self.assertIn("第三页总结", result["text"])
        self.assertNotIn("第一页标题", result["text"])
        self.assertEqual(result["slide_count"], 3)

    def test_reads_xlsx_shared_strings_and_sheet_filter(self):
        result = document_reader.read(self.xlsx)
        self.assertIn("[工作表: 预算]", result["text"])
        self.assertIn("服务器", result["text"])
        self.assertIn("1200", result["text"])
        self.assertEqual(result["sheets"], ["预算"])
        with self.assertRaises(document_reader.DocumentError):
            document_reader.read(self.xlsx, sheet="不存在")

    def test_rejects_files_outside_user_roots(self):
        outside = os.path.join(self.tmp.name, "outside.txt")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("secret")
        with self.assertRaises(document_reader.DocumentError):
            document_reader.read(outside)
        result = document_reader.read(outside, require_user_root=False)
        self.assertIn("secret", result["text"])

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "pypdf not installed")
    def test_reads_optional_pdf_if_available(self):
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        with open(self.pdf, "wb") as f:
            writer.write(f)
        result = document_reader.read(self.pdf)
        self.assertEqual(result["format"], "pdf")
        self.assertEqual(result["page_count"], 1)
        self.assertIn("[第 1 页]", result["text"])

    @unittest.skipUnless(importlib.util.find_spec("reportlab"), "reportlab not installed")
    def test_reads_pdf_pages_and_reports_backend(self):
        from reportlab.pdfgen import canvas

        pdf = os.path.join(self.root, "三页.pdf")
        sheet = canvas.Canvas(pdf)
        for text in ("Page one", "Page two budget 1200", "Page three conclusion"):
            sheet.drawString(72, 760, text)
            sheet.showPage()
        sheet.save()
        result = document_reader.read(pdf, page_start=2, page_end=2)
        self.assertEqual(result["format"], "pdf")
        self.assertEqual(result["page_count"], 3)
        self.assertEqual(result["selected_pages"], [2, 2])
        self.assertIn("[第 2 页]", result["text"])
        self.assertIn("Page two", result["text"])
        self.assertNotIn("Page one", result["text"])
        self.assertIn(result.get("pdf_backend"), {"pymupdf", "pypdf"})

    def test_chunk_offset_continues_without_repeating(self):
        long_text = os.path.join(self.root, "长文.txt")
        with open(long_text, "w", encoding="utf-8") as f:
            f.write("开始" + "内容" * 600 + "结束")
        first = document_reader.read(long_text, max_chars=500)
        self.assertTrue(first["truncated"])
        self.assertGreater(first["next_offset"], 0)
        second = document_reader.read(
            long_text, max_chars=500, offset=first["next_offset"]
        )
        self.assertEqual(second["offset"], first["next_offset"])
        self.assertNotIn(first["text"][:20], second["text"])
        self.assertGreater(second["total_chars"], second["offset"])
        with self.assertRaises(document_reader.DocumentError):
            document_reader.read(long_text, offset=999999)

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow not installed")
    def test_image_reads_with_mocked_local_ocr(self):
        image_path = os.path.join(self.root, "扫描.png")
        from PIL import Image

        Image.new("RGB", (80, 40), "white").save(image_path)
        fake = {"text": "扫描文字", "engine": "test", "language": "zh-Hans"}
        with patch("app.document_reader.ocr.recognize_image_file", return_value=fake):
            result = document_reader.read(image_path)
        self.assertEqual(result["format"], "image")
        self.assertEqual(result["ocr_engine"], "test")
        self.assertIn("扫描文字", result["text"])

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow not installed")
    def test_image_ocr_error_is_user_facing(self):
        image_path = os.path.join(self.root, "扫描2.png")
        from PIL import Image

        Image.new("RGB", (80, 40), "white").save(image_path)
        with patch(
            "app.document_reader.ocr.recognize_image_file",
            side_effect=document_reader.ocr.OcrError("本机没有可用的 OCR 引擎"),
        ):
            with self.assertRaises(document_reader.DocumentError):
                document_reader.read(image_path)

    def test_pdf_empty_page_can_use_ocr_hook(self):
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        with open(self.pdf, "wb") as f:
            writer.write(f)
        fake = {"text": "OCR PAGE TEXT", "engine": "test", "language": "en"}
        with patch("app.document_reader.ocr.recognize_image_bytes", return_value=fake):
            result = document_reader.read(self.pdf, ocr_enabled=True)
        self.assertIn("OCR PAGE TEXT", result["text"])
        self.assertEqual(result.get("ocr_pages"), [1])

    def test_tool_branch_forwards_and_validates(self):
        with patch("app.document_reader.read", return_value={"text": "ok"}) as reader:
            result = ai_client.run_readonly_tool(
                "read_document",
                {"path": self.txt, "max_chars": 1000, "offset": 120, "ocr": False},
            )
        self.assertEqual(result, {"text": "ok"})
        reader.assert_called_once_with(
            self.txt, page_start=None, page_end=None, sheet=None,
            max_chars=1000, offset=120, ocr_enabled=False,
        )
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("read_document", {"path": self.txt, "max_chars": 10})
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("read_document", {"path": self.txt, "offset": -1})


if __name__ == "__main__":
    unittest.main()
