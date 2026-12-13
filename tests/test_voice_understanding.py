"""v1.0.26：语音回合「听得懂」的接线——跳过意图预分类 + 语音转写提示。

背景：意图预分类判「需要澄清」时直接追问、主模型不出场，转写里的同音错字最容易被
判成目标不清；模型又不知道输入来自语音，照字面找不到名字只会回「没听清」。
判据：语音回合不调分类器且如实显示「已跳过」；打字回合行为不变；关掉开关即恢复；
语音回合的消息里带「转写铁律」，打字回合不带。
"""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import ai_client, config as cfg, voice_reply
from app.chat_panel import ChatPanel

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CLARIFY = {
    "kind": "open_app", "target": "", "confidence": 0.92,
    "missing_slots": ["target"], "question": "你想打开哪个软件？",
    "needs_clarification": True,
}


class VoiceSkipIntentConfigTests(unittest.TestCase):
    def test_default_is_on(self):
        self.assertIs(cfg.DEFAULTS["system"]["voice_skip_intent"], True)
        self.assertIs(cfg.DEFAULTS["system"]["enable_intent_recognition"], True)

    def test_example_config_ships_the_switch(self):
        with open(os.path.join(PROJECT_ROOT, "config.example.json"), encoding="utf-8") as handle:
            example = json.load(handle)
        self.assertIs(example["system"]["voice_skip_intent"], True)


class VoiceSkipIntentWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def _run(self, is_voice=False, system_cfg=None):
        config = {
            "ai": {"stream": False},
            "agent": {"max_model_rounds": 2},
            "system": dict(system_cfg if system_cfg is not None
                           else {"enable_intent_recognition": True}),
        }
        messages = ai_client.build_messages(config, "打开质朴青言")
        worker = ai_client.ChatWorker(config, messages, is_voice=is_voice)
        result, model_calls, skipped, intents = {}, [], [], []
        worker.finished_ok.connect(lambda text: result.update(ok=text))
        worker.finished_err.connect(lambda text: result.update(err=text))
        worker.intent_skipped.connect(skipped.append)
        worker.intent_ready.connect(intents.append)

        def normal_call(_config, outgoing, **_kwargs):
            model_calls.append([dict(item) for item in outgoing])
            return {"role": "assistant", "content": "正常回答"}

        with patch.object(ai_client, "classify_user_intent", return_value=dict(CLARIFY)) as classifier, \
             patch.object(ai_client, "call_api", side_effect=normal_call):
            worker.start()
            worker.wait(5000)
            self.app.processEvents()
        worker.deleteLater()
        return result, model_calls, skipped, intents, classifier

    def test_voice_turn_skips_classifier_and_reaches_main_model(self):
        # 分类器本会直接追问「你想打开哪个软件」——语音回合必须绕开它。
        result, model_calls, skipped, intents, classifier = self._run(is_voice=True)
        self.assertEqual(classifier.call_count, 0)
        self.assertEqual(result.get("ok"), "正常回答")
        self.assertEqual(len(model_calls), 1)
        self.assertEqual(skipped, ["语音回合：跳过意图预分类，由主模型直接理解"])
        self.assertEqual(intents, [])
        context = "\n".join(str(item.get("content")) for item in model_calls[0])
        # 主提示词本身就提到「结构化意图」四个字，所以只认分类结果注入时的那行抬头。
        self.assertNotIn("【系统提供的结构化意图", context)

    def test_typed_turn_that_classifies_confidently_injects_intent(self):
        # 对照组：打字回合里分类器有把握时，分类结果照旧注入主模型。
        confident = dict(CLARIFY, needs_clarification=False, missing_slots=[],
                         confidence=0.95, target="记事本")
        config = {
            "ai": {"stream": False}, "agent": {"max_model_rounds": 2},
            "system": {"enable_intent_recognition": True},
        }
        messages = ai_client.build_messages(config, "打开记事本")
        worker = ai_client.ChatWorker(config, messages)
        model_calls = []
        worker.finished_ok.connect(lambda _text: None)

        def normal_call(_config, outgoing, **_kwargs):
            model_calls.append([dict(item) for item in outgoing])
            return {"role": "assistant", "content": "好"}

        with patch.object(ai_client, "classify_user_intent", return_value=confident), \
             patch.object(ai_client, "call_api", side_effect=normal_call):
            worker.start()
            worker.wait(5000)
            self.app.processEvents()
        worker.deleteLater()
        context = "\n".join(str(item.get("content")) for item in model_calls[0])
        self.assertIn("【系统提供的结构化意图", context)
        self.assertIn("target=记事本", context)

    def test_typed_turn_still_classifies_and_asks_directly(self):
        result, model_calls, skipped, intents, classifier = self._run(is_voice=False)
        self.assertEqual(classifier.call_count, 1)
        self.assertEqual(result.get("ok"), "你想打开哪个软件？")
        self.assertEqual(model_calls, [])
        self.assertEqual(skipped, [])
        self.assertEqual(len(intents), 1)

    def test_switch_off_restores_old_behaviour_for_voice(self):
        result, model_calls, skipped, _intents, classifier = self._run(
            is_voice=True, system_cfg={"enable_intent_recognition": True, "voice_skip_intent": False})
        self.assertEqual(classifier.call_count, 1)
        self.assertEqual(result.get("ok"), "你想打开哪个软件？")
        self.assertEqual(model_calls, [])
        self.assertEqual(skipped, [])

    def test_is_voice_defaults_to_false(self):
        config = {"ai": {"stream": False}}
        self.assertIs(ai_client.ChatWorker(config, []).is_voice, False)

    def test_voice_turn_without_intent_recognition_is_unchanged(self):
        # 分类本来就关着：不需要报「已跳过」，也不该出错。
        result, model_calls, skipped, _intents, classifier = self._run(
            is_voice=True, system_cfg={"enable_intent_recognition": False})
        self.assertEqual(result.get("ok"), "正常回答")
        self.assertEqual(classifier.call_count, 0)
        self.assertEqual(skipped, [])

    def test_voice_turn_without_system_section_does_not_crash(self):
        result, model_calls, skipped, _intents, classifier = self._run(is_voice=True, system_cfg={})
        self.assertEqual(result.get("ok"), "正常回答")
        self.assertEqual(skipped, [])


class VoiceHintWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {},
            "agent": {"max_model_rounds": 2},
            "system": {"enable_env_awareness": False},
        })

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _send_and_capture(self, via_voice=False):
        # v1.0.32：不能用「打开某应用」当试金石——那是本地直通命令，不会起模型 worker。
        # 这里测的是语音提示的注入，用一句普通提问即可。
        utterance = "帮我看看这台电脑的内存占用"
        captured = {}

        def fake_start_worker(messages, **kwargs):
            captured["messages"] = [dict(m) for m in messages]
            captured["is_voice"] = kwargs.get("is_voice")

        with patch.object(self.chat, "_start_worker", side_effect=fake_start_worker), \
             patch.object(cfg, "load", return_value=self.chat.config):
            if via_voice:
                self.chat.submit_transcript(utterance)
            else:
                self.chat.input.setText(utterance)
                self.chat.send()
        return captured

    def test_voice_turn_passes_is_voice_and_both_hints(self):
        captured = self._send_and_capture(via_voice=True)
        self.assertIs(captured["is_voice"], True)
        messages = captured["messages"]
        # 第 1 位仍是回复风格提示（和改动前一致），转写铁律紧跟其后。
        self.assertEqual(messages[1]["content"], voice_reply.VOICE_REPLY_HINT)
        self.assertEqual(messages[2]["content"], voice_reply.VOICE_INPUT_HINT)

    def test_typed_turn_gets_neither_hint(self):
        captured = self._send_and_capture(via_voice=False)
        self.assertIs(captured["is_voice"], False)
        contents = [str(item.get("content")) for item in captured["messages"]]
        self.assertFalse(any("本轮是语音对话" in text for text in contents))
        self.assertFalse(any("本轮输入来自语音转写" in text for text in contents))

    def test_voice_flag_is_consumed_once(self):
        self.chat._voice_input_pending = True
        self.assertIs(self._send_and_capture()["is_voice"], True)
        self.assertIs(self._send_and_capture()["is_voice"], False)

    def test_voice_input_hint_states_the_rules(self):
        hint = voice_reply.VOICE_INPUT_HINT
        for must in ("语音转写", "同音错字", "resolve_name", "unique=true",
                     "不要自己改写名字", "确认框", "用一句话列出来", "没听清",
                     "绝不自行替换目标"):
            self.assertIn(must, hint)
        # 提示只改「叫什么名字」，不能被读成放宽权限。
        self.assertIn("不改权限", hint)

    def test_system_prompt_no_substitution_rule_is_untouched(self):
        # 「绝不自行替换目标」原句必须还在主提示词里——语音回合的例外只写在临时提示中。
        self.assertIn("绝不自行替换目标", ai_client.SYSTEM_PROMPT)
        self.assertNotIn("VOICE_INPUT_HINT", ai_client.SYSTEM_PROMPT)

    def test_skipped_status_is_shown_as_skipped_not_failure(self):
        self.chat._on_intent_skipped("语音回合：跳过意图预分类，由主模型直接理解")
        self.assertEqual(self.chat.last_intent,
                         {"kind": "unknown", "confidence": 0.0, "skipped": True})
        self.assertNotIn("degraded", self.chat.last_intent)


