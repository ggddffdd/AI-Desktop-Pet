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

    def test_low_confidence_asks_only_for_key_gap(self):
        value = intent.normalize_intent({
            "kind": "delegate", "target": "", "confidence": 0.42,
            "missing_slots": ["target"], "question": "",
        })
        self.assertTrue(intent.needs_clarification(value))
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
        with patch.object(ai_client, "_post_json", side_effect=fake_post):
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
        chat = ChatPanel({"ai": {}, "agent": {"max_steps": 2}})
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
        chat = ChatPanel({"ai": {}, "agent": {"max_steps": 2}})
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


if __name__ == "__main__":
    unittest.main()
