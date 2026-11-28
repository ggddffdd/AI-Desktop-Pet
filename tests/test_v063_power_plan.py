"""v0.63.0 阶段2第六包：电源计划管理（只读诊断 + 提权切换）双向判据。

只读 get_power_plan_report 走 environment.py（普通权限、逐项降级、可注入 runner）；
提权 set_power_plan 走 maintenance + elevation 参数化白名单（语义关键词→内置 GUID，
GUID 精确白名单二次校验，执行后只读回读核对）。两条路径职责分开，互不提供对方的出口。
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, elevation, environment, maintenance  # noqa: E402
from app.brain import prompts  # noqa: E402

BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
SAVER = "a1841308-3541-4fab-bc81-f71556f20b4a"


class PowerPlanParsingTests(unittest.TestCase):
    """environment 的三个纯解析函数：中英文兼容、失败返回 None、不伪造结论。"""

    def test_parse_active_chinese(self):
        text = "电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡)\n"
        self.assertEqual(
            environment._parse_powercfg_active(text),
            {"guid": BALANCED, "name": "平衡"},
        )

    def test_parse_active_english(self):
        text = "Power Scheme GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (High performance)\n"
        parsed = environment._parse_powercfg_active(text)
        self.assertEqual(parsed["guid"], HIGH)
        self.assertEqual(parsed["name"], "High performance")

    def test_parse_active_returns_none_on_garbage(self):
        for bad in ("", None, "no guid here", 123):
            with self.subTest(bad=bad):
                self.assertIsNone(environment._parse_powercfg_active(bad))

    def test_parse_list_chinese_with_active_mark(self):
        # 真实格式（真机核过）：GUID 在前、名字在圆括号里、活动 * 在行尾。
        text = (
            "现有电源使用方案 (* Active)\n-----------------------------------\n"
            f"电源方案 GUID: {BALANCED}  (平衡) *\n"
            f"电源方案 GUID: {HIGH}  (高性能)\n"
        )
        plans = environment._parse_powercfg_list(text)
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0], {"name": "平衡", "guid": BALANCED, "active": True})
        self.assertEqual(plans[1], {"name": "高性能", "guid": HIGH, "active": False})

    def test_parse_list_english(self):
        text = f"Power Scheme GUID: {HIGH}  (High performance) *\n"
        plans = environment._parse_powercfg_list(text)
        self.assertEqual(plans, [{"name": "High performance", "guid": HIGH, "active": True}])

    def test_parse_sleep_timeout_chinese_hex(self):
        text = "当前交流电源设置索引: 0x00000000\n当前直流电源设置索引: 0x000003c0\n"
        parsed = environment._parse_powercfg_sleep_timeout(text)
        self.assertEqual(parsed["ac_minutes"], 0)    # 0 = 从不
        self.assertEqual(parsed["dc_minutes"], 960)  # 0x3c0 = 960

    def test_parse_sleep_timeout_english(self):
        text = "Current AC Power Setting Index: 0x0000001e\nCurrent DC Power Setting Index: 0x0000000a\n"
        parsed = environment._parse_powercfg_sleep_timeout(text)
        self.assertEqual(parsed["ac_minutes"], 30)
        self.assertEqual(parsed["dc_minutes"], 10)

    def test_parse_sleep_timeout_returns_none_when_missing(self):
        self.assertIsNone(environment._parse_powercfg_sleep_timeout("random text"))
        self.assertIsNone(environment._parse_powercfg_sleep_timeout(""))


class PowerPlanReportTests(unittest.TestCase):
    """报告函数逐项降级：单项失败不影响其它项，绝不说成『没有计划/设置正常』。"""

    def test_report_with_injected_runner(self):
        outputs = {
            "/getactivescheme": f"电源方案 GUID: {BALANCED}  (平衡)\n",
            "/list": f"电源方案 GUID: {BALANCED}  (平衡) *\n电源方案 GUID: {HIGH}  (高性能)\n",
            "/query": "当前交流电源设置索引: 0x0000001e\n当前直流电源设置索引: 0x0000000a\n",
        }

        def runner(argv):
            if "/getactivescheme" in argv:
                return outputs["/getactivescheme"]
            if "/list" in argv:
                return outputs["/list"]
            return outputs["/query"]

        report = environment.power_plan_report(runner=runner)
        self.assertFalse(report["unavailable"])
        self.assertEqual(report["active"]["guid"], BALANCED)
        self.assertEqual(len(report["plans"]), 2)
        self.assertEqual(report["sleep_timeout"]["ac_minutes"], 30)

    def test_report_partial_failure_keeps_other_items(self):
        def runner(argv):
            if "/getactivescheme" in argv:
                raise RuntimeError("命令失败")
            if "/list" in argv:
                return f"电源方案 GUID: {BALANCED}  (平衡) *\n"
            return "no sleep info"

        report = environment.power_plan_report(runner=runner)
        self.assertIsNone(report["active"])
        self.assertEqual(len(report["plans"]), 1)
        self.assertIsNone(report["sleep_timeout"])
        self.assertTrue(report["errors"])  # 失败如实记录，不伪造

    def test_report_all_unavailable_flag(self):
        def runner(argv):
            raise RuntimeError("全部失败")

        report = environment.power_plan_report(runner=runner)
        self.assertTrue(report["unavailable"])
        self.assertIsNone(report["active"])
        self.assertIsNone(report["plans"])


class PowerPlanElevationTests(unittest.TestCase):
    """elevation 参数化白名单：只认三个内置 GUID，任意 GUID/命令被拒。"""

    def test_valid_builtin_guids_accepted(self):
        for guid in (BALANCED, HIGH, SAVER):
            with self.subTest(guid=guid):
                self.assertTrue(elevation._valid_power_plan_guid(guid))

    def test_case_insensitive_and_whitespace(self):
        self.assertTrue(elevation._valid_power_plan_guid("  " + BALANCED.upper() + "  "))

    def test_arbitrary_guid_rejected(self):
        for bad in (
            "00000000-0000-0000-0000-000000000000",
            "381b4222-f694-41f0-9685-ff5bb260df2f",  # 末位改动
            "", None, 123, "powercfg /setactive " + BALANCED,
            "381b4222-f694-41f0-9685-ff5bb260df2e; calc",
        ):
            with self.subTest(bad=bad):
                self.assertFalse(elevation._valid_power_plan_guid(bad))

    def test_job_command_builds_fixed_command(self):
        self.assertEqual(
            elevation.job_command("set_power_plan", HIGH),
            (("powercfg", "/setactive", HIGH),),
        )

    def test_job_command_rejects_bad_guid(self):
        with self.assertRaises(ValueError):
            elevation.job_command("set_power_plan", "00000000-0000-0000-0000-000000000000")

    def test_set_power_plan_high_risk_and_needs_elevation(self):
        self.assertTrue(elevation.action_needs_elevation("set_power_plan"))
        self.assertTrue(capabilities.is_high_risk("set_power_plan"))


class PowerPlanMaintenanceTests(unittest.TestCase):
    """maintenance 四件套：关键词映射、revalidate、执行回读核对、verify 诚实。"""

    def test_validate_accepts_all_keywords_and_chinese_aliases(self):
        expected = {
            "balanced": BALANCED, "平衡": BALANCED,
            "high": HIGH, "高性能": HIGH,
            "power_saver": SAVER, "节能": SAVER,
        }
        for keyword, guid in expected.items():
            with self.subTest(keyword=keyword):
                label, value = maintenance.validate("set_power_plan", {"plan": keyword})
                self.assertEqual(value, guid)
                self.assertIn("切换电源计划", label)

    def test_validate_rejects_arbitrary_guid_and_command(self):
        for bad in (
            {"plan": BALANCED}, {"plan": "shutdown -s"}, {"plan": ""},
            {"plan": 123}, {}, [], None,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    maintenance.validate("set_power_plan", bad)

    def test_revalidate_accepts_whitelisted_guid(self):
        label, value = maintenance.revalidate("set_power_plan", HIGH)
        self.assertEqual(value, HIGH)
        self.assertIn("切换电源计划", label)

    def test_revalidate_rejects_tampered_guid(self):
        with self.assertRaises(ValueError):
            maintenance.revalidate("set_power_plan", "00000000-0000-0000-0000-000000000000")

    def test_execute_verifies_active_plan_by_readback(self):
        fake_result = {
            "job": "set_power_plan", "elevated": True,
            "steps": [{"returncode": 0, "output": "OK"}],
        }
        with patch.object(elevation, "run_elevated", return_value=fake_result) as run, \
             patch("app.environment.power_plan_report", return_value={
                 "active": {"guid": HIGH, "name": "High performance"},
             }):
            message = maintenance.execute("set_power_plan", HIGH)
        run.assert_called_once_with("set_power_plan", param=HIGH, timeout=90.0)
        self.assertIn("回读核对通过", message)

    def test_execute_honest_when_readback_mismatch(self):
        fake_result = {
            "job": "set_power_plan", "elevated": True,
            "steps": [{"returncode": 0, "output": "OK"}],
        }
        with patch.object(elevation, "run_elevated", return_value=fake_result), \
             patch("app.environment.power_plan_report", return_value={
                 "active": {"guid": BALANCED, "name": "平衡"},
             }):
            message = maintenance.execute("set_power_plan", HIGH)
        self.assertIn("未能确认", message)
        self.assertIn("复查", message)

    def test_execute_raises_on_nonzero_returncode(self):
        fake_result = {
            "job": "set_power_plan", "elevated": True,
            "steps": [{"returncode": 1, "output": "Unable to set active plan"}],
        }
        with patch.object(elevation, "run_elevated", return_value=fake_result):
            with self.assertRaises(RuntimeError):
                maintenance.execute("set_power_plan", HIGH)

    def test_execute_propagates_cancellation(self):
        with patch.object(elevation, "run_elevated",
                          side_effect=elevation.ElevationCancelled("no")):
            with self.assertRaises(elevation.ElevationCancelled):
                maintenance.execute("set_power_plan", HIGH)

    def test_verify_never_claims_success_from_exit_code(self):
        verified, note = maintenance.verify("set_power_plan", HIGH)
        self.assertIsNone(verified)
        self.assertIn("回读", note)
        self.assertIn("不凭命令退出码", note)


class PowerPlanCapabilityTests(unittest.TestCase):
    """权限闸与工具面：默认关、可配置、标签/指引齐全。"""

    def test_tool_spec_only_accepts_semantic_keywords(self):
        cap = capabilities.registry().get("set_power_plan")
        enum = cap.tool["function"]["parameters"]["properties"]["plan"]["enum"]
        self.assertEqual(set(enum), {"balanced", "high", "power_saver", "平衡", "高性能", "节能"})

    def test_toggle_default_off(self):
        policy = capabilities.policy_from_config({})
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("set_power_plan", {"plan": "high"})

    def test_toggle_can_be_enabled(self):
        policy = capabilities.policy_from_config(
            {"permissions": {"allow_set_power_plan": True}}
        )
        policy.check_toggle("set_power_plan", {"plan": "high"})

    def test_policy_from_config_reads_key(self):
        policy = capabilities.policy_from_config({"permissions": {"allow_set_power_plan": True}})
        self.assertTrue(policy.allow_set_power_plan)

    def test_high_risk_never_exempt_from_auto(self):
        # auto 档不豁免高风险：set_power_plan 在 high_risk_names 里即受硬闸门管。
        self.assertIn("set_power_plan", capabilities.high_risk_names())

    def test_labels_and_prompt_guidance_present(self):
        self.assertEqual(prompts.TOOL_LABELS.get("get_power_plan_report"), "查看当前电源计划")
        self.assertEqual(prompts.TOOL_LABELS.get("set_power_plan"), "切换电源计划")
        self.assertIn("get_power_plan_report", prompts.SYSTEM_PROMPT)
        self.assertIn("set_power_plan", prompts.SYSTEM_PROMPT)

    def test_readonly_tool_has_no_side_effect_and_action_does(self):
        self.assertNotIn("get_power_plan_report", prompts.SIDE_EFFECT_TOOLS)
        self.assertIn("set_power_plan", prompts.SIDE_EFFECT_TOOLS)


if __name__ == "__main__":
    unittest.main()
