"""v1.0.26：带抗混叠低通的重采样（app.resample）与转写线程数。

判据重点：输出点数口径和旧的线性插值逐一致（兼容现有调用方）；目标奈奎斯特
以上的成分必须被压掉（线性插值会把它们原样折叠进语音频带）；通带内的单音
幅度不变、直流增益为 1；逐点算权重的慢路径和快路径结果一致；转写线程数默认 4
并可由配置改。全部用合成波形，不加载模型、不碰麦克风。
"""
import io
import json
import os
import unittest
import wave
from unittest.mock import patch

import numpy as np

from app import config as cfg, local_asr, resample

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RATES = (8000, 16000, 22050, 24000, 32000, 44100, 48000)


def _linear(samples, rate):
    """旧实现的线性插值，用来对照「到底改了什么」。"""
    count = max(1, round(len(samples) * 16000 / rate))
    src = np.arange(len(samples), dtype=np.float32)
    dst = np.arange(count, dtype=np.float32) * rate / 16000
    return np.interp(dst, src, samples).astype(np.float32)


def _tone(rate, seconds, *frequencies, amplitude=0.3):
    t = np.arange(int(rate * seconds)) / rate
    wave_ = np.zeros_like(t)
    for frequency in frequencies:
        wave_ = wave_ + np.sin(2 * np.pi * frequency * t)
    return (amplitude * wave_).astype(np.float32)


def _amplitude(samples, frequency, rate=16000):
    """某频率分量的幅度（取中段，避开首尾的淡入淡出）。"""
    middle = samples[len(samples) // 4: 3 * len(samples) // 4]
    t = np.arange(len(middle)) / rate
    return float(abs(np.mean(middle * np.exp(-2j * np.pi * frequency * t))) * 2)


def _make_wav(samples, rate=16000, channels=1):
    buf = io.BytesIO()
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buf.getvalue()


class OutputContractTests(unittest.TestCase):
    def test_output_length_matches_old_formula(self):
        for rate in RATES:
            for count in (1, 7, 999, 16000, 44100):
                with self.subTest(rate=rate, count=count):
                    self.assertEqual(len(resample.resample(np.zeros(count, dtype=np.float32), rate)),
                                     max(1, round(count * 16000 / rate)))

    def test_same_rate_returns_float32_copy(self):
        source = np.linspace(-1, 1, 100, dtype=np.float64)
        out = resample.resample(source, 16000, 16000)
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 100)
        out[0] = 9.0
        self.assertNotEqual(source[0], 9.0)

    def test_empty_input_returns_single_zero(self):
        for rate in (48000, 8000):
            out = resample.resample(np.zeros(0, dtype=np.float32), rate)
            self.assertEqual(out.tolist(), [0.0])
            self.assertEqual(out.dtype, np.float32)

    def test_rejects_invalid_rates(self):
        for rate in (0, -16000):
            with self.subTest(rate=rate):
                with self.assertRaises(ValueError):
                    resample.resample(np.zeros(100, dtype=np.float32), rate)
                with self.assertRaises(ValueError):
                    resample.resample(np.zeros(100, dtype=np.float32), 48000, rate)

    def test_accepts_lists_and_float64_without_mutating_input(self):
        source = [0.0, 0.5, 1.0, 0.5, 0.0] * 200
        out = resample.resample(source, 32000)
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(source[:5], [0.0, 0.5, 1.0, 0.5, 0.0])
        big = _tone(48000, 0.5, 1000, amplitude=0.2).astype(np.float64)
        snapshot = big.copy()
        resample.resample(big, 48000)
        np.testing.assert_array_equal(big, snapshot)

    def test_other_target_rates(self):
        out = resample.resample(_tone(48000, 0.5, 1000), 48000, 8000)
        self.assertEqual(len(out), 4000)
        self.assertAlmostEqual(_amplitude(out, 1000, 8000), 0.3, delta=0.01)


