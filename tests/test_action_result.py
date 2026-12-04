"""统一 ActionResult 契约判据（v0.13.0，架构审查阶段 0 第 2 条）。

改坏必红：
1. UI 字典 / 文件字典 / 字符串三类结果都归一化成 ActionResult；
2. verified=True/False/None 分别 → verified / failed / unverifiable，
   不再把"不知道"当成功（to_legacy 保持历史 unknown 防重放语义）；
3. fill_verified=False 降级为 failed，警告进文本与 verification_note；
4. 截图进 observation.image，绝不进 text；undo 凭据进 undo_receipt；
5. idempotency_key 稳定且参数变化会变；to_event 不落图片 base64；
6. 非法状态值被拒。
"""
import json
import unittest

from app.action_result import (
    ActionResult, idempotency_key, normalize_action_result,
)

_PNG = "data:image/png;base64," + "A" * 40


class NormalizeTests(unittest.TestCase):

    def test_ui_dict_normalized_full_contract(self):
        ar = normalize_action_result(
            "ui_fill",
            {"summary": "已填写", "window": {"title": "记事本"},
             "evidence": {"image": _PNG, "control": "Edit1"}, "fill_verified": True},
            verified=True, verification_note="读回一致",
        )
        self.assertEqual(ar.execution_status, "executed")
        self.assertEqual(ar.verification, "verified")
        self.assertTrue(ar.ok)
        self.assertEqual(ar.text, "已填写")
        self.assertEqual(ar.observation["image"], _PNG)
        self.assertEqual(ar.observation["window"], {"title": "记事本"})
        self.assertEqual(ar.observation["fill_verified"], True)
        self.assertNotIn("base64", ar.text, "截图 base64 绝不进结果文本")
        self.assertEqual(ar.verification_note, "读回一致")
        self.assertEqual(ar.to_legacy(), ("已填写", "completed", _PNG, None))

    def test_file_dict_normalized_undo_receipt(self):
        ar = normalize_action_result(
            "overwrite_text_file",
            {"message": "已覆盖 x.txt", "backup": "C:/bak/x.txt.bak-1"},
            verified=True,
        )
        self.assertEqual(ar.text, "已覆盖 x.txt")
        self.assertEqual(ar.undo_receipt, "C:/bak/x.txt.bak-1")
        self.assertIsNone(ar.image_url)
        self.assertEqual(ar.to_legacy()[3], "C:/bak/x.txt.bak-1")

    def test_plain_string_normalized(self):
        ar = normalize_action_result("open_app", "已打开记事本", verified=None)
        self.assertEqual(ar.text, "已打开记事本")
        self.assertEqual(ar.verification, "unverifiable")
        self.assertFalse(ar.ok)

    def test_verification_three_way_split(self):
        for verified, expected, legacy_status in [
            (True, "verified", "completed"),
            (False, "failed", "unknown"),
            (None, "unverifiable", "unknown"),
        ]:
            with self.subTest(verified=verified):
                ar = normalize_action_result("ui_click", "ok", verified=verified)
                self.assertEqual(ar.verification, expected)
                self.assertEqual(ar.to_legacy()[1], legacy_status)

    def test_unverifiable_never_reported_completed(self):
        """改坏必红：没有验证能力 ≠ 成功。"""
        ar = normalize_action_result("send_hotkey", "已发送", verified=None)
        self.assertNotEqual(ar.to_legacy()[1], "completed")
        self.assertFalse(ar.ok)

    def test_fill_verified_false_downgrades_and_warns(self):
        """改坏必红：读回不一致必须降级 + 警告，不得静默通过。"""
        ar = normalize_action_result(
            "ui_fill", {"summary": "已填写", "fill_verified": False}, verified=True)
        self.assertEqual(ar.verification, "failed")
        self.assertFalse(ar.ok)
        self.assertIn("读回验证不一致", ar.text)
        self.assertIn("读回验证不一致", ar.verification_note)
        self.assertEqual(ar.to_legacy()[1], "unknown")

    def test_fill_verified_none_note(self):
        ar = normalize_action_result(
            "ui_fill", {"summary": "已填写", "fill_verified": None}, verified=True)
        self.assertIn("目视核对", ar.verification_note)
        # v1.0.8（改判据不删判据）：原来这条只钉住 note，机器仍拿到 verified=True。
        # 读回失败就是没验证，必须降级——否则恢复时会把没验证的填写判成 skip。
        self.assertEqual(ar.verification, "unverifiable")
        self.assertFalse(ar.ok)

    def test_fill_verified_true_stays_verified_without_verify_flag(self):
        """改坏必红：读回一致是实测证据，verify 拿不到它也不能误降级真成功的填写。"""
        ar = normalize_action_result(
            "ui_fill", {"summary": "已填写", "fill_verified": True}, verified=None)
        self.assertEqual(ar.verification, "verified")
        self.assertTrue(ar.ok)

    def test_click_text_post_verify_false_is_unverifiable(self):
        """改坏必红：点后没认出期望文字 = 未确认，不能算成功。"""
        ar = normalize_action_result(
            "click_text_in_window",
            {"summary": "已点击", "verified": False, "verify_note": "画面没有变化"},
            verified=True,
        )
        self.assertEqual(ar.verification, "unverifiable")
        self.assertFalse(ar.ok)

    def test_click_text_post_verify_partial_is_unverifiable(self):
        """改坏必红：画面变了但没指定期望文字 = 弱核对，效果未定，不算成功。"""
        ar = normalize_action_result(
            "click_text_in_window",
            {"summary": "已点击", "verified": "partial", "verify_note": "文字有变化"},
            verified=True,
        )
        self.assertEqual(ar.verification, "unverifiable")

    def test_click_text_post_verify_true_is_verified(self):
        """点后复扫唯一命中期望文字 = 强核对，可以记 verified。"""
        ar = normalize_action_result(
            "click_text_in_window",
            {"summary": "已点击", "verified": True, "verify_note": "出现目标文字"},
            verified=None,
        )
        self.assertEqual(ar.verification, "verified")

    def test_other_action_opened_field_not_treated_as_chat_evidence(self):
        """改坏必红：opened 证据只属于会话动作，别误伤派单等带同名字段的结果。"""
        ar = normalize_action_result(
            "delegate_gui", {"summary": "已派单", "opened": False}, verified=True)
        self.assertEqual(ar.verification, "verified",
                         "非会话动作的 opened 字段不该被当成打开失败")

    def test_chat_not_opened_is_unverifiable(self):
        """改坏必红：标题栏没读到会话名 = 没确认打开，窗口还在也不算成功。"""
        ar = normalize_action_result(
            "open_chat_conversation",
            {"summary": "已点击会话", "opened": False, "title_note": "标题栏复核失败"},
            verified=True,
        )
        self.assertEqual(ar.verification, "unverifiable")
        self.assertFalse(ar.ok)

    def test_chat_opened_is_verified(self):
        """标题栏读回确认会话名 = 强证据，可以记 verified。"""
        ar = normalize_action_result(
            "open_chat_conversation",
            {"summary": "已打开会话", "opened": True, "title_note": "读到会话标题"},
            verified=None,
        )
        self.assertEqual(ar.verification, "verified")

    def test_delegate_receipt_carries_stdout_and_status(self):
        """P0-1：派单回执的真实 stdout/退出码必须进文本与 observation，不能只剩一句话。"""
        receipt = {
            "message": "派单给 dsh 完成（退出码 0）",
            "agent_id": "dsh", "agent_name": "dsh", "exit_code": 0,
            "timed_out": False, "cancelled": False, "ok": True,
            "stdout": "统计结果：42 个文件", "stderr": "",
            "stdout_truncated": False, "stderr_truncated": False,
        }
        ar = normalize_action_result("delegate_cli", receipt, verified=True)
        self.assertIn("统计结果：42 个文件", ar.text)
        self.assertIn("stdout:", ar.text)
        self.assertEqual(ar.observation["exit_code"], 0)
        self.assertEqual(ar.observation["agent_id"], "dsh")
        self.assertFalse(ar.observation["timed_out"])
        self.assertTrue(ar.ok)

    def test_delegate_failure_receipt_carries_stderr_and_exit_code(self):
        receipt = {
            "message": "派单给 dsh 完成（退出码 1）",
            "agent_id": "dsh", "exit_code": 1,
            "timed_out": False, "cancelled": False, "ok": False,
            "stdout": "", "stderr": "出错了：磁盘满",
        }
        ar = normalize_action_result("delegate_cli", receipt, verified=False)
        self.assertIn("出错了：磁盘满", ar.text)
        self.assertEqual(ar.observation["exit_code"], 1)
        self.assertFalse(ar.ok)

    def test_file_message_dict_not_treated_as_delegate(self):
        """文件写入字典（message+backup）不含 exit_code/stdout，归一化行为不变。"""
        ar = normalize_action_result(
            "overwrite_text_file", {"message": "已覆盖 x.txt", "backup": "b.bak"},
            verified=True)
        self.assertEqual(ar.text, "已覆盖 x.txt")
        self.assertEqual(ar.observation, {})
        self.assertEqual(ar.undo_receipt, "b.bak")


