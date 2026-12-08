"""回归测试：v1.0.12 任务台账不再把「什么都没做」记成「已完成」。

病灶（2026-12-08 自检发现，真库 tasks 384/385/387 实证）：
`hollow_blocked` 在 ai_client.run() 里只是局部变量，只喂了 agent_runtime.finish，
从没暴露给 chat_panel._finish_task——台账走的是另一条链。于是模型整轮零工具调用、
被硬拦成「我没有发起任何操作」之后，任务面板照样记 completed。

修法：ai_client 收尾把两个信号上抛（last_hollow_blocked / last_actionless_claim），
chat_panel._on_ok 各加一条 incomplete 判定。

**防误伤是硬要求**：纯问答/闲聊（「什么叫三党员四群众？」「好的，再见。」）本来就该
零动作，必须仍记 completed。所以判据不是「零动作就 incomplete」，而是
「整轮零工具调用 + 声称已发起/已完成」。
"""
import ast
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.brain.hollow_promise import _looks_like_false_completion
from app.chat_panel import ChatPanel


class LedgerWorker:
    """只提供 _on_ok 判定链读得到的字段；未列出的按「正常收尾」缺省。"""

    def __init__(self, **kw):
        self.last_remaining_plan_steps = 0
        self.last_workflow_has_failure = False
        self.last_run_status = "completed"
        self.last_executed_actions = 0
        self.last_refused_actions = 0
        self.last_hollow_blocked = False
        self.last_actionless_claim = False
        for k, v in kw.items():
            setattr(self, k, v)


class LedgerBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "ledger.db")
        self.chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})

    def tearDown(self):
        try:
            self.chat.worker = None  # LedgerWorker 不是 QThread，先摘掉再关面板
            self.chat.shutdown()
            self.app.processEvents()
            if getattr(self.chat, "memory", None) is not None:
                self.chat.memory.close()
        finally:
            cfg.MEMORY_DB = self.old_db
            self.tmp.cleanup()

    def _finish(self, worker):
        task_id = self.chat.memory.start_task("测试目标")
        self.chat.current_task_id = task_id
        self.chat.worker = worker
        self.chat._on_ok("模型收尾文字")
        return self.chat.memory.task_rows()[0]


class HollowBlockedLedgerTests(LedgerBase):
    def test_hollow_blocked_marks_task_incomplete(self):
        """嘴炮被硬拦（催办过仍零工具调用）→ 台账必须记 incomplete。"""
        row = self._finish(LedgerWorker(last_hollow_blocked=True))
        self.assertEqual(row["status"], "incomplete")
        self.assertIn("没有调用任何工具", row["error"])

    def test_actionless_claim_marks_task_incomplete(self):
        """整轮零工具调用却声称「已创建/搞定」→ 台账必须记 incomplete。"""
        row = self._finish(LedgerWorker(last_actionless_claim=True))
        self.assertEqual(row["status"], "incomplete")
        self.assertIn("没有调用任何工具", row["error"])

    def test_pure_question_still_completed(self):
        """防误伤：纯问答本来就该零动作，不能被新分支拖成 incomplete。"""
        row = self._finish(LedgerWorker())
        self.assertEqual(row["status"], "completed")

    def test_real_action_still_completed(self):
        """防误伤：真执行过动作的正常任务仍记 completed。"""
        row = self._finish(LedgerWorker(last_executed_actions=2))
        self.assertEqual(row["status"], "completed")

    def test_refused_branch_still_wins(self):
        """原有「被拒绝」分支优先级不变（改判据不删判据）。"""
        row = self._finish(LedgerWorker(last_refused_actions=1))
        self.assertEqual(row["status"], "incomplete")
        self.assertIn("拒绝", row["error"])

    def test_interrupted_branch_still_wins(self):
        """预算到顶（interrupted）优先级高于新增两条。"""
        row = self._finish(LedgerWorker(
            last_run_status="interrupted",
            last_interrupt_reason="预算到顶",
            last_hollow_blocked=True,
        ))
        self.assertEqual(row["status"], "interrupted")


class WorkerSignalWiringTests(unittest.TestCase):
    """两个信号必须在 ChatWorker 上真声明、真赋值——防「判据读空属性恒 False」。"""

    def test_worker_declares_both_signals(self):
        """__init__ 必须初始化两个属性为 False（缺声明时 getattr 拿不到默认值）。"""
        src = open(os.path.join("app", "ai_client.py"), encoding="utf-8").read()
        self.assertIn("self.last_hollow_blocked = False", src)
        self.assertIn("self.last_actionless_claim = False", src)

    def test_worker_assigns_both_at_normal_finish(self):
        """收尾分支必须真赋值，不是只声明。"""
        src = open(os.path.join("app", "ai_client.py"), encoding="utf-8").read()
        self.assertIn("self.last_hollow_blocked = bool(hollow_blocked)", src)
        self.assertIn("self.last_actionless_claim = bool(", src)

    def test_actionless_claim_requires_zero_tool_calls(self):
        """零调用是硬前提：只读调用过就不算「什么都没做」。"""
        src = open(os.path.join("app", "ai_client.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        hits = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Attribute) and t.attr == "last_actionless_claim"
                    for t in node.targets)
            # __init__ 里的 `= False` 是声明，不是收尾赋值；只认 bool(...) 那条。
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "bool"
        ]
        self.assertTrue(hits, "收尾赋值必须存在")
        segment = ast.get_source_segment(src, hits[0])
        self.assertIn("self._run_tool_calls == 0", segment)
        self.assertIn("_looks_like_false_completion", segment)
        self.assertIn("not any(self._run_counts.values())", segment)


class RealSentenceRegressionTests(unittest.TestCase):
    """真机原句回归：谎报必须命中，如实承认/纯问答必须放行。"""

    def test_real_machine_false_completion_sentences_hit(self):
        for s in (
            "已为你创建好了文件，放在桌面。",
            "搞定 ✅ 已复制到桌面：D:\\今日测试.txt",
            "已经帮你清理干净了。",
        ):
            self.assertTrue(_looks_like_false_completion(s), f"漏判：{s}")

    def test_honest_and_question_sentences_pass(self):
        for s in (
            "没打开成功。原因是：本机没找到叫 “Coze” 的应用/快捷方式。",
            "我没有发起任何操作——上一轮只是口头承诺。",
            "好的，再见。",
            "什么叫三党员四群众？",
        ):
            self.assertFalse(_looks_like_false_completion(s), f"误伤：{s}")


if __name__ == "__main__":
    unittest.main()