class AntiAliasingTests(unittest.TestCase):
    def test_48k_tone_above_target_nyquist_is_removed(self):
        # 12 kHz 在 16k 采样率下会折叠成 4 kHz：线性插值保留约 0.24，新实现必须压掉。
        source = _tone(48000, 1.0, 1000, 12000)
        out = resample.resample(source, 48000)
        self.assertAlmostEqual(_amplitude(out, 1000), 0.3, delta=0.01)
        self.assertLess(_amplitude(out, 4000), 0.003)
        self.assertGreater(_amplitude(_linear(source, 48000), 4000), 0.2)

    def test_44_1k_and_22_05k_tones_above_target_nyquist_are_removed(self):
        # 这两个采样率的小数相位分别有 160 / 320 种，覆盖按相位分组的权重表。
        for rate in (44100, 22050):
            with self.subTest(rate=rate):
                source = _tone(rate, 1.0, 1000, 10000)
                out = resample.resample(source, rate)
                self.assertAlmostEqual(_amplitude(out, 1000), 0.3, delta=0.01)
                self.assertLess(_amplitude(out, 6000), 0.003)
                self.assertGreater(_amplitude(_linear(source, rate), 6000), 0.1)

    def test_integer_ratio_rates_remove_aliased_tone(self):
        # 32k 和 24k 的相位数是 1 和 2，走的是「每隔 step 行取一行」的同一条路。
        for rate, alias in ((32000, 4000), (24000, 6000)):
            with self.subTest(rate=rate):
                out = resample.resample(_tone(rate, 1.0, 1000, 10000), rate)
                self.assertAlmostEqual(_amplitude(out, 1000), 0.3, delta=0.01)
                self.assertLess(_amplitude(out, alias), 0.003)

    def test_passband_tones_keep_their_amplitude(self):
        for rate in (48000, 44100, 22050):
            with self.subTest(rate=rate):
                for frequency in (300, 3000, 6000, 7000):
                    out = resample.resample(_tone(rate, 1.0, frequency), rate)
                    self.assertAlmostEqual(_amplitude(out, frequency), 0.3, delta=0.015)

    def test_dc_gain_is_one(self):
        out = resample.resample(np.full(4800, 0.5, dtype=np.float32), 48000)
        # 首尾各有约 21 个输出点的淡入淡出，只看中段。
        np.testing.assert_allclose(out[40:-40], 0.5, atol=1e-4)

    def test_edges_settle_within_about_a_millisecond_and_a_half(self):
        # 开头补了零，等效于信号从 0 跳到 0.5：第一个输出点落在阶跃响应起步处
        # （约 0.33），有过冲和振铃，但 64 个输入采样点（48k 下约 21 个输出点）
        # 之内收敛到 0.5。一句话开头是静音或弱音，这一毫秒出头听不出来。
        out = resample.resample(np.full(4800, 0.5, dtype=np.float32), 48000)
        self.assertGreater(float(out[0]), 0.25)
        self.assertLess(float(out[0]), 0.4)
        np.testing.assert_allclose(out[24:-24], 0.5, atol=1e-3)

    def test_dc_gain_is_one(self):
        out = resample.resample(np.full(4800, 0.5, dtype=np.float32), 48000)
        # 首尾各有一毫秒出头的振铃，只看中段。
        np.testing.assert_allclose(out[40:-40], 0.5, atol=1e-4)

    def test_band_limited_sine_is_reconstructed_faithfully(self):
        # 3 kHz 单音在 16k 下仍可无失真表示：输出应当就是理想采样，不是折线。
        # 用 44.1k：整数倍（如 48k→16k）时线性插值恰好落在原采样点上，看不出折线误差。
        rate, frequency, amplitude = 44100, 3000, 0.5
        out = resample.resample(_tone(rate, 1.0, frequency, amplitude=amplitude), rate)
        ideal = amplitude * np.sin(2 * np.pi * frequency * np.arange(len(out)) / 16000)
        self.assertLess(float(np.max(np.abs(out[200:-200] - ideal[200:-200]))), 0.004)
        linear = _linear(_tone(rate, 1.0, frequency, amplitude=amplitude), rate)
        self.assertGreater(float(np.max(np.abs(linear[200:-200] - ideal[200:-200]))), 0.006)

    def test_upsampling_uses_sinc_not_linear_interpolation(self):
        rate, frequency, amplitude = 8000, 1000, 0.5
        out = resample.resample(_tone(rate, 1.0, frequency, amplitude=amplitude), rate)
        self.assertEqual(len(out), 16000)
        ideal = amplitude * np.sin(2 * np.pi * frequency * np.arange(len(out)) / 16000)
        self.assertLess(float(np.max(np.abs(out[200:-200] - ideal[200:-200]))), 0.01)
        linear = _linear(_tone(rate, 1.0, frequency, amplitude=amplitude), rate)
        self.assertGreater(float(np.max(np.abs(linear[200:-200] - ideal[200:-200]))), 0.03)

    def test_short_input_does_not_go_out_of_bounds(self):
        for count in (1, 2, 63, 64, 65, 200):
            with self.subTest(count=count):
                out = resample.resample(np.ones(count, dtype=np.float32), 48000)
                self.assertEqual(len(out), max(1, round(count / 3)))
                self.assertTrue(np.all(np.isfinite(out)))

    def test_slow_path_matches_fast_path(self):
        for rate in (48000, 44100, 8000):
            with self.subTest(rate=rate):
                source = _tone(rate, 0.3, 1000, 5000)
                fast = resample.resample(source, rate)
                with patch.object(resample, "MAX_PHASES", 0):
                    slow = resample.resample(source, rate)
                np.testing.assert_allclose(slow, fast, atol=2e-5)

    def test_weights_sum_to_one_for_every_phase(self):
        for cutoff in (1 / 3, 160 / 441, 1.0):
            with self.subTest(cutoff=cutoff):
                weights = resample._weights(np.linspace(0, 1, 50, endpoint=False), cutoff)
                np.testing.assert_allclose(weights.sum(axis=1), 1.0, atol=1e-9)

    def test_long_input_is_full_length_and_smooth(self):
        source = (np.random.default_rng(1).standard_normal(48000 * 15) * 0.05).astype(np.float32)
        out = resample.resample(source, 48000)
        self.assertEqual(len(out), 240000)
        # 8 kHz 以上的成分被压掉后，相邻采样点的跳变必然比原信号小得多。
        self.assertLess(float(np.abs(np.diff(out)).max()),
                        float(np.abs(np.diff(source)).max()) * 0.5)


