"""语音与聊天模型解耦：聊天换成智谱，语音仍用 DeepSeek 的 ASR/TTS Key。"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from app import config as cfg
from app.voice import VoiceBar


from PySide6.QtCore import Signal


class _FakeKwsWorker(QObject):
    """唤醒词 worker 替身：测试只验证 key/供应商，不加载真 ONNX 模型。"""

    loaded = Signal()
    failed = Signal(str)
    wake = Signal()

    def start(self):
        # 信号已 connect 完（connect 在 start 前），同步 emit 走通 _on_kws_loaded。
        self.loaded.emit()

    def stop(self):
        pass

    def wait(self, ms=0):
        return True

    def isRunning(self):
        return False

    def configure(self, channels, rate):
        pass

    def submit(self, frame):
        pass

    def deleteLater(self):
        pass


class VoiceProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old = (cfg.KEY_FILE, cfg.APP_DATA_DIR)
        cfg.APP_DATA_DIR = self.tmp.name
        cfg.KEY_FILE = os.path.join(self.tmp.name, "key.dat")
        self.kws_patch = patch("app.voice.KwsWorker", _FakeKwsWorker)
        self.kws_patch.start()

    def tearDown(self):
        self.kws_patch.stop()
        cfg.KEY_FILE, cfg.APP_DATA_DIR = self.old
        self.tmp.cleanup()

    def _bar(self):
        bar = VoiceBar({"system": {"enable_voice_input": True}})
        # 只验证 Key/供应商判定，不真的开麦（唤醒词加载走 KwsWorker，
        # setUp 已 patch 成 _FakeKwsWorker，这里不需要再单独 mock）
        bar._start_capture = lambda: None
        return bar

    def test_works_when_chat_model_is_not_deepseek(self):
        cfg.save_provider_key("deepseek", "sk-deep-voice-key")
        cfg.save_provider_key("zhipu", "zp-chat-key")
        bar = self._bar()
        try:
            bar.button.setChecked(True)
            self.assertTrue(bar.listening_mode)
            self.assertEqual(bar.api_key, "sk-deep-voice-key")
        finally:
            bar.close()

    def test_missing_deepseek_key_gives_actionable_error(self):
        # v0.77.0：Key 解绑——本地唤醒/声纹不依赖 Key，点话筒不再被拦；
        # 只有走到云端 ASR 才提示缺 Key。保留「提示可操作」判据，改断言位置。
        cfg.save_provider_key("zhipu", "zp-chat-key")
        bar = self._bar()
        try:
            bar.button.setChecked(True)
            # 本地流程照常开启，Key 为空
            self.assertTrue(bar.listening_mode)
            self.assertEqual(bar.api_key, "")
            # 真正送 ASR 时给出可操作提示（不再发必然 401 的请求）
            from unittest.mock import patch
            with patch.object(bar, "_on_asr_failed") as failed:
                bar._send_to_asr(b"fake-wav")
            failed.assert_called_once()
            self.assertIn("DeepSeek Key", failed.call_args[0][0])
        finally:
            bar.close()

    def test_deepseek_key_is_not_the_chat_key(self):
        cfg.save_provider_key("deepseek", "sk-deep-voice-key")
        cfg.save_provider_key("agnes", "sk-agnes-chat-key")
        bar = self._bar()
        try:
            bar.button.setChecked(True)
            self.assertEqual(bar.api_key, "sk-deep-voice-key")
            self.assertNotIn("agnes", bar.api_key)
        finally:
            bar.close()


if __name__ == "__main__":
    unittest.main()
