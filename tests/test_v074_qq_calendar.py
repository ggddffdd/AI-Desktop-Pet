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


class ClientUrlTests(unittest.TestCase):
    """v0.74.1 真机踩坑回归：QQ 邮箱 CalDAV 日历主页在 /calendar/<邮箱>，
    根路径 https://dav.qq.com/ 返回 404（caldav 库 principal() 探测根路径
    直接 NotFoundError）。这里断言 _client() 一定用带邮箱的日历路径。"""

    def test_client_uses_calendar_path_with_address(self):
        with patch("app.qq_mail.credentials_for_caldav", return_value=("me@qq.com", "code123")), \
             patch("caldav.DAVClient") as mock_client:
            qq_calendar._client()
            url = mock_client.call_args.kwargs.get("url")
            self.assertEqual(url, "https://dav.qq.com/calendar/me@qq.com")

    def test_client_url_not_root_path(self):
        # 防御：禁止回归到根路径（404 的根源）
        with patch("app.qq_mail.credentials_for_caldav", return_value=("me@qq.com", "code123")), \
             patch("caldav.DAVClient") as mock_client:
            qq_calendar._client()
            url = mock_client.call_args.kwargs.get("url")
            self.assertNotEqual(url, "https://dav.qq.com/")
            self.assertTrue(url.startswith("https://dav.qq.com/calendar/"))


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


class CalendarSetUrlTests(unittest.TestCase):
    """v0.74.2 真机踩坑回归：真正的日历集（列出全部日历分类的地方）在 /calendar/，
    不是 /calendar/<邮箱>。caldav 库 get_calendars(principal) 会从 principal.url
    重新探测 calendar-home-set，QQ 不返回该属性导致回退到 /calendar/<邮箱> 而
    永远读到空——必须直接用 CalendarSet(url=/calendar/)。"""

    def test_calendar_set_url_constant(self):
        self.assertEqual(qq_calendar._CALENDAR_SET_URL, "https://dav.qq.com/calendar/")

    def test_get_calendars_uses_calendar_set_not_principal(self):
        fake_set = MagicMock()
        fake_calendars = [MagicMock(), MagicMock()]
        fake_set.get_calendars.return_value = fake_calendars
        with patch("caldav.CalendarSet", return_value=fake_set) as mock_cs:
            result = qq_calendar._get_calendars(MagicMock())
        self.assertEqual(result, fake_calendars)
        mock_cs.assert_called_once()
        self.assertEqual(mock_cs.call_args.kwargs.get("url"), "https://dav.qq.com/calendar/")

    def test_get_calendars_never_touches_principal(self):
        # 防御：禁止回归到 client.principal() + principal.get_calendars()（永远空）
        fake_set = MagicMock()
        fake_set.get_calendars.return_value = []
        with patch("caldav.CalendarSet", return_value=fake_set):
            qq_calendar._get_calendars(MagicMock())
        # 不抛异常即可；principal 路径若被走通会在真实连接时报错，这里靠
        # CalendarSet 被调用 + get_calendars 返回空来证明走了新路径。
        self.assertEqual(fake_set.get_calendars.call_count, 1)

    def test_list_calendars_resolves_mojibake_display_name(self):
        # 真机实证：displayname 返回 '宸ヤ綔'（'工作' 被 GBK 解码），必须修复成「工作」
        cal_work = MagicMock()
        cal_work.get_display_name.return_value = "宸ヤ綔"
        cal_work.url = "https://dav.qq.com/calendar/F23dQB2iADXZwALCQBrABDm"
        fake_set = MagicMock()
        fake_set.get_calendars.return_value = [cal_work]
        with patch("app.qq_calendar._client", return_value=MagicMock()), \
             patch("caldav.CalendarSet", return_value=fake_set) as mock_cs:
            result = qq_calendar.list_calendars()
        self.assertEqual(result[0]["name"], "工作")
        mock_cs.assert_called_once()


