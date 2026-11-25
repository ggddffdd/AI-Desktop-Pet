"""AgentRuntime 判据（v0.13.0 架构阶段 1）。

改坏必红：
1. 状态机持有 WorkflowRuntime，actionable 按拓扑/依赖推进；
2. claim/complete 写入事件日志（幂等键 + 验证结论），完成推进计划；
3. 失败步骤 on_fail=abort 触发 aborted 事件，后续无可行动作；
4. 预算三闸（动作数/模型轮数/秒数）生效；
5. recover 按幂等键对账：verified→skip、unknown/认领未完成→reobserve、
   未认领→pending，绝不盲目重放副作用；
6. to_jsonl 不落 base64。
"""
import unittest

from app import workflow
from app.action_result import normalize_action_result
from app.agent_runtime import AgentRuntime, EventJournal


def make_plan(steps=None, scope="low_only"):
    steps = steps or [
        {"tool": "open_app", "arguments": {"app": "notepad"}, "value": {"app": "notepad"},
         "label": "打开记事本", "source_index": 1, "depends_on": (), "on_fail": "abort",
         "value_key": "app:notepad", "risk": "normal", "reason": "",
         "undoable": False},
        {"tool": "append_text_file", "arguments": {"path": "x.txt", "content": "a"},
         "value": {"path": "x.txt", "content": "a"}, "label": "追加", "source_index": 2,
         "depends_on": (1,), "on_fail": "abort", "value_key": "file:x", "risk": "normal",
         "reason": "", "undoable": True},
    ]
    return workflow.WorkflowPlan(steps, scope, len(steps))


def ok_result(name="open_app", verified=True):
    return normalize_action_result(name, "完成", verified=verified)


class RuntimeFlowTests(unittest.TestCase):

    def test_actionable_respects_dependencies(self):
        rt = AgentRuntime("t1", make_plan())
        first = rt.next_actionable()
        self.assertEqual(first["source_index"], 1)
        self.assertEqual(first["tool"], "open_app")
        self.assertEqual(first["idempotency_key"], rt.actionable()[0]["idempotency_key"])
        # 第二步依赖第一步，此刻尚未可执行 → actionable 只有 1 步
        self.assertEqual(rt.remaining, 1)
        self.assertEqual(len(rt.actionable()), 1)

    def test_claim_complete_advances_and_journals(self):
        rt = AgentRuntime("t2", make_plan())
        spec = rt.claim(1)
        self.assertEqual(spec["tool"], "open_app")
        self.assertTrue(spec["idempotency_key"])
        rt.complete(1, ok_result(verified=True))
        self.assertEqual(rt.next_actionable()["source_index"], 2)
        kinds = [e["kind"] for e in rt.journal.events()]
        self.assertEqual(kinds[0], "plan")
        self.assertIn("claim", kinds)
        self.assertIn("verified", kinds)
        claim_event = rt.journal.of_kind("claim")[0]
        self.assertEqual(claim_event["payload"]["idempotency_key"], spec["idempotency_key"])

    def test_abort_stops_further_steps(self):
        rt = AgentRuntime("t3", make_plan())
        rt.claim(1)
        rt.complete(1, ok_result(verified=False))
        self.assertTrue(rt.has_failure)
        self.assertEqual(rt.actionable(), [])
        self.assertTrue(any(e["kind"] == "aborted" for e in rt.journal.events()))

    def test_unverifiable_result_not_counted_as_success(self):
        rt = AgentRuntime("t4", make_plan())
        rt.claim(1)
        rt.complete(1, ok_result(verified=None))
        # unverifiable → ok=False → on_fail=abort 触发
        self.assertTrue(rt.has_failure)

    def test_complete_plan(self):
        rt = AgentRuntime("t5", make_plan())
        for source in (1, 2):
            rt.claim(source)
            rt.complete(source, ok_result(verified=True))
        self.assertTrue(rt.is_complete)
        self.assertEqual(rt.remaining, 0)


class BudgetTests(unittest.TestCase):

    def test_model_call_budget(self):
        rt = AgentRuntime("b1", make_plan(), max_model_calls=2)
        rt.note_model_call()
        rt.note_model_call()
        with self.assertRaises(workflow.WorkflowError):
            rt.check_budget()

    def test_action_budget(self):
        plan = make_plan()
        rt = AgentRuntime("b2", plan, max_actions=1)
        rt.claim(1)
        rt.complete(1, ok_result(verified=True))
        with self.assertRaises(workflow.WorkflowError):
            rt.check_budget()

    def test_second_claim_blocked_after_abort(self):
        rt = AgentRuntime("b3", make_plan())
        rt.claim(1)
        rt.complete(1, ok_result(verified=False))
        with self.assertRaises(workflow.WorkflowError):
            rt.claim(2)


class RecoveryTests(unittest.TestCase):

    def test_recover_classifies_each_step(self):
        rt = AgentRuntime("r1", make_plan())
        # 步骤1 完成且验证通过 → skip
        rt.claim(1)
        rt.complete(1, ok_result(verified=True))
        # 步骤2 认领但未完成 → reobserve（可能有副作用，禁止盲目重放）
        rt.claim(2)
        advice = rt.recover()
        actions = {s["source_index"]: s["action"] for s in advice["steps"]}
        self.assertEqual(actions[1], "skip")
        self.assertEqual(actions[2], "reobserve")

    def test_recover_unverified_result_reobserves(self):
        rt = AgentRuntime("r2", make_plan())
        rt.claim(1)
        rt.complete(1, ok_result(verified=None))
        advice = rt.recover()
        self.assertEqual(advice["steps"][0]["action"], "reobserve")

    def test_recover_never_replays_without_claim(self):
        rt = AgentRuntime("r3", make_plan())
        advice = rt.recover()
        self.assertTrue(all(s["action"] == "pending" for s in advice["steps"]))

    def test_journal_jsonl_no_base64(self):
        rt = AgentRuntime("r4", make_plan())
        rt.claim(1)
        ar = normalize_action_result(
            "ui_click", {"summary": "点击", "evidence": {"image": "data:image/png;base64,AAAA"}},
            verified=True,
        )
        rt.complete(1, ar)
        text = rt.journal.to_jsonl()
        self.assertNotIn("base64", text)
        self.assertIn("verified", text)

    def test_interrupt_and_replan_events(self):
        rt = AgentRuntime("r5", make_plan())
        rt.note_interrupt("Ctrl+Alt+End")
        rt.note_replan("窗口变化")
        rt.finish("interrupted", "用户打断")
        kinds = [e["kind"] for e in rt.journal.events()]
        self.assertEqual(kinds[-1], "task_end")
        self.assertIn("interrupted", kinds)
        self.assertIn("replan", kinds)


class JournalTests(unittest.TestCase):

    def test_seq_monotonic_and_cap(self):
        j = EventJournal("j1", max_events=10)
        for _ in range(15):
            j.append("tick")
        events = j.events()
        self.assertEqual([e["seq"] for e in events], list(range(6, 16)))


if __name__ == "__main__":
    unittest.main()
