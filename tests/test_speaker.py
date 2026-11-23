"""声纹确认模块的单元测试（纯逻辑，不加载真模型）。"""
import os
import tempfile
import unittest

import numpy as np

from app import speaker


class SpeakerLogicTests(unittest.TestCase):
    def test_cosine_identical(self):
        v = [1.0, 2.0, 3.0]
        self.assertAlmostEqual(speaker.cosine(v, v), 1.0, places=6)

    def test_cosine_orthogonal(self):
        self.assertAlmostEqual(speaker.cosine([1, 0], [0, 1]), 0.0, places=6)

    def test_cosine_empty_is_zero(self):
        self.assertEqual(speaker.cosine([], [1, 2]), 0.0)
        self.assertEqual(speaker.cosine(None, [1, 2]), 0.0)

    def test_voiceprint_save_load_roundtrip(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            path = os.path.join(tmp.name, "voiceprint.json")
            self.assertFalse(speaker.voiceprint_exists(path))
            emb = [0.01] * 512
            speaker.save_voiceprint(emb, path)
            self.assertTrue(speaker.voiceprint_exists(path))
            loaded = speaker.load_voiceprint(path)
            self.assertEqual(len(loaded), 512)
            self.assertAlmostEqual(loaded[0], 0.01, places=6)
        finally:
            tmp.cleanup()

    def test_voiceprint_corrupt_file_is_absent(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            path = os.path.join(tmp.name, "voiceprint.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("not json")
            self.assertIsNone(speaker.load_voiceprint(path))
            self.assertFalse(speaker.voiceprint_exists(path))
        finally:
            tmp.cleanup()

    def test_verify_without_enrollment_fails(self):
        v = speaker.SpeakerVerifier()
        passed, score = v.verify([0.0] * 16000, None)
        self.assertFalse(passed)
        self.assertEqual(score, 0.0)

    def test_threshold_configurable(self):
        v = speaker.SpeakerVerifier(threshold=0.9)
        self.assertEqual(v.threshold, 0.9)
        v2 = speaker.SpeakerVerifier()
        self.assertEqual(v2.threshold, speaker.DEFAULT_THRESHOLD)


class SpeakerModelIntegrationTests(unittest.TestCase):
    """真模型集成：验证加载/embedding 维度/同段相似度高于异段。

    用合成信号代替真人语音，只验证模型管线可用，不验证生物学准确率。
    """

    def setUp(self):
        if not speaker.model_path().is_file():
            self.skipTest("声纹模型未安装")
        self.v = speaker.SpeakerVerifier()

    def test_model_loads_and_dim_is_512(self):
        self.v.load()
        self.assertEqual(self.v._dim, 512)

    def test_same_signal_scores_higher_than_different(self):
        rng = np.random.default_rng(42)
        a = rng.normal(0, 0.2, 16000 * 2).astype(np.float32)
        b = rng.normal(0, 0.2, 16000 * 2).astype(np.float32)
        ea = self.v.embedding(a)
        self.assertEqual(len(ea), 512)
        same = speaker.cosine(ea, ea)
        diff = speaker.cosine(ea, self.v.embedding(b))
        self.assertGreater(same, diff)


if __name__ == "__main__":
    unittest.main()