class ContractIntegrityTests(unittest.TestCase):

    def test_idempotency_key_stable_and_sensitive(self):
        k1 = idempotency_key("overwrite_text_file", {"path": "a.txt", "content": "x"})
        k2 = idempotency_key("overwrite_text_file", {"content": "x", "path": "a.txt"})
        k3 = idempotency_key("overwrite_text_file", {"path": "a.txt", "content": "y"})
        self.assertEqual(k1, k2, "键顺序不应影响幂等键")
        self.assertNotEqual(k1, k3, "参数变化必须改变幂等键")
        self.assertEqual(len(k1), 16)

    def test_event_has_no_image_base64(self):
        ar = normalize_action_result(
            "ui_click", {"summary": "点击", "evidence": {"image": _PNG}}, verified=True)
        event = ar.to_event()
        self.assertFalse(event["has_image"] is False)
        self.assertNotIn("image", event["observation"])
        self.assertNotIn(_PNG, json.dumps(event))

    def test_duration_and_timestamps(self):
        ar = ActionResult("open_app", "ok", verification="verified",
                          started_at=100.0, finished_at=100.25,
                          idempotency_key="abc")
        self.assertAlmostEqual(ar.duration_ms, 250.0)
        self.assertEqual(ar.idempotency_key, "abc")

    def test_invalid_status_rejected(self):
        with self.assertRaises(ValueError):
            ActionResult("x", "y", execution_status="maybe")
        with self.assertRaises(ValueError):
            ActionResult("x", "y", verification="perhaps")


