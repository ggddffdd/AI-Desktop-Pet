"""Task-runtime tests: progress, bounded read retry, and no side-effect replay."""
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import ai_client, config as cfg
from app.chat_panel import ChatPanel
from app.memory import MemoryStore
from app.task_panel import TaskPanel


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


class TaskRuntimeWorkerTests(unittest.TestCase):
    def _worker(self, **agent):
        settings = {
            "max_steps": 4,
            "max_actions_per_step": 2,
            "readonly_retries": 2,
            "readonly_retry_delay": 0,
        }
        settings.update(agent)
        return ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": settings},
            [{"role": "user", "content": "测试"}],
        )

    @patch("app.ai_client.run_readonly_tool")
    @patch("app.ai_client.call_api")
    def test_readonly_tool_retries_then_succeeds(self, mock_api, mock_tool):
        mock_tool.side_effect = [OSError("临时读取失败"), {"cpu_percent": 10}]
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("get_system_status")]},
            {"role": "assistant", "content": "状态正常"},
        ]
        worker = self._worker()
        progress = []
        ok = []
        worker.progress_changed.connect(progress.append)
        worker.finished_ok.connect(ok.append)
        worker.run()

        self.assertEqual(ok, ["状态正常"])
        self.assertEqual(mock_tool.call_count, 2)
        self.assertTrue(any(item.get("phase") == "retry" for item in progress))
        tool_messages = [
            item for item in mock_api.call_args_list[1].args[1]
            if item.get("role") == "tool"
        ]
        self.assertIn("cpu_percent", tool_messages[0]["content"])

    @patch("app.ai_client.run_readonly_tool", side_effect=OSError("一直失败"))
    @patch("app.ai_client.call_api")
    def test_readonly_retry_is_bounded(self, mock_api, mock_tool):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("get_system_status")]},
            {"role": "assistant", "content": "读取失败"},
        ]
        worker = self._worker(readonly_retries=2)
        worker.run()

        # Initial attempt plus two bounded retries, then stop.
        self.assertEqual(mock_tool.call_count, 3)
        tool_messages = [
            item for item in mock_api.call_args_list[1].args[1]
            if item.get("role") == "tool"
        ]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["side_effect"])
        self.assertFalse(payload["retryable"])

    @patch("app.ai_client.run_readonly_tool", side_effect=ValueError("参数无效"))
    @patch("app.ai_client.call_api")
    def test_validation_error_is_not_retried(self, mock_api, mock_tool):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("read_document", {"path": "x"})]},
            {"role": "assistant", "content": "读取失败"},
        ]
        worker = self._worker()
        worker.run()

        self.assertEqual(mock_tool.call_count, 1)
        tool_messages = [
            item for item in mock_api.call_args_list[1].args[1]
            if item.get("role") == "tool"
        ]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["side_effect"])
        self.assertFalse(payload["retryable"])

    @patch("app.ai_client.call_api")
    def test_failed_side_effect_is_marked_non_replayable(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("open_website", {"url": "https://example.com"})],
            },
            {"role": "assistant", "content": "操作没有完成"},
        ]
        worker = self._worker()
        actions = []
        worker.action_requested.connect(
            lambda request_id, name, arguments: worker.resolve_action(
                request_id, False, "操作失败：浏览器启动异常", status="failed"
            )
        )
        worker.finished_ok.connect(actions.append)
        worker.run()

        self.assertEqual(actions, ["操作没有完成"])
        tool_messages = [
            item for item in mock_api.call_args_list[1].args[1]
            if item.get("role") == "tool"
        ]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["side_effect"])
        self.assertFalse(payload["retryable"])
        self.assertEqual(payload["status"], "failed")

    @patch("app.ai_client.call_api")
    def test_unknown_side_effect_status_is_not_auto_replayed(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("open_website", {"url": "https://example.com"})],
            },
            {"role": "assistant", "content": "请先核对"},
        ]
        worker = self._worker()
        worker.action_requested.connect(
            lambda request_id, name, arguments: worker.resolve_action(
                request_id, False, "验证没有通过，请核对", status="unknown"
            )
        )
        worker.run()

        tool_messages = [
            item for item in mock_api.call_args_list[1].args[1]
            if item.get("role") == "tool"
        ]
        payload = json.loads(tool_messages[0]["content"])
        self.assertEqual(payload["status"], "unknown")
        self.assertTrue(payload["side_effect"])
        self.assertFalse(payload["retryable"])

    @patch("app.ai_client.run_readonly_tool", return_value={"ok": True})
    @patch("app.ai_client.call_api")
    def test_progress_reaches_tool_phase(self, mock_api, _mock_tool):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("get_system_status")]},
            {"role": "assistant", "content": "完成"},
        ]
        worker = self._worker()
        progress = []
        worker.progress_changed.connect(progress.append)
        worker.run()

        phases = [item.get("phase") for item in progress]
        self.assertIn("model", phases)
        self.assertIn("tool", phases)
        self.assertTrue(all(item.get("total") == 4 for item in progress))