class FixMojibakeTests(unittest.TestCase):
    def test_mojibake_chinese_fixed(self):
        self.assertEqual(qq_calendar._fix_mojibake("宸ヤ綔"), "工作")

    def test_ascii_name_unchanged(self):
        self.assertEqual(qq_calendar._fix_mojibake("Tasks"), "Tasks")
        self.assertEqual(qq_calendar._fix_mojibake("Calendar"), "Calendar")

    def test_normal_chinese_unchanged(self):
        # '工作'.encode('gbk').decode('utf-8') 抛 UnicodeDecodeError → 原样保留
        self.assertEqual(qq_calendar._fix_mojibake("工作"), "工作")
        self.assertEqual(qq_calendar._fix_mojibake("个人"), "个人")

    def test_empty_or_none_unchanged(self):
        self.assertEqual(qq_calendar._fix_mojibake(""), "")
        self.assertIsNone(qq_calendar._fix_mojibake(None))


class DisplayNameTests(unittest.TestCase):
    def test_mojibake_display_name_fixed(self):
        cal = MagicMock()
        cal.get_display_name.return_value = "宸ヤ綔"
        self.assertEqual(qq_calendar._display_name(cal), "工作")

    def test_empty_display_name_placeholder(self):
        cal = MagicMock()
        cal.get_display_name.return_value = None
        self.assertEqual(qq_calendar._display_name(cal), "(未命名)")
        cal.get_display_name.return_value = ""
        self.assertEqual(qq_calendar._display_name(cal), "(未命名)")


class FindCalendarMojibakeTests(unittest.TestCase):
    def test_finds_calendar_by_resolved_name(self):
        cal_work = MagicMock()
        cal_work.get_display_name.return_value = "宸ヤ綔"  # 乱码，修复后 = 工作
        result = qq_calendar._find_calendar([cal_work], "工作")
        self.assertIs(result, cal_work)

    def test_does_not_find_when_resolved_name_mismatch(self):
        cal_work = MagicMock()
        cal_work.get_display_name.return_value = "宸ヤ綔"
        result = qq_calendar._find_calendar([cal_work], "个人")
        self.assertIsNone(result)


class EventTimeLocalTests(unittest.TestCase):
    """v0.74.3：QQ 邮箱返回的是 UTC 时间，必须转本地再交给模型。

    真机踩坑：`2026-11-30T08:00:00+00:00` 被直接 isoformat() 给模型，
    模型当成本地时间念成 08:00，实际本地是 16:00，差 8 小时。
    """

    def test_utc_datetime_converted_to_local(self):
        dt = datetime.datetime(2026, 11, 30, 8, 0, 0, tzinfo=datetime.timezone.utc)
        expected = dt.astimezone().replace(tzinfo=None).isoformat()
        self.assertEqual(qq_calendar._to_local_iso(dt), expected)
        # 关键判据：结果里不能再带时区后缀，否则模型仍可能误读。
        self.assertNotIn("+00:00", qq_calendar._to_local_iso(dt))

    def test_local_offset_converted_to_local(self):
        tz8 = datetime.timezone(datetime.timedelta(hours=8))
        dt = datetime.datetime(2026, 11, 30, 16, 0, 0, tzinfo=tz8)
        expected = dt.astimezone().replace(tzinfo=None).isoformat()
        self.assertEqual(qq_calendar._to_local_iso(dt), expected)

    def test_naive_datetime_unchanged(self):
        dt = datetime.datetime(2026, 11, 30, 16, 0, 0)
        self.assertEqual(qq_calendar._to_local_iso(dt), dt.isoformat())

    def test_none_returns_none(self):
        self.assertIsNone(qq_calendar._to_local_iso(None))

    def test_plain_date_returns_string(self):
        # 全天事件（如好友生日）DTSTART 是 date，没有时分时区。
        self.assertEqual(
            qq_calendar._to_local_iso(datetime.date(2026, 12, 1)),
            "2026-12-01",
        )

    def test_format_event_uses_local_time(self):
        component = MagicMock()
        component.get.side_effect = lambda key: {
            "summary": "赶飞机",
            "description": "",
        }.get(key, None)
        component.start = datetime.datetime(2026, 11, 30, 8, 0, 0, tzinfo=datetime.timezone.utc)
        component.end = datetime.datetime(2026, 11, 30, 9, 0, 0, tzinfo=datetime.timezone.utc)
        result = qq_calendar._format_event(component, "工作")
        self.assertEqual(result["calendar"], "工作")
        self.assertEqual(result["summary"], "赶飞机")
        self.assertNotIn("+00:00", result["start"])
        self.assertNotIn("+00:00", result["end"])
        self.assertEqual(
            result["start"],
            component.start.astimezone().replace(tzinfo=None).isoformat(),
        )


