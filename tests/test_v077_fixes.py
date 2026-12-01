"""v0.77.0 审查报告收口：7 个正确性/安全 Bug + 3 项优化 + README。

本文件逐条锁定回归判据，按报告条目分组：
- BudgetTests：①历史预算 >24000 不再被二次裁回
- CdpTests：②CDP 不再用 --remote-allow-origins=*
- QqBoundaryTests：③a IMAP 搜索转义 ③b CalDAV 时区统一
- ConfigDriftTests：④a 配置模板同步 ④b 提示词 window_control 契约
- AuditToggleTests：⑤权限审计两开关 + mouse.click mock
- VoiceTests：②声纹复用 ③语音 key 解绑
- ContextRouteTests：①上下文分域加载
"""
import os
import sys
import unittest
from unittest.mock import patch, MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class BudgetTests(unittest.TestCase):
    """① build_messages 透传 max_chars：>24000 预算不再被第二次 trim 截回。"""

    def test_build_messages_respects_large_budget(self):
        from app.brain.history import build_messages
        # 单条 30000 字符 > 默认 24000；max_chars=50000 时必须保留
        history = [
            {"role": "user", "content": "甲" * 30000},
            {"role": "assistant", "content": "乙" * 20000},
        ]
        msgs = build_messages({}, "本轮", history, max_chars=50000)
        contents = [m["content"] for m in msgs if isinstance(m.get("content"), str)]
        self.assertTrue(any("甲" * 30000 in c for c in contents))
        self.assertTrue(any("乙" * 20000 in c for c in contents))

    def test_build_messages_default_still_24000(self):
        from app.brain.history import build_messages
        history = [
            {"role": "user", "content": "甲" * 30000},
            {"role": "assistant", "content": "乙" * 100},
        ]
        msgs = build_messages({}, "本轮", history)  # 不传 max_chars → 旧行为
        contents = [m["content"] for m in msgs if isinstance(m.get("content"), str)]
        # 默认 24000：30000 那条应被裁掉（只剩助手那条 + 本轮）
        self.assertFalse(any("甲" * 30000 in c for c in contents))

    def test_resolve_history_budget_over_24000(self):
        from app.brain.history import resolve_history_budget
        cfg = {"ai": {"provider": "deepseek"},
               "agent": {"history_char_budget": 100000}}
        self.assertEqual(resolve_history_budget(cfg), 100000)


class QqBoundaryTests(unittest.TestCase):
    """③a IMAP 搜索清洗 ③b CalDAV 时区统一。"""

    def test_imap_keyword_sanitized(self):
        from app.qq_mail import _sanitize_search_keyword
        self.assertEqual(_sanitize_search_keyword('hello"world'), "helloworld")
        self.assertEqual(_sanitize_search_keyword("a\\b"), "ab")
        self.assertEqual(_sanitize_search_keyword("foo\r\nBAR"), "fooBAR")
        self.assertEqual(_sanitize_search_keyword('  \t\n  '), "")
        self.assertEqual(_sanitize_search_keyword("普通关键词"), "普通关键词")
        self.assertLessEqual(len(_sanitize_search_keyword("x" * 500)), 120)

    def test_imap_search_not_called_with_unsafe_keyword(self):
        from app import qq_mail
        conn = MagicMock()
        conn.select.return_value = ("OK", [b""])
        conn.search.return_value = ("OK", [b""])
        with patch.object(qq_mail, "_connect_imap", return_value=conn):
            qq_mail.list_mails(keyword='" OR 1=1 --\r\n')
        # 清洗后无引号/CRLF——发给 IMAP 的是安全字面量（不再注入）
        args = conn.search.call_args[0]
        self.assertEqual(args[0], None)
        self.assertEqual(args[1], "TEXT")
        self.assertNotIn('"', args[2][1:-1])
        self.assertNotIn("\r", args[2])
        self.assertNotIn("\n", args[2])

    def test_caldav_mixed_tz_no_typeerror(self):
        import datetime
        from app import qq_calendar
        # 本地时区（测试机可能非 +08），用 astimezone 得到与本地 naive 同一时刻的 aware
        local_tz = datetime.datetime.now().astimezone().tzinfo
        start_naive = datetime.datetime(2026, 12, 1, 9, 0, 0)
        end_aware = datetime.datetime(2026, 12, 1, 10, 0, 0, tzinfo=local_tz)
        with patch.object(qq_calendar, "is_configured", return_value=True):
            # aware end + naive start 混合：归一后再比较，不抛 TypeError
            label, value = qq_calendar.validate("create_calendar_event", {
                "calendar_name": "工作",
                "summary": "测试",
                "start": start_naive.isoformat(),
                "end": end_aware.isoformat(),
            })
            self.assertIn("测试", label)
            self.assertNotIn("+", value["end"])  # 已归一为 naive isoformat

    def test_caldav_both_aware_idempotency_normalized(self):
        import datetime
        from app import qq_calendar
        tz8 = datetime.timezone(datetime.timedelta(hours=8))
        start = datetime.datetime(2026, 12, 1, 9, 0, 0, tzinfo=tz8)
        end = datetime.datetime(2026, 12, 1, 10, 0, 0, tzinfo=tz8)
        self.assertEqual(qq_calendar._to_local_naive(start), start.replace(tzinfo=None))
        # create_event 入口归一后，_find_existing 用 naive 比较不会再恒 False
        with patch.object(qq_calendar, "_client"), \
             patch.object(qq_calendar, "_get_calendars", return_value=[]), \
             self.assertRaises(ValueError):
            qq_calendar.create_event("工作", "测试", start, end)


