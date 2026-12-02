# -*- coding: utf-8 -*-
"""v0.15.0 阶段 3 全双工语音真链路冒烟。

真链路：ChatPanel._on_progress（真信号）→ VoiceBar.announce_progress（真内核/
真 VAD/真打断）→ 连续人声帧打断播报 → 真 VAD 收句 → ASR 转写 →
ChatPanel.submit_transcript（真插话路由）→ 取消当前任务。

只 mock 三个外部边界：TTS 合成（网络）、播放器出声（无声卡）、ASR 服务（网络）。
状态机、轮次失效、VAD、路由、取消全走生产代码。
"""
import os
import struct
import sys
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QApplication

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.chat_panel import ChatPanel  # noqa: E402
from app.voice import VoiceBar  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)
_app.setQuitOnLastWindowClosed(False)

CONFIG = {
    "ai": {"stream": False},
    "agent": {"max_steps": 4},
    "pet": {"always_on_top": False},
    "system": {
        "enable_voice_input": True,
        "enable_progress_voice": True,
        "voiceprint_enabled": False,
    },
}

LOUD = struct.pack("<h", 20000) * 320   # 640 bytes ≈ 20ms @16k mono
SILENCE = b"\x00" * 640


class FakeTtsWorker(QThread):
    """只替代外部 TTS 网络请求；真发 audio_ready 信号。"""

    audio_ready = Signal(bytes)
    failed = Signal(str)

    def run(self):
        self.audio_ready.emit(b"RIFFfake")


class FakeAsrWorker(QThread):
    """只替代外部 ASR 网络请求；真发 recognized 信号。"""

    recognized = Signal(str)
    failed = Signal(str)

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.text = text

    def run(self):
        self.recognized.emit(self.text)


class FullDuplexE2E(unittest.TestCase):
    def setUp(self):
        self.chat = ChatPanel(CONFIG)
        self.bar = VoiceBar(CONFIG)
        self.bar.listening_mode = True
        self.worker = MagicMock()
        self.worker.cancelled_flag = False
        self.worker.cancel.side_effect = lambda: setattr(self.worker, "cancelled_flag", True)
        self.chat.worker = self.worker
        self.chat._busy = True
        self.events = {"transcripts": [], "tts": []}

        self.chat.progress_announce.connect(self.bar.announce_progress)
        self.bar.transcript_ready.connect(self.events["transcripts"].append)
        self.bar.transcript_ready.connect(self.chat.submit_transcript)

        self.patches = [
            patch("app.voice.EdgeTtsWorker", side_effect=lambda *a, **kw: FakeTtsWorker()),
            patch("app.voice.AsrWorker", side_effect=lambda *a, **kw: FakeAsrWorker("停下")),
            patch.object(self.bar, "_play_reply", side_effect=self._on_audio),
            patch("app.voice.cfg.load", return_value=CONFIG),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(self._cleanup)

    def _on_audio(self, audio, turn=None):
        # `VoiceBar._play_reply` 后来多了 turn 参数（v0.15 的 turn_id 防串台），
        # 这里的替身必须跟着收，否则 TypeError 会被 TTS 线程吞掉，
        # 表现为「events["tts"] 永远是空」——看起来像产品没播报，其实是替身签名过时。
        self.events["tts"].append(audio)
        self.bar._announce_audio_active = True

    def _cleanup(self):
        for item in reversed(self.patches):
            item.stop()
        self.bar.shutdown()
        self.chat.shutdown()
        self.bar.deleteLater()
        self.chat.deleteLater()
        _app.processEvents()

    def _pump(self, frames, limit=2000):
        """直接喂帧并让 Qt 事件循环跑完 worker 的异步信号。"""
        for frame in frames:
            self.bar._process_frame(frame)
        for _ in range(limit):
            _app.processEvents()
            if self.events["transcripts"]:
                return
            if not any(
                getattr(getattr(self.bar, attr, None), "isRunning", lambda: False)()
                for attr in ("tts_worker", "asr_worker", "speaker_worker")
            ) and self.bar._audio_pending == bytearray():
                # 再跑几轮，等直接连接的 Signal 全部投递完
                for _ in range(5):
                    _app.processEvents()
                return

    def test_progress_barge_in_interrupt_full_chain(self):
        # 1. 真进度事件进播报 lane
        self.chat._on_progress({
            "step": 1, "total": 4, "label": "打开文件", "phase": "running",
        })
        self.assertTrue(self.bar._progress_mode)
        self.assertIn("第1步，共4步", self.bar._tts_fallback_text)
        for _ in range(20):
            _app.processEvents()
        self.assertEqual(len(self.events["tts"]), 1)
        self.assertTrue(self.bar._announce_audio_active)

        stale_turn = self.bar._speak_turn

        # 2. 连续三帧人声：真 BargeInDetector 触发打断
        for frame in (LOUD, LOUD, LOUD):
            self.bar._process_frame(frame)
        self.assertFalse(self.bar._progress_mode)
        self.assertFalse(self.bar._announce_audio_active)
        self.assertTrue(self.bar._awaiting_wake_command)
        self.assertFalse(self.bar.turns.is_current(stale_turn))

        # 3. 真 VAD 收句（5 帧起说 + 35 帧静音结束）
        self._pump([LOUD] * 6 + [SILENCE] * 40)

        # 4. 真 ASR 结果 → 真插话路由 → 取消当前任务
        self.assertEqual(self.events["transcripts"], ["停下"])
        self.assertTrue(self.worker.cancelled_flag)
        self.assertEqual(self.chat.voice_queue, [])

    def test_progress_without_barge_does_not_cancel_task(self):
        self.chat._on_progress({
            "step": 1, "total": 4, "label": "打开文件", "phase": "running",
        })
        for _ in range(40):
            self.bar._process_frame(SILENCE)
        _app.processEvents()
        self.assertFalse(self.worker.cancelled_flag)
        self.assertEqual(self.events["transcripts"], [])

    def test_progress_voice_disabled_keeps_microphone_untouched(self):
        self.bar.progress_voice_enabled = False
        self.chat._on_progress({
            "step": 2, "total": 4, "label": "写入内容", "phase": "running",
        })
        self.assertFalse(self.bar._progress_mode)
        self.assertEqual(self.events["tts"], [])
        self.assertFalse(self.worker.cancelled_flag)


if __name__ == "__main__":
    unittest.main(verbosity=2)
