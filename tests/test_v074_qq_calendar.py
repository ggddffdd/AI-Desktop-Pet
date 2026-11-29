"""v0.74.0 QQ 邮箱日历集成（app/qq_calendar.py）：纯逻辑函数单元测试。

云端沙箱/CI 无法安装 caldav 库也无法连接真实 CalDAV 服务器，这里只覆盖不依赖
caldav 库本身的纯函数：参数校验、权限闸、保守的权限错误文本识别。真机连接
QQ 邮箱 CalDAV 服务器的端到端行为（包括 caldav 库真实抛出的异常类型）需要用户
本机验证，这是本次调研阶段就已经如实说明的已知限制，不在这个文件的覆盖范围内。
"""
import datetime
import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, qq_calendar  # noqa: E402

T = "tests.test_v074_qq_calendar"


class IsPermissionErrorTests(unittest.TestCase):
    def test_403_in_text_detected(self):
        self.assertTrue(qq_calendar._is_permission_error(Exception("Server returned 403")))

    def test_forbidden_word_detected(self):
        self.assertTrue(qq_calendar._is_permission_error(Exception("Forbidden")))
        self.assertTrue(qq_calendar._is_permission_error(Exception("forbidden by server")))

    def test_unrelated_error_not_detected(self):
        self.assertFalse(qq_calendar._is_permission_error(Exception("connection timed out")))
        self.assertFalse(qq_calendar._is_permission_error(Exception("404 not found")))


class IsConfiguredTests(unittest.TestCase):
    def test_false_when_mail_not_configured(self):
        with patch("app.qq_mail.credentials_for_caldav", return_value=(None, None)):
            self.assertFalse(qq_calendar.is_configured())

    def test_true_when_mail_configured(self):
        with patch("app.qq_mail.credentials_for_caldav", return_value=("me@qq.com", "code123")):
            self.assertTrue(qq_calendar.is_configured())


class CreateEventValidationTests(unittest.TestCase):
    """create_event 本身的参数校验（不触发真实网络连接的那部分）。"""

    def test_requires_calendar_name(self):
        start = datetime.datetime(2026, 12, 1, 9, 0)
        end = datetime.datetime(2026, 12, 1, 10, 0)
        with self.assertRaises(ValueError):
            qq_calendar.create_event("", "summary", start, end)

    def test_requires_summary(self):
        start = datetime.datetime(2026, 12, 1, 9, 0)
        end = datetime.datetime(2026, 12, 1, 10, 0)
        with self.assertRaises(ValueError):
            qq_calendar.create_event("日历A", "", start, end)

    def test_requires_datetime_objects(self):
        with self.assertRaises(ValueError):
            qq_calendar.create_event("日历A", "summary", "2026-12-01", "2026-12-02")

    def test_end_must_be_after_start(self):
        start = datetime.datetime(2026, 12, 1, 10, 0)
        end = datetime.datetime(2026, 12, 1, 9, 0)
        with self.assertRaises(ValueError):
            qq_calendar.create_event("日历A", "summary", start, end)


class FindCalendarTests(unittest.TestCase):
    def test_finds_by_exact_display_name(self):
        cal_a = MagicMock()
        cal_a.get_display_name.return_value = "工作"
        cal_b = MagicMock()
        cal_b.get_display_name.return_value = "个人"
        result = qq_calendar._find_calendar([cal_a, cal_b], "个人")
        self.assertIs(result, cal_b)

    def test_returns_none_when_not_found(self):
        cal_a = MagicMock()
        cal_a.get_display_name.return_value = "工作"
        result = qq_calendar._find_calendar([cal_a], "不存在的日历")
        self.assertIsNone(result)


class CalendarCapabilityValidateTests(unittest.TestCase):
    """create_calendar_event 走 capabilities 四件套（qq_calendar.py 自带引擎）。"""

    def test_registered_as_high_risk(self):
        self.assertTrue(capabilities.is_high_risk("create_calendar_event"))

    def test_validate_requires_configuration(self):
        with patch("app.qq_calendar.is_configured", return_value=False):
            with self.assertRaises(ValueError):
                capabilities.validate(
                    "create_calendar_event",
                    {
                        "calendar_name": "日历A",
                        "summary": "开会",
                        "start": "2026-12-01T09:00:00",
                        "end": "2026-12-01T10:00:00",
                    },
                )

    def test_validate_requires_calendar_name(self):
        with patch("app.qq_calendar.is_configured", return_value=True):
            with self.assertRaises(ValueError):
                capabilities.validate(
                    "create_calendar_event",
                    {
                        "calendar_name": "",
                        "summary": "开会",
                        "start": "2026-12-01T09:00:00",
                        "end": "2026-12-01T10:00:00",
                    },
                )

    def test_validate_rejects_end_before_start(self):
        with patch("app.qq_calendar.is_configured", return_value=True):
            with self.assertRaises(ValueError):
                capabilities.validate(
                    "create_calendar_event",
                    {
                        "calendar_name": "日历A",
                        "summary": "开会",
                        "start": "2026-12-01T10:00:00",
                        "end": "2026-12-01T09:00:00",
                    },
                )

    def test_validate_label_includes_calendar_summary_and_time(self):
        with patch("app.qq_calendar.is_configured", return_value=True):
            label, value = capabilities.validate(
                "create_calendar_event",
                {
                    "calendar_name": "工作安排",
                    "summary": "项目评审会",
                    "start": "2026-12-01T09:00:00",
                    "end": "2026-12-01T10:00:00",
                },
            )
            self.assertIn("工作安排", label)
            self.assertIn("项目评审会", label)
            self.assertEqual(value["calendar_name"], "工作安排")

    def test_execute_wraps_read_only_error_as_runtime_error(self):
        value = {
            "calendar_name": "默认聚合日历",
            "summary": "开会",
            "start": "2026-12-01T09:00:00",
            "end": "2026-12-01T10:00:00",
            "description": "",
        }
        with patch(
            "app.qq_calendar.create_event",
            side_effect=qq_calendar.QQCalendarReadOnlyError("日历不可写入"),
        ):
            with self.assertRaises(RuntimeError):
                capabilities.execute("create_calendar_event", value)

    def test_verify_does_not_claim_delivery_confirmed(self):
        current, note = capabilities.verify("create_calendar_event", {"calendar_name": "工作"})
        self.assertIsNone(current)
        self.assertIn("未做独立回读确认", note)


class PermissionGateTests(unittest.TestCase):
    def test_default_policy_denies_create_calendar_event(self):
        policy = capabilities.PermissionPolicy(allowed_apps=frozenset())
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("create_calendar_event", {})

    def test_policy_from_config_respects_allow_calendar_event_true(self):
        policy = capabilities.policy_from_config({"permissions": {"allow_calendar_event": True}})
        policy.check_toggle("create_calendar_event", {})  # 不应抛异常

    def test_policy_from_config_defaults_to_denied(self):
        policy = capabilities.policy_from_config({"permissions": {}})
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("create_calendar_event", {})


if __name__ == "__main__":
    unittest.main()