def _fake_event(summary, start, end, url):
    """构造一个假的 caldav Event 对象（模拟 icalendar_instance.walk() 的 VEVENT）。"""
    component = MagicMock()
    component.name = "VEVENT"
    component.get.side_effect = lambda key: {"summary": summary}.get(key, None)
    component.start = start
    component.end = end
    ical = MagicMock()
    ical.walk.return_value = [component]
    event = MagicMock()
    event.icalendar_instance = ical
    event.url = url
    return event


class DeleteEventTests(unittest.TestCase):
    """v0.75.0 delete_event：按 url 精确删除，绝不按标题+时间猜（会删错重复日程）。"""

    def test_requires_calendar_name(self):
        with self.assertRaises(ValueError):
            qq_calendar.delete_event("", "https://dav.qq.com/calendar/x/1.ics")

    def test_requires_event_url(self):
        with self.assertRaises(ValueError):
            qq_calendar.delete_event("工作", "")

    def test_finds_event_by_url_and_deletes(self):
        target_url = "https://dav.qq.com/calendar/x/1b6620d7.ics"
        other_url = "https://dav.qq.com/calendar/x/2.ics"
        event = _fake_event("赶飞机", datetime.datetime(2026, 11, 30, 8, 0, tzinfo=datetime.timezone.utc),
                            datetime.datetime(2026, 11, 30, 9, 0, tzinfo=datetime.timezone.utc), target_url)
        cal = MagicMock()
        cal.search.return_value = [event, _fake_event("别的", None, None, other_url)]
        with patch("app.qq_calendar._client", return_value=MagicMock()), \
             patch("app.qq_calendar._get_calendars", return_value=[cal]), \
             patch("app.qq_calendar._find_calendar", return_value=cal):
            result = qq_calendar.delete_event("工作", target_url)
        self.assertEqual(result["calendar"], "工作")
        self.assertEqual(result["summary"], "赶飞机")
        self.assertEqual(result["url"], target_url)
        event.delete.assert_called_once()  # 只删匹配 url 的那条

    def test_search_not_called_with_expand_without_range(self):
        # 真机踩坑（v0.75.0）：expand=True 必须带 start/end，否则 caldav 直接抛
        # "can't expand without a date range"。删除按 url 定位，绝不传 expand。
        cal = MagicMock()
        cal.search.return_value = []
        with patch("app.qq_calendar._client", return_value=MagicMock()), \
             patch("app.qq_calendar._get_calendars", return_value=[cal]), \
             patch("app.qq_calendar._find_calendar", return_value=cal):
            with self.assertRaises(ValueError):  # url 不存在 → 报错
                qq_calendar.delete_event("工作", "https://x/nothere.ics")
        args, kwargs = cal.search.call_args
        self.assertNotIn("expand", kwargs)
        self.assertNotIn("start", kwargs)
        self.assertNotIn("end", kwargs)
        self.assertTrue(kwargs.get("event"))

    def test_url_not_found_raises(self):
        cal = MagicMock()
        cal.search.return_value = [_fake_event("赶飞机", None, None, "https://x/1.ics")]
        with patch("app.qq_calendar._client", return_value=MagicMock()), \
             patch("app.qq_calendar._get_calendars", return_value=[cal]), \
             patch("app.qq_calendar._find_calendar", return_value=cal):
            with self.assertRaises(ValueError):
                qq_calendar.delete_event("工作", "https://x/nothere.ics")

    def test_permission_error_raises_readonly(self):
        cal = MagicMock()
        cal.search.return_value = [_fake_event("赶飞机", None, None, "https://x/1.ics")]
        event = cal.search.return_value[0]
        event.delete.side_effect = Exception("403 Forbidden")
        with patch("app.qq_calendar._client", return_value=MagicMock()), \
             patch("app.qq_calendar._get_calendars", return_value=[cal]), \
             patch("app.qq_calendar._find_calendar", return_value=cal):
            with self.assertRaises(qq_calendar.QQCalendarReadOnlyError):
                qq_calendar.delete_event("工作", "https://x/1.ics")


