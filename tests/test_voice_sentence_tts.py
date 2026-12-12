"""v1.0.27：语音回复按句朗读——第一句合成完就播，播放期间预合成下一句。

以前整段回复合成完才出声。这一组判据守住：
1. 多句回复只先合成第一句，起播后才预合成第二句（同时最多预合成一句）；
2. 音频按句序播，早到的下一句存着、不插队；最后一句播完才算这一轮结束；
3. 打断/关闭会话/合成失败时队列清空，迟到的音频不会再出声；
4. 单句回复仍走旧路径（一个合成线程、一次播放），行为不变；
5. 进度播报与按句队列互不干扰。
"""
import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication

from app import voice

EDGE = QMediaPlayer.MediaStatus.EndOfMedia


class FakeEdge(QObject):
    """不联网的 edge-tts 替身：记录文字，测试手动发音频/失败信号。"""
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

    def wait(self, _ms=0):
        return True

    def deleteLater(self):
        pass


class SentenceTtsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self._real_edge = voice.EdgeTtsWorker
        self._real_ds = voice.TtsWorker
        self.created = []

        def edge(text, config=None, parent=None):
            worker = FakeEdge(text, config, parent)
            self.created.append(worker)
            return worker

        def ds(text, key, config=None, parent=None):
            worker = FakeEdge(text, config, parent)
            self.created.append(worker)
            return worker

        voice.EdgeTtsWorker = edge
        voice.TtsWorker = ds
        self.bar = voice.VoiceBar({"pet": {"always_on_top": False},
                                   "system": {"enable_voice_input": True}})
        self.bar.listening_mode = True
        self.bar.player = MagicMock()
        self.bar._wake_command_timer.stop()
        self.finished = []
        self.bar._speech_callback = None

    def tearDown(self):
        self.bar.shutdown()
        self.bar.deleteLater()
        self.app.processEvents()
        voice.EdgeTtsWorker = self._real_edge
        voice.TtsWorker = self._real_ds

    def _speak(self, text):
        with patch("app.voice.cfg.load", return_value={}):
            self.bar.speak_reply(text, on_finished=lambda: self.finished.append(True))

    def test_multi_sentence_starts_with_the_first_sentence_only(self):
        self._speak("第一句说完了。第二句接着说。")
        self.assertEqual([w.text for w in self.created], ["第一句说完了。"],
                         "起播前不预合成，避免合成请求堆在 edge-tts 上")
        self.assertIsNotNone(self.bar._speech_queue)
        self.assertEqual(self.bar._speech_queue.started, 1)

    def test_first_audio_plays_and_prefetches_the_next_sentence(self):
        self._speak("第一句说完了。第二句接着说。")
        self.created[0].audio_ready.emit(b"audio-1")
        self.bar.player.play.assert_called()
        self.assertTrue(self.bar._reply_audio_active)
        self.assertEqual([w.text for w in self.created],
                         ["第一句说完了。", "第二句接着说。"])

    def test_playback_end_advances_to_the_prefetched_sentence(self):
        self._speak("第一句说完了。第二句接着说。")
        self.created[0].audio_ready.emit(b"audio-1")
        self.created[1].audio_ready.emit(b"audio-2")   # 下一句先合成好了，等着
        self.assertEqual(self.finished, [])
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.assertEqual(self.finished, [], "第二句还没播完，不能收尾")
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.assertEqual(self.finished, [True], "最后一句播完才回调")
        self.assertFalse(self.bar._reply_mode)
        self.assertIsNone(self.bar._speech_queue)

    def test_playback_waits_when_the_next_audio_is_not_ready(self):
        self._speak("第一句说完了。第二句接着说。")
        self.created[0].audio_ready.emit(b"audio-1")
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.assertEqual(self.finished, [], "第二句音频没到，先等着")
        self.assertIsNotNone(self.bar._speech_queue)
        self.created[1].audio_ready.emit(b"audio-2")
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.assertEqual(self.finished, [True])

    def test_three_sentences_play_in_order(self):
        self._speak("第一句说完了。第二句接着说。第三句收尾。")
        self.assertEqual([w.text for w in self.created], ["第一句说完了。"])
        self.created[0].audio_ready.emit(b"a")
        self.created[1].audio_ready.emit(b"b")
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)   # 「第一句」播完
        # 「第二句」起播后才预合成「第三句」（「第二句」的音频早到了，所以立即播）
        self.assertIn("第三句收尾。", [w.text for w in self.created])
        self.created[2].audio_ready.emit(b"c")
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.assertEqual(self.finished, [True])

    def test_single_sentence_keeps_the_old_path(self):
        self._speak("只有这一句。")
        self.assertIsNone(self.bar._speech_queue, "单句不必排队，行为与改前一致")
        self.assertEqual(self.bar._tts_fallback_text, "只有这一句。")
        self.created[0].audio_ready.emit(b"audio")
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.assertEqual(self.finished, [True])

    def test_interrupt_clears_the_queue_and_drops_late_audio(self):
        self._speak("第一句说完了。第二句接着说。")
        self.bar._stop_reply()
        self.assertIsNone(self.bar._speech_queue)
        self.created[0].audio_ready.emit(b"late-audio")
        self.bar.player.play.assert_not_called()
        self.assertEqual(self.finished, [])

    def test_new_turn_discards_the_previous_queue(self):
        self._speak("第一句说完了。第二句接着说。")
        self._speak("新的一句。")
        self.assertIsNone(self.bar._speech_queue)
        self.assertEqual(self.bar._tts_fallback_text, "新的一句。")

    def test_edge_failure_falls_back_to_deepseek_for_the_same_sentence(self):
        with patch("app.voice.cfg.load", return_value={}):
            self.bar.speak_reply("第一句说完了。第二句接着说。")
        self.bar.api_key = "sk-test"
        self.created[0].failed.emit("403")
        self.assertEqual([w.text for w in self.created],
                         ["第一句说完了。", "第一句说完了。"],
                         "回退朗读的是同一句，不是整段")
        self.created[1].audio_ready.emit(b"audio-1")
        self.bar.player.play.assert_called()

    def test_progress_announcement_does_not_use_the_queue(self):
        with patch("app.voice.cfg.load", return_value={}):
            self.assertTrue(self.bar.announce_progress(
                {"step": 1, "total": 2, "label": "打开文件"}))
        self.assertIsNone(self.bar._speech_queue)
        self.assertTrue(self.bar._progress_mode)

    def test_barge_in_stops_everything(self):
        self._speak("第一句说完了。第二句接着说。")
        self.bar._reply_audio_active = True
        self.bar.barge_detector = voice.full_duplex.BargeInDetector()
        self.bar._on_barge_in()
        self.assertIsNone(self.bar._speech_queue)
        self.assertFalse(self.bar._reply_mode)


