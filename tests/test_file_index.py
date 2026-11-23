import os
import tempfile
import time
import unittest
from unittest.mock import patch

from app import ai_client
from app.file_index import FileIndex


class FileIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "user")
        os.makedirs(os.path.join(self.root, "Projects"))
        os.makedirs(os.path.join(self.root, "node_modules"))
        self.pptx = os.path.join(self.root, "Projects", "上周方案.pptx")
        self.txt = os.path.join(self.root, "notes.txt")
        self.skipped = os.path.join(self.root, "node_modules", "skip.js")
        for path in (self.pptx, self.txt, self.skipped):
            with open(path, "w", encoding="utf-8") as f:
                f.write("test")
        now = time.time()
        os.utime(self.pptx, (now, now))
        os.utime(self.txt, (now - 40 * 86400,) * 2)
        self.index = FileIndex(path=os.path.join(self.tmp.name, "files.db"))

    def tearDown(self):
        self.index.close()
        self.tmp.cleanup()

    def test_indexes_metadata_and_skips_ignored_dirs(self):
        report = self.index.index_roots(roots=[self.root], max_files=100)
        self.assertEqual(report["indexed"], 2)
        status = self.index.status()
        self.assertEqual(status["indexed_count"], 2)
        self.assertEqual(status["roots"], [self.root])
        self.assertEqual(self.index.search("skip"), [])

    def test_search_by_name_extension_and_age(self):
        self.index.index_roots(roots=[self.root], max_files=100)

        self.assertEqual(self.index.search("方案")[0]["path"], self.pptx)
        self.assertEqual(self.index.search("上周")[0]["path"], self.pptx)
        self.assertEqual(self.index.search("上周方案")[0]["extension"], ".pptx")
        self.assertEqual(
            self.index.search(extension="pptx")[0]["path"], self.pptx
        )
        recent = self.index.search(days=7)
        self.assertEqual([item["path"] for item in recent], [self.pptx])
        old = self.index.search(days=60)
        self.assertEqual(len(old), 2)

    def test_missing_indexed_file_is_not_returned(self):
        self.index.index_roots(roots=[self.root], max_files=100)
        os.remove(self.txt)
        results = self.index.search("notes")
        self.assertEqual(results, [])

    def test_incremental_refresh_adds_updates_and_deletes(self):
        self.index.index_roots(roots=[self.root], max_files=100)
        new_path = os.path.join(self.root, "Projects", "新增资料.pdf")
        with open(new_path, "w", encoding="utf-8") as f:
            f.write("new")
        now = time.time()
        os.utime(new_path, (now, now))
        with open(self.txt, "a", encoding="utf-8") as f:
            f.write(" changed")
        os.utime(self.txt, (now - 3600, now - 3600))
        os.remove(self.pptx)

        report = self.index.index_roots(roots=[self.root], max_files=100)
        self.assertEqual(report["new"], 1)
        self.assertEqual(report["updated"], 1)
        self.assertEqual(report["deleted"], 1)
        self.assertEqual(self.index.status()["indexed_count"], 2)
        self.assertEqual(self.index.search("新增资料")[0]["path"], new_path)
        self.assertEqual(self.index.search("上周方案"), [])

    def test_fts5_search_and_short_query_fallback(self):
        self.index.index_roots(roots=[self.root], max_files=100)
        status = self.index.status()
        self.assertIn("fts5", status)
        # Four-character Chinese and path-like queries exercise FTS when the
        # SQLite build supports trigram; short queries use LIKE.
        self.assertEqual(self.index.search("上周方案")[0]["path"], self.pptx)
        self.assertEqual(self.index.search("方案")[0]["path"], self.pptx)
        self.assertEqual(self.index.search("Projects")[0]["path"], self.pptx)
        self.assertEqual(self.index.search('"%_'), [])

    def test_complete_scan_can_remove_vanished_rows_but_truncated_scan_does_not(self):
        self.index.index_roots(roots=[self.root], max_files=100)
        truncated = self.index.index_roots(roots=[self.root], max_files=1)
        self.assertTrue(truncated["truncated"])
        self.assertEqual(truncated["deleted"], 0)
        self.assertEqual(self.index.status()["indexed_count"], 2)
        os.remove(self.txt)
        complete = self.index.index_roots(roots=[self.root], max_files=100)
        self.assertEqual(complete["deleted"], 1)
        self.assertEqual(self.index.status()["indexed_count"], 1)

    def test_recent_index_is_reused_without_rescan(self):
        self.index.index_roots(roots=[self.root], max_files=100)
        with patch.object(self.index, "index_roots") as scan:
            status = self.index.ensure_indexed(max_age=3600)
        scan.assert_not_called()
        self.assertEqual(status["indexed_count"], 2)

    def test_search_tool_validates_and_uses_index(self):
        root = self.root
        pptx = self.pptx

        class FakeIndex:
            def ensure_indexed(self):
                return {"indexed_count": 1, "last_scan": time.time(), "roots": [root]}

            def search(self, query, extension, days, limit):
                return [{"name": "上周方案.pptx", "path": pptx}]

            def close(self):
                pass

        with patch("app.file_index.FileIndex", return_value=FakeIndex()):
            result = ai_client.run_readonly_tool(
                "search_files", {"query": "方案", "extension": "pptx", "days": 7, "limit": 5}
            )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["results"][0]["path"], self.pptx)
        self.assertIn("没有读取", result["note"])


if __name__ == "__main__":
    unittest.main()
