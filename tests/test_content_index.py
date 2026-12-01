"""v0.81.0 文档正文全文检索：索引、切片、检索、增量、降级、工具接线。"""
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from app import ai_client
from app import document_reader
from app.file_index import (
    FileIndex, _content_fingerprint, _slice_text,
    CONTENT_MAX_FILE_BYTES,
)


class SliceTests(unittest.TestCase):
    def test_slice_empty_and_overlap(self):
        self.assertEqual(_slice_text(""), [])
        self.assertEqual(_slice_text("   "), [])
        chunks = _slice_text("甲乙丙丁戊己庚辛壬癸" * 60, size=200, overlap=50)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(c.strip() for c in chunks))
        # overlapping step means consecutive chunks share a boundary
        self.assertEqual(chunks[0][-50:], chunks[1][:50])

    def test_fingerprint_changes_with_size_or_mtime(self):
        a = _content_fingerprint(100, 1000.0)
        b = _content_fingerprint(101, 1000.0)
        c = _content_fingerprint(100, 1000.5)
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertEqual(a, _content_fingerprint(100, 1000.0))


class ContentIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "user")
        os.makedirs(os.path.join(self.root, "projects"))
        self.doc = os.path.join(self.root, "projects", "报价方案.txt")
        self._write(self.doc, "这是上个月写的报价方案。客户是隔壁老王，合同金额十二万元整。")
        self.other = os.path.join(self.root, "会议纪要.md")
        self._write(self.other, "# 会议纪要\n讨论了新项目的排期，负责人张三。")
        self.index = FileIndex(path=os.path.join(self.tmp.name, "files.db"))
        self.index.index_roots(roots=[self.root], max_files=100)

    def tearDown(self):
        self.index.close()
        self.tmp.cleanup()

    @staticmethod
    def _write(path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def _index(self):
        return self.index.index_content(roots=[self.root], require_user_root=False)

    def test_indexes_content_and_searches_by_inner_text(self):
        report = self._index()
        self.assertEqual(report["indexed"], 2)
        self.assertEqual(report["failed"], 0)
        status = self.index.status()
        self.assertEqual(status["content_files"], 2)
        self.assertGreater(status["content_chunks"], 0)

        hits = self.index.search_content("隔壁老王")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["path"], self.doc)
        self.assertIn("老王", hits[0]["snippet"])
        self.assertEqual(hits[0]["match_type"], "content")

        hits = self.index.search_content("负责人张三")
        self.assertEqual(hits[0]["path"], self.other)

    def test_filename_only_query_does_not_match(self):
        # '报价方案' is in the filename AND content; '不存在的词' is nowhere.
        self._index()
        self.assertEqual(self.index.search_content("绝不存在的词xyz"), [])
        self.assertEqual(self.index.search("报价方案")[0]["path"], self.doc)

    def test_empty_query_returns_empty(self):
        self._index()
        self.assertEqual(self.index.search_content(""), [])
        self.assertEqual(self.index.search_content("   "), [])

    def test_incremental_reindex_only_changed_file(self):
        self._index()
        again = self._index()
        self.assertEqual(again["candidates"], 0)  # unchanged fingerprints
        self._write(self.doc, "全新内容：供应商换成了李四，报价八万元。")
        now = time.time()
        os.utime(self.doc, (now, now))
        self.index.index_roots(roots=[self.root], max_files=100)  # refresh metadata fingerprint
        changed = self._index()
        self.assertEqual(changed["candidates"], 1)
        self.assertEqual(changed["indexed"], 1)
        hits = self.index.search_content("李四")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["path"], self.doc)
        self.assertEqual(self.index.search_content("隔壁老王"), [])

    def test_deleted_file_content_is_pruned(self):
        self._index()
        os.remove(self.other)
        self.index.index_roots(roots=[self.root], max_files=100)
        self._index()
        self.assertEqual(self.index.search_content("负责人张三"), [])
        self.assertEqual(self.index.status()["content_files"], 1)

    def test_search_prunes_stale_rows_without_reindex(self):
        # v0.92.0 bug1 判据（改坏必红）：索引建好后删除源文件，但**不重新索引**，
        # 此时 doc_chunks 里还留着已删文件的行，search_content 命中该词会走到
        # missing 清理分支的三条批量 DELETE。v0.92.0 之前这里误用
        # execute(sql, [(p,)...]) → sqlite3.ProgrammingError，整次检索崩溃；
        # 改成 executemany 后应正常返回（且把失效行清掉）。
        self._index()
        os.remove(self.other)  # "负责人张三" 只在 self.other 里
        hits = self.index.search_content("负责人张三")  # 不重新索引，直接检索
        self.assertEqual(hits, [])  # 失效已被就地清理，不再返回已删文件
        self.assertEqual(self.index.status()["content_files"], 1)
        # 再检索一次不应抛异常（验证清理路径稳定）。
        self.assertEqual(self.index.search_content("隔壁老王")[0]["path"], self.doc)

    def test_failed_extraction_recorded_not_fatal(self):
        # A .docx that is not a real zip: extraction fails, index continues.
        bad = os.path.join(self.root, "损坏.docx")
        self._write(bad, "not a zip")
        self.index.index_roots(roots=[self.root], max_files=100)
        report = self._index()
        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["indexed"], 2)
        self.assertGreaterEqual(self.index.status()["content_files"], 2)

    def test_extension_and_days_filter(self):
        self._index()
        self.assertEqual(self.index.search_content("隔壁老王", extension="txt")[0]["path"], self.doc)
        self.assertEqual(self.index.search_content("隔壁老王", extension=".md"), [])
        self.assertEqual(self.index.search_content("隔壁老王", days=1)[0]["path"], self.doc)

    def test_like_fallback_when_fts_disabled(self):
        self._index()
        with patch.object(self.index, "_content_fts_enabled", False):
            hits = self.index.search_content("隔壁老王")
        self.assertEqual(len(hits), 1)
        self.assertIn("老王", hits[0]["snippet"])

    def test_oversized_file_skipped(self):
        big = os.path.join(self.root, "巨大.txt")
        with open(big, "wb") as f:
            f.write(b"x" * (CONTENT_MAX_FILE_BYTES + 1))
        self.index.index_roots(roots=[self.root], max_files=100)
        report = self._index()
        self.assertEqual(report["indexed"], 2)  # big file not indexed
        self.assertEqual(self.index.search_content("xxxxx"), [])

    def test_image_file_never_indexed(self):
        # A real PNG in the scan root must not enter the content index.
        img = os.path.join(self.root, "截图.png")
        with open(img, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"fake-image-data")
        self.index.index_roots(roots=[self.root], max_files=100)
        self._index()
        rows = self.index._conn.execute(
            "SELECT path FROM doc_state WHERE path=?", (img,)
        ).fetchall()
        self.assertEqual(rows, [])
        self.assertEqual(self.index.status()["content_files"], 2)

    def test_nonempty_text_produces_chunks(self):
        chunks = _slice_text("有内容的文档" * 100)
        self.assertGreater(len(chunks), 0)
        self.assertTrue(all("有内容" in c or "文档" in c for c in chunks))

    def test_snippet_centers_on_query(self):
        text = "前" * 200 + "关键证据在这里" + "后" * 200
        snippet = FileIndex._make_snippet(text, "关键证据", width=120)
        self.assertIn("关键证据", snippet)
        self.assertLessEqual(len(snippet), 124)


