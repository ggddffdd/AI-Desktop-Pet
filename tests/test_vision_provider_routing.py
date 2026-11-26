"""v0.32.0：用户主动发截图时，视觉模型必须按当前供应商配置解析。

根因：chat_panel.send() 曾硬编码 model_override="deepseek-flash"，
在 Agnes 通道上报 HTTP 404 model_not_found（Agnes 不认这个 DeepSeek 模型名）。
判据：
1. 源码不得再有该硬编码；
2. Agnes 配置 → 视觉请求用 agnes 主模型（不再拿 deepseek-flash 打别家）；
3. DeepSeek 配置 → 用 deepseek-flash（实测该 key 下确有此模型）；
4. ai.vision_model 显式配置优先；
5. 无截图时不注入视觉模型。
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import chat_panel
from app.provider_adapter import ProviderAdapter, vision_model_for


class VisionProviderRoutingTests(unittest.TestCase):
    def test_no_hardcoded_model_override_in_chat_panel(self):
        with open(chat_panel.__file__, encoding="utf-8") as handle:
            source = handle.read()
        body = source[source.index("    def send(self):"):]
        body = body[:body.index("\n    def ", 10)]
        self.assertNotIn('"deepseek-flash"', body)
        self.assertIn("ProviderAdapter", body)

    def test_agnes_config_uses_main_model_not_deepseek_name(self):
        config = {"ai": {"provider": "agnes", "model": "agnes-3.0-flash"}}
        self.assertEqual(vision_model_for(config), "agnes-3.0-flash")
        self.assertEqual(ProviderAdapter(config).vision_model(), "agnes-3.0-flash")

    def test_deepseek_config_uses_deepseek_vision_model(self):
        config = {"ai": {"provider": "deepseek", "model": "deepseek-flash"}}
        self.assertEqual(vision_model_for(config), "deepseek-flash")

    def test_explicit_vision_model_has_priority(self):
        config = {"ai": {"provider": "agnes", "model": "agnes-3.0-flash",
                         "vision_model": "agnes-image-vision"}}
        self.assertEqual(vision_model_for(config), "agnes-image-vision")

    def test_no_screenshot_keeps_no_override(self):
        # 无截图路径在 send 中走 else None，视觉模型解析只在 image_url 分支。
        with open(chat_panel.__file__, encoding="utf-8") as handle:
            source = handle.read()
        body = source[source.index("    def send(self):"):]
        body = body[:body.index("\n    def ", 10)]
        self.assertIn("if image_url else None", body)


if __name__ == "__main__":
    unittest.main()
