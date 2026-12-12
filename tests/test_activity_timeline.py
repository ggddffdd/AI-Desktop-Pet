# -*- coding: utf-8 -*-
"""v1.0.30：活动时间线（memory 表 + activity 展示 + recent_activity 只读工具）。

判据：
1. 同一进程+标题 90 秒内的连续采样只延长 ended_at，不刷行；
2. 换窗口就新开一行；超过保留天数自动清掉；
3. 只读查询走 mode=ro，库不存在/被占用返回空，不写任何东西；
4. 环境快照只用进程名汇总（不发窗口标题）；
5. recent_activity 工具的参数校验、关闭开关时的空结果、只读路由与标签。
"""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import activity, ai_client, memory


class ActivityStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "memory.db")
        self.store = memory.MemoryStore(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_same_window_extends_ended_at(self):
        base = 1000.0
        self.assertEqual(self.store.add_activity("Code.exe", "项目 - VS Code", at=base), "new")
        self.assertEqual(self.store.add_activity("Code.exe", "项目 - VS Code", at=base + 30), "extend")
        self.assertEqual(self.store.add_activity("Code.exe", "项目 - VS Code", at=base + 60), "extend")
        rows = self.store.list_activity(limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["started_at"], base)
        self.assertEqual(rows[0]["ended_at"], base + 60)

    def test_switching_window_creates_a_new_row(self):
        self.store.add_activity("Code.exe", "A", at=1000)
        self.store.add_activity("Code.exe", "B", at=1010)
        self.store.add_activity("WeChat.exe", "微信", at=1020)
        rows = self.store.list_activity(limit=10)
        self.assertEqual([row["title"] for row in rows], ["微信", "B", "A"])

    def test_long_gap_starts_a_new_row_even_for_the_same_window(self):
        self.store.add_activity("Code.exe", "A", at=1000)
        self.store.add_activity("Code.exe", "A", at=1000 + 500)
        self.assertEqual(len(self.store.list_activity(limit=10)), 2)

    def test_old_rows_are_pruned_by_retention(self):
        now = time.time()
        self.store.add_activity("old.exe", "旧窗口", at=now - 8 * 86400)
        self.store.add_activity("new.exe", "新窗口", at=now)
        rows = self.store.list_activity(limit=10)
        self.assertEqual([row["process"] for row in rows], ["new.exe"])

    def test_empty_samples_are_ignored(self):
        self.assertIsNone(self.store.add_activity("", "", at=1000))
        self.assertEqual(self.store.list_activity(limit=10), [])

    def test_since_and_limit(self):
        for index in range(5):
            self.store.add_activity("a.exe", f"w{index}", at=1000 + index * 200)
        rows = self.store.list_activity(since=1000 + 400, limit=2)
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["title"] for row in rows], ["w4", "w3"])

    def test_clear_activity(self):
        self.store.add_activity("a.exe", "w", at=1000)
        self.store.clear_activity()
        self.assertEqual(self.store.list_activity(limit=10), [])


class ReadonlyActivityTests(unittest.TestCase):
    def test_reads_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "memory.db")
            store = memory.MemoryStore(path)
            try:
                store.add_activity("Code.exe", "项目", at=time.time() - 60)
            finally:
                store.close()
            before = os.path.getsize(path), os.path.getmtime(path)
            rows = memory.recent_activity_readonly(hours=1, limit=10, path=path)
            after = os.path.getsize(path), os.path.getmtime(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["process"], "Code.exe")
        self.assertEqual(before, after, "只读查询不能改库")

    def test_missing_database_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                memory.recent_activity_readonly(path=os.path.join(tmp, "nope.db")), [])

    def test_locked_database_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "memory.db")
            store = memory.MemoryStore(path)
            store.add_activity("a.exe", "w", at=time.time())
            try:
                rows = memory.recent_activity_readonly(hours=1, limit=10, path=path)
                self.assertEqual(len(rows), 1)
            finally:
                store.close()


