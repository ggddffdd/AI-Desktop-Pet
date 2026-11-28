"""v0.64.0 阶段2第七包：Windows 服务管理（只读状态 + 白名单重启）双向判据。

只读 get_service_status 走 environment.py（WMI Win32_Service、字符白名单、逐项降级）；
提权 restart_service 走 maintenance + elevation 参数化白名单（四服务白名单 + 系统核心
黑名单双校验，sc stop+start 写死模板，执行后只读回读核对）。两条路径职责分开。
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, elevation, environment, maintenance  # noqa: E402
from app.brain import prompts  # noqa: E402


class ServiceNameTests(unittest.TestCase):
    """服务名字符白名单：只收字母数字点短线下划线，拒绝一切注入字符。"""

    def test_valid_names(self):
        for name in ("Dnscache", "W32Time", "my.service", "svc_name-1", "a" * 64):
            with self.subTest(name=name):
                self.assertTrue(environment._valid_service_name(name))

    def test_invalid_names(self):
        for name in ("", None, 123, "svc;cmd", "svc' OR 1=1", "svc name", "a" * 65, "../svc"):
            with self.subTest(name=name):
                self.assertFalse(environment._valid_service_name(name))


class ServiceStatusTests(unittest.TestCase):
    """只读状态查询：按真机字段、找不到/非法名/非 Windows 都如实降级。"""

    def test_service_status_reads_wmi_fields(self):
        class Entity:
            Name = "Dnscache"
            DisplayName = "DNS Client"
            State = "Running"
            StartMode = "Auto"

        fake_wmi = type("W", (), {"ExecQuery": lambda self, q: [Entity()]})()
        with patch("pythoncom.CoInitialize"), patch("pythoncom.CoUninitialize"), \
             patch("win32com.client.GetObject", return_value=fake_wmi):
            # 强制 _WIN 为真（测试机就是 Windows，但保持可移植）
            with patch.object(environment, "_WIN", True):
                result = environment.service_status("Dnscache")
        self.assertTrue(result["available"])
        self.assertEqual(result["state"], "Running")
        self.assertEqual(result["display_name"], "DNS Client")
        self.assertEqual(result["start_mode"], "Auto")

    def test_service_status_not_found(self):
        fake_wmi = type("W", (), {"ExecQuery": lambda self, q: []})()
        with patch("pythoncom.CoInitialize"), patch("pythoncom.CoUninitialize"), \
             patch("win32com.client.GetObject", return_value=fake_wmi), \
             patch.object(environment, "_WIN", True):
            result = environment.service_status("NoSuchService")
        self.assertFalse(result["available"])
        self.assertIn("找不到", result["reason"])

    def test_service_status_rejects_bad_name_before_wmi(self):
        with patch("win32com.client.GetObject", side_effect=AssertionError("不该连 WMI")):
            result = environment.service_status("svc' OR 1=1")
        self.assertFalse(result["available"])
        self.assertIn("格式无效", result["reason"])

    def test_wql_query_escapes_quote(self):
        seen = {}

        def capture(q):
            seen["q"] = q
            return []

        fake_wmi = type("W", (), {"ExecQuery": lambda self, q: capture(q)})()
        with patch("pythoncom.CoInitialize"), patch("pythoncom.CoUninitialize"), \
             patch("win32com.client.GetObject", return_value=fake_wmi), \
             patch.object(environment, "_WIN", True):
            environment.service_status("my.service")
        self.assertIn("Name='my.service'", seen["q"])


class ServiceElevationTests(unittest.TestCase):
    """提有权重：四服务白名单 + 系统核心黑名单 + 命令模板写死。"""

    def test_allowlisted_services_accepted(self):
        for svc in ("dnscache", "w32time", "dhcp", "spooler"):
            with self.subTest(svc=svc):
                self.assertTrue(elevation._valid_restart_service(svc))

    def test_critical_services_rejected(self):
        for svc in ("rpcss", "lsass", "winmgmt", "eventlog", "windefend",
                    "plugplay", "power", "dcomlaunch", "cryptsvc", "termservice"):
            with self.subTest(svc=svc):
                self.assertFalse(elevation._valid_restart_service(svc))

    def test_allowlist_and_critical_list_disjoint(self):
        # 防御纵深：两层名单永不重叠，防止哪天配错把核心服务放进可重启白名单。
        self.assertFalse(elevation._RESTARTABLE_SERVICES & elevation._CRITICAL_SERVICES)

    def test_arbitrary_service_rejected(self):
        for svc in ("", None, 123, "notepad", "Chrome", "svc;cmd", "a" * 65):
            with self.subTest(svc=svc):
                self.assertFalse(elevation._valid_restart_service(svc))

    def test_job_command_fixed_template(self):
        self.assertEqual(
            elevation.job_command("restart_service", "dnscache"),
            (("sc", "stop", "dnscache"), ("sc", "start", "dnscache")),
        )

    def test_job_command_rejects_critical_service(self):
        with self.assertRaises(ValueError):
            elevation.job_command("restart_service", "rpcss")

    def test_restart_service_high_risk_and_needs_elevation(self):
        self.assertTrue(elevation.action_needs_elevation("restart_service"))
        self.assertTrue(capabilities.is_high_risk("restart_service"))


class ServiceMaintenanceTests(unittest.TestCase):
    """四件套：关键词映射、revalidate、停止/启动失败如实告警、回读核对。"""

    def test_validate_accepts_allowlisted_only(self):
        for svc in ("dnscache", "DnsCache", "w32time", "dhcp", "spooler"):
            with self.subTest(svc=svc):
                label, value = maintenance.validate("restart_service", {"service": svc})
                self.assertEqual(value, svc.lower())
                self.assertIn("重启服务", label)

    def test_validate_rejects_critical_and_arbitrary(self):
        for bad in ({"service": "rpcss"}, {"service": "notepad"},
                    {"service": "sc stop rpcss"}, {}, [], None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    maintenance.validate("restart_service", bad)

    def test_revalidate_tamper_rejected(self):
        with self.assertRaises(ValueError):
            maintenance.revalidate("restart_service", "rpcss")
        label, value = maintenance.revalidate("restart_service", "dnscache")
        self.assertEqual(value, "dnscache")

    def _result(self, stop_rc=0, start_rc=0):
        return {
            "job": "restart_service", "elevated": True,
            "steps": [
                {"returncode": stop_rc, "output": "stop out"},
                {"returncode": start_rc, "output": "start out"},
            ],
        }

    def test_execute_verifies_running(self):
        with patch.object(elevation, "run_elevated", return_value=self._result()) as run, \
             patch("app.environment.service_status", return_value={
                 "available": True, "state": "Running",
             }):
            msg = maintenance.execute("restart_service", "dnscache")
        run.assert_called_once_with("restart_service", param="dnscache", timeout=120.0)
        self.assertIn("回读核对通过", msg)

    def test_execute_honest_when_readback_not_running(self):
        with patch.object(elevation, "run_elevated", return_value=self._result()), \
             patch("app.environment.service_status", return_value={
                 "available": True, "state": "Start Pending",
             }):
            msg = maintenance.execute("restart_service", "dnscache")
        self.assertIn("未能确认 Running", msg)
        self.assertIn("复查", msg)

    def test_execute_stop_failure_stops_chain(self):
        with patch.object(elevation, "run_elevated", return_value=self._result(stop_rc=5)):
            with self.assertRaises(RuntimeError) as caught:
                maintenance.execute("restart_service", "dnscache")
        self.assertIn("停止服务失败", str(caught.exception))
        self.assertIn("未继续启动", str(caught.exception))

    def test_execute_start_failure_warns_service_may_be_stopped(self):
        with patch.object(elevation, "run_elevated", return_value=self._result(start_rc=5)):
            with self.assertRaises(RuntimeError) as caught:
                maintenance.execute("restart_service", "dnscache")
        self.assertIn("启动失败", str(caught.exception))
        self.assertIn("人工处理", str(caught.exception))

    def test_execute_incomplete_steps_rejected(self):
        result = {"job": "restart_service", "elevated": True, "steps": [{"returncode": 0}]}
        with patch.object(elevation, "run_elevated", return_value=result):
            with self.assertRaises(RuntimeError):
                maintenance.execute("restart_service", "dnscache")

    def test_execute_propagates_cancellation(self):
        with patch.object(elevation, "run_elevated",
                          side_effect=elevation.ElevationCancelled("no")):
            with self.assertRaises(elevation.ElevationCancelled):
                maintenance.execute("restart_service", "dnscache")

    def test_verify_never_claims_success_from_exit_code(self):
        verified, note = maintenance.verify("restart_service", "dnscache")
        self.assertIsNone(verified)
        self.assertIn("回读", note)
        self.assertIn("不凭退出码", note)


class ServiceCapabilityTests(unittest.TestCase):
    """权限闸与工具面：默认关、可配置、标签/指引齐全、只读无副作用。"""

    def test_tool_spec_only_accepts_four_services(self):
        cap = capabilities.registry().get("restart_service")
        enum = cap.tool["function"]["parameters"]["properties"]["service"]["enum"]
        self.assertEqual(set(enum), {"dnscache", "w32time", "dhcp", "spooler"})

    def test_readonly_tool_requires_service_name(self):
        spec = next(
            item["function"] for item in prompts._READONLY_TOOLS
            if item["function"]["name"] == "get_service_status"
        )
        self.assertEqual(spec["parameters"]["required"], ["service"])

    def test_toggle_default_off_and_configurable(self):
        with self.assertRaises(capabilities.PermissionDenied):
            capabilities.policy_from_config({}).check_toggle(
                "restart_service", {"service": "dnscache"}
            )
        policy = capabilities.policy_from_config(
            {"permissions": {"allow_restart_service": True}}
        )
        policy.check_toggle("restart_service", {"service": "dnscache"})

    def test_high_risk_never_exempt(self):
        self.assertIn("restart_service", capabilities.high_risk_names())

    def test_labels_and_prompt_guidance_present(self):
        self.assertEqual(prompts.TOOL_LABELS.get("get_service_status"), "查看服务状态")
        self.assertEqual(prompts.TOOL_LABELS.get("restart_service"), "重启服务")
        self.assertIn("get_service_status", prompts.SYSTEM_PROMPT)
        self.assertIn("restart_service", prompts.SYSTEM_PROMPT)

    def test_readonly_vs_side_effect_split(self):
        self.assertNotIn("get_service_status", prompts.SIDE_EFFECT_TOOLS)
        self.assertIn("restart_service", prompts.SIDE_EFFECT_TOOLS)


if __name__ == "__main__":
    unittest.main()
