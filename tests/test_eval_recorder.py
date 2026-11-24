"""自动化评测记录器测试：纯观测、档位推导、落库、汇总、接入判据。"""
import json
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import eval_recorder
from app.memory import MemoryStore


class _FakeEval:
    def __init__(self):
        self.finished = []

    def finish(self, task_id, status, error):
        self.finished.append((task_id, status, error))
        return True


class _FakeMemory:
    def __init__(self):
        self.finished = []

    def finish_task(self, task_id, status, error):
        self.finished.append((task_id, status, error))
        return True


class _FakePanel:
    """duck-typed ChatPanel，验证 _finish_task 的 eval 钩子真的执行。"""

    def __init__(self):
        self.current_task_id = 42
        self.memory = _FakeMemory()
        self.eval = _FakeEval()
        self.notified = False

    def _notify_task_changed(self):
        self.notified = True


def _config(all_once=False, session_trust=False, ui_mode="confirmed", auto_mode=False):
    perms = {
        "ui_mode": ui_mode,
        "allow_all_once": all_once,
        "allow_session_trust": session_trust,
        "trust_threshold": 3,
    }
    if auto_mode:
        perms["auto_mode"] = "auto"
    return {"permissions": perms}


class TierInferenceTests(unittest.TestCase):
    def test_l0_all_closed(self):
        self.assertEqual(eval_recorder.infer_tier({"allow_all_once": False, "allow_session_trust": False}), "L0")

    def test_l1_only_all_once(self):
        self.assertEqual(eval_recorder.infer_tier({"allow_all_once": True, "allow_session_trust": False}), "L1")

    def test_l2_session_trust(self):
        self.assertEqual(eval_recorder.infer_tier({"allow_all_once": False, "allow_session_trust": True}), "L2")

    def test_l2_wins_when_both_open(self):
        self.assertEqual(eval_recorder.infer_tier({"allow_all_once": True, "allow_session_trust": True}), "L2")

    def test_l3_auto_mode(self):
        self.assertEqual(eval_recorder.infer_tier({"auto_mode": "auto", "allow_session_trust": True}), "L3")

    def test_non_auto_string_is_not_l3(self):
        # confirmed / off 等其他档位不得判成 L3（防止真值误判）。
        self.assertEqual(eval_recorder.infer_tier({"auto_mode": "confirmed", "allow_session_trust": False}), "L0")
        self.assertEqual(eval_recorder.infer_tier({"auto_mode": "off", "allow_session_trust": True}), "L2")

    def test_none_input_is_l0(self):
        self.assertEqual(eval_recorder.infer_tier(None), "L0")

    def test_build_snapshot_reads_permissions_scope(self):
        snap = eval_recorder.build_snapshot(_config(all_once=True, ui_mode="trial"))
        self.assertEqual(snap["ui_mode"], "trial")
        self.assertTrue(snap["allow_all_once"])


class EvalRecorderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "memory.db")
        self.store = MemoryStore(path=self.path)
        self.rec = eval_recorder.EvalRecorder(self.store)

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()

    def _task(self):
        return self.store.start_task("评测任务")

    def test_full_lifecycle_writes_one_row(self):
        tid = self._task()
        self.rec.begin(tid, _config(session_trust=True))
        self.rec.inc_confirm(tid)
        self.rec.inc_confirm(tid)
        self.rec.inc_plan_confirm(tid)
        self.rec.inc_safety(tid)
        self.store.finish_task(tid, "completed")
        self.assertTrue(self.rec.finish(tid, "completed"))
        row = self.store.eval_run_for_task(tid)
        self.assertIsNotNone(row)
        self.assertEqual(row["tier"], "L2")
        self.assertEqual(row["confirm_count"], 2)
        self.assertEqual(row["plan_confirm_count"], 1)
        self.assertEqual(row["safety_count"], 1)
        self.assertEqual(row["status"], "completed")
        self.assertGreaterEqual(row["duration"], 0)
        snap = json.loads(row["permissions_json"])
        self.assertTrue(snap["allow_session_trust"])

    def test_manual_remedy_from_resume_count(self):
        tid = self._task()
        self.store.finish_task(tid, "interrupted")
        self.store.mark_task_resumed(tid)
        self.store.finish_task(tid, "completed")
        self.rec.begin(tid, _config())
        self.assertTrue(self.rec.finish(tid, "completed"))
        row = self.store.eval_run_for_task(tid)
        self.assertEqual(row["manual_remedy_count"], 1)

    def test_action_count_recorded(self):
        tid = self._task()
        self.store.log_task_action(tid, "open_app", "notepad")
        self.store.log_task_action(tid, "type_text", "hi")
        self.rec.begin(tid, _config())
        self.store.finish_task(tid, "completed")
        self.rec.finish(tid, "completed")
        self.assertEqual(self.store.eval_run_for_task(tid)["action_count"], 2)

    def test_finish_twice_only_one_row(self):
        tid = self._task()
        self.rec.begin(tid, _config())
        self.rec.finish(tid, "completed")
        self.rec.begin(tid, _config())
        self.rec.finish(tid, "failed", "第二次")
        rows = self.store.eval_runs()
        self.assertEqual(len([r for r in rows if r["task_id"] == tid]), 1)
        self.assertEqual(self.store.eval_run_for_task(tid)["status"], "failed")

    def test_finish_without_begin_returns_false(self):
        tid = self._task()
        self.assertFalse(self.rec.finish(tid, "completed"))
        self.assertIsNone(self.store.eval_run_for_task(tid))

    def test_counters_do_not_leak_across_tasks(self):
        t1, t2 = self._task(), self._task()
        self.rec.begin(t1, _config())
        self.rec.begin(t2, _config())
        self.rec.inc_confirm(t1)
        self.rec.inc_confirm(t1)
        self.rec.inc_confirm(t2)
        self.rec.finish(t1, "completed")
        self.rec.finish(t2, "completed")
        self.assertEqual(self.store.eval_run_for_task(t1)["confirm_count"], 2)
        self.assertEqual(self.store.eval_run_for_task(t2)["confirm_count"], 1)

    def test_tier_summary_groups_and_computes(self):
        for tier, cfg_ in (("L0", _config()), ("L0", _config()), ("L2", _config(session_trust=True))):
            tid = self._task()
            self.rec.begin(tid, cfg_)
            self.rec.inc_confirm(tid)
            self.store.finish_task(tid, "completed")
            self.rec.finish(tid, "completed")
        summary = {s["tier"]: s for s in self.store.eval_tier_summary()}
        self.assertEqual(summary["L0"]["n"], 2)
        self.assertEqual(summary["L0"]["completed"], 2)
        self.assertEqual(summary["L0"]["avg_confirm"], 1)
        self.assertEqual(summary["L2"]["n"], 1)

    def test_pending_snapshot_readable(self):
        tid = self._task()
        self.rec.begin(tid, _config(all_once=True))
        self.rec.inc_safety(tid)
        snap = self.rec.pending(tid)
        self.assertEqual(snap["tier"], "L1")
        self.assertEqual(snap["safety"], 1)
        self.rec.finish(tid, "incomplete")
        self.assertIsNone(self.rec.pending(tid))

    def test_zero_task_id_is_ignored(self):
        self.rec.begin(0, _config())
        self.rec.inc_confirm(0)
        self.assertFalse(self.rec.finish(0, "completed"))