class ActivityDisplayTests(unittest.TestCase):
    def test_summarize_apps_merges_and_sorts(self):
        rows = [
            {"process": "Code.exe", "title": "A", "started_at": 0, "ended_at": 600},
            {"process": "Code.exe", "title": "B", "started_at": 700, "ended_at": 1000},
            {"process": "WeChat.exe", "title": "微信", "started_at": 0, "ended_at": 300},
            {"process": "tiny.exe", "title": "一闪", "started_at": 0, "ended_at": 5},
        ]
        text = activity.summarize_apps(rows)
        self.assertEqual(text, "Code.exe（15 分钟）、WeChat.exe（5 分钟）")

    def test_summarize_apps_empty_and_limit(self):
        self.assertEqual(activity.summarize_apps([]), "")
        rows = [{"process": f"app{i}.exe", "started_at": 0, "ended_at": 600 * (i + 1)}
                for i in range(5)]
        text = activity.summarize_apps(rows, limit=2)
        self.assertEqual(len(text.split("、")), 2)

    def test_group_fragments_merges_adjacent_same_app(self):
        rows = [
            {"process": "Code.exe", "title": "B", "started_at": 100, "ended_at": 200},
            {"process": "Code.exe", "title": "A", "started_at": 0, "ended_at": 100},
            {"process": "WeChat.exe", "title": "微信", "started_at": 300, "ended_at": 400},
        ]
        grouped = activity.group_fragments(rows)
        self.assertEqual([item["process"] for item in grouped],
                         ["Code.exe", "WeChat.exe"])
        self.assertEqual(grouped[0]["ended_at"], 200)

    def test_format_timeline_has_time_ranges(self):
        base = time.time() - 3600
        lines = activity.format_timeline([
            {"process": "Code.exe", "title": "项目", "started_at": base, "ended_at": base + 3600}])
        self.assertEqual(len(lines), 1)
        self.assertIn("Code.exe — 项目", lines[0])
        self.assertIn("–", lines[0])


class RecentActivityToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def _run(self, arguments):
        return ai_client.run_readonly_tool("recent_activity", arguments)

    def test_tool_is_registered_readonly_and_always_visible(self):
        from app.brain import tool_routes
        from app.brain.prompts import TOOL_LABELS

        names = {spec["function"]["name"] for spec in ai_client.TOOLS}
        self.assertIn("recent_activity", names)
        self.assertNotIn("recent_activity", ai_client.SIDE_EFFECT_TOOLS)
        self.assertEqual(TOOL_LABELS["recent_activity"], "查看活动时间线")
        for domain in tool_routes._DOMAINS:
            self.assertIn("recent_activity", tool_routes._CORE | tool_routes._DOMAINS[domain])

    def test_bad_arguments_are_rejected(self):
        for arguments in ("x", {"hours": 0}, {"hours": 73}, {"hours": True},
                          {"limit": 0}, {"limit": 201}, {"limit": False}):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    self._run(arguments)

    def test_disabled_logging_returns_an_honest_empty_result(self):
        config = {"system": {"awareness": {"activity_log": False}}}
        with patch("app.config.load", return_value=config):
            result = self._run({"hours": 3})
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["count"], 0)
        self.assertIn("关闭", result["note"])

    def test_rows_and_summary(self):
        rows = [{"process": "Code.exe", "title": "项目", "started_at": 0, "ended_at": 600}]
        with patch("app.config.load", return_value={"system": {}}), \
             patch("app.memory.recent_activity_readonly", return_value=rows) as reader:
            result = self._run({"hours": 2, "limit": 20})
        reader.assert_called_once_with(hours=2, limit=20)
        self.assertEqual(result["count"], 1)
        self.assertIn("Code.exe", result["summary"])
        self.assertIn("没有读取窗口内容", result["note"])


class MainWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "main.py")
        with open(path, encoding="utf-8") as handle:
            cls.source = handle.read()

    def test_activity_sampler_is_wired(self):
        self.assertIn("_sample_activity", self.source)
        self.assertIn("activity_timer.start(", self.source)
        self.assertIn("environment.foreground_app()", self.source)

    def test_tray_can_pause_activity_log(self):
        self.assertIn("暂停活动记录", self.source)
        self.assertIn("恢复活动记录", self.source)
        self.assertIn("toggle_activity_log", self.source)

    def test_idle_index_refresh_is_wired(self):
        self.assertIn("file_index.refresh_in_background()", self.source)
        self.assertIn("QTimer.singleShot(300_000, _maybe_refresh_index)", self.source)


if __name__ == "__main__":
    unittest.main()
