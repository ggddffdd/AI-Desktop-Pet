"""v0.69.0：清空回收站（原生 Shell API 调用 + 提权 + 高风险 + 不可撤销）判据。

和项目里所有「delete 一律走回收站（send2trash），不直删」的既有铁律不同——
这个动作清掉的正是那条退路本身，没有「回收站的回收站」。判据重点守住：
①确认框文案必须带具体数字（不能是空泛的「确定要清空吗」）；
②执行后必须用回读核对真的清空了，不能凭 API 调用没报错就断言成功；
③不接入 UNDOABLE_ACTIONS（这是真实的不可逆操作，不该假装可以撤销）。
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import actions, capabilities, elevation, maintenance  # noqa: E402


class QueryRecycleBinTests(unittest.TestCase):
    """只读查询：成功/失败两种结果都要如实返回，不能在失败时假装是空的。

    注：真正填充 SHQUERYRBINFO 输出参数（i64Size/i64NumItems）这部分依赖
    ctypes 的 byref 传出语义，属于需要真机验证的系统调用细节，不在这里用
    mock 猜测其内部实现——这里只测 HRESULT 非零/异常两种失败路径的判定逻辑，
    这是本函数自己写的、不依赖 ctypes 内部结构的部分。
    """

    def test_query_nonzero_hresult_does_not_claim_empty(self):
        with patch("ctypes.windll.shell32.SHQueryRecycleBinW", return_value=0x80070002):
            info = elevation.query_recycle_bin()
        self.assertFalse(info["ok"])
        self.assertIn("reason", info)
        self.assertNotIn("items", info)

    def test_query_exception_does_not_raise(self):
        with patch("ctypes.windll.shell32.SHQueryRecycleBinW", side_effect=OSError("boom")):
            info = elevation.query_recycle_bin()
        self.assertFalse(info["ok"])
        self.assertIn("boom", info["reason"])


class NativeCallJobRegistryTests(unittest.TestCase):
    """白名单接线：job_command/validate_result_path 都要认得这个新任务类别。"""

    def test_in_native_call_jobs(self):
        self.assertIn("empty_recycle_bin", elevation.NATIVE_CALL_JOBS)

    def test_job_command_returns_empty_no_argv(self):
        # 零参数任务，不拼 argv——和 FILE_WRITE_JOBS 一样不经过命令行。
        self.assertEqual(elevation.job_command("empty_recycle_bin", None), ())

    def test_validate_result_path_accepts_native_call_job(self):
        import tempfile
        import time as _time
        with tempfile.TemporaryDirectory() as tmp:
            directory, token, result_path = elevation.create_request(
                "empty_recycle_bin", directory=tmp
            )
            token2, param = elevation.validate_result_path(
                result_path, "empty_recycle_bin", directory=tmp, now=_time.time()
            )
        self.assertEqual(token, token2)
        self.assertIsNone(param)

    def test_in_elevated_actions(self):
        self.assertIn("empty_recycle_bin", elevation.ELEVATED_ACTIONS)


class RunEmptyRecycleBinTests(unittest.TestCase):
    """执行分支：核对标准是「清空后回读项目数为 0」，不是调用返回码本身。"""

    def _patch_query(self, sequence):
        """依次返回 sequence 里的结果：第一次调用是 before，第二次是 after。"""
        it = iter(sequence)
        return patch("app.elevation.query_recycle_bin", side_effect=lambda *a, **k: next(it))

    def test_success_when_after_is_truly_empty(self):
        before = {"ok": True, "items": 5, "bytes": 2048}
        after = {"ok": True, "items": 0, "bytes": 0}
        with self._patch_query([before, after]), \
             patch("ctypes.windll.shell32.SHEmptyRecycleBinW", return_value=0):
            result = elevation._run_empty_recycle_bin("empty_recycle_bin", None)
        self.assertTrue(result["ok"])
        self.assertEqual(result["before"], before)
        self.assertEqual(result["after"], after)

    def test_already_empty_s_false_still_ok(self):
        # S_FALSE(1)：回收站本来就是空的，Windows 当作成功，不是错误。
        before = {"ok": True, "items": 0, "bytes": 0}
        after = {"ok": True, "items": 0, "bytes": 0}
        with self._patch_query([before, after]), \
             patch("ctypes.windll.shell32.SHEmptyRecycleBinW", return_value=1):
            result = elevation._run_empty_recycle_bin("empty_recycle_bin", None)
        self.assertTrue(result["ok"])

    def test_not_ok_when_after_still_has_items(self):
        # 调用返回码是 0（没报错），但回读发现还有东西——这不能算成功。
        # 这是本测试守住的核心不变量：ok 由 after 的真实状态决定，不是调用码。
        before = {"ok": True, "items": 5, "bytes": 2048}
        after = {"ok": True, "items": 2, "bytes": 512}
        with self._patch_query([before, after]), \
             patch("ctypes.windll.shell32.SHEmptyRecycleBinW", return_value=0):
            result = elevation._run_empty_recycle_bin("empty_recycle_bin", None)
        self.assertFalse(result["ok"])

    def test_not_ok_when_after_query_fails(self):
        # 清空后查不到状态——没法确认，不能算成功。
        before = {"ok": True, "items": 5, "bytes": 2048}
        after = {"ok": False, "reason": "denied"}
        with self._patch_query([before, after]), \
             patch("ctypes.windll.shell32.SHEmptyRecycleBinW", return_value=0):
            result = elevation._run_empty_recycle_bin("empty_recycle_bin", None)
        self.assertFalse(result["ok"])

    def test_not_ok_on_bad_hresult(self):
        before = {"ok": True, "items": 5, "bytes": 2048}
        with self._patch_query([before, {"ok": True, "items": 5, "bytes": 2048}]), \
             patch("ctypes.windll.shell32.SHEmptyRecycleBinW", return_value=0x80070005):
            result = elevation._run_empty_recycle_bin("empty_recycle_bin", None)
        self.assertFalse(result["ok"])

    def test_api_exception_does_not_raise(self):
        before = {"ok": True, "items": 5, "bytes": 2048}
        with self._patch_query([before]), \
             patch("ctypes.windll.shell32.SHEmptyRecycleBinW", side_effect=OSError("boom")):
            result = elevation._run_empty_recycle_bin("empty_recycle_bin", None)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["after"])


class MaintenanceFourPieceTests(unittest.TestCase):
    """四件套：确认框带具体数字、执行诚实转述、verify 独立复核。"""

    def test_validate_includes_concrete_numbers(self):
        with patch("app.elevation.query_recycle_bin",
                   return_value={"ok": True, "items": 7, "bytes": 10 * 1024 * 1024}):
            label, value = maintenance.validate("empty_recycle_bin", {})
        self.assertIn("7", label)
        self.assertIn("无法恢复", label)
        self.assertEqual(value, "empty_recycle_bin")

    def test_validate_degrades_when_query_fails(self):
        # 查不到具体数字也不阻断确认，但要如实说明查不到，不能假装是 0。
        with patch("app.elevation.query_recycle_bin",
                   return_value={"ok": False, "reason": "denied"}):
            label, value = maintenance.validate("empty_recycle_bin", {})
        self.assertIn("没能查到", label)

    def test_execute_reports_before_after(self):
        fake_result = {
            "job": "empty_recycle_bin", "ok": True,
            "steps": [{"command": "x", "returncode": 0, "output": "ok"}],
            "elevated": True,
            "before": {"items": 5, "bytes": 1024 * 1024},
            "after": {"items": 0, "bytes": 0},
        }
        with patch("app.elevation.run_elevated", return_value=fake_result):
            summary = maintenance.execute("empty_recycle_bin", "empty_recycle_bin")
        self.assertIn("5", summary)
        self.assertIn("管理员权限", summary)

    def test_execute_raises_when_not_confirmed_empty(self):
        fake_result = {
            "job": "empty_recycle_bin", "ok": False,
            "steps": [{"command": "x", "returncode": 0, "output": "清空后仍有 2 项"}],
            "elevated": True,
            "before": {"items": 5, "bytes": 1024}, "after": {"items": 2, "bytes": 512},
        }
        with patch("app.elevation.run_elevated", return_value=fake_result):
            with self.assertRaises(RuntimeError):
                maintenance.execute("empty_recycle_bin", "empty_recycle_bin")

    def test_execute_propagates_cancellation(self):
        with patch("app.elevation.run_elevated", side_effect=elevation.ElevationCancelled()):
            with self.assertRaises(elevation.ElevationCancelled):
                maintenance.execute("empty_recycle_bin", "empty_recycle_bin")

    def test_verify_checks_independently(self):
        with patch("app.elevation.query_recycle_bin",
                   return_value={"ok": True, "items": 0, "bytes": 0}):
            verified, note = maintenance.verify("empty_recycle_bin", "empty_recycle_bin")
        self.assertTrue(verified)

    def test_verify_flags_when_not_actually_empty(self):
        with patch("app.elevation.query_recycle_bin",
                   return_value={"ok": True, "items": 3, "bytes": 999}):
            verified, note = maintenance.verify("empty_recycle_bin", "empty_recycle_bin")
        self.assertFalse(verified)
        self.assertIn("3", note)

    def test_verify_unknown_when_query_fails(self):
        with patch("app.elevation.query_recycle_bin",
                   return_value={"ok": False, "reason": "denied"}):
            verified, note = maintenance.verify("empty_recycle_bin", "empty_recycle_bin")
        self.assertIsNone(verified)


class PermissionGateTests(unittest.TestCase):
    """权限闸：默认关闭，auto 档不豁免（高风险动作的通用约束）。"""

    def test_denied_by_default(self):
        # PermissionPolicy 是 dataclass，allowed_apps 是唯一无默认值的必填字段
        # （管 open_app/focus_app，与 check_toggle 测的权限无关）；这里显式传
        # 空集构造，不是在验证 allowed_apps 本身。
        policy = capabilities.PermissionPolicy(allowed_apps=frozenset())
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("empty_recycle_bin")

    def test_allowed_when_permission_set(self):
        policy = capabilities.policy_from_config(
            {"permissions": {"allow_empty_recycle_bin": True}}
        )
        policy.check_toggle("empty_recycle_bin")  # 不抛即通过

    def test_is_high_risk(self):
        self.assertIn("empty_recycle_bin", capabilities.high_risk_names())

    def test_not_undoable(self):
        # 真实不可逆操作：不该出现在可撤销动作集合里，不该假装能撤销。
        self.assertNotIn("empty_recycle_bin", actions.UNDOABLE_ACTIONS)


class IntentGuidanceTests(unittest.TestCase):
    """提示词铁律：「回收站」优先按系统功能词理解，不被相似历史项目名带偏。

    真机反馈：用户说「清空回收站」时，模型联想到一个历史项目「星空回收站」产生
    歧义反问（未误执行，安全行为正确，但体验不好）。这条铁律定优先级：系统
    功能词优先直连 empty_recycle_bin；真有歧义要确认时，给判断依据，不是甩一堆
    选项让用户自己选。
    """

    def test_recycle_bin_intent_rule_present(self):
        from app import ai_client
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("清空回收站意图识别铁律", prompt)
        self.assertIn("直接走 empty_recycle_bin", prompt)
        self.assertIn("不是在找一个同名的东西", prompt)


if __name__ == "__main__":
    unittest.main()
