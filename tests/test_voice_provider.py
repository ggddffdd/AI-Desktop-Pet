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
        # v0.78.0：默认本地引擎不需要 Key；只有显式切到云端档才提示缺 Key。
        # 这条锁定「云端档缺 Key 有可操作提示，不发必然 401 的请求」。
        cfg.save_provider_key("zhipu", "zp-chat-key")
        bar = self._bar()
        try:
            bar.button.setChecked(True)
            self.assertTrue(bar.listening_mode)
            self.assertEqual(bar.api_key, "")
            from unittest.mock import patch
            # AsrWorker 必须打桩。这不是"顺手加个 mock"——它本身就是判据的一半：
            # 缺 Key 时绝不能走到构造云端 worker 那一步（那会发出必然 401 的请求）。
            # 不打桩时，变异版本会真的 new 一个 QThread 去联网，于是这条用例
            # 时而报 F、时而全绿（线程时序不定），最后解释器退出还常被 QThread
            # 未回收拖成 abort（Windows 下 0xC0000409），把"变异被抓住"伪装成
            # "环境不可用"。打桩后既稳定，又直接把"不许构造 worker"钉成断言。
            with patch("app.voice.cfg.load", return_value={"system": {"asr_engine": "cloud"}}), \
                 patch("app.voice.AsrWorker") as cloud_worker:
                with patch.object(bar, "_on_asr_failed") as failed:
                    bar._send_to_asr(b"fake-wav")
            failed.assert_called_once()
            self.assertIn("DeepSeek Key", failed.call_args[0][0])
            cloud_worker.assert_not_called()
        finally:
            bar.close()

    def test_local_engine_needs_no_key(self):
        # v0.78.0：本地档即使没有 DeepSeek Key 也照常送识别（模型齐全时），
        # 不弹缺 Key 提示——整条语音链路离线可用是本版核心卖点。
        cfg.save_provider_key("zhipu", "zp-chat-key")
        bar = self._bar()
        try:
            bar.button.setChecked(True)
            from unittest.mock import patch
            local_config = {"system": {"asr_engine": "local"}}
            with patch("app.voice.cfg.load", return_value=local_config), \
                 patch("app.voice.local_asr.model_ready", return_value=True), \
                 patch("app.voice.LocalAsrWorker") as worker_cls, \
                 patch.object(bar, "_on_asr_failed") as failed:
                bar._send_to_asr(b"fake-wav")
            failed.assert_not_called()
            worker_cls.assert_called_once()
        finally:
            bar.close()

    def test_local_engine_missing_model_gives_actionable_error(self):
        # v0.78.0：本地模型缺失时如实报错并给出切换建议，绝不硬送识别
        # （否则会拿到空结果或异常，让用户以为"没听清"）。此条亦为变异判据：
        # 把 model_ready 拦截改坏，本测试必须红。
        bar = self._bar()
        try:
            bar.button.setChecked(True)
            from unittest.mock import patch
            local_config = {"system": {"asr_engine": "local"}}
            with patch("app.voice.cfg.load", return_value=local_config), \
                 patch("app.voice.local_asr.model_ready", return_value=False), \
                 patch("app.voice.LocalAsrWorker") as worker_cls, \
                 patch.object(bar, "_on_asr_failed") as failed:
                bar._send_to_asr(b"fake-wav")
            failed.assert_called_once()
            self.assertIn("本地语音识别模型缺失", failed.call_args[0][0])
            self.assertIn("云端", failed.call_args[0][0])
            worker_cls.assert_not_called()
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