class CdpTests(unittest.TestCase):
    """② CDP 不再用 --remote-allow-origins=*，客户端不发送 Origin。"""

    def test_launch_args_have_no_wildcard_origin(self):
        from app import browser
        # 真抓 Popen 的 args（不查源码文本——注释里出现的参数名会误命中）
        version = {"Browser": "Edge/120"}
        with patch.object(browser, "edge_path", return_value="C:\\fake\\msedge.exe"), \
             patch.object(browser, "_version", side_effect=[None, version]), \
             patch.object(browser, "_is_our_edge", return_value=True), \
             patch.object(browser, "_ensure_managed_target"), \
             patch.object(browser.time, "sleep"), \
             patch("subprocess.Popen") as popen:
            browser.ensure_browser()
        args = popen.call_args[0][0]
        self.assertFalse(any("--remote-allow-origins" in a for a in args))
        self.assertTrue(any("--remote-debugging-port" in a for a in args))

    def test_websocket_client_suppresses_origin(self):
        import inspect
        from app import browser
        src = inspect.getsource(browser)
        self.assertIn("suppress_origin=True", src)


class ConfigDriftTests(unittest.TestCase):
    """④a 配置模板同步 ④b 提示词 window_control 契约一致。"""

    def test_example_matches_defaults(self):
        import json
        from app.config import DEFAULTS
        ex = json.load(open("config.example.json", encoding="utf-8"))
        self.assertNotIn("max_steps", ex.get("agent", {}))
        self.assertNotIn("max_actions_per_step", ex.get("agent", {}))
        self.assertEqual(ex["permissions"]["workflow_max_side_effects"],
                         DEFAULTS["permissions"]["workflow_max_side_effects"])
        self.assertEqual(ex["permissions"]["workflow_max_seconds"],
                         DEFAULTS["permissions"]["workflow_max_seconds"])
        for key in ("background", "delegate", "proactive"):
            self.assertIn(key, ex)
        for key in ("auto_mode", "allow_browser_skill", "allow_delegate_cli"):
            self.assertIn(key, ex["permissions"])

    def test_load_normalizes_proactive(self):
        # 直接测纯函数（避免 patch 全局 CONFIG_PATH 在并发/全量下被其他测试污染）
        from app import config as cfg
        self.assertIn("proactive", cfg._SECTION_KEYS)
        data = cfg._normalize_sections({"proactive": "corrupted", "ai": None})
        self.assertIsInstance(data["proactive"], dict)
        self.assertIsInstance(data["ai"], dict)

    def test_prompt_window_control_no_false_claim(self):
        from app.brain.prompts import SYSTEM_PROMPT
        self.assertNotIn("它可选任意窗口", SYSTEM_PROMPT)
        # v0.82.0：window_control 仍不接受"任意窗口标题"——只接受 list_windows
        # 返回过的精确标题（精确匹配+唯一命中+红区过滤）。旧文案"不能按任意窗口
        # 标题激活"改为新的精确语义，判据不删只改判据。
        self.assertIn("只接受 active 或 list_windows 返回过的精确标题", SYSTEM_PROMPT)
        self.assertIn("绝不要凭印象猜标题", SYSTEM_PROMPT)
        from app.actions import ACTION_NAMES
        for name in ("ui_click", "read_ui_tree", "open_chat_conversation"):
            self.assertIn(name, ACTION_NAMES)


