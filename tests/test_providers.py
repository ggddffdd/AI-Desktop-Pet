"""模型预设与多供应商 Key 存储测试。"""
import os
import tempfile
import unittest

from app import config as cfg
from app import providers


class PresetTableTests(unittest.TestCase):
    def test_ids_are_unique_and_complete(self):
        ids = [item["id"] for item in providers.PRESETS]
        self.assertEqual(len(ids), len(set(ids)))
        for item in providers.PRESETS:
            for key in ("label", "provider", "base_url", "model"):
                self.assertIn(key, item)
            self.assertTrue(item["base_url"].startswith("https://"))
            self.assertIn(item["provider"], providers.PROVIDER_ENV)

    def test_free_fallback_preset_exists(self):
        preset = providers.by_id("zhipu-glm-4-flash")
        self.assertIsNotNone(preset)
        self.assertTrue(preset["tools_ok"])
        self.assertEqual(preset["provider"], "zhipu")

    def test_by_id_unknown_returns_none(self):
        self.assertIsNone(providers.by_id("nope"))

    def test_find_for_matches_provider_model_and_base(self):
        found = providers.find_for(
            "zhipu", "glm-4-flash", "https://open.bigmodel.cn/api/paas/v4/"
        )
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], "zhipu-glm-4-flash")
        self.assertIsNone(providers.find_for("zhipu", "glm-4-flash", "https://other.example"))

    def test_env_names(self):
        self.assertEqual(providers.env_name("deepseek"), "DEEPSEEK_API_KEY")
        self.assertEqual(providers.env_name("zhipu"), "ZHIPU_API_KEY")
        self.assertEqual(providers.env_name("unknown"), "")


class MultiKeyStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old = (cfg.KEY_FILE, cfg.APP_DATA_DIR)
        cfg.APP_DATA_DIR = self.tmp.name
        cfg.KEY_FILE = os.path.join(self.tmp.name, "key.dat")

    def tearDown(self):
        cfg.KEY_FILE, cfg.APP_DATA_DIR = self.old
        self.tmp.cleanup()

    def test_keys_are_stored_per_provider(self):
        cfg.save_provider_key("deepseek", "sk-deep-123456")
        cfg.save_provider_key("zhipu", "zp-abc-789")
        self.assertEqual(cfg.provider_key("deepseek"), "sk-deep-123456")
        self.assertEqual(cfg.provider_key("zhipu"), "zp-abc-789")
        self.assertEqual(cfg.provider_key("agnes"), "")

    def test_saving_one_provider_keeps_the_others(self):
        cfg.save_provider_key("deepseek", "sk-deep-123456")
        cfg.save_provider_key("zhipu", "zp-abc-789")
        cfg.save_provider_key("deepseek", "sk-deep-updated")
        self.assertEqual(cfg.provider_key("deepseek"), "sk-deep-updated")
        self.assertEqual(cfg.provider_key("zhipu"), "zp-abc-789")

    def test_empty_key_removes_only_that_provider(self):
        cfg.save_provider_key("deepseek", "sk-deep-123456")
        cfg.save_provider_key("zhipu", "zp-abc-789")
        cfg.save_provider_key("zhipu", "")
        self.assertEqual(cfg.provider_key("zhipu"), "")
        self.assertEqual(cfg.provider_key("deepseek"), "sk-deep-123456")

    def test_legacy_single_string_is_read_as_deepseek(self):
        import win32crypt

        blob = win32crypt.CryptProtectData(
            b"sk-legacy-000", "AI-Desktop-Pet", None, None, None, 0
        )
        with open(cfg.KEY_FILE, "wb") as handle:
            handle.write(blob)
        self.assertEqual(cfg.provider_key("deepseek"), "sk-legacy-000")
        self.assertEqual(cfg.provider_key("zhipu"), "")

    def test_status_never_returns_the_key(self):
        cfg.save_provider_key("zhipu", "zp-secret-value")
        source, state = cfg.api_key_status("zhipu")
        self.assertNotIn("zp-secret-value", source + state)
        self.assertIn("已配置", state)
        self.assertTrue(source)


if __name__ == "__main__":
    unittest.main()
