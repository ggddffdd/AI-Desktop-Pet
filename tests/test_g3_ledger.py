"""G3 回执账本与真验收判据（v0.24.0，改坏必红）。

方向 A（大哥拍板）：结构化账本 + 大脑驱动验收钩子。
1. task_actions 迁移出 agent_id/exit_code/receipt 三列，旧库平滑升级；
2. 派单回执结构化落账（派给谁/退出码/stdout 摘要/谁派的），非派单动作不受影响；
3. exit_code 缺失/非整数记 NULL，绝不冒充 0；
4. delegate_ledger_receipt 纯函数压摘要，dispatcher 恒「用户点名」（不自动挑人）；
5. 任务面板 detail_lines 独立展示派给谁/退出码/回执摘要；
6. 大脑侧真验收：SYSTEM_PROMPT 铁律 + 派单成功后只读验收提示（仅 delegate_cli∧ok），
   代码不自动回读、不重放副作用。
"""
import inspect
import json
import os
import sqlite3
import tempfile
import unittest

from app import batch_presentation as bp
from app.memory import MemoryStore


def _receipt(**over):
    raw = {
        "message": "派单给 dsh 完成（退出码 0）",
        "agent_id": "dsh",
        "agent_name": "dsh",
        "exit_code": 0,
        "timed_out": False,
        "cancelled": False,
        "ok": True,
        "stdout": "统计完成：共 42 个文件",
        "stderr": "",
        "stdout_truncated": False,
        "stderr_truncated": False,
        "started_at": 1.0,
        "ended_at": 2.0,
    }
    raw.update(over)
    return raw


class LedgerStorageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "memory.db")
        self.store = MemoryStore(path=self.path)
        self.task_id = self.store.start_task("让 dsh 统计目录")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()

    def test_migration_adds_receipt_columns_to_old_db(self):
        # 造一个没有新列的旧库，MemoryStore 打开后必须迁移出三列。
        old_path = os.path.join(self._tmp.name, "old.db")
        conn = sqlite3.connect(old_path)
        conn.executescript(
            "CREATE TABLE task_actions (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "task_id INTEGER NOT NULL, action TEXT NOT NULL,"
            "detail TEXT NOT NULL DEFAULT '', approved INTEGER NOT NULL DEFAULT 0,"
            "result TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT '',"
            "plan_step INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);"
        )
        conn.commit()
        conn.close()
        store = MemoryStore(path=old_path)
        try:
            cols = {r[1] for r in store._conn.execute("PRAGMA table_info(task_actions)")}
            self.assertIn("agent_id", cols)
            self.assertIn("exit_code", cols)
            self.assertIn("receipt", cols)
        finally:
            store.close()

    def test_log_task_action_stores_structured_receipt(self):
        ledger = bp.delegate_ledger_receipt(_receipt())
        self.store.log_task_action(
            self.task_id, "delegate_cli", "派单给 dsh", True, "完成",
            status="completed", receipt=ledger,
        )
        row = self.store.task_actions(self.task_id)[-1]
        self.assertEqual(row["agent_id"], "dsh")
        self.assertEqual(row["exit_code"], 0)
        parsed = json.loads(row["receipt"])
        self.assertEqual(parsed["agent_name"], "dsh")
        self.assertEqual(parsed["dispatcher"], "用户点名")
        self.assertIn("42", parsed["stdout_summary"])

    def test_finish_task_action_updates_receipt(self):
        action_id = self.store.begin_task_action(self.task_id, "delegate_cli", "派单给 dsh")
        ledger = bp.delegate_ledger_receipt(_receipt(exit_code=3, ok=False))
        ok = self.store.finish_task_action(
            action_id, self.task_id, "delegate_cli", "派单给 dsh", True, "失败",
            status="failed", receipt=ledger,
        )
        self.assertTrue(ok)
        row = self.store.task_actions(self.task_id)[-1]
        self.assertEqual(row["exit_code"], 3)
        self.assertEqual(row["agent_id"], "dsh")
        self.assertFalse(json.loads(row["receipt"])["ok"])

    def test_non_delegate_action_has_empty_receipt(self):
        self.store.log_task_action(
            self.task_id, "open_app", "打开记事本", True, "已打开", status="completed",
        )
        row = self.store.task_actions(self.task_id)[-1]
        self.assertEqual(row["agent_id"], "")
        self.assertIsNone(row["exit_code"])
        self.assertEqual(row["receipt"], "")

    def test_exit_code_none_not_coerced_to_zero(self):
        ledger = bp.delegate_ledger_receipt(_receipt(exit_code=None, ok=False, timed_out=True))
        self.store.log_task_action(
            self.task_id, "delegate_cli", "派单", True, "超时", status="failed", receipt=ledger,
        )
        row = self.store.task_actions(self.task_id)[-1]
        self.assertIsNone(row["exit_code"])  # 超时没有退出码，绝不冒充 0

    def test_exit_code_non_integer_becomes_none(self):
        agent_id, exit_code, _ = MemoryStore._receipt_fields({"agent_id": "x", "exit_code": "abc"})
        self.assertEqual(agent_id, "x")
        self.assertIsNone(exit_code)


