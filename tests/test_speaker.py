"""声纹确认模块的单元测试（纯逻辑，不加载真模型）。"""
import os
import tempfile
import unittest
import unittest.mock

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

    def test_voiceprint_save_load_roundtrip_single_vector(self):
        # v0.93.0：save_voiceprint 仍接受「单个扁平向量」的历史调用方式
        # （自动识别包一层），load_voiceprint 的返回值统一是「向量的列表」。
        tmp = tempfile.TemporaryDirectory()
        try:
            path = os.path.join(tmp.name, "voiceprint.json")
            self.assertFalse(speaker.voiceprint_exists(path))
            emb = [0.01] * 512
            speaker.save_voiceprint(emb, path)
            self.assertTrue(speaker.voiceprint_exists(path))
            loaded = speaker.load_voiceprint(path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(len(loaded[0]), 512)
            self.assertAlmostEqual(loaded[0][0], 0.01, places=6)
        finally:
            tmp.cleanup()

    def test_voiceprint_save_load_roundtrip_multi_vector(self):
        # v0.93.0 核心新增：多段录音分别提取的向量，原样存取，不取平均。
        tmp = tempfile.TemporaryDirectory()
        try:
            path = os.path.join(tmp.name, "voiceprint.json")
            embeddings = [[0.01] * 512, [0.02] * 512, [0.03] * 512]
            speaker.save_voiceprint(embeddings, path)
            loaded = speaker.load_voiceprint(path)
            self.assertEqual(len(loaded), 3)
            self.assertAlmostEqual(loaded[0][0], 0.01, places=6)
            self.assertAlmostEqual(loaded[1][0], 0.02, places=6)
            self.assertAlmostEqual(loaded[2][0], 0.03, places=6)
        finally:
            tmp.cleanup()

    def test_voiceprint_old_format_file_still_loads(self):
        # 老用户已经录过的单向量旧格式文件（{"embedding": [...]}）要能继续
        # 加载，不强制用户重新录入——按「只有一段」的多向量声纹对待。
        tmp = tempfile.TemporaryDirectory()
        try:
            path = os.path.join(tmp.name, "voiceprint.json")
            with open(path, "w", encoding="utf-8") as f:
                import json
                json.dump({"sample_rate": 16000, "dim": 3, "embedding": [0.1, 0.2, 0.3]}, f)
            loaded = speaker.load_voiceprint(path)
            self.assertEqual(loaded, [[0.1, 0.2, 0.3]])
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

    def test_save_voiceprint_rejects_empty(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            path = os.path.join(tmp.name, "voiceprint.json")
            with self.assertRaises(ValueError):
                speaker.save_voiceprint([], path)
        finally:
            tmp.cleanup()

    def test_verify_without_enrollment_fails(self):
        v = speaker.SpeakerVerifier()
        passed, score = v.verify([0.0] * 16000, None)
        self.assertFalse(passed)
        self.assertEqual(score, 0.0)

    def test_verify_empty_enrollment_list_fails(self):
        v = speaker.SpeakerVerifier()
        passed, score = v.verify([0.0] * 16000, [])
        self.assertFalse(passed)
        self.assertEqual(score, 0.0)

    def test_threshold_configurable(self):
        v = speaker.SpeakerVerifier(threshold=0.9)
        self.assertEqual(v.threshold, 0.9)
        v2 = speaker.SpeakerVerifier()
        self.assertEqual(v2.threshold, speaker.DEFAULT_THRESHOLD)

    def test_verify_multi_vector_takes_best_score_not_average(self):
        # v0.93.0 核心判据：多向量比对要取「最高分」，不是「平均分」——
        # 一个向量完美匹配、另外两个完全不像时，仍应判定通过。
        v = speaker.SpeakerVerifier(threshold=0.5)
        probe = [1.0, 0.0, 0.0]
        enrolled = [[1.0, 0.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
        emb_patch = unittest.mock.patch.object(v, "embedding", return_value=probe)
        with emb_patch:
            passed, score = v.verify([0.0], enrolled)
        self.assertTrue(passed)
        self.assertAlmostEqual(score, 1.0, places=6)

    def test_verify_accepts_legacy_flat_vector(self):
        # verify() 也要兼容调用方直接传入单个扁平向量（历史调用方式）。
        v = speaker.SpeakerVerifier(threshold=0.5)
        probe = [1.0, 0.0, 0.0]
        with unittest.mock.patch.object(v, "embedding", return_value=probe):
            passed, score = v.verify([0.0], [1.0, 0.0, 0.0])
        self.assertTrue(passed)
        self.assertAlmostEqual(score, 1.0, places=6)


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