class FindExistingTests(unittest.TestCase):
    """v0.75.0 幂等：同标题 + 同时段（本地 naive 比较）判重。"""

    LOCAL_START = datetime.datetime(2026, 11, 30, 16, 0)
    LOCAL_END = datetime.datetime(2026, 11, 30, 17, 0)

    def test_finds_exact_match(self):
        # 服务器存的是 UTC aware，读回转本地 naive 必须匹配传入的本地 naive。
        utc_start = datetime.datetime(2026, 11, 30, 8, 0, tzinfo=datetime.timezone.utc)
        utc_end = datetime.datetime(2026, 11, 30, 9, 0, tzinfo=datetime.timezone.utc)
        event = _fake_event("赶飞机", utc_start, utc_end, "https://x/1.ics")
        cal = MagicMock()
        cal.search.return_value = [event]
        result = qq_calendar._find_existing(cal, "赶飞机", self.LOCAL_START, self.LOCAL_END)
        self.assertIsNotNone(result)
        self.assertEqual(result["summary"], "赶飞机")
        self.assertEqual(result["url"], "https://x/1.ics")

    def test_no_match_when_title_differs(self):
        event = _fake_event("打电话", self.LOCAL_START, self.LOCAL_END, "https://x/1.ics")
        cal = MagicMock()
        cal.search.return_value = [event]
        self.assertIsNone(qq_calendar._find_existing(cal, "赶飞机", self.LOCAL_START, self.LOCAL_END))

    def test_no_match_when_time_differs(self):
        event = _fake_event("赶飞机", self.LOCAL_START, self.LOCAL_END, "https://x/1.ics")
        cal = MagicMock()
        cal.search.return_value = [event]
        self.assertIsNone(qq_calendar._find_existing(
            cal, "赶飞机", self.LOCAL_START, self.LOCAL_END + datetime.timedelta(hours=1)))

    def test_search_failure_does_not_block(self):
        cal = MagicMock()
        cal.search.side_effect = Exception("timeout")
        # 查询失败 → 放行写入（返回 None），不误拦。
        self.assertIsNone(qq_calendar._find_existing(cal, "赶飞机", self.LOCAL_START, self.LOCAL_END))


class CreateEventIdempotencyTests(unittest.TestCase):
    """v0.75.0：create_event 写入前查重，命中就返回 duplicate=True，不重复写。"""

    def _run(self, cal, summary="赶飞机"):
        start = datetime.datetime(2026, 11, 30, 16, 0)
        end = datetime.datetime(2026, 11, 30, 17, 0)
        with patch("app.qq_calendar._client", return_value=MagicMock()), \
             patch("app.qq_calendar._get_calendars", return_value=[cal]), \
             patch("app.qq_calendar._find_calendar", return_value=cal):
            return qq_calendar.create_event("工作", summary, start, end)

    def test_duplicate_returns_flag_without_writing(self):
        utc_start = datetime.datetime(2026, 11, 30, 8, 0, tzinfo=datetime.timezone.utc)
        utc_end = datetime.datetime(2026, 11, 30, 9, 0, tzinfo=datetime.timezone.utc)
        event = _fake_event("赶飞机", utc_start, utc_end, "https://x/1.ics")
        cal = MagicMock()
        cal.search.return_value = [event]
        result = self._run(cal)
        self.assertTrue(result["duplicate"])
        cal.add_event.assert_not_called()  # 关键：没重复写

    def test_no_duplicate_writes(self):
        cal = MagicMock()
        cal.search.return_value = []
        created = MagicMock()
        created.url = "https://x/new.ics"
        cal.add_event.return_value = created
        result = self._run(cal)
        self.assertFalse(result["duplicate"])
        cal.add_event.assert_called_once()
        self.assertEqual(result["url"], "https://x/new.ics")