class ContentToolTests(unittest.TestCase):
    def test_tool_spec_registered(self):
        names = {t["function"]["name"] for t in ai_client.TOOLS}
        self.assertIn("search_content", names)
        self.assertEqual(ai_client.TOOL_LABELS.get("search_content"), "按内容找文档")

    def test_dispatcher_validates_arguments(self):
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("search_content", {"query": "x" * 300})
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("search_content", {"query": "a", "days": 0})
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("search_content", {"query": "a", "limit": 99})

    def test_dispatcher_runs_index_and_search(self):
        state = {"indexed_called": False}

        class FakeIndex:
            def ensure_indexed(self):
                return {"indexed_count": 10, "last_scan": time.time(), "roots": []}

            def index_content(self):
                state["indexed_called"] = True
                return {"indexed": 3}

            def search_content(self, query, extension, days, limit):
                return [{"path": "C:\\x\\a.docx", "name": "a.docx", "snippet": "命中片段"}]

            def status(self):
                return {"content_files": 3, "content_chunks": 7, "content_fts": True}

            def close(self):
                pass

        with patch("app.file_index.FileIndex", return_value=FakeIndex()):
            result = ai_client.run_readonly_tool(
                "search_content", {"query": "报价", "extension": "docx", "limit": 5}
            )
        self.assertTrue(state["indexed_called"], "工具分支必须先建立内容索引")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["results"][0]["snippet"], "命中片段")
        self.assertEqual(result["index"]["content_files"], 3)
        self.assertIn("本机内容索引", result["note"])

    def test_extract_full_text_rejects_images(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.close()
        try:
            with self.assertRaises(document_reader.DocumentError):
                document_reader.extract_full_text(tmp.name, require_user_root=False)
        finally:
            os.remove(tmp.name)


if __name__ == "__main__":
    unittest.main()
