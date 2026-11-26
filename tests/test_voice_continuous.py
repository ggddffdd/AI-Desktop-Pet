"""v0.32.0 连续语音会话：回复后听 15 秒、播报中插话先停再辨。"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtMultimedia import QAudioFormat, QMediaPlayer
from PySide6.QtWidgets import QApplication

from app.voice import TtsWorker, VoiceBar


class FakeBarge:
    def __init__(self, fire=False):
        self.fire = fire
        self.frames = []
        self.resets = 0

    def feed(self, rms, speaking):
        self.frames.append((rms, speaking))
        return self.fire

    def reset(self):
        self.resets += 1


class ContinuousVoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _bar(self, **system):
        values = {
            "enable_voice_input": True,
            "enable_continuous_voice": True,
            "continuous_listen_seconds": 15,
            "enable_progress_voice": True,
        }
        values.update(system)
        bar = VoiceBar({"pet": {"always_on_top": False}, "system": values})
        bar.listening_mode = True
        bar._wake_command_timer.stop()
        return bar

    def _close(self, bar):
        bar.shutdown()
        bar.deleteLater()
        self.app.processEvents()

    def test_reply_end_starts_exactly_fifteen_second_followup_window(self):
        bar = self._bar()
        try:
            bar._reply_mode = True
            bar._reply_audio_active = True
            with patch.object(bar, "_start_capture") as capture:
                bar._finish_reply_playback()
            self.assertFalse(bar._reply_mode)
            self.assertTrue(bar._continuous_active)
            self.assertEqual(bar._continuous_timer.interval(), 15000)
            self.assertTrue(bar._continuous_timer.isActive())
            self.assertFalse(bar._awaiting_wake_command)
            capture.assert_called_once()
            self.assertIn("15 秒", bar.note.text())
        finally:
            self._close(bar)

    def test_end_of_media_enters_followup_for_normal_reply(self):
        bar = self._bar()
        try:
            bar._reply_mode = True
            bar._reply_audio_active = True
            bar._speak_turn = bar.turns.next()
            bar._playing_turn = bar._speak_turn
            bar._on_media_status(QMediaPlayer.MediaStatus.EndOfMedia)
            self.assertFalse(bar._reply_mode)
            self.assertFalse(bar._reply_audio_active)
            self.assertTrue(bar._continuous_active)
            self.assertTrue(bar._continuous_timer.isActive())
        finally:
            self._close(bar)

    def test_speech_during_tts_synthesis_cancels_late_reply(self):
        bar = self._bar()
        try:
            bar._continuous_active = True
            bar._reply_mode = True
            bar._reply_audio_active = False
            with patch.object(bar, "_stop_capture"), \
                 patch.object(bar, "_start_capture"), \
                 patch.object(bar, "_send_to_asr") as send:
                for _ in range(5):
                    bar._process_frame(b"\xe8\x03" * 320)
            self.assertFalse(bar._reply_mode)
            self.assertTrue(bar._continuous_active)
            send.assert_not_called()
        finally:
            self._close(bar)

    def test_active_followup_countdown_is_not_restarted_by_playback_events(self):
        bar = self._bar()
        try:
            bar._begin_continuous_listening()
            with patch.object(bar._continuous_timer, "start") as restart:
                bar._finish_announcement()
                bar._begin_continuous_listening()
            restart.assert_not_called()
            self.assertTrue(bar._continuous_timer.isActive())
        finally:
            self._close(bar)

    def test_valid_continuous_transcript_hands_off_and_closes_countdown(self):
        bar = self._bar()
        received = []
        bar.transcript_ready.connect(received.append)
        try:
            bar._asr_turn = bar.turns.next()
            bar._continuous_active = True
            bar._continuous_timer.start(15000)
            bar._on_recognized("帮我看一下这段代码")
            self.assertEqual(received, ["帮我看一下这段代码"])
            self.assertFalse(bar._continuous_active)
            self.assertFalse(bar._continuous_timer.isActive())
        finally:
            self._close(bar)

    def test_stale_end_of_media_does_not_finish_new_reply(self):
        bar = self._bar()
        try:
            old_turn = bar.turns.next()
            bar._speak_turn = bar.turns.next()
            bar._playing_turn = old_turn
            bar._reply_mode = True
            bar._reply_audio_active = True
            with patch.object(bar, "_finish_reply_playback") as finish:
                bar._on_media_status(QMediaPlayer.MediaStatus.EndOfMedia)
            finish.assert_not_called()
            self.assertTrue(bar._reply_mode)
            self.assertTrue(bar._reply_audio_active)
        finally:
            self._close(bar)

    def test_stale_media_error_does_not_finish_new_reply(self):
        bar = self._bar()
        try:
            old_turn = bar.turns.next()
            bar._speak_turn = bar.turns.next()
            bar._playing_turn = old_turn
            bar._reply_mode = True
            with patch.object(bar, "_on_tts_failed") as failed:
                bar._on_media_error(type("Error", (), {"name": "FormatError"})(), "old audio")
            failed.assert_not_called()
            self.assertTrue(bar._reply_mode)
        finally:
            self._close(bar)

    def test_current_media_error_routes_with_playing_turn(self):
        bar = self._bar()
        try:
            playing_turn = bar.turns.next()
            bar._speak_turn = playing_turn
            bar._playing_turn = playing_turn
            bar._reply_mode = True
            with patch.object(bar, "_on_tts_failed") as failed:
                bar._on_media_error(type("Error", (), {"name": "FormatError"})(), "bad audio")
            failed.assert_called_once_with("bad audio", playing_turn, playback=True)
        finally:
            self._close(bar)

    def test_followup_timeout_returns_to_wake_word_idle(self):
        bar = self._bar()
        try:
            bar._begin_continuous_listening()
            self.assertTrue(bar._continuous_active)
            bar._expire_continuous_listening()
            self.assertFalse(bar._continuous_active)
            self.assertFalse(bar._continuous_timer.isActive())
            self.assertIn("小伴小伴", bar.note.text())
        finally:
            self._close(bar)

    def test_followup_speech_stops_countdown_but_keeps_session(self):
        bar = self._bar()
        try:
            bar._begin_continuous_listening()
            self.assertTrue(bar._continuous_timer.isActive())
            for _ in range(5):
                bar._process_frame(b"\xe8\x03" * 320)
            self.assertFalse(bar._continuous_timer.isActive())
            self.assertTrue(bar._speech_started)
            self.assertTrue(bar._continuous_active)
        finally:
            self._close(bar)

    def test_normal_reply_keeps_microphone_open_for_barge_in(self):
        bar = self._bar()
        try:
            bar.recording = False
            with patch.object(bar, "_stop_capture") as stop, \
                 patch.object(bar, "_start_capture") as capture, \
                 patch.object(bar, "_try_edge_tts"):
                bar.speak_reply("我听到了")
            stop.assert_not_called()
            capture.assert_called_once()
            self.assertTrue(bar._reply_mode)
            self.assertFalse(bar._progress_mode)
        finally:
            self._close(bar)

    def test_reply_barge_in_stops_audio_then_enters_followup_listening(self):
        bar = self._bar()
        detector = FakeBarge(fire=True)
        bar.barge_detector = detector
        received = []
        bar.transcript_ready.connect(received.append)
        try:
            bar._reply_mode = True
            bar._reply_audio_active = True
            bar._continuous_active = True
            with patch.object(bar, "_start_capture") as capture:
                bar._process_frame(b"\x01\x00" * 320)
            self.assertFalse(bar._reply_mode)
            self.assertFalse(bar._reply_audio_active)
            self.assertTrue(bar._continuous_active)
            self.assertTrue(bar._continuous_timer.isActive())
            self.assertEqual(received, [])
            self.assertTrue(detector.frames)
            capture.assert_called_once()
        finally:
            self._close(bar)

    def test_stale_tts_failure_cannot_start_fallback_after_interrupt(self):
        bar = self._bar()
        try:
            turn = bar.turns.next()
            bar.turns.invalidate()
            with patch.object(bar, "_try_ds_tts") as fallback:
                bar._on_edge_tts_failed("late failure", turn)
            fallback.assert_not_called()
        finally:
            self._close(bar)

    def test_explicit_session_end_is_local_and_not_sent_to_model(self):
        bar = self._bar()
        received = []
        bar.transcript_ready.connect(received.append)
        try:
            bar._asr_turn = bar.turns.next()
            bar._continuous_active = True
            bar._on_recognized("小伴小伴，结束连续对话")
            self.assertEqual(received, [])
            self.assertFalse(bar._continuous_active)
            self.assertIn("小伴小伴", bar.note.text())
        finally:
            self._close(bar)

    def test_short_utterance_restarts_followup_instead_of_dead_mic(self):
        bar = self._bar()
        try:
            fmt = QAudioFormat()
            fmt.setSampleRate(16000)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            bar.audio_format = fmt
            bar._continuous_active = True
            bar._speech_frames = bytearray(b"\x00\x00" * 100)
            with patch.object(bar, "_send_to_asr") as send, \
                 patch.object(bar, "_start_capture") as capture:
                bar._finish_utterance()
            send.assert_not_called()
            capture.assert_called_once()
            self.assertTrue(bar._continuous_timer.isActive())
        finally:
            self._close(bar)

    def test_cancelled_tts_worker_emits_no_late_failure(self):
        worker = TtsWorker("你好", "test-key", {})
        failures = []
        worker.failed.connect(failures.append)
        worker.stop()
        with patch("app.voice.net.urlopen", side_effect=OSError("late failure")):
            worker.run()
        self.assertEqual(failures, [])

    def test_continuous_voice_can_be_disabled(self):
        bar = self._bar(enable_continuous_voice=False)
        try:
            bar._reply_mode = True
            with patch.object(bar, "_start_capture") as capture:
                bar._finish_reply_playback()
            self.assertFalse(bar._continuous_active)
            capture.assert_called_once()
        finally:
            self._close(bar)


if __name__ == "__main__":
    unittest.main()
