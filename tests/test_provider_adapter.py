"""ProviderAdapter 判据（v0.14.0 阶段 2，意见书决策 5）。

改坏必红：
1. 非 deepseek 供应商（agnes/openrouter）不得收到 deepseek-flash；
2. 显式 ai.vision_model 优先于 provider 推断；
3. 无 provider 回落历史默认 deepseek-flash（兼容 v0.12.0 判据）；
4. ChatWorker._vision_model_override 真委托 Adapter（接线，不是摆设）。
"""
import unittest

from app import ai_client
from app.provider_adapter import ProviderAdapter, vision_model_for


class ResolutionTests(unittest.TestCase):

    def test_agnes_never_gets_deepseek_model_name(self):
        # 当前真实配置就是 agnes + agnes-3.0-flash——不能再发 deepseek-flash
        model = vision_model_for({"ai": {"provider": "agnes",
                                         "model": "agnes-3.0-flash"}})
        self.assertEqual(model, "agnes-3.0-flash")
        self.assertNotIn("deepseek", model.lower())

    def test_openrouter_uses_its_own_main_model(self):
        model = vision_model_for({"ai": {"provider": "openrouter",
                                         "model": "qwen/qwen3-vl:free"}})
        self.assertEqual(model, "qwen/qwen3-vl:free")

    def test_deepseek_uses_specialized_vision_model(self):
        model = vision_model_for({"ai": {"provider": "deepseek",
                                         "model": "deepseek-chat"}})
        self.assertEqual(model, "deepseek-flash")

    def test_explicit_vision_model_wins_over_provider(self):
        model = vision_model_for({"ai": {"provider": "agnes",
                                         "model": "agnes-3.0-flash",
                                         "vision_model": "custom-vl"}})
        self.assertEqual(model, "custom-vl")

    def test_no_provider_falls_back_to_legacy_default(self):
        # 兼容 v0.12.0：无 provider 的旧配置仍得 deepseek-flash
        self.assertEqual(vision_model_for({"ai": {"stream": False}}),
                         "deepseek-flash")
        self.assertEqual(vision_model_for({}), "deepseek-flash")

    def test_provider_without_main_model_falls_back(self):
        self.assertEqual(vision_model_for({"ai": {"provider": "agnes"}}),
                         "deepseek-flash")

    def test_adapter_class_matches_function(self):
        cfg = {"ai": {"provider": "agnes", "model": "agnes-3.0-flash"}}
        adapter = ProviderAdapter(cfg)
        self.assertEqual(adapter.provider, "agnes")
        self.assertEqual(adapter.vision_model(), vision_model_for(cfg))
        self.assertFalse(adapter.supports_explicit_vision_model())
        self.assertTrue(ProviderAdapter({"ai": {"vision_model": "x"}})
                        .supports_explicit_vision_model())


class WorkerWiringTests(unittest.TestCase):

    def _worker(self, ai_cfg):
        return ai_client.ChatWorker({"ai": {"stream": False, **ai_cfg}},
                                    [{"role": "user", "content": "x"}])

    def test_worker_agnes_config_no_deepseek_vision_name(self):
        worker = self._worker({"provider": "agnes", "model": "agnes-3.0-flash"})
        self.assertEqual(worker._vision_model_override(), "agnes-3.0-flash")

    def test_worker_explicit_vision_model_still_wins(self):
        worker = self._worker({"vision_model": "qwen-vl-max"})
        self.assertEqual(worker._vision_model_override(), "qwen-vl-max")

    def test_worker_blank_vision_model_falls_back(self):
        worker = self._worker({"vision_model": "  "})
        self.assertEqual(worker._vision_model_override(), "deepseek-flash")


if __name__ == "__main__":
    unittest.main()