class LedgerPresentationTests(unittest.TestCase):
    def test_delegate_ledger_receipt_extracts_fields(self):
        ledger = bp.delegate_ledger_receipt(_receipt())
        self.assertEqual(ledger["agent_id"], "dsh")
        self.assertEqual(ledger["exit_code"], 0)
        self.assertTrue(ledger["ok"])
        self.assertIn("42", ledger["stdout_summary"])

    def test_delegate_ledger_receipt_dispatcher_is_user_named(self):
        # 点名就派：谁派的恒「用户点名」，绝不自动挑人。
        self.assertEqual(bp.delegate_ledger_receipt(_receipt())["dispatcher"], "用户点名")

    def test_delegate_ledger_receipt_stdout_summary_truncated(self):
        ledger = bp.delegate_ledger_receipt(_receipt(stdout="字" * 500))
        self.assertLessEqual(len(ledger["stdout_summary"]), 201)
        self.assertTrue(ledger["stdout_summary"].endswith("…"))

    def test_delegate_ledger_receipt_non_dict_returns_none(self):
        self.assertIsNone(bp.delegate_ledger_receipt(None))
        self.assertIsNone(bp.delegate_ledger_receipt("x"))
        self.assertIsNone(bp.delegate_ledger_receipt({}))

    def test_receipt_display_shows_who_code_summary(self):
        line = bp.receipt_display(bp.delegate_ledger_receipt(_receipt()))
        self.assertIn("派给 dsh", line)
        self.assertIn("退出码 0", line)
        self.assertIn("回执：", line)

    def test_receipt_display_flags_cancelled_timed_out(self):
        line = bp.receipt_display(bp.delegate_ledger_receipt(
            _receipt(cancelled=True, timed_out=True, exit_code=None, ok=False)))
        self.assertIn("已叫停", line)
        self.assertIn("超时", line)
        self.assertIn("退出码 —", line)

    def test_parse_receipt_from_json_column(self):
        ledger = bp.delegate_ledger_receipt(_receipt())
        action = {"receipt": json.dumps(ledger, ensure_ascii=False)}
        self.assertEqual(bp.parse_receipt(action)["agent_id"], "dsh")
        self.assertIsNone(bp.parse_receipt({"receipt": ""}))
        self.assertIsNone(bp.parse_receipt({"receipt": "not-json"}))

    def test_batch_summary_detail_lines_include_receipt(self):
        ledger = bp.delegate_ledger_receipt(_receipt())
        actions = [{
            "action": "delegate_cli", "detail": "派单给 dsh", "plan_step": 0,
            "result": "完成", "status": "completed",
            "receipt": json.dumps(ledger, ensure_ascii=False),
        }]
        view = bp.batch_summary("", actions, status="completed")
        joined = "\n".join(view["detail_lines"])
        self.assertIn("派给 dsh", joined)
        self.assertIn("退出码 0", joined)

    def test_batch_summary_non_delegate_no_receipt_line(self):
        actions = [{"action": "open_app", "detail": "打开记事本", "plan_step": 0,
                    "result": "已打开", "status": "completed", "receipt": ""}]
        view = bp.batch_summary("", actions, status="completed")
        self.assertNotIn("↳ 派给", "\n".join(view["detail_lines"]))


class AcceptanceHookTests(unittest.TestCase):
    def test_system_prompt_has_g3_acceptance_clause(self):
        from app import ai_client
        self.assertIn("真验收铁律（G3", ai_client.SYSTEM_PROMPT)
        self.assertIn("需人工确认", ai_client.SYSTEM_PROMPT)
        self.assertIn("只读感知回读核对", ai_client.SYSTEM_PROMPT)

    def test_acceptance_note_gated_on_delegate_and_ok(self):
        # 事后钩子必须只在 delegate_cli∧ok 时注入，且提示只读回读、不重放副作用。
        from app import ai_client
        src = inspect.getsource(ai_client.ChatWorker)
        self.assertIn('if name == "delegate_cli" and ok:', src)
        self.assertIn('payload["acceptance_note"]', src)
        self.assertIn("只读感知回读核对", src)
        self.assertIn("不要自己重做那个副作用", src)

    def test_acceptance_hook_does_not_auto_execute(self):
        # 验收钩子只是提示文字，绝不在钩子里调 execute/revalidate 自动重放。
        from app import ai_client
        src = inspect.getsource(ai_client.ChatWorker)
        idx = src.index('payload["acceptance_note"]')
        block = src[idx:idx + 600]
        self.assertNotIn("capabilities.execute", block)
        self.assertNotIn(".revalidate(", block)


if __name__ == "__main__":
    unittest.main()