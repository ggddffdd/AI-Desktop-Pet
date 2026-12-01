"""逐个直调任务也落事件日志、崩溃可续跑（v0.91.0）。

背景（真机验收结论）：模型稳定逐个直调工具，不走 propose_plan。v0.88 的
事件日志只在 propose_plan 批准、创建 AgentRuntime 时才绑定 → 真机上日志恒空、
崩溃续跑无据可对。本套件钉住新行为：**日志跟任务走，不跟计划走**。

改坏必红：
1. run() 入口不建任务日志 → 直调任务 journal 为空（判据 1/2）。
2. 直调动作不记 claim / verified → 对账拿不到已完成事实（判据 2/3）。
3. 拒绝动作记成 executed → 会被误判 reobserve 而非 pending（判据 4）。
4. 无任务号仍落盘 → 用户目录堆 unknown__*.jsonl（判据 5）。
5. 计划路径另建 journal → 同一任务两份日志、seq 分裂（判据 6）。
6. 正常收尾不写 journal_closed → 续跑误判 crashed（判据 7）。
"""
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

# 日志目录隔离到临时目录，绝不碰用户真实 LOCALAPPDATA。
_ISOLATED = tempfile.mkdtemp(prefix="pet_v091_import_")
os.environ["PET_JOURNAL_DIR"] = _ISOLATED

from app import ai_client, task_resume
from app.agent_runtime import (
    EventJournal, journal_dir, journal_path_for, latest_journal, recover_advice,
)


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id, "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


