"""edge-tts 优先 + DeepSeek TTS 兜底的链路测试。

全部用 mock 的 worker，不联网、不写真实音频。
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from app import voice


class FakeWorker(QObject):
    """最小的 worker 替身：只提供信号与 start/stop/isRunning 接口。"""
    audio_ready = Signal(bytes)
    failed = Signal(str)

    def __init__(self, text="", config=None, parent=None):
        super().__init__(parent)
        self.text = text
        self.config = config or {}

    def start(self):
        pass

    def isRunning(self):
        return False

    def stop(self):
        pass

    def wait(self, ms=0):
        return True

    def deleteLater(self):
        pass


class EdgeVoiceMappingTests(unittest.TestCase):
    def test_default_voice_maps_to_male_neural(self):
        self.assertEqual(voice.edge_tts_voice({}), "zh-CN-YunxiNeural")
        self.assertEqual(
            voice.edge_tts_voice({"system": {"tts_voice": "tide"}}),
            "zh-CN-YunxiNeural",
        )

    def test_female_voice_maps_to_xiaoxiao(self):
        self.assertEqual(
            voice.edge_tts_voice({"system": {"tts_voice": "stella"}}),
            "zh-CN-XiaoxiaoNeural",
        )

    def test_unknown_voice_falls_back(self):
        self.assertEqual(
            voice.edge_tts_voice({"system": {"tts_voice": "nope"}}),
            voice.EDGE_VOICE_FALLBACK,
        )

    def test_sanitize_removes_markdown_and_half_punctuation(self):
        text = "**重点**：看[这里](http://x)（真的） - 完了 #1"
        cleaned = voice.sanitize_edge_text(text)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("http", cleaned)
        self.assertNotIn("(", cleaned)
        self.assertIn("重点", cleaned)
        self.assertIn("完了", cleaned)

    def test_proxy_explicit_url_passed_direct(self):
        self.assertEqual(
            voice.tts_proxy({"ai": {"proxy": "http://127.0.0.1:7890"}}),
            "http://127.0.0.1:7890",
        )

    def test_proxy_system_and_empty_are_none(self):
        self.assertIsNone(voice.tts_proxy({"ai": {"proxy": "system"}}))
        self.assertIsNone(voice.tts_proxy({"ai": {"proxy": ""}}))
        self.assertIsNone(voice.tts_proxy({}))


class VoiceBarFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self._saved_engine = os.environ.pop("AI_DESKTOP_PET_TTS_ENGINE", None)
        self._real_edge = voice.EdgeTtsWorker
        self._real_ds = voice.TtsWorker
        bar = voice.VoiceBar({"system": {"enable_voice_input": False}})
        self.bar = bar
        bar.listening_mode = True
        bar.api_key = "sk-test"
        bar._tts_fallback_text = "你好"
        bar._tts_fallback_config = {}
        self.created = []

        def fake_edge(text, config=None, parent=None):
            w = FakeWorker(text, config, parent)
            self.created.append(("edge", w))
            return w

        def fake_ds(text, key, config=None, parent=None):
            w = FakeWorker(text, config, parent)
            self.created.append(("ds", w))
            return w

        voice.EdgeTtsWorker = fake_edge
        voice.TtsWorker = fake_ds

    def tearDown(self):
        self.bar.close()
        self.bar.deleteLater()
        self.app.processEvents()
        voice.EdgeTtsWorker = self._real_edge
        voice.TtsWorker = self._real_ds
        if self._saved_engine is None:
            os.environ.pop("AI_DESKTOP_PET_TTS_ENGINE", None)
        else:
            os.environ["AI_DESKTOP_PET_TTS_ENGINE"] = self._saved_engine

    def test_edge_is_used_first(self):
        self.bar._try_edge_tts()
        self.assertEqual([name for name, _ in self.created], ["edge"])

    def test_edge_failure_falls_back_to_ds(self):
        self.bar._try_edge_tts()
        edge = self.created[0][1]
        edge.failed.emit("403")
        self.assertEqual([name for name, _ in self.created], ["edge", "ds"])

    def test_env_can_force_ds_and_skip_edge(self):
        os.environ["AI_DESKTOP_PET_TTS_ENGINE"] = "deepseek"
        self.bar._try_edge_tts()
        self.assertEqual([name for name, _ in self.created], ["ds"])

    def test_fallback_without_key_does_not_start_ds(self):
        self.bar.api_key = ""
        self.bar._try_edge_tts()
        self.created[0][1].failed.emit("403")
        self.assertEqual([name for name, _ in self.created], ["edge"])


if __name__ == "__main__":
    unittest.main()
