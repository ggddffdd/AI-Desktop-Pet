"""v0.66.0 阶段2第九包：DISM 组件存储只读扫描双向判据。

零参数提权任务（照 sfc_verify）：命令写死 dism /Online /Cleanup-Image /ScanHealth，
绝不 /RestoreHealth（红区）；不解读退出码、只转述原始输出；高风险 + allow 开关默认关。
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, elevation, maintenance  # noqa: E402
from app.brain import prompts  # noqa: E402


class DismElevationTests(unittest.TestCase):
    """零参数提权白名单：命令写死固定四段、无参数、绝不 RestoreHealth。"""

    def test_job_command_is_fixed_readonly_scan(self):
        self.assertEqual(
            elevation.job_command("dism_scanhealth"),
            (("dism", "/Online", "/Cleanup-Image", "/ScanHealth"),),
        )

    def test_no_restorehealth_anywhere_in_commands(self):
        for job, steps in elevation.ELEVATED_JOBS.items():
            for step in steps:
                for part in step:
                    self.assertNotIn("RestoreHealth", str(part), job)

    def test_job_command_ignores_params(self):
        # 零参数任务忽略 param——调用方塞什么都进不了命令
        self.assertEqual(
            elevation.job_command("dism_scanhealth", "/RestoreHealth"),
            (("dism", "/Online", "/Cleanup-Image", "/ScanHealth"),),
        )

    def test_dism_scan_high_risk_and_needs_elevation(self):
        self.assertTrue(elevation.action_needs_elevation("dism_scan"))
        self.assertTrue(capabilities.is_high_risk("dism_scan"))

    def test_zero_param_and_parameterized_jobs_disjoint(self):
        self.assertFalse(set(elevation.ELEVATED_JOBS) & set(elevation.PARAMETERIZED_JOBS))


class DismMaintenanceTests(unittest.TestCase):
    """四件套：validate/revalidate 映射任务名、execute 转述输出、verify 不解读。"""

    def test_validate_maps_to_task_name(self):
        label, value = maintenance.validate("dism_scan", {})
        self.assertEqual(value, "dism_scanhealth")
        self.assertIn("DISM", label)

    def test_validate_rejects_non_dict(self):
        for bad in ([], None, "scan", 123):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    maintenance.validate("dism_scan", bad)

    def test_revalidate_stable(self):
        label, value = maintenance.revalidate("dism_scan", "dism_scanhealth")
        self.assertEqual(value, "dism_scanhealth")

    def _result(self, rc=0, output="组件存储未损坏"):
        return {
            "job": "dism_scanhealth", "elevated": True,
            "steps": [{"returncode": rc, "output": output}],
        }

    def test_execute_relays_raw_output(self):
        with patch.object(elevation, "run_elevated", return_value=self._result()) as run:
            msg = maintenance.execute("dism_scan", "dism_scanhealth")
        run.assert_called_once_with("dism_scanhealth", timeout=630.0)
        self.assertIn("组件存储未损坏", msg)
        self.assertIn("退出码 0", msg)

    def test_execute_reject_nonzero_output_too(self):
        # 和 sfc 一样：非零退出码也如实转述，不自己判定"损坏/正常"
        with patch.object(elevation, "run_elevated",
                          return_value=self._result(rc=1, output="发现损坏")):
            msg = maintenance.execute("dism_scan", "dism_scanhealth")
        self.assertIn("发现损坏", msg)
        self.assertIn("退出码 1", msg)

    def test_execute_missing_record_rejected(self):
        with patch.object(elevation, "run_elevated",
                          return_value={"job": "dism_scanhealth", "steps": []}):
            with self.assertRaises(RuntimeError):
                maintenance.execute("dism_scan", "dism_scanhealth")

    def test_execute_propagates_cancellation(self):
        with patch.object(elevation, "run_elevated",
                          side_effect=elevation.ElevationCancelled("no")):
            with self.assertRaises(elevation.ElevationCancelled):
                maintenance.execute("dism_scan", "dism_scanhealth")

    def test_verify_does_not_guess_and_refuses_restorehealth(self):
        verified, note = maintenance.verify("dism_scan", "dism_scanhealth")
        self.assertIsNone(verified)
        self.assertIn("不做自动判断", note)
        self.assertIn("不代做", note)


class DismCapabilityTests(unittest.TestCase):
    """权限闸、工具面、提示词：默认关、可配置、绝不提 RestoreHealth 代做。"""

    def test_toggle_default_off_and_configurable(self):
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.policy_from_config({}).check_toggle("dism_scan", {})
        policy = capabilities.policy_from_config({"permissions": {"allow_dism_scan": True}})
        policy.check_toggle("dism_scan", {})

    def test_tool_spec_has_no_params(self):
        cap = capabilities.registry().get("dism_scan")
        self.assertEqual(cap.tool["function"]["parameters"]["properties"], {})
        self.assertFalse(cap.tool["function"]["parameters"]["additionalProperties"])

    def test_high_risk_never_exempt(self):
        self.assertIn("dism_scan", capabilities.high_risk_names())

    def test_scope_label_is_dism(self):
        scope = capabilities.scope_label("dism_scan", "dism_scanhealth")
        self.assertIn("dism", scope)

    def test_label_and_prompt_guidance(self):
        self.assertEqual(prompts.TOOL_LABELS.get("dism_scan"), "DISM 组件存储扫描")
        self.assertIn("dism_scan", prompts.SYSTEM_PROMPT)

    def test_prompt_explicitly_forbids_restorehealth(self):
        # 精确锚定"绝不执行 /RestoreHealth"这条红线，不能只查泛泛的"不代做"——
        # 否则把"绝不"改成"可以"仍绿（变异假绿）。
        self.assertIn("绝不执行 /RestoreHealth", prompts.SYSTEM_PROMPT)

    def test_side_effect_tool(self):
        self.assertIn("dism_scan", prompts.SIDE_EFFECT_TOOLS)


if __name__ == "__main__":
    unittest.main()