class V091JournalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pet_v091_")
        self._saved = os.environ.get("PET_JOURNAL_DIR")
        os.environ["PET_JOURNAL_DIR"] = self.dir
        self.addCleanup(self._restore_env)
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _restore_env(self):
        if self._saved is None:
            os.environ.pop("PET_JOURNAL_DIR", None)
        else:
            os.environ["PET_JOURNAL_DIR"] = self._saved

    def _worker(self, task_label="", replies=None, approved=True, status="completed",
                rounds=3):
        """构造一个直接跑 run() 的 worker；动作确认同步自动通过/拒绝。"""
        config = {"ai": {"stream": False}, "agent": {"max_model_rounds": rounds}}
        worker = ai_client.ChatWorker(
            config, [{"role": "user", "content": "测试"}], task_label=task_label
        )
        worker._replies = list(replies or [])
        worker._approve = approved
        worker._status = status
        self.seen_actions = []

        def on_action(request_id, name, arguments):
            self.seen_actions.append(name)
            worker.resolve_action(
                request_id, approved, "已执行" if approved else "用户取消",
                status=status,
            )

        worker.action_requested.connect(on_action)

        def fake_call(_config, _outgoing, **_kwargs):
            if worker._replies:
                return worker._replies.pop(0)
            return {"role": "assistant", "content": "完成"}

        self._fake_call = fake_call
        return worker

    def _run(self, worker):
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        with patch.object(ai_client, "call_api", side_effect=self._fake_call), \
             patch.object(ai_client, "run_readonly_tool", return_value={"ok": True}):
            worker.run()
        return ok, errors

    # ---- 判据 1：直调任务落盘 ----------------------------------------
    def test_direct_task_creates_journal_without_plan(self):
        """没有 propose_plan，仅靠任务号就落 journal（核心缺口）。"""
        worker = self._worker(
            task_label="42",
            replies=[
                {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            ],
        )
        self._run(worker)
        self.assertIn("rebuild_index", self.seen_actions)
        path = latest_journal("42", directory=self.dir)
        self.assertTrue(path, "直调任务必须留下 <任务号>__<短号>.jsonl")
        self.assertTrue(os.path.basename(path).startswith("42__"))

    # ---- 判据 2：事件字段齐全 ----------------------------------------
    def test_direct_action_has_claim_and_verified_with_unified_fields(self):
        worker = self._worker(
            task_label="77",
            replies=[
                {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            ],
        )
        self._run(worker)
        path = latest_journal("77", directory=self.dir)
        events = EventJournal.load(path).events()
        kinds = [e["kind"] for e in events]
        self.assertIn("task_start", kinds)
        self.assertIn("claim", kinds)
        self.assertIn("verified", kinds)
        claims = [e for e in events if e["kind"] == "claim"]
        self.assertEqual(claims[0]["payload"]["tool"], "rebuild_index")
        self.assertTrue(claims[0]["payload"]["idempotency_key"])
        self.assertEqual(claims[0]["payload"]["origin"], "direct")
        verified = [e for e in events if e["kind"] == "verified"]
        self.assertEqual(verified[0]["payload"]["verification"], "verified")
        self.assertEqual(verified[0]["payload"]["execution_status"], "executed")

    # ---- 判据 3：崩溃续跑对账 ----------------------------------------
    def test_crash_recovery_advice_from_direct_events(self):
        worker = self._worker(
            task_label="88",
            replies=[
                {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            ],
        )
        self._run(worker)
        path = latest_journal("88", directory=self.dir)
        events = EventJournal.load(path).events()
        advice = recover_advice([], events)  # 无计划体 → 按事件里的 source_index 重建
        self.assertEqual(len(advice), 1)
        self.assertEqual(advice[0]["action"], "skip")
        self.assertEqual(advice[0]["tool"], "rebuild_index")
        # 正常 run() 收尾写了 closed → 不算崩溃
        advice2 = task_resume.load_journal_advice("88")
        self.assertFalse(advice2["crashed"])

    # ---- 判据 4：拒绝动作不可当成功 ----------------------------------
    def test_refused_direct_action_is_failed_pending(self):
        worker = self._worker(
            task_label="99", approved=False, status="cancelled",
            replies=[
                {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            ],
        )
        self._run(worker)
        path = latest_journal("99", directory=self.dir)
        events = EventJournal.load(path).events()
        results = [e for e in events if e["kind"] == "result"]
        self.assertTrue(results, "被拒动作必须记 result 事件")
        self.assertEqual(results[0]["payload"]["execution_status"], "failed")
        advice = recover_advice([], events)
        self.assertEqual(advice[0]["action"], "pending")

    # ---- 判据 5：无任务号不落盘 --------------------------------------
    def test_no_task_label_writes_nothing(self):
        worker = self._worker(
            task_label="",
            replies=[
                {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            ],
        )
        self._run(worker)
        self.assertIn("rebuild_index", self.seen_actions)
        self.assertEqual(os.listdir(self.dir), [], "无任务号绝不能落 unknown__*.jsonl")

    # ---- 判据 6：计划与直调共享一份日志 ------------------------------
    def test_plan_and_direct_share_one_journal(self):
        """同一任务里先走计划、再直调，必须是同一份文件、同一条 seq 流。"""
        plan = {
            "title": "打开设置页", "approval_scope": "low_only",
            "steps": [
                {"tool": "open_settings", "arguments": {"page": "display"}},
            ],
        }
        worker = self._worker(
            task_label="123", rounds=5,
            replies=[
                {"role": "assistant", "content": "", "tool_calls": [tool_call("propose_plan", plan)]},
                {"role": "assistant", "content": "", "tool_calls": [tool_call("open_settings", {"page": "display"})]},
                {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            ],
        )
        # 计划批准：propose_plan 会发 plan_requested，需自动批准
        worker.plan_requested.connect(
            lambda rid, _preview: worker.resolve_plan(rid, True, "批准")
        )
        self._run(worker)
        files = [f for f in os.listdir(self.dir) if f.endswith(".jsonl")]
        self.assertEqual(len(files), 1, f"同一任务只能一份日志，实际 {files}")
        events = EventJournal.load(os.path.join(self.dir, files[0])).events()
        seqs = [e["seq"] for e in events]
        self.assertEqual(seqs, sorted(seqs), "seq 必须单调，计划与直调共享同一流")
        self.assertEqual(len(seqs), len(set(seqs)), "seq 不能重复")
        kinds = [e["kind"] for e in events]
        self.assertIn("plan", kinds)  # 计划路径写的
        self.assertIn("claim", kinds)  # 直调路径写的

    # ---- 判据 7：正常收尾标记 ----------------------------------------
    def test_normal_finish_marks_closed(self):
        worker = self._worker(
            task_label="55",
            replies=[
                {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            ],
        )
        self._run(worker)
        path = latest_journal("55", directory=self.dir)
        events = EventJournal.load(path).events()
        self.assertTrue(any(e["kind"] == "journal_closed" for e in events))
        advice = task_resume.load_journal_advice("55")
        self.assertIn("事件日志对账", task_resume.format_journal_advice(advice))

    # ---- 判据 8：动作仍走确认闸门 ------------------------------------
    def test_direct_action_still_requires_confirmation(self):
        worker = self._worker(
            task_label="66", approved=False, status="cancelled",
            replies=[
                {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            ],
        )
        self._run(worker)
        self.assertEqual(len(self.seen_actions), 1, "动作仍必须经过确认回调")
        counts = worker.last_run_counts()
        self.assertEqual(counts["refused"], 1)
        self.assertEqual(counts["executed"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
