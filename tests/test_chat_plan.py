import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.actions import value_key
from app.chat_panel import ChatPanel


class FakeWorker:
    def __init__(self):
        self.plan_resolutions = []
        self.action_resolutions = []

    def isRunning(self):
        return False

    def resolve_plan(self, request_id, approved, message):
        self.plan_resolutions.append((request_id, approved, message))

    def resolve_action(self, request_id, approved, message):
        self.action_resolutions.append((request_id, approved, message))


class ChatPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})
        self.worker = FakeWorker()
        self.chat.worker = self.worker

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def test_plan_preview_is_shown_and_resolved(self):
        plans = []
        self.chat.plan_proposed.connect(lambda request_id, plan: plans.append((request_id, plan)))
        self.chat._on_plan_requested("plan-1", {
            "title": "打开记事本并访问网页",
            "steps": [
                {"tool": "open_app", "label": "打开应用：记事本", "risk": "normal"},
                {"tool": "open_website", "label": "打开网站：https://example.com", "risk": "normal"},
            ],
        })

        self.assertEqual(plans[0][0], "plan-1")
        self.assertEqual(plans[0][1]["title"], "打开记事本并访问网页")
        self.assertIn("计划预览：打开记事本并访问网页", self.chat.browser.toPlainText())
        self.chat.resolve_plan("plan-1", True, "已批准")
        self.assertEqual(self.worker.plan_resolutions, [("plan-1", True, "已批准")])

    def test_low_risk_planned_action_gets_batch_metadata(self):
        proposed = []
        self.chat.action_proposed.connect(
            lambda request_id, name, details: proposed.append((request_id, name, details))
        )
        # v0.53.0：open_app 已进高风险清单，低风险批量判据改用仍为 normal 的音量动作。
        self.chat._on_action_batch_info("action-1", {
            "batch_approved": True,
            "risk": "normal",
            "plan_title": "调高音量",
            "value_key": value_key("up"),
        })
        self.chat._on_action_requested("action-1", "adjust_volume", {"direction": "up"})

        self.assertEqual(len(proposed), 1)
        self.assertTrue(proposed[0][2]["batch_approved"])
        self.assertEqual(proposed[0][2]["risk"], "normal")
        self.assertIn("计划内批量执行", self.chat.browser.toPlainText())

    def test_changed_plan_target_requires_fresh_confirmation(self):
        proposed = []
        self.chat.action_proposed.connect(
            lambda request_id, name, details: proposed.append((request_id, name, details))
        )
        self.chat._on_action_batch_info("action-changed", {
            "batch_approved": True,
            "risk": "normal",
            "plan_title": "调整音量",
            "value_key": value_key("up"),
        })
        self.chat._on_action_requested("action-changed", "adjust_volume", {"direction": "down"})

        self.assertEqual(len(proposed), 1)
        self.assertFalse(proposed[0][2]["batch_approved"])
        self.assertIn("计划目标已变化", self.chat.browser.toPlainText())

    def test_unplanned_high_risk_action_is_not_labelled_as_plan_step(self):
        proposed = []
        self.chat.action_proposed.connect(
            lambda request_id, name, details: proposed.append((request_id, name, details))
        )
        self.chat._on_action_requested("action-normal", "type_text", {"text": "普通输入"})

        self.assertEqual(len(proposed), 1)
        self.assertFalse(proposed[0][2]["batch_approved"])
        self.assertNotIn("计划内", self.chat.browser.toPlainText())
        self.assertIn("等待确认", self.chat.browser.toPlainText())

    def test_high_risk_planned_action_keeps_individual_confirmation(self):
        proposed = []
        self.chat.action_proposed.connect(
            lambda request_id, name, details: proposed.append((request_id, name, details))
        )
        self.chat._on_action_batch_info("action-2", {
            "batch_approved": False,
            "risk": "high",
            "plan_title": "输入文字",
        })
        self.chat._on_action_requested("action-2", "type_text", {"text": "测试"})

        self.assertEqual(len(proposed), 1)
        self.assertFalse(proposed[0][2]["batch_approved"])
        self.assertEqual(proposed[0][2]["risk"], "high")
        self.assertIn("高风险步骤，仍需单独确认", self.chat.browser.toPlainText())


if __name__ == "__main__":
    unittest.main()