class WavToFloat16kTests(unittest.TestCase):
    def test_goes_through_the_new_resampler_only_when_needed(self):
        with patch.object(resample, "resample", wraps=resample.resample) as spy:
            local_asr.wav_to_float16k(_make_wav(np.zeros(160, dtype=np.float32), 16000))
            spy.assert_not_called()
            local_asr.wav_to_float16k(_make_wav(np.zeros(160, dtype=np.float32), 48000))
            spy.assert_called_once()
            args = spy.call_args.args
            self.assertEqual((args[1], args[2]), (48000, 16000))

    def test_removes_aliased_tone_end_to_end(self):
        source = _tone(48000, 1.0, 1000, 12000)
        out = local_asr.wav_to_float16k(_make_wav(source, 48000))
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 16000)
        self.assertAlmostEqual(_amplitude(out, 1000), 0.3, delta=0.01)
        self.assertLess(_amplitude(out, 4000), 0.003)


class AsrThreadsTests(unittest.TestCase):
    def test_default_is_four_everywhere(self):
        self.assertEqual(local_asr.DEFAULT_THREADS, 4)
        self.assertEqual(cfg.DEFAULTS["system"]["asr_threads"], 4)
        with open(os.path.join(PROJECT_ROOT, "config.example.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["system"]["asr_threads"], 4)

    def test_reads_config_and_clamps(self):
        for value, expected in ((None, 4), (2, 2), ("3", 3), (0, 1), (-5, 1), (99, 16), (32, 16)):
            with self.subTest(value=value):
                with patch.object(cfg, "load", return_value={"system": {"asr_threads": value}}):
                    self.assertEqual(local_asr.asr_threads(), expected)

    def test_falls_back_to_default_on_bad_config(self):
        with patch.object(cfg, "load", return_value={"system": {"asr_threads": "abc"}}):
            self.assertEqual(local_asr.asr_threads(), 4)
        with patch.object(cfg, "load", return_value={"system": None}):
            self.assertEqual(local_asr.asr_threads(), 4)
        with patch.object(cfg, "load", return_value="not-a-dict"):
            self.assertEqual(local_asr.asr_threads(), 4)
        with patch.object(cfg, "load", side_effect=OSError("读不到配置")):
            self.assertEqual(local_asr.asr_threads(), 4)

    def test_service_loads_model_with_configured_threads(self):
        created = []

        class _FakeAsr:
            def __init__(self, num_threads=1):
                self.num_threads = num_threads
                created.append(self)

            def recognize_wav(self, _data):
                return "假识别"

        service = local_asr.LocalAsrService()
        try:
            with patch.object(local_asr, "SenseVoiceAsr", _FakeAsr), \
                 patch.object(cfg, "load", return_value={"system": {"asr_threads": 3}}):
                self.assertEqual(service.submit(_make_wav(np.zeros(1600, dtype=np.float32)), timeout=5),
                                 "假识别")
        finally:
            service._tasks.put(None)
        self.assertEqual([item.num_threads for item in created], [3])

    def test_recognizer_default_when_constructed_directly_is_unchanged(self):
        # 直接构造时的默认值保持 1：线程数只在服务线程加载模型时按配置决定。
        self.assertEqual(local_asr.SenseVoiceAsr().num_threads, 1)
        self.assertEqual(local_asr.SenseVoiceAsr(num_threads=8).num_threads, 8)


if __name__ == "__main__":
    unittest.main()
