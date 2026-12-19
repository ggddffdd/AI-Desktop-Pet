# -*- coding: utf-8 -*-
"""v1.0.37 S6：离线演示模式（本地假模型）与数据去向说明。"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app import data_notice, demo_mode


class DemoModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def test_switch(self):
        self.assertFalse(demo_mode.is_enabled({}))
        self.assertFalse(demo_mode.is_enabled({"ai": {"demo_mode": False}}))
        self.assertTrue(demo_mode.is_enabled({"ai": {"demo_mode": True}}))
        self.assertFalse(demo_mode.is_enabled(None))

    def test_demo_message_and_reply(self):
        self.assertIsNone(demo_mode.demo_message([], {}))
        msg = demo_mode.demo_message([], {"ai": {"demo_mode": True}})
        self.assertEqual(msg["role"], "assistant")
        self.assertIn("离线演示模式", msg["content"])
        self.assertNotIn("tool_calls", msg)
        self.assertIn("本地只读观察", msg["content"])

    def test_chat_worker_call_model_uses_demo_without_network(self):
        from app import ai_client

        worker = ai_client.ChatWorker(
            {"ai": {"demo_mode": True, "stream": True}, "agent": {}},
            [{"role": "user", "content": "你好"}],
        )
        with patch.object(ai_client, "call_api", side_effect=AssertionError("不应联网")), \
             patch.object(ai_client, "call_api_stream", side_effect=AssertionError("不应联网")):
            msg = worker._call_model([{"role": "user", "content": "你好"}], use_stream=True)
        self.assertEqual(msg.get("role"), "assistant")
        self.assertIn("离线演示模式", msg.get("content", ""))
        self.assertFalse(msg.get("tool_calls"))

    def test_run_in_demo_skips_intent_and_finishes_ok(self):
        from app import ai_client

        worker = ai_client.ChatWorker(
            {"ai": {"demo_mode": True, "stream": True},
             "agent": {"max_model_rounds": 1},
             "system": {"enable_intent_recognition": True,
                        "enable_env_awareness": False}},
            [{"role": "user", "content": "你好"}],
        )
        got = []
        worker.finished_ok.connect(lambda text: got.append(text))
        with patch("app.ai_client.classify_user_intent",
                   side_effect=AssertionError("演示模式不跑意图分类")):
            worker.run()
        self.assertTrue(got)
        self.assertIn("离线演示模式", got[-1])


class DataNoticeTests(unittest.TestCase):
    def test_notice_text_lists_destination_and_items(self):
        config = {"ai": {"provider": "deepseek",
                         "base_url": "https://api.deepseek.com/v1"}}
        text = data_notice.notice_text(config)
        self.assertIn("DeepSeek", text)
        self.assertIn("https://api.deepseek.com/v1", text)
        self.assertIn("对话文字", text)
        self.assertIn("语音转写文字", text)
        self.assertIn("DPAPI", text)
        self.assertNotIn("api_key", text)

    def test_ack_roundtrip_and_provider_binding(self):
        config = {"ai": {"provider": "deepseek"}}
        self.assertFalse(data_notice.is_acknowledged(config))
        acked = data_notice.ack_config(config)
        self.assertEqual(acked["ai"]["data_notice_ack"], "deepseek")
        self.assertTrue(data_notice.is_acknowledged(acked))
        self.assertTrue(data_notice.is_acknowledged(acked, "deepseek"))
        self.assertFalse(data_notice.is_acknowledged(acked, "zhipu"))
        self.assertEqual(config["ai"].get("data_notice_ack"), None, "不改入参")
        live = {"ai": {"provider": "zhipu"}}
        self.assertTrue(data_notice.mark_ack(live))
        self.assertEqual(live["ai"]["data_notice_ack"], "zhipu")
        # 换服务商需要重新确认
        self.assertTrue(data_notice.is_acknowledged(live, "zhipu"))
        self.assertFalse(data_notice.is_acknowledged(live, "deepseek"))

    def test_needs_notice_only_when_key_configured_and_unacked(self):
        config = {"ai": {"provider": "deepseek"}}
        # 真实状态串带后缀（「已配置（51 字符）」）——v1.0.38 回归用例
        for state in ("已配置", "已配置（51 字符）"):
            with patch("app.config.api_key_status",
                       return_value=("Windows DPAPI 加密文件", state)):
                self.assertTrue(data_notice.needs_notice(config), state)
                self.assertFalse(data_notice.needs_notice(data_notice.ack_config(config)))
        with patch("app.config.api_key_status", return_value=("未配置", "未配置")):
            self.assertFalse(data_notice.needs_notice(config))

    def test_config_defaults_have_new_keys(self):
        self.assertIs(cfg.DEFAULTS["ai"]["demo_mode"], False)
        self.assertEqual(cfg.DEFAULTS["ai"]["data_notice_ack"], "")

    def test_notice_box_is_modal_topmost_with_continue_button(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        box = data_notice._build_notice_box(None, {"ai": {"provider": "deepseek"}})
        try:
            self.assertEqual(box.windowTitle(), "数据去向说明")
            self.assertEqual(box.windowModality(), Qt.WindowModality.ApplicationModal)
            self.assertTrue(box.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            self.assertIn("DeepSeek", box.text())
            self.assertEqual(box.button(box.StandardButton.Yes).text(), "继续")
            self.assertEqual(box.button(box.StandardButton.No).text(), "取消")
            self.assertEqual(box.defaultButton(), box.button(box.StandardButton.No))
        finally:
            box.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
