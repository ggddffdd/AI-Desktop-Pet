"""ChatWorker 结构化意图预判：拿不准交主模型，有把握的缺口才直接追问。"""
import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import ai_client


class ChatIntentWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _run(self, intent_value, answer="正常回答"):
        config = {
            "ai": {"stream": False},
            "agent": {"max_model_rounds": 2},
            "system": {"enable_intent_recognition": True},
        }
        messages = ai_client.build_messages(config, "帮我处理一下")
        worker = ai_client.ChatWorker(config, messages)
        result = {}
        worker.finished_ok.connect(lambda text: result.update(ok=text))
        worker.finished_err.connect(lambda text: result.update(err=text))
        seen = []

        def normal_call(_config, outgoing, model_override=None, cancel_token=None, **_kwargs):
            seen.append(list(outgoing))
            return {"role": "assistant", "content": answer}

        with patch.object(ai_client, "classify_user_intent", return_value=intent_value), \
             patch.object(ai_client, "call_api", side_effect=normal_call):
            worker.start()
            worker.wait(5000)
            self.app.processEvents()
        return result, seen, worker

    def test_low_confidence_goes_to_main_model_with_uncertain_note(self):
        # v0.48.0（自检 B12）：以前低置信度直接以追问收尾、主模型不出场；
        # 现在带着「分类不确定」的提示交主模型，由它决定追问还是动手。
        result, seen, worker = self._run({
            "kind": "delegate", "target": "", "confidence": 0.3,
            "missing_slots": ["target"], "question": "",
        })
        self.assertEqual(result["ok"], "正常回答")
        self.assertEqual(len(seen), 1)
        context = "\n".join(str(item.get("content")) for item in seen[0])
        self.assertIn("分类不确定", context)
        self.assertIn("不要猜着执行", context)
        worker.deleteLater()

    def test_unknown_kind_goes_to_main_model(self):
        result, seen, worker = self._run({
            "kind": "unknown", "confidence": 0.9, "missing_slots": [], "question": "",
        })
        self.assertEqual(result["ok"], "正常回答")
        self.assertEqual(len(seen), 1)
        context = "\n".join(str(item.get("content")) for item in seen[0])
        self.assertIn("类型未知", context)
        worker.deleteLater()

    def test_confident_gap_still_asks_directly(self):
        # 分类器有把握且明确指出缺项：仍直接追问，不多花一次主模型调用（语音场景）。
        result, seen, worker = self._run({
            "kind": "clarify", "confidence": 0.9, "needs_clarification": True,
            "missing_slots": ["content"], "question": "给媳妇儿发什么内容？",
        })
        self.assertEqual(result["ok"], "给媳妇儿发什么内容？")
        self.assertEqual(seen, [])
        worker.deleteLater()

    def test_high_confidence_injects_intent_context_then_runs_normally(self):
        result, seen, worker = self._run({
            "kind": "maintenance", "target": "电脑", "confidence": 0.93,
            "constraints": ["先诊断"], "missing_slots": [], "question": "",
        })
        self.assertEqual(result["ok"], "正常回答")
        self.assertEqual(len(seen), 1)
        context = "\n".join(str(item.get("content")) for item in seen[0])
        self.assertIn("结构化意图", context)
        self.assertIn("maintenance", context)
        worker.deleteLater()

    def test_classifier_failure_degrades_to_normal_model_flow(self):
        config = {
            "ai": {"stream": False}, "agent": {"max_model_rounds": 2},
            "system": {"enable_intent_recognition": True},
        }
        worker = ai_client.ChatWorker(config, ai_client.build_messages(config, "你好"))
        result = {}
        worker.finished_ok.connect(lambda text: result.update(ok=text))
        with patch.object(ai_client, "classify_user_intent", side_effect=RuntimeError("offline")), \
             patch.object(ai_client, "call_api", return_value={"content": "你好呀"}), \
             patch.object(worker, "status_message") if hasattr(worker, "status_message") else patch("app.brain.transport._post_json"):
            worker.start()
            worker.wait(5000)
            self.app.processEvents()
        self.assertEqual(result["ok"], "你好呀")
        worker.deleteLater()


if __name__ == "__main__":
    unittest.main()
