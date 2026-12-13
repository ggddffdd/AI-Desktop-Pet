"""v1.0.27：边生成边说（实验开关 system.voice_stream_tts，默认关）。

模型流式吐字时，凑齐一句就先送去合成、先开口；同一轮里一旦出现工具调用，
立即停播，回到「最终回复整段朗读」的老路。判据：
1. 开关默认关；关着或不是语音轮时，一个句子都不发；
2. 打开后按句发出，半句不发；说够 MAX_SPOKEN_CHARS 就停，剩下的留给屏幕；
3. 工具调用（stream_break）会发停止信号，并把「已说过」状态清掉——
   最终回复照常整段朗读，不会因为说了一半就哑掉；
4. 全程说完时不再重复朗读最终回复；
5. 语音条能接收流式句子、按序播，并在结束时正常收尾。
"""
import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication

from app import config as cfg
from app import voice, voice_reply
from app.chat_panel import ChatPanel

EDGE = QMediaPlayer.MediaStatus.EndOfMedia
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeEdge(QObject):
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


class StreamConfigTests(unittest.TestCase):
    def test_default_is_off(self):
        self.assertIs(cfg.DEFAULTS["system"]["voice_stream_tts"], False)

    def test_example_config_ships_the_switch_off(self):
        import json

        with open(os.path.join(PROJECT_ROOT, "config.example.json"), encoding="utf-8") as handle:
            example = json.load(handle)
        self.assertIs(example["system"]["voice_stream_tts"], False)


class StreamFeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel({
            "ai": {},
            "agent": {"max_model_rounds": 2},
            # v1.0.32：这组测流式语音状态，关掉「打开应用」本地直通，
            # 否则 send() 不会进到 worker / 流式路径。
            "system": {"enable_env_awareness": False, "local_open_app": False},
        })
        self.sent = []
        self.done = []
        self.cancelled = []
        self.chat.stream_sentence.connect(self.sent.append)
        self.chat.stream_voice_done.connect(lambda: self.done.append(True))
        self.chat.stream_voice_cancel.connect(lambda: self.cancelled.append(True))
        self.replies = []
        self.chat.reply_received.connect(self.replies.append)

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _turn(self, enabled=True, voice=True):
        self.chat._stream_voice_turn = voice
        self.chat._stream_voice_enabled = enabled and voice
        self.chat._stream_voice_spoke = False
        self.chat._stream_voice_cancelled = False
        self.chat._stream_voice_feed_stopped = False
        self.chat._stream_voice_buffer = ""
        self.chat._stream_voice_chars = 0

    def test_switch_off_never_emits(self):
        self._turn(enabled=False)
        self.chat._on_stream_delta("已经打开了。")
        self.assertEqual(self.sent, [])

    def test_typed_turn_never_emits(self):
        self._turn(voice=False)
        self.chat._on_stream_delta("已经打开了。")
        self.assertEqual(self.sent, [])

    def test_complete_sentence_is_emitted_immediately(self):
        self._turn()
        self.chat._on_stream_delta("已经")
        self.assertEqual(self.sent, [], "半句不发")
        self.chat._on_stream_delta("打开了。")
        self.assertEqual(self.sent, ["已经打开了。"])

    def test_budget_stops_further_sentences(self):
        self._turn()
        long_sentence = "甲" * 60 + "。"   # 一句 61 字，两句还没到 160
        self.chat._on_stream_delta(long_sentence)
        self.chat._on_stream_delta(long_sentence)
        self.assertEqual(len(self.sent), 2)
        self.chat._on_stream_delta(long_sentence)   # 第三句会超过预算
        self.assertEqual(len(self.sent), 2, "说够预算就不再追加，剩下的留给屏幕")
        self.assertTrue(self.chat._stream_voice_feed_stopped)

    def test_tool_call_cancels_early_speech_and_restores_full_reply(self):
        self._turn()
        self.chat._stream_voice_spoke = True
        self.chat._on_stream_break()
        self.assertEqual(self.cancelled, [True])
        self.assertFalse(self.chat._stream_voice_spoke,
                         "工具调用后，最终回复要照常整段朗读")
        self.chat._on_stream_delta("这是工具调用后的新一段。")
        self.assertEqual(self.sent, [], "取消后不再边生成边说")

    def test_done_signal_after_streamed_reply(self):
        self._turn()
        self.chat._on_stream_delta("已经打开了。")
        self.chat._on_ok("已经打开了。")
        self.assertEqual(self.done, [True])
        self.assertEqual(self.replies, [], "已经说过的回复不再整段重复")

    def test_regular_reply_still_goes_through_reply_received(self):
        self._turn(enabled=False)
        self.chat._on_ok("已经打开了。")
        self.assertEqual(self.replies, [voice_reply.speakable_reply("已经打开了。")])
        self.assertEqual(self.done, [])

    def test_send_reads_the_switch_and_the_voice_turn(self):
        self.chat.config["system"]["voice_stream_tts"] = True
        with patch.object(self.chat, "_start_worker"), \
             patch.object(cfg, "load", return_value=self.chat.config):
            self.chat.submit_transcript("打开微信")
        self.assertTrue(self.chat._stream_voice_turn)
        self.assertTrue(self.chat._stream_voice_enabled)
        # 打字回合即使开关打开也不流式朗读。
        with patch.object(self.chat, "_start_worker"), \
             patch.object(cfg, "load", return_value=self.chat.config):
            self.chat.input.setText("打开微信")
            self.chat.send()
        self.assertFalse(self.chat._stream_voice_enabled)