class CleanupStaleTtsFilesTests(unittest.TestCase):
    def test_removes_old_tts_cache_but_keeps_the_probe_file(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            names = ["pet_tts_123_456.mp3", "pet_tts_probe.mp3", "memory.db", "pet_tts_x.wav"]
            for name in names:
                with open(os.path.join(folder, name), "wb") as handle:
                    handle.write(b"x")
            with patch.object(voice.cfg, "APP_DATA_DIR", folder):
                removed = voice.cleanup_stale_tts_files()
            left = sorted(os.listdir(folder))
        self.assertEqual(removed, 1)
        self.assertEqual(left, sorted(["pet_tts_probe.mp3", "memory.db", "pet_tts_x.wav"]),
                         "只清 edge-tts 的 mp3 缓存，探针文件和别的数据不碰")

    def test_missing_folder_is_not_an_error(self):
        with patch.object(voice.cfg, "APP_DATA_DIR", "Z:\\definitely\\missing"):
            self.assertEqual(voice.cleanup_stale_tts_files(), 0)


class MainWiringTests(unittest.TestCase):
    """接线判据：主程序真的把流式信号接上、启动时真的清理临时文件。"""

    def test_main_wires_the_streaming_signals(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "main.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("chat.stream_sentence.connect(voice_bar.speak_stream_sentence)", source)
        self.assertIn("chat.stream_voice_done.connect(voice_bar.finish_stream_reply)", source)
        self.assertIn("chat.stream_voice_cancel.connect(voice_bar.cancel_stream_reply)", source)
        self.assertIn("cleanup_stale_tts_files()", source)


if __name__ == "__main__":
    unittest.main()
