# -*- coding: utf-8 -*-
"""v0.39.0 模型显示名不得当 API ID 发出去（改坏必红）。

病灶：设置页把下拉 label「DeepSeek 官方 · deepseek-flash（主力，收费）」存进
ai.model，请求时原样发给 API → 400「不支持的模型名」。修法：纯函数
providers.resolve_model_name 精确匹配 label→真 model；发送入口与保存入口都用。
"""
import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client, providers


class ResolveModelNameTests(unittest.TestCase):
    def test_all_preset_labels_map_to_real_model(self):
        for preset in providers.PRESETS:
            if not preset["label"] or not preset["model"]:
                continue
            self.assertEqual(
                providers.resolve_model_name(preset["label"]),
                preset["model"],
                f"显示名未还原：{preset['label']}",
            )

    def test_real_bad_config_value(self):
        # 大哥 dist 配置里实际存坏的值。
        self.assertEqual(
            providers.resolve_model_name("DeepSeek 官方 · deepseek-flash（主力，收费）"),
            "deepseek-flash",
        )

    def test_real_model_names_pass_through(self):
        for name in ("deepseek-flash", "deepseek-chat", "agnes-3.0-flash",
                     "inclusionai/ling-3.2-flash:free", "glm-4-flash"):
            self.assertEqual(providers.resolve_model_name(name), name)

    def test_empty_and_none_safe(self):
        self.assertEqual(providers.resolve_model_name(""), "")
        self.assertEqual(providers.resolve_model_name(None), "")

    def test_ascii_paren_variant(self):
        self.assertEqual(
            providers.resolve_model_name("DeepSeek 官方 · deepseek-flash(主力,收费)"),
            "deepseek-flash",
        )


class RequestPartsSanitizationTests(unittest.TestCase):
    def _config(self, model, provider="deepseek"):
        return {
            "ai": {
                "api_key": "test-key-not-real",
                "base_url": "https://api.deepseek.com/v1",
                "model": model,
                "provider": provider,
            }
        }

    def test_bad_stored_model_sanitized_in_request(self):
        cfg = self._config("DeepSeek 官方 · deepseek-flash（主力，收费）")
        _url, payload, _key, _timeout = ai_client._request_parts(cfg, [])
        self.assertEqual(payload["model"], "deepseek-flash")

    def test_model_override_also_sanitized(self):
        cfg = self._config("agnes-3.0-flash", provider="agnes")
        _url, payload, _key, _timeout = ai_client._request_parts(
            cfg, [], model_override="DeepSeek 官方 · deepseek-chat（收费）"
        )
        self.assertEqual(payload["model"], "deepseek-chat")

    def test_custom_model_untouched(self):
        cfg = self._config("my-custom-model-2026")
        _url, payload, _key, _timeout = ai_client._request_parts(cfg, [])
        self.assertEqual(payload["model"], "my-custom-model-2026")

    @patch("app.brain.transport._post_json")
    def test_intent_classification_sanitized(self, mock_post):
        # 意图分类走 _request_parts，坏显示名同样不得漏到 payload。
        mock_post.return_value = {
            "choices": [{"message": {"content": json.dumps(
                {"kind": "chat", "confidence": 0.9}, ensure_ascii=False)}}],
            "usage": {},
        }
        cfg = self._config("DeepSeek 官方 · deepseek-flash（主力，收费）")
        ai_client.classify_user_intent(cfg, "你好")
        payload = mock_post.call_args.args[1]
        self.assertEqual(payload["model"], "deepseek-flash")


class SaveEntrySanitizationTests(unittest.TestCase):
    def test_save_uses_resolver(self):
        import inspect
        from app import settings_panel
        src = inspect.getsource(settings_panel.SettingsPanel._save)
        self.assertIn("providers.resolve_model_name", src)


if __name__ == "__main__":
    unittest.main()
