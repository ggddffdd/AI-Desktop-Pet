"""本地离线 ASR（SenseVoice）测试：纯逻辑判据 + 真模型集成。

纯逻辑部分不加载模型，验证 WAV 解码/重采样、标记清洗、服务线程契约；
真模型集成验证模型能加载并完成一次识别（只验证管线可用，不验证语义准确率）。
"""
import io
import os
import tempfile
import unittest
import wave

import numpy as np

from app import local_asr


def _make_wav(samples, rate=16000, channels=1, width=2):
    """把 float32 样本写成 int16 WAV bytes。"""
    buf = io.BytesIO()
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class LocalAsrLogicTests(unittest.TestCase):
    def test_model_ready_uses_config_resource(self):
        # 只验证能解析到目录且不抛异常；模型是否存在由集成测试覆盖。
        d = local_asr.model_dir()
        self.assertTrue(str(d).endswith(local_asr.MODEL_DIR_NAME))

    def test_clean_text_removes_sensevoice_tags(self):
        raw = "<|ZH|>打开记事本<|NEUTRAL|>"
        self.assertEqual(local_asr.clean_text(raw), "打开记事本")

    def test_clean_text_handles_empty(self):
        self.assertEqual(local_asr.clean_text(None), "")
        self.assertEqual(local_asr.clean_text("  <|ZH|>  "), "")

    def test_wav_to_float16k_mono(self):
        src = np.sin(np.linspace(0, 20, 16000)).astype(np.float32) * 0.5
        wav = _make_wav(src)
        out = local_asr.wav_to_float16k(wav)
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 16000)
        self.assertAlmostEqual(float(out[0]), float(src[0]), places=3)

    def test_wav_to_float16k_resamples_to_16k(self):
        # 8k 输入 8000 样本 -> 16k 输出 16000 样本（线性插值）
        src = np.zeros(8000, dtype=np.float32)
        wav = _make_wav(src, rate=8000)
        out = local_asr.wav_to_float16k(wav)
        self.assertEqual(len(out), 16000)

    def test_wav_to_float16k_downmixes_channels(self):
        src = np.full(16000 * 2, 0.5, dtype=np.float32)
        wav = _make_wav(src, channels=2)
        out = local_asr.wav_to_float16k(wav)
        self.assertEqual(len(out), 16000)
        self.assertAlmostEqual(float(out.mean()), 0.5, places=2)

    def test_wav_rejects_non_16bit(self):
        wav = _make_wav(np.zeros(100, dtype=np.float32), width=4)
        with self.assertRaises(ValueError):
            local_asr.wav_to_float16k(wav)

    def test_recognize_empty_samples_returns_empty_without_load(self):
        asr = local_asr.SenseVoiceAsr()
        self.assertEqual(asr.recognize_samples(np.array([], dtype=np.float32)), "")

    def test_service_submit_returns_text(self):
        svc = local_asr.LocalAsrService()
        wav = _make_wav(np.zeros(1600, dtype=np.float32))
        # 不依赖真模型：临时替换服务线程里的识别器为假对象，只验证队列/Future 契约
        class _FakeAsr:
            def recognize_wav(self, data):
                return "假识别"

        svc._asr = _FakeAsr()
        svc._ensure_started()
        self.assertEqual(svc.submit(wav, timeout=5), "假识别")


class LocalAsrModelIntegrationTests(unittest.TestCase):
    """真模型：加载 + 一次识别，验证打包模型与 sherpa-onnx 管线可用。"""

    def setUp(self):
        if not local_asr.model_ready():
            self.skipTest("SenseVoice 本地模型未安装")

    def test_model_loads_and_recognizes(self):
        # 合成 2 秒 440Hz 纯音：不验证识别出什么，只验证管线不抛异常且返回字符串。
        rate = 16000
        t = np.arange(rate * 2) / rate
        tone = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        wav = _make_wav(tone)
        asr = local_asr.SenseVoiceAsr()
        asr.load()
        text = asr.recognize_wav(wav)
        self.assertIsInstance(text, str)
        self.assertNotIn("<|", text)


if __name__ == "__main__":
    unittest.main()
