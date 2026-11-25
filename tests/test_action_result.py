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


if __name__ == "__main__":
    unittest.main()