class EvalSchemaMigrationTests(unittest.TestCase):
    def test_old_db_gets_eval_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            import sqlite3
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, goal TEXT, status TEXT, created_at REAL, updated_at REAL)")
            conn.commit()
            conn.close()
            store = MemoryStore(path=path)
            self.assertIsNotNone(store.eval_tier_summary())
            self.assertEqual(store.eval_runs(), [])
            store.close()


class EvalWiringGuardTests(unittest.TestCase):
    """接入判据：埋点代码存在且位置正确，变异（删埋点/放错分支）必须红。"""

    @staticmethod
    def _src(path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_chat_panel_wires_begin_finish_and_safety(self):
        src = self._src(os.path.join(os.path.dirname(__file__), "..", "app", "chat_panel.py"))
        self.assertIn("self.eval.begin(self.current_task_id, self.config)", src)
        self.assertIn("self.eval.begin(task_id, self.config)", src)
        self.assertIn("self.eval.inc_safety(self.current_task_id)", src)

    def test_finish_hook_actually_runs(self):
        """行为判据：删除/短路 finish 钩子必须红（静态字符串查不到死分支）。"""
        from app.chat_panel import ChatPanel
        panel = _FakePanel()
        ChatPanel._finish_task(panel, "completed", "")
        self.assertEqual(panel.eval.finished, [(42, "completed", "")])
        self.assertEqual(panel.current_task_id, 0)
        self.assertTrue(panel.notified)

    def test_main_wires_confirm_plan_and_revalidate(self):
        src = self._src(os.path.join(os.path.dirname(__file__), "..", "main.py"))
        self.assertIn("chat.eval.inc_plan_confirm(chat.current_task_id)", src)
        self.assertIn("chat.eval.inc_confirm(chat.current_task_id)", src)
        self.assertIn("chat.eval.inc_safety(chat.current_task_id)", src)

    def test_confirm_counter_after_both_no_dialog_branches(self):
        """判据：inc_confirm 必须晚于两个免弹框分支（批量放行/会话信任）。"""
        src = self._src(os.path.join(os.path.dirname(__file__), "..", "main.py"))
        batch_idx = src.index("run_action_async(action_label, plan_step, batch_approved=True)")
        trust_idx = src.index("trust_store.is_trusted(name)")
        confirm_idx = src.index("chat.eval.inc_confirm(chat.current_task_id)")
        self.assertGreater(confirm_idx, batch_idx)
        self.assertGreater(confirm_idx, trust_idx)

    def test_eval_never_touches_authorization(self):
        """判据：记录器模块不得调用权限闸或 execute；纯观测。"""
        src = self._src(os.path.join(os.path.dirname(__file__), "..", "app", "eval_recorder.py"))
        for forbidden in ("capabilities.", "check_toggle", ".execute(", "PermissionDenied"):
            self.assertNotIn(forbidden, src)


if __name__ == "__main__":
    unittest.main()