class VoiceTests(unittest.TestCase):
    """②声纹常驻复用（模型只加载一次） ③语音 key 解绑（本地流程不拦 Key）。"""

    def test_speaker_service_reuses_one_verifier(self):
        import numpy as np
        from app import speaker
        svc = speaker.SpeakerVerifierService()
        # 连续两次提交应复用同一 verifier（模型只加载一次）
        calls = []
        real_embed = speaker.SpeakerVerifier.embedding

        def fake_embed(self, samples):
            calls.append(1)
            return [1.0, 0.0]

        with patch.object(speaker.SpeakerVerifier, "embedding", fake_embed):
            svc.submit(np.array([0.0] * 100, dtype=np.float32), [1.0, 0.0])
            svc.submit(np.array([0.0] * 100, dtype=np.float32), [1.0, 0.0])
        self.assertEqual(len(calls), 2)
        self.assertTrue(svc.verifier_loaded())

    def test_speaker_service_singleton(self):
        from app import speaker
        a = speaker.SpeakerVerifierService.get_instance()
        b = speaker.SpeakerVerifierService.get_instance()
        self.assertIs(a, b)

    def test_toggle_does_not_require_key(self):
        import inspect
        from app import voice
        src = inspect.getsource(voice.VoiceBar._on_toggle)
        # Key 读取仍是 deepseek（ASR 需要），但不再因缺 Key 直接 _turn_off
        self.assertIn("provider_key", src)
        self.assertNotIn("raise RuntimeError", src)

    def test_asr_missing_key_gives_guidance(self):
        import inspect
        from app import voice
        src = inspect.getsource(voice.VoiceBar._send_to_asr)
        self.assertIn("if not self.api_key", src)
        self.assertIn("语音转写需要", src)


class ContextRouteTests(unittest.TestCase):
    """①上下文分域：默认全量、单领域保守裁剪、模糊全量、工具名真实。"""

    def test_default_off_returns_all_tools(self):
        from app.brain.tool_routes import select_tools
        from app.brain.prompts import TOOLS
        self.assertIs(select_tools({"system": {}}, "查一下我的邮件"), TOOLS)

    def test_single_domain_mail_trims(self):
        from app.brain.tool_routes import select_tools
        from app.brain.prompts import TOOLS
        cfg = {"system": {"enable_tool_routing": True}}
        tools = select_tools(cfg, "帮我看看邮箱里有什么新邮件")
        self.assertLess(len(tools), len(TOOLS))
        names = {(t.get("function") or {}).get("name") for t in tools}
        self.assertIn("list_mails", names)
        self.assertIn("open_app", names)  # 核心工具永远在

    def test_multi_intent_falls_back_to_all(self):
        from app.brain.tool_routes import select_tools
        from app.brain.prompts import TOOLS
        cfg = {"system": {"enable_tool_routing": True}}
        self.assertIs(select_tools(cfg, "查邮件然后建个日程"), TOOLS)

    def test_unknown_domain_falls_back_to_all(self):
        from app.brain.tool_routes import select_tools
        from app.brain.prompts import TOOLS
        cfg = {"system": {"enable_tool_routing": True}}
        self.assertIs(select_tools(cfg, "今天天气怎么样啊"), TOOLS)

    def test_all_routing_tool_names_exist(self):
        # 防编造工具名（领域清单里的名字必须都在 TOOLS 里）
        from app.brain.tool_routes import _CORE, _DOMAINS
        from app.brain.prompts import TOOLS
        names = {(t.get("function") or {}).get("name", "") for t in TOOLS}
        self.assertEqual(_CORE - names, set())
        for domain, domain_names in _DOMAINS.items():
            self.assertEqual(domain_names - names, set(), f"{domain} 有编造工具名")

    def test_every_tool_is_routed_somewhere(self):
        # v0.95.0 修复：反方向的检查——TOOLS 里的每个工具都必须出现在 _CORE
        # 或某个 _DOMAINS 分类里，否则命中单领域裁剪条件时只能走全量兜底，
        # 完全享受不到裁剪的好处（不是安全问题，是优化空间被浪费）。之前
        # 15 个工具从一开始就没被归类，这条判据之前没人写，这次补上防止
        # 未来新增工具时再次漏归类。
        from app.brain.tool_routes import _CORE, _DOMAINS
        from app.brain.prompts import TOOLS
        all_names = {(t.get("function") or {}).get("name", "") for t in TOOLS}
        routed_names = set(_CORE)
        for domain_names in _DOMAINS.values():
            routed_names |= domain_names
        uncovered = all_names - routed_names
        self.assertEqual(
            uncovered, set(),
            f"以下工具未归入任何领域，命中单领域裁剪时只能全量兜底：{sorted(uncovered)}"
        )

    def test_config_default_off(self):
        from app.config import DEFAULTS
        self.assertFalse(DEFAULTS["system"]["enable_tool_routing"])


class AuditToggleTests(unittest.TestCase):
    """⑤权限审计两开关 + 测试 mouse.click mock。"""

    def test_audit_covers_browser_skill_and_delegate_cli(self):
        from app.permission_audit import TOGGLE_LABELS, snapshot
        self.assertIn("allow_browser_skill", TOGGLE_LABELS)
        self.assertIn("allow_delegate_cli", TOGGLE_LABELS)
        snap = snapshot({"allow_browser_skill": True, "allow_delegate_cli": False})
        self.assertIn("allow_browser_skill", snap)
        self.assertIn("allow_delegate_cli", snap)

    def test_action_evidence_mocks_mouse_click(self):
        import inspect
        from tests import test_action_evidence as t
        src = inspect.getsource(t)
        self.assertIn("pywinauto.mouse.click", src)


if __name__ == "__main__":
    unittest.main()