class VoiceTurnAppRenameTests(unittest.TestCase):
    """语音回合里模型照转写错字调 open_app（2026-12-13 评测实录「剪影」）：确认框里
    必须是真实名字，界面上说明换过；打字回合绝不换名。"""

    NOTE = "按读音把「剪影」理解为「剪映」（语音转写常把专名听成同音错字）。"

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {},
            "agent": {"max_model_rounds": 2},
            "system": {"enable_env_awareness": False},
        })

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _request(self, via_voice):
        proposed, statuses = [], []
        self.chat.action_proposed.connect(
            lambda rid, name, details: proposed.append((name, details)))
        self.chat.worker = SimpleNamespace(is_voice=via_voice, isRunning=lambda: False)
        with patch.object(self.chat, "append_status", side_effect=statuses.append), \
             patch("app.name_resolver.voice_app_arguments",
                   return_value=({"app": "剪映"}, self.NOTE)) as rename, \
             patch("app.capabilities.policy_from_config", return_value=None), \
             patch("app.capabilities.validate",
                   return_value=("打开应用：剪映专业版", "剪映")) as validate:
            self.chat._on_action_requested("r1", "open_app", {"app": "剪影"})
        return proposed, statuses, rename, validate

    def test_voice_turn_confirms_the_real_name_and_says_so(self):
        proposed, statuses, rename, validate = self._request(via_voice=True)
        rename.assert_called_once_with("open_app", {"app": "剪影"})
        validate.assert_called_once_with("open_app", {"app": "剪映"}, policy=None)
        self.assertEqual(proposed[0][1]["label"], "打开应用：剪映专业版")
        self.assertEqual(proposed[0][1]["value"], "剪映")
        self.assertTrue(any(self.NOTE in text and "确认框" in text for text in statuses), statuses)
        # 换名字不等于免确认：照常走「等待确认」。
        self.assertIn("等待确认：打开应用：剪映专业版", statuses)

    def test_typed_turn_never_renames(self):
        # 打字输入没有转写错字，「绝不自行替换目标」原样保留。
        _proposed, _statuses, rename, validate = self._request(via_voice=False)
        rename.assert_not_called()
        validate.assert_called_once_with("open_app", {"app": "剪影"}, policy=None)

    def test_missing_worker_flag_means_typed(self):
        self.chat.worker = None
        with patch("app.name_resolver.voice_app_arguments",
                   side_effect=AssertionError("没有语音标记时不该换名")), \
             patch("app.capabilities.policy_from_config", return_value=None), \
             patch("app.capabilities.validate", return_value=("打开应用：剪影", "剪影")) as validate:
            self.chat._on_action_requested("r1", "open_app", {"app": "剪影"})
        validate.assert_called_once_with("open_app", {"app": "剪影"}, policy=None)


if __name__ == "__main__":
    unittest.main()