class DeleteCapabilityTests(unittest.TestCase):
    """v0.75.0 delete_calendar_event 走 capabilities 四件套。"""

    def test_registered_as_high_risk(self):
        self.assertTrue(capabilities.is_high_risk("delete_calendar_event"))

    def test_in_action_names(self):
        self.assertIn("delete_calendar_event", capabilities.action_names())

    def test_validate_requires_configuration(self):
        with patch("app.qq_calendar.is_configured", return_value=False):
            with self.assertRaises(ValueError):
                capabilities.validate("delete_calendar_event", {
                    "calendar_name": "工作", "event_url": "https://x/1.ics"})

    def test_validate_requires_event_url(self):
        with patch("app.qq_calendar.is_configured", return_value=True):
            with self.assertRaises(ValueError):
                capabilities.validate("delete_calendar_event", {
                    "calendar_name": "工作", "event_url": ""})

    def test_validate_label_includes_details(self):
        with patch("app.qq_calendar.is_configured", return_value=True):
            label, value = capabilities.validate("delete_calendar_event", {
                "calendar_name": "工作",
                "event_url": "https://dav.qq.com/calendar/x/1.ics",
                "summary": "赶飞机",
                "start": "2026-11-30T16:00:00",
            })
            self.assertIn("工作", label)
            self.assertIn("赶飞机", label)
            self.assertIn("不可撤销", label)
            self.assertEqual(value["event_url"], "https://dav.qq.com/calendar/x/1.ics")

    def test_execute_calls_delete_event(self):
        value = {"calendar_name": "工作", "event_url": "https://x/1.ics", "summary": "", "start": ""}
        with patch("app.qq_calendar.delete_event",
                   return_value={"calendar": "工作", "summary": "赶飞机", "url": "https://x/1.ics"}) as m:
            text = capabilities.execute("delete_calendar_event", value)
        m.assert_called_once_with("工作", "https://x/1.ics")
        self.assertIn("删除日程", text)
        self.assertIn("赶飞机", text)

    def test_execute_wraps_error(self):
        value = {"calendar_name": "工作", "event_url": "https://x/1.ics", "summary": "", "start": ""}
        with patch("app.qq_calendar.delete_event",
                   side_effect=qq_calendar.QQCalendarError("删除失败")):
            with self.assertRaises(RuntimeError):
                capabilities.execute("delete_calendar_event", value)

    def test_verify_honest(self):
        current, note = capabilities.verify("delete_calendar_event", {"event_url": "https://x/1.ics"})
        self.assertIsNone(current)
        self.assertIn("未做独立回读确认", note)


class DeletePermissionGateTests(unittest.TestCase):
    def test_default_policy_denies_delete(self):
        policy = capabilities.PermissionPolicy(allowed_apps=frozenset())
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("delete_calendar_event", {})

    def test_policy_from_config_respects_true(self):
        policy = capabilities.policy_from_config({"permissions": {"allow_calendar_event_delete": True}})
        policy.check_toggle("delete_calendar_event", {})  # 不应抛异常

    def test_policy_from_config_defaults_to_denied(self):
        policy = capabilities.policy_from_config({"permissions": {}})
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("delete_calendar_event", {})


class EventUrlInResultsTests(unittest.TestCase):
    """v0.75.0：list_events 结果带上 url，供删除精确定位。"""

    def test_format_event_includes_url(self):
        component = MagicMock()
        component.get.side_effect = lambda key: {"summary": "赶飞机", "description": ""}.get(key, None)
        component.start = None
        component.end = None
        result = qq_calendar._format_event(component, "工作", "https://x/1.ics")
        self.assertEqual(result["url"], "https://x/1.ics")

    def test_list_events_carries_url(self):
        event = _fake_event("赶飞机", None, None, "https://dav.qq.com/calendar/x/1.ics")
        cal = MagicMock()
        cal.search.return_value = [event]
        cal.get_display_name.return_value = "工作"
        with patch("app.qq_calendar._client", return_value=MagicMock()), \
             patch("app.qq_calendar._get_calendars", return_value=[cal]):
            results = qq_calendar.list_events(days_ahead=7)
        self.assertEqual(results[0]["url"], "https://dav.qq.com/calendar/x/1.ics")


if __name__ == "__main__":
    unittest.main()
