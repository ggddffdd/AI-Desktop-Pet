"""阶段 3 全双工语音判据：播报 lane / 说话打断 / turn_id 防串台 / 真接线。"""
import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.voice import VoiceBar

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeBarge:
    """可注入检测器：指定哪一帧触发打断，并记录喂帧。"""

    def __init__(self, fire=False):
        self.fire = fire
        self.frames = []
        self.resets = 0

    def feed(self, rms, speaking):
        self.frames.append((rms, speaking))
        return self.fire

    def reset(self):
        self.resets += 1


class VoiceFullDuplexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _bar(self, progress_voice=True):
        bar = VoiceBar({
            "pet": {"always_on_top": False},
            "system": {
                "enable_voice_input": True,
                "enable_progress_voice": progress_voice,
            },
        })
        bar.listening_mode = True
        bar._wake_command_timer.stop()
        return bar

    def _announce(self, bar, payload=None, recording=False):
        payload = payload or {"step": 1, "total": 3, "label": "打开文件"}
        with patch("app.voice.cfg.load", return_value={}), \
             patch.object(bar, "_try_edge_tts") as tts, \
             patch.object(bar, "_start_capture") as capture:
            bar.recording = recording
            result = bar.announce_progress(payload)
        return result, tts, capture

    def test_no_announcement_when_voice_session_off(self):
        bar = self._bar()
        try:
            bar.listening_mode = False
            result, tts, _ = self._announce(bar)
            self.assertFalse(result)
            tts.assert_not_called()
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_no_announcement_when_setting_disabled(self):
        bar = self._bar(progress_voice=False)
        try:
            result, tts, _ = self._announce(bar)
            self.assertFalse(result)
            tts.assert_not_called()
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_announcement_uses_progress_lane_and_turn(self):
        bar = self._bar()
        try:
            before = bar.turns.current()
            result, tts, _ = self._announce(bar)
            self.assertTrue(result)
            self.assertTrue(bar._progress_mode)
            self.assertGreater(bar.turns.current(), before)
            self.assertIn("第1步，共3步", bar._tts_fallback_text)
            tts.assert_called_once()
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_announcement_keeps_microphone_open(self):
        bar = self._bar()
        try:
            _, _, capture = self._announce(bar, recording=True)
            capture.assert_not_called()   # 已在采：播报不能停麦
            self.assertTrue(bar._progress_mode)
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_announcement_reopens_microphone_when_stopped(self):
        bar = self._bar()
        try:
            _, _, capture = self._announce(bar, recording=False)
            capture.assert_called_once()
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_repeated_progress_is_throttled(self):
        bar = self._bar()
        try:
            first, _, _ = self._announce(bar)
            second, tts, _ = self._announce(bar)
            self.assertTrue(first)
            self.assertFalse(second)
            self.assertEqual(tts.call_count, 0)
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_announcement_never_stacks_on_playing_lane(self):
        bar = self._bar()
        try:
            first, tts, _ = self._announce(bar, {"step": 1, "total": 3, "label": "打开文件"})
            second, tts2, _ = self._announce(bar, {"step": 2, "total": 3, "label": "写入内容"})
            self.assertTrue(first)
            self.assertFalse(second)
            tts2.assert_not_called()
            self.assertTrue(bar._progress_mode)
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_stuck_announcement_has_timeout_release(self):
        bar = self._bar()
        try:
            with patch("app.voice.time.monotonic", return_value=100.0):
                self._announce(bar)
            self.assertTrue(bar._progress_mode)
            # 合成卡死 20 秒后必须释放播报 lane；这里屏蔽新播报只看释放动作。
            with patch("app.voice.time.monotonic", return_value=121.0), \
                 patch.object(bar.progress_announcer, "announce", return_value=None):
                result, _, _ = self._announce(bar, {"step": 2, "total": 3, "label": "写入内容"})
            self.assertFalse(bar._progress_mode)
            self.assertFalse(result)
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_barge_in_stops_announcement_and_enters_listening(self):
        bar = self._bar()
        detector = FakeBarge(fire=True)
        bar.barge_detector = detector
        try:
            bar._progress_mode = True
            bar._announce_audio_active = True
            bar._awaiting_wake_command = False
            old_turn = bar.turns.next()
            transcript = []
            bar.transcript_ready.connect(transcript.append)

            bar._process_frame(b"\x01" * 640)

            self.assertFalse(bar._progress_mode)
            self.assertFalse(bar._announce_audio_active)
            self.assertTrue(bar._awaiting_wake_command)
            self.assertFalse(bar.turns.is_current(old_turn))
            self.assertTrue(detector.frames)
            self.assertTrue(all(speaking for _, speaking in detector.frames))
            self.assertEqual(transcript, [])
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_no_barge_detection_when_not_announcing(self):
        bar = self._bar()
        detector = FakeBarge(fire=True)
        bar.barge_detector = detector
        try:
            bar._progress_mode = False
            bar._announce_audio_active = False
            bar._awaiting_wake_command = False
            bar._process_frame(b"\x01" * 640)
            self.assertEqual(detector.frames, [])
            self.assertFalse(bar._awaiting_wake_command)
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_stale_asr_result_is_discarded_after_interrupt(self):
        bar = self._bar()
        received = []
        bar.transcript_ready.connect(received.append)
        try:
            bar._asr_turn = bar.turns.next()
            bar.turns.invalidate()          # 模拟说话打断
            bar._on_recognized("停下")
            self.assertEqual(received, [])

            bar._asr_turn = bar.turns.next()  # 新的一轮才接收
            bar._on_recognized("打开文件")
            self.assertEqual(received, ["打开文件"])
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_stale_tts_audio_is_not_played(self):
        bar = self._bar()
        try:
            with patch.object(bar, "_on_tts_failed") as failed:
                self._announce(bar)
                turn = bar._speak_turn
                bar.turns.invalidate()
                bar._play_reply(b"fake-audio")
                self.assertFalse(bar._announce_audio_active)
                failed.assert_not_called()
                self.assertTrue(turn)
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_wake_word_stops_announcement(self):
        bar = self._bar()
        try:
            with patch.object(bar, "_on_tts_failed"):
                self._announce(bar)
            self.assertTrue(bar._progress_mode)
            bar._on_wake_detected()
            self.assertFalse(bar._progress_mode)
            self.assertTrue(bar._awaiting_wake_command)
        finally:
            bar.shutdown()
            bar.deleteLater()


class FullDuplexWiringTests(unittest.TestCase):
    def test_chat_progress_is_wired_to_voice_bar_in_main(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as fh:
            main_src = fh.read()
        self.assertIn("chat.progress_announce.connect(voice_bar.announce_progress)", main_src)

    def test_chat_panel_emits_progress_payload(self):
        with open(os.path.join(ROOT, "app", "chat_panel.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("progress_announce = Signal(dict)", src)
        self.assertIn("self.progress_announce.emit({", src)

    def test_config_has_progress_voice_toggle(self):
        with open(os.path.join(ROOT, "app", "config.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('"enable_progress_voice": True', src)

    def test_voice_bar_requires_announce_audio_before_barge_check(self):
        with open(os.path.join(ROOT, "app", "voice.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn(
            "if self._progress_mode and self._announce_audio_active:", src
        )


if __name__ == "__main__":
    unittest.main()