class McpTimeoutStateTests(unittest.TestCase):
    """v1.0.9：MCP 超时的「结果未知」必须进 UI 文本、observation 与 Agent note。

    审核报告 P2：超时后远端可能仍完成。状态机本来就对（unverifiable → reobserve、
    不自动重放），缺的是把这件事说清楚、且让机器也能读到。
    """

    def _err(self, name="mcp__srv__delete_file", **kw):
        raw = {
            "ok": False,
            "error": (
                "MCP server 调用超时（20s）：请求可能已提交，远端仍可能完成；"
                "不要直接重试，先核对结果"
            ),
            "timeout": True,
        }
        raw.update(kw)
        return normalize_action_result(
            name, raw, verified=None,
            verification_note="外部 MCP 工具无本地验证手段，以调用返回为准",
        )

    def test_timeout_carries_unknown_state_into_text_observation_and_note(self):
        ar = self._err(hint="http_timeout")
        self.assertEqual(ar.verification, "unverifiable")
        self.assertEqual(ar.to_legacy()[1], "unknown")  # 绝不报 completed
        self.assertIn("请求可能已提交", ar.text)
        self.assertIn("结果未知", ar.text)
        self.assertIn("不要直接重试", ar.text)
        self.assertIs(ar.observation["timeout"], True)
        self.assertIs(ar.observation["ok"], False)
        self.assertEqual(ar.observation["hint"], "http_timeout")
        self.assertIn("结果未知", ar.verification_note)
        self.assertIs(ar.to_event()["observation"]["timeout"], True)

    def test_non_timeout_mcp_error_has_no_unknown_warning(self):
        """普通错误（参数错等）不该喊「结果未知」——没发起请求就别吓人。"""
        ar = normalize_action_result(
            "mcp__srv__x", {"ok": False, "error": "参数错误"}, verified=None)
        self.assertEqual(ar.text, "参数错误")
        self.assertNotIn("结果未知", ar.text)
        self.assertEqual(ar.verification, "unverifiable")
        self.assertNotIn("timeout", ar.observation)

    def test_non_mcp_dict_still_json_dumped(self):
        """限定动作名：别的工具返回的 ok/error 字段不能被改写成 MCP 文案。"""
        ar = self._err(name="delegate_cli")
        self.assertTrue(ar.text.startswith("{"))
        self.assertNotIn("结果未知", ar.text)

    def test_unverifiable_mcp_result_not_skipped_on_recovery(self):
        """超时步骤恢复时只能 reobserve，绝不能当成功跳过。"""
        from app.agent_runtime import _advice_from_state
        advice = _advice_from_state(
            [{"source_index": 0, "tool": "mcp__srv__delete_file"}],
            {0: "idem-key"},
            {0: {"execution_status": "executed", "verification": "unverifiable"}},
            {},
        )
        self.assertEqual(advice[0]["action"], "reobserve")


if __name__ == "__main__":
    unittest.main()
