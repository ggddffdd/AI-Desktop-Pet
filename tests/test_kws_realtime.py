"""Real-model guard for the wake-word inference path.

Regression: KwsWorker._detect used to call accept_waveform on the spotter
(sherpa-onnx 2.x exposes it on the stream instead), so every wake-word frame
raised AttributeError. Mock-only tests never caught it. These tests run the
actual sherpa-onnx model with real PCM frames so that mistake turns red.
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import voice

_app = QApplication.instance() or QApplication([])


@unittest.skipUnless(
    all(
        (
            voice.KWS_DIR / name
        ).is_file()
        for name in (
            "tokens.txt",
            "keywords.txt",
            "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
            "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
            "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
        )
    ),
    "KWS model files not present",
)
class TestKwsRealtimeInference(unittest.TestCase):
    def test_detect_accepts_waveform_without_error(self):
        """_detect must feed frames to the stream, not the spotter."""
        worker = voice.KwsWorker()
        try:
            # 走真实的 _load()：加载模型、建 spotter 和 stream
            worker._load()
            self.assertIsNotNone(worker._spotter, "spotter should load")
            self.assertIsNotNone(worker._stream, "stream should be created")
            # 喂 10 帧 100ms 静音，逐帧跑推理；旧代码会抛 AttributeError
            frame = b"\x00\x00" * 1600  # 1600 int16 samples = 100ms @16k
            for _ in range(10):
                result = worker._detect(frame)
                self.assertIsInstance(result, bool)
        finally:
            worker.stop()
            worker.wait(1000)

    def test_accept_waveform_lives_on_stream_not_spotter(self):
        """Pin the sherpa-onnx API surface so a version/API drift is visible."""
        worker = voice.KwsWorker()
        try:
            worker._load()
            self.assertFalse(
                hasattr(worker._spotter, "accept_waveform"),
                "KeywordSpotter should NOT own accept_waveform in sherpa-onnx 2.x",
            )
            self.assertTrue(
                hasattr(worker._stream, "accept_waveform"),
                "OnlineStream must own accept_waveform",
            )
        finally:
            worker.stop()
            worker.wait(1000)


if __name__ == "__main__":
    unittest.main()
