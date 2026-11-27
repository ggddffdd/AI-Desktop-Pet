"""v0.32.0 本地安全控制 + 模型结构化意图判据。"""
import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import ai_client, config, intent
from app.chat_panel import ChatPanel


class IntentNormalizationTests(unittest.TestCase):
    def test_normalizes_slots_constraints_and_confidence(self):
        value = intent.normalize_intent({
            "kind": "delegate",
            "target": "  小臭玩AI  ",
            "constraints": ["只读", "只读", 3],
            "confidence": 1.8,
            "missing_slots": ["deliverable"],
            "question": "要交付什么？",
        })
        self.assertEqual(value["kind"], "delegate")
        self.assertEqual(value["target"], "小臭玩AI")
        self.assertEqual(value["constraints"], ["只读"])
        self.assertEqual(value["confidence"], 1.0)
        self.assertEqual(value["missing_slots"], ["deliverable"])

    def test_unknown_or_malformed_kind_is_unknown(self):
        self.assertEqual(intent.normalize_intent({"kind": "delete_everything"})["kind"], "unknown")
        self.assertEqual(intent.normalize_intent([])["kind"], "unknown")

    def test_low_confidence_is_handed_to_main_model(self):
        # v0.48.0（自检 B12）：低置信度不再直接追问，交主模型判断。
        value = intent.normalize_intent({
            "kind": "delegate", "target": "", "confidence": 0.42,
            "missing_slots": ["target"], "question": "",
        })
        self.assertFalse(intent.needs_clarification(value))
        self.assertTrue(intent.is_uncertain(value))
        context = intent.intent_context(value)
        self.assertIn("分类不确定", context)
        self.assertIn("0.42", context)
        self.assertIn("0.65", context)
        # 追问文案生成器保留，供有把握的缺口直接追问。
        question = intent.clarification_question(value)
        self.assertIn("目标", question)
        self.assertLess(len(question), 120)

    def test_degraded_classifier_never_blocks_normal_chat(self):
        value = intent.normalize_intent({"kind": "unknown", "confidence": 0.0, "degraded": True})
        self.assertFalse(intent.needs_clarification(value))

    def test_high_confidence_maintenance_does_not_clarify(self):
        value = intent.normalize_intent({"kind": "maintenance", "confidence": 0.91})
        self.assertFalse(intent.needs_clarification(value))
        self.assertIn("maintenance", intent.intent_context(value))


class StructuredIntentRequestTests(unittest.TestCase):
    def test_production_defaults_enable_continuous_voice_and_intent(self):
        system = config.DEFAULTS["system"]
        self.assertTrue(system["enable_continuous_voice"])
        self.assertEqual(system["continuous_listen_seconds"], 15)
        self.assertTrue(system["enable_intent_recognition"])
        self.assertEqual(system["intent_confidence_threshold"], 0.65)

    def test_request_uses_json_object_without_tools(self):
        captured = {}

        def fake_post(url, payload, api_key, timeout, config=None):
            captured.update(payload)
            return {"choices": [{"message": {"content": json.dumps({
                "kind": "chat", "confidence": 0.9,
            })}}]}

        config = {"ai": {"api_key": "test", "provider": "deepseek"}}
        with patch("app.brain.transport._post_json", side_effect=fake_post):
            result = ai_client.classify_user_intent(config, "你好", [])
        self.assertEqual(result["kind"], "chat")
        self.assertNotIn("tools", captured)
        self.assertEqual(captured["response_format"], {"type": "json_object"})
        self.assertIn("confidence", captured["messages"][-1]["content"])


class LocalStopRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_idle_voice_stop_is_local_and_emits_stop_signal(self):
        chat = ChatPanel({"ai": {}, "agent": {"max_model_rounds": 2}})
        received = []
        chat.stop_requested.connect(lambda: received.append("stop"))
        try:
            with patch.object(chat, "send") as send:
                chat.submit_transcript("小伴，停下")
            send.assert_not_called()
            self.assertEqual(received, ["stop"])
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_idle_emergency_remains_emergency_signal(self):
        chat = ChatPanel({"ai": {}, "agent": {"max_model_rounds": 2}})
        received = []
        chat.emergency_interrupt.connect(lambda: received.append("emergency"))
        try:
            with patch.object(chat, "send") as send:
                chat.submit_transcript("紧急刹车")
            send.assert_not_called()
            self.assertEqual(received, ["emergency"])
        finally:
            chat.shutdown()
            chat.deleteLater()


class NaturalClarificationTests(unittest.TestCase):
    """v0.40.0：说话快只说一半时，像正常人一样针对性反问，且不误伤「说清就干」。"""

    def test_only_question_without_slots_still_triggers_clarification(self):
        # 说话快时模型常只写自然 question 漏填 missing_slots，不能因此放行瞎猜。
        value = intent.normalize_intent({
            "kind": "clarify", "confidence": 0.9,
            "needs_clarification": True, "missing_slots": [],
            "question": "给媳妇儿发什么内容？",
        })
        self.assertTrue(intent.needs_clarification(value))
        self.assertEqual(intent.clarification_question(value), "给媳妇儿发什么内容？")

    def test_missing_file_slot_asks_which_file_naturally(self):
        value = intent.normalize_intent({
            "kind": "delegate", "confidence": 0.9,
            "needs_clarification": True, "missing_slots": ["file"], "question": "",
        })
        self.assertTrue(intent.needs_clarification(value))
        question = intent.clarification_question(value)
        self.assertIn("文件", question)
        self.assertIn("哪个", question)

    def test_missing_recipient_slot_asks_whom_naturally(self):
        value = intent.normalize_intent({
            "kind": "delegate", "confidence": 0.9,
            "needs_clarification": True, "missing_slots": ["recipient"], "question": "",
        })
        self.assertIn("发给谁", intent.clarification_question(value))

    def test_fully_specified_request_does_not_clarify(self):
        # 前几轮刚修的「说清就别问」不能被本轮改动误伤。
        value = intent.normalize_intent({
            "kind": "control", "confidence": 0.95,
            "needs_clarification": False, "missing_slots": [], "question": "",
        })
        self.assertFalse(intent.needs_clarification(value))

    def test_no_mechanical_prefix_in_emit_and_no_vague_fallback(self):
        import inspect
        src = inspect.getsource(ai_client.ChatWorker.run)
        self.assertNotIn('"我先确认一个关键点："', src)
        self.assertNotIn("你想让我具体做什么？", intent.INTENT_SYSTEM_PROMPT)
        self.assertNotIn("你想让我具体做什么？", inspect.getsource(intent.clarification_question))


if __name__ == "__main__":
    unittest.main()