class StreamPlaybackTests(unittest.TestCase):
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
        self.finished = []
        self.bar._speech_callback = lambda: self.finished.append(True)

    def tearDown(self):
        self.bar.shutdown()
        self.bar.deleteLater()
        self.app.processEvents()
        voice.EdgeTtsWorker = self._real_edge
        voice.TtsWorker = self._real_ds

    def _open_stream(self):
        with patch("app.voice.cfg.load", return_value={}):
            self.assertTrue(self.bar.speak_stream_sentence("第一句。"))

    def test_streaming_sentence_starts_reply_mode(self):
        self._open_stream()
        self.assertTrue(self.bar._reply_mode)
        self.assertEqual([w.text for w in self.created], ["第一句。"])
        self.assertTrue(self.bar._stream_speech_open)

    def test_streaming_waits_for_done_before_finishing(self):
        self._open_stream()
        # 流式开始会重置完成回调（main 不传回调，靠 speech_finished/连续聆听收尾）；
        # 这里挂回来，只为断言「什么时候真的收尾」。
        self.bar._speech_callback = lambda: self.finished.append(True)
        self.created[0].audio_ready.emit(b"a")
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.assertEqual(self.finished, [], "流还没结束，不能收尾")
        self.assertTrue(self.bar._reply_mode)
        # 第二句在流结束前到达，继续排、继续播。
        self.assertTrue(self.bar.speak_stream_sentence("第二句。"))
        self.created[1].audio_ready.emit(b"b")
        self.bar._playing_turn = self.bar._speak_turn
        self.bar._on_media_status(EDGE)
        self.assertEqual(self.finished, [])
        self.bar.finish_stream_reply()
        self.assertEqual(self.finished, [True])
        self.assertFalse(self.bar._reply_mode)

    def test_cancel_stream_stops_playback(self):
        self._open_stream()
        self.bar.cancel_stream_reply()
        self.assertFalse(self.bar._reply_mode)
        self.assertIsNone(self.bar._speech_queue)

    def test_stream_ignored_when_voice_session_off(self):
        self.bar.listening_mode = False
        with patch("app.voice.cfg.load", return_value={}):
            self.assertFalse(self.bar.speak_stream_sentence("第一句。"))
        self.assertEqual(self.created, [])


if __name__ == "__main__":
    unittest.main()
