"""v0.31.0 点名 Agent 打开流程判据。

覆盖三条真实故障链：
1. ASR 把本机「小臭玩AI」听成「小臭文AI」时，按本机候选做保守同音纠正；
2. 用户点名的 Agent 不在名册时，提示词要求立即只读扫描，不索要路径、不改派；
3. delegate_gui 区分「仅打开」与「打开并填词」：仅打开不猜 locator、不填词、
   不发送，未入册目标只能来自本次精确扫描候选，仍逐项确认。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import agent_registry, batch_presentation as bp, capabilities
from app import delegate_gui as dg
from app import voice


def _gui_agent(**over):
    record = {
        "id": "xiao-chou",
        "name": "小臭玩AI",
        "channel": "gui",
        "app_name": "小臭玩AI",
        "window_title": "小臭玩AI",
        "input_locator": {},
        "response_locator": {},
        "pending": True,
        "enabled": True,
    }
    record.update(over)
    return record


class AsrNameCorrectionTests(unittest.TestCase):
    def test_corrects_single_homophone_against_real_candidate(self):
        self.assertEqual(
            voice.correct_asr_app_names("帮我打开小臭文AI", ["小臭玩AI"]),
            "帮我打开小臭玩AI",
        )

    def test_preserves_unrelated_prose_and_exact_names(self):
        self.assertEqual(
            voice.correct_asr_app_names("请写一篇文章", ["小臭玩AI"]),
            "请写一篇文章",
        )
        self.assertEqual(
            voice.correct_asr_app_names("写一篇关于小臭文AI的文章", ["小臭玩AI"]),
            "写一篇关于小臭文AI的文章",
        )
        self.assertEqual(
            voice.correct_asr_app_names("打开小臭玩AI", ["小臭玩AI"]),
            "打开小臭玩AI",
        )

    def test_does_not_guess_short_or_multi_character_names(self):
        self.assertEqual(voice.correct_asr_app_names("打开小文", ["小玩"]), "打开小文")
        self.assertEqual(
            voice.correct_asr_app_names("打开小臭文玩AI", ["小臭玩文AI"]),
            "打开小臭文玩AI",
        )

    def test_exact_name_wins_even_when_both_homophone_candidates_exist(self):
        names = ["小臭玩AI", "小臭文AI"]
        self.assertEqual(voice.correct_asr_app_names("打开小臭玩AI", names), "打开小臭玩AI")
        self.assertEqual(voice.correct_asr_app_names("打开小臭文AI", names), "打开小臭文AI")

    def test_preserves_quoted_and_rename_contexts(self):
        quoted = '请把“小臭文AI”改成“小臭玩AI”'
        self.assertEqual(voice.correct_asr_app_names(quoted, ["小臭玩AI"]), quoted)
        self.assertEqual(
            voice.correct_asr_app_names("请把 小臭文AI 改为 小臭玩AI", ["小臭玩AI"]),
            "请把 小臭文AI 改为 小臭玩AI",
        )
        self.assertEqual(
            voice.correct_asr_app_names("小臭文AI改名为小臭玩AI", ["小臭玩AI"]),
            "小臭文AI改名为小臭玩AI",
        )
        rename_and_open = "打开小臭文AI，然后把它改名为小臭玩AI"
        self.assertEqual(
            voice.correct_asr_app_names(rename_and_open, ["小臭玩AI"]),
            rename_and_open,
        )
        self.assertEqual(
            voice.correct_asr_app_names('他说“小臭文AI”，帮我打开小臭文AI', ["小臭玩AI"]),
            '他说“小臭文AI”，帮我打开小臭玩AI',
        )

    def test_voice_bar_emits_corrected_text(self):
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        bar = voice.VoiceBar({
            "pet": {"always_on_top": False},
            "system": {"enable_voice_input": True},
        })
        self.addCleanup(bar.deleteLater)
        bar.listening_mode = True
        bar._wake_command_timer.stop()
        received = []
        bar.transcript_ready.connect(received.append)
        try:
            bar._asr_turn = bar.turns.next()
            with patch("app.voice._local_gui_app_names", return_value=["小臭玩AI"]):
                bar._on_recognized("小伴小伴，帮我打开小臭文AI")
            self.assertEqual(received, ["帮我打开小臭玩AI"])
        finally:
            bar.shutdown()


class AsrPinyinFallbackTests(unittest.TestCase):
    """v0.70.0 L2：L1 同音字表没命中时的拼音编辑距离兜底。

    用 patch 固定拼音映射（不依赖真实 pypinyin 的具体读音表），只验证
    「编辑距离判定 + 候选分级」这套逻辑本身；真实中文读音的正确性交给
    pypinyin 这个库本身负责，不是这层要测的东西。
    """

    @staticmethod
    def _pinyin_map(mapping):
        def _fake_pinyin_of(text):
            return mapping.get(text)
        return patch("app.voice._pinyin_of", side_effect=_fake_pinyin_of)

    def test_l2_fires_only_when_l1_finds_nothing(self):
        # “维信”不在 L1 的文/玩同音字表里，L1 走不通，应该落到 L2。
        with self._pinyin_map({"微信": "weixin", "维信": "weixin"}):
            self.assertEqual(
                voice.correct_asr_app_names("帮我打开维信", ["微信"]),
                "帮我打开微信",
            )

    def test_l2_two_char_name_requires_exact_pinyin_match(self):
        # 2 字候选名收紧到编辑距离 0（必须拼音完全相同），不放宽到 1。
        with self._pinyin_map({"微信": "weixin", "灰信": "huixin"}):
            self.assertEqual(
                voice.correct_asr_app_names("帮我打开灰信", ["微信"]),
                "帮我打开灰信",
            )

    def test_l2_three_char_name_allows_distance_one(self):
        with self._pinyin_map({"小臭玩": "xiaochouwan", "小臭万": "xiaochouwan"}):
            self.assertEqual(
                voice.correct_asr_app_names("帮我打开小臭万", ["小臭玩"]),
                "帮我打开小臭玩",
            )

    def test_l2_ambiguous_candidates_not_replaced(self):
        # 同一位置两个不同候选名的拼音都在容忍范围内——不猜，保持原文。
        with self._pinyin_map({"微信": "weixin", "惟心": "weixin", "为信": "weixin"}):
            self.assertEqual(
                voice.correct_asr_app_names("帮我打开为信", ["微信", "惟心"]),
                "帮我打开为信",
            )

    def test_l2_respects_action_intent_boundary(self):
        with self._pinyin_map({"微信": "weixin", "维信": "weixin"}):
            self.assertEqual(
                voice.correct_asr_app_names("维信是什么软件", ["微信"]),
                "维信是什么软件",
            )

    def test_l2_respects_rename_context_boundary(self):
        with self._pinyin_map({"微信": "weixin", "维信": "weixin"}):
            self.assertEqual(
                voice.correct_asr_app_names("把维信改成微信", ["微信"]),
                "把维信改成微信",
            )

    def test_l2_respects_quoted_context_boundary(self):
        with self._pinyin_map({"微信": "weixin", "维信": "weixin"}):
            quoted = '他说“维信”，帮我打开维信'
            self.assertEqual(
                voice.correct_asr_app_names(quoted, ["微信"]),
                '他说“维信”，帮我打开微信',
            )

    def test_l1_still_takes_priority_over_l2(self):
        # L1（文/玩同音字）命中时，根本不应该触发 L2 的拼音计算路径。
        with patch("app.voice._pinyin_of") as mock_pinyin:
            self.assertEqual(
                voice.correct_asr_app_names("帮我打开小臭文AI", ["小臭玩AI"]),
                "帮我打开小臭玩AI",
            )
            mock_pinyin.assert_not_called()

    def test_l2_no_match_returns_original(self):
        with self._pinyin_map({"微信": "weixin", "抖音": "douyin"}):
            self.assertEqual(
                voice.correct_asr_app_names("帮我打开抖音", ["微信"]),
                "帮我打开抖音",
            )

    def test_edit_distance_helper(self):
        self.assertTrue(voice._edit_distance_le("weixin", "weixin", 1))
        self.assertTrue(voice._edit_distance_le("weixin", "weisin", 1))
        self.assertFalse(voice._edit_distance_le("weixin", "qq", 1))
        self.assertFalse(voice._edit_distance_le("weixin", "wexisn", 1))


class NamedAgentRecoveryPromptTests(unittest.TestCase):
    def test_missing_named_agent_triggers_scan_not_path_question(self):
        from app import ai_client
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("点名目标缺失恢复铁律", prompt)
        # v0.98.0：仍会调只读 agent_scan，但触发收紧为「明确点名+明确动作」，
        # 不再是任何情况下「立即调用」（单字「查」不得触发查名册）。
        self.assertIn("调用只读 agent_scan", prompt)
        self.assertIn("明确点名", prompt)
        self.assertIn("单字「查」不算", prompt)
        self.assertIn("不要索要 .exe/.lnk 路径", prompt)
        self.assertIn("不要改派 dsh", prompt)

    def test_open_only_is_distinct_from_fill_and_send(self):
        from app import ai_client
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("仅打开点名的 Agent", prompt)
        self.assertIn('mode="open"', prompt)
        self.assertIn("未入册也能仅打开", prompt)
        self.assertIn("不需要输入框 locator", prompt)


class OpenOnlyDelegateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(self._cleanup)
        self.reg = agent_registry.AgentRegistry(os.path.join(self.tmp, "agents.json"))
        self.reg.register(_gui_agent())
        self.calls = []
        self.candidate = {
            "name": "小臭玩AI", "channel": "gui", "app_name": "小臭玩AI",
            "source": "开始菜单/桌面快捷方式",
        }

    def _cleanup(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _client(self, candidates=None, opener=None, finder=None, filler=None):
        def default_opener(app):
            self.calls.append(("open", app))
            return "已启动"

        def default_finder(title):
            self.calls.append(("find", title))
            return 123

        def default_filler(task, locator, title):
            self.calls.append(("fill", task, locator, title))
            return {"filled": True}

        return dg.DelegateGuiClient(
            self.reg,
            opener=opener or default_opener,
            window_finder=finder or default_finder,
            filler=filler or default_filler,
            candidate_finder=lambda: list(candidates or []),
            sleep=lambda _seconds: None,
            window_wait=0.0,
        )

    def test_registered_pending_agent_can_open_without_locator(self):
        client = self._client()
        label, value = client.plan("xiao-chou", "", mode="open")
        self.assertIn("仅打开", label)
        self.assertNotIn("填写提示词", label)
        receipt = client.execute(value)
        self.assertTrue(receipt["opened"])
        self.assertTrue(receipt["window_found"])
        self.assertFalse(receipt["filled"])
        self.assertFalse(receipt["needs_manual_fill"])
        self.assertFalse(receipt["needs_manual_send"])
        self.assertTrue(receipt["ok"])
        self.assertEqual([call[0] for call in self.calls], ["open", "find"])
        ok, note = client.verify(value, receipt)
        self.assertTrue(ok)
        self.assertIn("未填词", note)

    def test_display_name_cannot_bypass_disabled_registry_record(self):
        self.reg.set_enabled("xiao-chou", False)
        client = self._client(candidates=[self.candidate])
        with self.assertRaises(PermissionError):
            client.plan("小臭玩AI", "", mode="open")

    def test_enabled_display_name_resolves_registered_record(self):
        client = self._client()
        _label, value = client.plan("小臭玩AI", "", mode="open")
        self.assertTrue(value["registered"])
        self.assertEqual(value["agent_id"], "xiao-chou")

    def test_legacy_confirmation_without_registered_field_still_works(self):
        self.reg.register(_gui_agent(pending=False, input_locator={"auto_id": "Prompt"}))
        client = self._client()
        _label, value = client.plan("xiao-chou", "写诗", mode="prompt")
        value.pop("registered")
        receipt = client.execute(value)
        self.assertTrue(receipt["filled"])
        self.assertEqual([call[0] for call in self.calls], ["open", "find", "fill"])

    def test_revalidate_rejects_registered_target_change(self):
        client = self._client()
        previous = dg.client()
        self.addCleanup(dg.configure, previous)
        dg.configure(client)
        _label, value = dg.validate("delegate_gui", {"agent": "xiao-chou", "mode": "open"})
        self.reg.register(_gui_agent(app_name="Notepad", window_title="Notepad"))
        with self.assertRaises(dg.DelegateGuiError):
            dg.revalidate("delegate_gui", value)
        self.assertEqual(self.calls, [])

    def test_execute_rechecks_registered_window_binding(self):
        client = self._client()
        _label, value = client.plan("xiao-chou", "", mode="open")
        self.reg.register(_gui_agent(window_title="Other Window"))
        with self.assertRaises(dg.DelegateGuiError):
            client.execute(value)
        self.assertEqual(self.calls, [])

    def test_execute_rechecks_registered_response_binding(self):
        client = self._client()
        _label, value = client.plan("xiao-chou", "", mode="open")
        self.reg.register(_gui_agent(
            response_locator={"auto_id": "OtherResponse"},
        ))
        with self.assertRaises(dg.DelegateGuiError):
            client.execute(value)
        self.assertEqual(self.calls, [])

    def test_scanned_launcher_is_pinned_against_target_swap(self):
        empty = agent_registry.AgentRegistry(os.path.join(self.tmp, "pinned.json"))
        candidate = dict(self.candidate, launcher=r"C:\Desktop\小臭玩AI.lnk")
        client = dg.DelegateGuiClient(
            empty, opener=lambda app: "ok", window_finder=lambda title: 123,
            candidate_finder=lambda: [candidate], window_wait=0.0,
        )
        _label, value = client.plan("小臭玩AI", "", mode="open")
        value["launcher"] = r"C:\Desktop\Notepad.lnk"
        with self.assertRaises(dg.DelegateGuiError):
            client.execute(value)

    def test_revalidate_rejects_scanned_launcher_swap_before_execution(self):
        empty = agent_registry.AgentRegistry(os.path.join(self.tmp, "swap.json"))
        candidate = dict(self.candidate, launcher=r"C:\Desktop\A.lnk")
        current = [candidate]
        calls = []
        client = dg.DelegateGuiClient(
            empty,
            opener=lambda app: calls.append(("open", app)) or "ok",
            window_finder=lambda title: 123,
            candidate_finder=lambda: list(current),
            window_wait=0.0,
        )
        previous = dg.client()
        self.addCleanup(dg.configure, previous)
        dg.configure(client)
        _label, value = dg.validate("delegate_gui", {"agent": "小臭玩AI", "mode": "open"})
        self.assertEqual(value["launcher"], r"C:\Desktop\A.lnk")
        current[0] = dict(candidate, launcher=r"C:\Desktop\B.lnk")
        with self.assertRaises(dg.DelegateGuiError):
            dg.revalidate("delegate_gui", value)
        self.assertEqual(calls, [])

    def test_unregistered_default_opener_requires_pinned_launcher(self):
        empty = agent_registry.AgentRegistry(os.path.join(self.tmp, "unpinned.json"))
        client = dg.DelegateGuiClient(
            empty, candidate_finder=lambda: [self.candidate], window_wait=0.0,
        )
        _label, value = client.plan("小臭玩AI", "", mode="open")
        with self.assertRaises(dg.DelegateGuiError):
            client.execute(value)

    def test_default_opener_rechecks_exact_scanned_launcher(self):
        from app import app_discovery
        client = dg.DelegateGuiClient(self.reg)
        with patch.object(app_discovery, "refresh") as refresh, \
             patch.object(app_discovery, "find_app", return_value=("小臭玩AI Tool", r"C:\Other\小臭玩AI.lnk")), \
             patch("app.actions.validate") as validate, \
             patch("app.actions.execute") as execute:
            with self.assertRaises(dg.DelegateGuiError):
                client._default_opener("小臭玩AI", r"C:\Desktop\小臭玩AI.lnk")
        refresh.assert_called_once_with()
        validate.assert_not_called()
        execute.assert_not_called()

    def test_unregistered_exact_scanned_candidate_can_open_without_registering(self):
        empty = agent_registry.AgentRegistry(os.path.join(self.tmp, "empty.json"))
        client = dg.DelegateGuiClient(
            empty,
            opener=lambda app: self.calls.append(("open", app)) or "ok",
            window_finder=lambda title: self.calls.append(("find", title)) or 123,
            filler=lambda *args: self.fail("仅打开绝不填词"),
            candidate_finder=lambda: [self.candidate],
            sleep=lambda _seconds: None,
            window_wait=0.0,
        )
        _label, value = client.plan("小臭玩AI", "", mode="open")
        self.assertFalse(value["registered"])
        receipt = client.execute(value)
        self.assertTrue(receipt["ok"])
        self.assertFalse(receipt["registered"])
        self.assertEqual(empty.list(), [])

    def test_unregistered_fuzzy_candidate_is_not_guessed(self):
        empty = agent_registry.AgentRegistry(os.path.join(self.tmp, "empty2.json"))
        client = dg.DelegateGuiClient(
            empty, candidate_finder=lambda: [self.candidate],
        )
        with self.assertRaises(dg.DelegateGuiError):
            client.plan("小臭文AI", "", mode="open")

    def test_prompt_mode_still_requires_registered_non_pending(self):
        client = self._client(candidates=[self.candidate])
        with self.assertRaises(PermissionError):
            client.plan("xiao-chou", "写诗", mode="prompt")
        with self.assertRaises(PermissionError):
            client.plan("小臭玩AI", "写诗", mode="prompt")

    def test_open_mode_rejects_nonempty_task(self):
        client = self._client()
        with self.assertRaises(dg.DelegateGuiError):
            client.plan("xiao-chou", "写诗", mode="open")

    def test_target_swap_cancels_before_opening(self):
        client = self._client()
        _label, value = client.plan("xiao-chou", "", mode="open")
        value["app_name"] = "notepad"
        with self.assertRaises(dg.DelegateGuiError):
            client.execute(value)
        self.assertEqual(self.calls, [])

    def test_missing_window_is_not_reported_as_verified_open(self):
        client = self._client(finder=lambda title: None)
        _label, value = client.plan("xiao-chou", "", mode="open")
        receipt = client.execute(value)
        self.assertTrue(receipt["opened"])
        self.assertFalse(receipt["window_found"])
        self.assertFalse(receipt["ok"])
        self.assertFalse(receipt["needs_manual_send"])
        ok, note = client.verify(value, receipt)
        self.assertFalse(ok)
        self.assertIn("窗口", note)


class OpenOnlyPermissionAndPresentationTests(unittest.TestCase):
    def _policy(self, **over):
        permissions = {
            "allow_delegate_gui": True,
            "allow_ui_fill": False,
            "ui_mode": "off",
        }
        permissions.update(over)
        return capabilities.policy_from_config({"permissions": permissions})

    def test_open_only_does_not_borrow_fill_permission(self):
        policy = self._policy()
        policy.check_toggle("delegate_gui", {"mode": "open"})
        policy.check("delegate_gui", {"mode": "open"})
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("delegate_gui", {"mode": "prompt"})
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check("delegate_gui", {"mode": "prompt"})

    def test_gui_delegate_switch_still_required_for_open_only(self):
        policy = self._policy(allow_delegate_gui=False)
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("delegate_gui", {"mode": "open"})
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check("delegate_gui", {"mode": "open"})

    def test_tool_spec_marks_task_optional_and_mode_explicit(self):
        spec = next(
            tool for tool in capabilities.tool_specs()
            if tool["function"]["name"] == "delegate_gui"
        )["function"]["parameters"]
        self.assertEqual(spec["required"], ["agent"])
        self.assertEqual(spec["properties"]["mode"]["enum"], ["prompt", "open"])

    def test_open_only_ledger_and_display_do_not_claim_manual_send(self):
        raw = {
            "agent_id": "scan-1", "agent_name": "小臭玩AI", "channel": "gui",
            "mode": "open", "registered": False, "opened": True,
            "window_found": True, "filled": False, "needs_manual_send": False,
            "needs_manual_fill": False, "ok": True, "message": "已打开小臭玩AI",
        }
        receipt = bp.delegate_ledger_receipt(raw)
        self.assertEqual(receipt["mode"], "open")
        self.assertFalse(receipt["needs_manual_send"])
        line = bp.receipt_display(receipt)
        self.assertIn("已打开", line)
        self.assertIn("仅打开", line)
        self.assertIn("未填词", line)
        self.assertIn("未发送", line)
        self.assertNotIn("派给", line)
        self.assertNotIn("待人工发送", line)
        self.assertNotIn("填不了", line)

    def test_open_acceptance_note_normalizes_mode(self):
        from app import ai_client
        note = ai_client.gui_acceptance_note({"mode": " OPEN "})
        self.assertIn("仅打开模式", note)
        self.assertIn("没有填词", note)
        self.assertNotIn("请你点发送", note)
        prompt_note = ai_client.gui_acceptance_note({"mode": " PROMPT "})
        self.assertIn("尚未发送", prompt_note)
        self.assertIn("请你点发送", prompt_note)


if __name__ == "__main__":
    unittest.main()