class TaskSchemaMigrationTests(unittest.TestCase):
    def test_old_task_table_gets_progress_columns(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "old.db")
            conn = sqlite3.connect(path)
            conn.execute(
                "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "session_id INTEGER NOT NULL, goal TEXT NOT NULL, "
                "status TEXT NOT NULL DEFAULT 'running', plan_title TEXT NOT NULL DEFAULT '', "
                "planned_steps INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', "
                "created_at REAL NOT NULL, updated_at REAL NOT NULL)"
            )
            conn.commit()
            conn.close()
            store = MemoryStore(path=path)
            try:
                columns = {
                    row[1] for row in store._conn.execute("PRAGMA table_info(tasks)")
                }
                self.assertTrue({
                    "progress_step", "progress_total", "progress_label",
                    "plan_json", "resume_count", "resume_choice",
                } <= columns)
            finally:
                store.close()

    def test_old_task_actions_table_gets_status_column(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "old-actions.db")
            conn = sqlite3.connect(path)
            conn.execute(
                "CREATE TABLE task_actions (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "task_id INTEGER NOT NULL, action TEXT NOT NULL, "
                "detail TEXT NOT NULL DEFAULT '', approved INTEGER NOT NULL DEFAULT 0, "
                "result TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL)"
            )
            conn.commit()
            conn.close()
            store = MemoryStore(path=path)
            try:
                columns = {
                    row[1]
                    for row in store._conn.execute("PRAGMA table_info(task_actions)")
                }
                self.assertIn("status", columns)
                self.assertIn("plan_step", columns)
            finally:
                store.close()


class TaskProgressPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_progress_is_persisted_and_rendered(self):
        task_id = self.store.start_task("检查电脑状态")
        self.store.update_task_plan(task_id, "检查", 2)
        self.assertTrue(
            self.store.update_task_progress(task_id, 2, 4, "读取系统状态")
        )
        row = self.store.task_rows()[0]
        self.assertEqual(row["progress_step"], 2)
        self.assertEqual(row["progress_total"], 4)
        self.assertEqual(row["progress_label"], "读取系统状态")

        class FakeChat:
            memory = self.store

        panel = TaskPanel(FakeChat())
        try:
            self.assertIn("进度 2/4", panel.table.item(0, 3).text())
            headers = [
                panel.table.horizontalHeaderItem(i).text()
                for i in range(panel.table.columnCount())
            ]
            progress_col = headers.index("进度")
            bar = panel.table.cellWidget(0, progress_col)
            self.assertIsNotNone(bar)
            self.assertEqual(bar.value(), 2)
        finally:
            panel.close()
            panel.deleteLater()

    def test_finished_progress_rejects_late_updates(self):
        task_id = self.store.start_task("已完成任务")
        self.store.update_task_progress(task_id, 1, 3, "读取")
        self.store.finish_task(task_id, "completed")
        self.assertFalse(self.store.update_task_progress(task_id, 2, 3, "不应写入"))
        row = self.store.task_rows()[0]
        self.assertEqual(row["progress_step"], 1)


class ChatProgressUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "chat-memory.db")
        self.chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_steps": 3}})
        self.task_id = self.chat.memory.start_task("检查进度")
        self.chat.current_task_id = self.task_id

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def test_chat_panel_renders_and_persists_progress(self):
        self.chat._on_progress({
            "step": 2,
            "total": 3,
            "label": "读取系统状态",
            "phase": "tool",
        })
        self.assertIn("读取系统状态", self.chat.progress_bar.format())
        self.assertEqual(self.chat.progress_bar.value(), 2)
        row = self.chat.memory.task_rows()[0]
        self.assertEqual(row["progress_step"], 2)
        self.assertEqual(row["progress_label"], "读取系统状态")

    def test_chat_panel_unknown_action_uses_warning_prefix(self):
        self.chat.resolve_action("request-1", False, "结果不确定", status="unknown")
        text = self.chat.browser.toPlainText()
        self.assertIn("⚠ 结果不确定", text)


if __name__ == "__main__":
    unittest.main()
