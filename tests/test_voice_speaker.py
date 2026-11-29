"""声纹确认接入 voice.py 的链路测试：验证/录入/放行逻辑，全部 mock。"""
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtMultimedia import QAudioFormat
from PySide6.QtWidgets import QApplication

from app import voice


class _Base(QObject):
    def isRunning(self):
        return False

    def stop(self):
        pass

    def wait(self, ms=0):
        return True

    def deleteLater(self):
        pass


class _CheckWorker(_Base):
    passed = Signal(float)
    rejected = Signal(float)
    failed = Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__()
        voice.test_last_check = self

    def start(self):
        pass


class _EnrollWorker(_Base):
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__()
        voice.test_last_enroll = self

    def start(self):
        pass


class _AsrWorker(_Base):
    recognized = Signal(str)
    failed = Signal(str)

    def __init__(self, wav, key, config=None, parent=None):
        super().__init__()
        self.wav = wav

    def start(self):
        voice.test_asr_instances.append(self)


class VoiceSpeakerGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.saved = {
            "check": voice.SpeakerCheckWorker,
            "enroll": voice.SpeakerEnrollWorker,
            "asr": voice.AsrWorker,
            "load": voice.speaker.load_voiceprint,
        }
        voice.SpeakerCheckWorker = _CheckWorker
        voice.SpeakerEnrollWorker = _EnrollWorker
        voice.AsrWorker = _AsrWorker
        # v0.78.0：_send_to_asr 按 asr_engine 分流。这组测试专注声纹链路、
        # stub 的是云端 AsrWorker，故固定走 cloud 档保持原判据语义；
        # 本地档分流由 test_voice_provider/test_local_asr 单独覆盖。
        self.cfg_patch = mock.patch.object(
            voice.cfg, "load", return_value={"system": {"asr_engine": "cloud"}}
        )
        self.cfg_patch.start()
        voice.test_asr_instances = []
        voice.test_last_check = None
        voice.test_last_enroll = None

        self.enrolled = ["0.1"] * 512

        def fake_load(path=None):
            return list(self.enrolled) if self.enrolled else None

        voice.speaker.load_voiceprint = fake_load

        bar = voice.VoiceBar({"system": {"enable_voice_input": True}})
        bar.listening_mode = True
        bar.api_key = "sk-test"
        fmt = QAudioFormat()
        fmt.setSampleRate(16000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        bar.audio_format = fmt
        bar._reset_vad()
        bar._speech_frames = bytearray(b"\x00\x00" * 16000)  # 1 秒静音（reset 后填充）
        self.bar = bar

    def tearDown(self):
        self.bar.close()
        self.bar.deleteLater()
        self.app.processEvents()
        self.cfg_patch.stop()
        voice.SpeakerCheckWorker = self.saved["check"]
        voice.SpeakerEnrollWorker = self.saved["enroll"]
        voice.AsrWorker = self.saved["asr"]
        voice.speaker.load_voiceprint = self.saved["load"]

    def finish(self):
        self.bar._finish_utterance()
        self.app.processEvents()

    def test_enrolled_starts_check_not_asr(self):
        self.bar.system_config = {"voiceprint_enabled": True}
        self.finish()
        self.assertIsNotNone(voice.test_last_check)
        self.assertEqual(len(voice.test_asr_instances), 0)

    def test_passed_sends_to_asr(self):
        self.bar.system_config = {"voiceprint_enabled": True}
        self.finish()
        voice.test_last_check.passed.emit(0.8)
        self.assertEqual(len(voice.test_asr_instances), 1)

    def test_rejected_does_not_send_asr(self):
        self.bar.system_config = {"voiceprint_enabled": True}
        self.finish()
        voice.test_last_check.rejected.emit(0.2)
        self.assertEqual(len(voice.test_asr_instances), 0)
        self.assertIn("不是主人", self.bar.note.text())

    def test_error_falls_back_to_asr(self):
        self.bar.system_config = {"voiceprint_enabled": True}
        self.finish()
        voice.test_last_check.failed.emit("model error")
        self.assertEqual(len(voice.test_asr_instances), 1)

    def test_not_enrolled_direct_asr(self):
        self.enrolled = None
        self.bar.system_config = {"voiceprint_enabled": True}
        self.finish()
        self.assertEqual(len(voice.test_asr_instances), 1)

    def test_disabled_direct_asr(self):
        self.bar.system_config = {"voiceprint_enabled": False}
        self.finish()
        self.assertEqual(len(voice.test_asr_instances), 1)

    def test_enrollment_invokes_worker(self):
        self.bar._enrolling = False
        self.bar._enroll_frames = bytearray(b"\x00\x00" * 1000)
        self.bar._finish_enrollment()
        self.assertIsNotNone(voice.test_last_enroll)


if __name__ == "__main__":
    unittest.main()
