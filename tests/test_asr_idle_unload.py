# -*- coding: utf-8 -*-
"""v1.0.29：转写模型闲置卸载（app/local_asr.LocalAsrService）。

判据：
1. 闲置超过配置秒数才释放，没到点、0（永不释放）、没加载过都不动；
2. 每次识别结束都刷新「最后使用时间」——刚说完不会立刻被卸；
3. 释放后下次识别重新加载（用假模型验证，不碰真实 239MB 权重）；
4. 配置读不到时回落到默认 10 分钟。
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config as cfg
from app import local_asr


class IdleUnloadRuleTests(unittest.TestCase):
    def setUp(self):
        self.service = local_asr.LocalAsrService()
        self.now = [1000.0]
        self.service._clock = lambda: self.now[0]

    def _configure(self, seconds):
        return patch.object(local_asr, "idle_unload_seconds", return_value=seconds)

    def test_release_only_after_the_limit(self):
        self.service._asr = object()
        self.service._last_used = 1000.0
        with self._configure(600):
            self.assertFalse(self.service.release_if_idle(now=1599.0))
            self.assertIsNotNone(self.service._asr)
            self.assertTrue(self.service.release_if_idle(now=1600.0))
            self.assertIsNone(self.service._asr)

    def test_zero_never_releases(self):
        self.service._asr = object()
        self.service._last_used = 0.0
        with self._configure(0):
            self.assertFalse(self.service.release_if_idle(now=10 ** 9))
        self.assertIsNotNone(self.service._asr)

    def test_not_loaded_is_a_no_op(self):
        with self._configure(600):
            self.assertFalse(self.service.release_if_idle(now=10 ** 9))

    def test_default_is_ten_minutes_when_config_is_unreadable(self):
        with patch.object(cfg, "load", side_effect=OSError("no config")):
            self.assertEqual(local_asr.idle_unload_seconds(), 600)

    def test_config_value_is_clamped(self):
        with patch.object(cfg, "load", return_value={"system": {"asr_idle_unload_seconds": -5}}):
            self.assertEqual(local_asr.idle_unload_seconds(), 0)
        with patch.object(cfg, "load", return_value={"system": {"asr_idle_unload_seconds": "abc"}}):
            self.assertEqual(local_asr.idle_unload_seconds(), 600)


class RecogniseRefreshesLastUsedTests(unittest.TestCase):
    class FakeAsr:
        instances = []

        def __init__(self, num_threads=4):
            self.num_threads = num_threads
            self.calls = []
            RecogniseRefreshesLastUsedTests.FakeAsr.instances.append(self)

        def recognize_wav(self, wav_bytes):
            self.calls.append(wav_bytes)
            return "转写结果"

    def setUp(self):
        self.service = local_asr.LocalAsrService()
        self.now = [500.0]
        self.service._clock = lambda: self.now[0]
        self.FakeAsr.instances = []

    def test_recognise_loads_once_and_refreshes_the_clock(self):
        with patch.object(local_asr, "SenseVoiceAsr", self.FakeAsr), \
             patch.object(local_asr, "asr_threads", return_value=4):
            self.assertEqual(self.service._recognize(b"wav-1"), "转写结果")
            self.now[0] = 600.0
            self.assertEqual(self.service._recognize(b"wav-2"), "转写结果")
        self.assertEqual(len(self.FakeAsr.instances), 1, "两次识别只加载一次模型")
        self.assertEqual(self.FakeAsr.instances[0].calls, [b"wav-1", b"wav-2"])
        self.assertEqual(self.service._last_used, 600.0)

    def test_failed_recognition_still_refreshes_the_clock(self):
        class Boom(RecogniseRefreshesLastUsedTests.FakeAsr):
            def recognize_wav(self, wav_bytes):
                raise RuntimeError("decode failed")

        with patch.object(local_asr, "SenseVoiceAsr", Boom):
            with self.assertRaises(RuntimeError):
                self.service._recognize(b"wav")
        self.assertEqual(self.service._last_used, 500.0, "失败也算用过，不能立刻被卸")

    def test_next_recognition_reloads_after_release(self):
        with patch.object(local_asr, "SenseVoiceAsr", self.FakeAsr), \
             patch.object(local_asr, "idle_unload_seconds", return_value=60):
            self.service._recognize(b"one")
            self.now[0] = 5000.0
            self.assertTrue(self.service.release_if_idle())
            self.service._recognize(b"two")
        self.assertEqual(len(self.FakeAsr.instances), 2, "释放后下次识别重新加载")


if __name__ == "__main__":
    unittest.main()
