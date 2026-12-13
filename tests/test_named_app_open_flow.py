"""v0.32.0：点名打开软件故障链回归。

实录：用户说「小臭文AI」（本机真名「小臭玩AI」），小伴反复索要路径、
改派 dsh、绕七八轮。三层修复判据：
1. 打字输入也走本机应用名保守纠错（此前只有语音路径有）；
2. agent_scan 支持可选 query，返回 exact / near（仅一字同音）；
3. near 只提示真实候选，绝不自动替换目标或入册。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import agent_scanner, ai_client, voice


class TypedNameCorrectionTests(unittest.TestCase):
    def test_chat_panel_send_uses_name_correction(self):
        # 真行为判据：打字输入误写的应用名，发给模型时必须纠正为本机真名；
        # 用户可见气泡仍保留原文（不篡改用户输入）。
        from PySide6.QtWidgets import QApplication
        from app import chat_panel as cp, config as cfg

        QApplication.instance() or QApplication([])
        tmp = tempfile.TemporaryDirectory()
        old_db, old_cwd = cfg.MEMORY_DB, os.getcwd()
        cfg.MEMORY_DB = os.path.join(tmp.name, "memory.db")
        captured = {}
        try:
            chat = cp.ChatPanel({
                "ai": {"stream": False}, "agent": {},
                # v1.0.32：这里测的是「打字纠错后交给模型」，关掉本地直通，
                # 否则「打开某应用」会被本地接走、走不到 build_messages。
                "system": {"enable_env_awareness": False, "local_open_app": False},
            })
            chat.input.setText("打开小臭文AI")

            def fake_build(config, user_text, history=None, env_text=None, image_url=None, **_kwargs):
                captured["text"] = user_text
                return [{"role": "user", "content": user_text}]

            with patch("app.ai_client.build_messages", side_effect=fake_build), \
                 patch.object(cp.ai_client.ChatWorker, "start", lambda self: None), \
                patch("app.chat_panel.cfg.load", return_value={
                    "ai": {"stream": False}, "agent": {},
                    "system": {"enable_env_awareness": False, "local_open_app": False},
                }):
                chat.send()
            self.assertIn("打开小臭玩AI", captured.get("text", ""))
            self.assertNotIn("小臭文AI", captured.get("text", ""))
        finally:
            chat.shutdown()
            cfg.MEMORY_DB = old_db
            os.chdir(old_cwd)
            tmp.cleanup()

    def test_correction_is_conservative_on_real_names(self):
        names = ["小臭玩AI", "葱头玩AI", "ChatGPT"]
        for query, expected in (
            ("打开小臭文AI", "打开小臭玩AI"),
            ("打开葱头文AI", "打开葱头玩AI"),
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    voice.correct_asr_app_names(query, candidates=names), expected
                )
        # 普通文章/改名语境不误伤。
        self.assertEqual(
            voice.correct_asr_app_names("把小臭文AI改成别的", candidates=names),
            "把小臭文AI改成别的",
        )


class ScanNameMatchTests(unittest.TestCase):
    def _candidates(self):
        return [
            {"name": "小臭玩AI", "channel": "gui"},
            {"name": "葱头玩AI", "channel": "gui"},
            {"name": "ChatGPT", "channel": "gui"},
        ]

    def test_exact_and_near_are_separate(self):
        self.assertEqual(
            agent_scanner.find_name_matches("小臭玩AI", self._candidates()),
            {"exact": ["小臭玩AI"], "near": []},
        )
        self.assertEqual(
            agent_scanner.find_name_matches("小臭文AI", self._candidates()),
            {"exact": [], "near": ["小臭玩AI"]},
        )

    def test_unknown_name_returns_no_matches(self):
        result = agent_scanner.find_name_matches("完全不存在xyz", self._candidates())
        self.assertEqual(result, {"exact": [], "near": []})

    def test_near_never_invents_non_homophone_matches(self):
        # 「小臭文」少一个 AI：差异超过一个字，不得给近似。
        result = agent_scanner.find_name_matches("小臭文", self._candidates())
        self.assertEqual(result["near"], [])

    def test_scan_query_is_read_only_and_never_registers(self):
        calls = []
        def fake_gui(known):
            calls.append(known)
            return self._candidates()
        report = agent_scanner.scan(
            registry=None,
            cli_collector=lambda known: [],
            gui_collector=fake_gui,
            query="小臭文AI",
        )
        self.assertEqual(report["name_matches"]["near"], ["小臭玩AI"])
        self.assertIn("须用户确认", report["note"])
        # 只读：没有写名册的副作用（无 registry、无 register 调用）。
        self.assertEqual(len(calls), 1)

    def test_agent_scan_tool_accepts_optional_query(self):
        # 真行为判据：调用工具入口传 query，必须透传给 agent_scanner.scan；
        # schema 也必须声明这个可选参数。
        from app import delegate_cli
        spec = next(
            t["function"] for t in ai_client.TOOLS
            if t["function"]["name"] == "agent_scan"
        )
        self.assertIn("query", spec["parameters"]["properties"])
        self.assertNotIn("query", spec["parameters"]["required"])
        fake_registry = object()
        with patch.object(delegate_cli, "client", return_value=type(
            "C", (), {"registry": fake_registry}
        )()), patch("app.agent_scanner.scan", return_value={"name_matches": {}}) as scan:
            ai_client.run_readonly_tool("agent_scan", {"query": "小臭文AI"})
        scan.assert_called_once_with(fake_registry, query="小臭文AI")


if __name__ == "__main__":
    unittest.main()
