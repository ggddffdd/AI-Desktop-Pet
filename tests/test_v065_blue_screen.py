"""v0.65.0 阶段2第八包：蓝屏/转储只读报告双向判据。

纯只读：列转储文件元数据 + 读 System 日志 1001(BugCheck)/6008(意外关机) 事件摘要。
不解析 .dmp 内容、不翻译 bugcheck 码、不猜根因；分项独立降级，查不到 ≠ 没蓝过屏。
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import ai_client, environment  # noqa: E402
from app.brain import prompts  # noqa: E402


# 真机核对过的 Windows 事件 XML 结构（1001 BugCheck 的 EventData 常见形式）
BUGCHECK_XML = (
    "<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'>"
    "<System><Provider Name='Microsoft-Windows-Kernel-Power'/>"
    "<EventID>1001</EventID><TimeCreated SystemTime='2026-11-20T08:30:00.0000000Z'/>"
    "</System><EventData>"
    "<Data Name='BugCheckCode'>0x0000003b</Data>"
    "<Data Name='BugCheckParameter1'>0xffffffffc0000005</Data>"
    "<Data Name='BugCheckParameter2'>0xfffff80212345678</Data>"
    "<Data Name='BugCheckParameter3'>0xfffff80287654321</Data>"
    "<Data Name='BugCheckParameter4'>0x0000000000000000</Data>"
    "</EventData></Event>"
)
SHUTDOWN_XML = (
    "<Event><System><EventID>6008</EventID>"
    "<TimeCreated SystemTime='2026-11-21T12:00:00.0000000Z'/>"
    "</System></Event>"
)


class BlueScreenParseTests(unittest.TestCase):
    """事件 XML 纯解析：码/参数原样带回，隐私字段不取，垃圾输入返回 None。"""

    def test_parse_bugcheck_event(self):
        item = environment._parse_blue_screen_event_xml(BUGCHECK_XML)
        self.assertEqual(item["event_id"], 1001)
        self.assertEqual(item["bugcheck_code"], "0x0000003b")
        self.assertEqual(len(item["bugcheck_parameters"]), 4)
        self.assertEqual(item["bugcheck_parameters"][0], "0xffffffffc0000005")
        self.assertEqual(item["time"], "2026-11-20T08:30:00.0000000Z")

    def test_parse_unexpected_shutdown_event(self):
        item = environment._parse_blue_screen_event_xml(SHUTDOWN_XML)
        self.assertEqual(item["event_id"], 6008)
        self.assertEqual(item["time"], "2026-11-21T12:00:00.0000000Z")
        self.assertNotIn("bugcheck_code", item)

    def test_no_privacy_fields(self):
        item = environment._parse_blue_screen_event_xml(BUGCHECK_XML)
        self.assertNotIn("computer", item)
        self.assertNotIn("user", item)
        self.assertFalse(any("LA-" in str(v) for v in item.values()))

    def test_garbage_returns_none(self):
        for bad in ("", None, "<Event></Event>", "<Event><EventID>xyz</EventID></Event>", 123):
            with self.subTest(bad=bad):
                self.assertIsNone(environment._parse_blue_screen_event_xml(bad))

    def test_bugcheck_without_data_params_returns_none_params(self):
        xml = "<Event><System><EventID>1001</EventID></System><EventData></EventData></Event>"
        item = environment._parse_blue_screen_event_xml(xml)
        self.assertEqual(item["event_id"], 1001)
        self.assertIsNone(item["bugcheck_code"])
        self.assertIsNone(item["bugcheck_parameters"])


class DumpFileTests(unittest.TestCase):
    """转储清单：只列元数据不读内容，MEMORY.DMP 不存在是常态不算错误。"""

    def test_collect_minidumps_and_memory(self):
        class Info:
            def __init__(self, size):
                self.st_size = size
                self.st_mtime = 1732100000

        def fake_list(pat):
            return [r"C:\Windows\Minidump\112026-12345-01.dmp"]

        def fake_stat(path):
            return Info(2 * 1024 * 1024)

        dumps, errors = environment._collect_dump_files(
            minidump_dir=r"C:\Windows\Minidump",
            memory_path=r"C:\Windows\MEMORY.DMP",
            lister=fake_list, stater=fake_stat,
        )
        self.assertEqual(len(dumps), 2)
        self.assertEqual(dumps[0]["name"], "112026-12345-01.dmp")
        self.assertEqual(dumps[0]["size_bytes"], 2 * 1024 * 1024)
        self.assertEqual(dumps[1]["name"], "MEMORY.DMP")

    def test_empty_minidump_no_memory_is_not_error(self):
        def fake_stat(path):
            raise FileNotFoundError("no file")

        dumps, errors = environment._collect_dump_files(
            lister=lambda pat: [], stater=fake_stat,
        )
        self.assertEqual(dumps, [])
        self.assertEqual(errors, [])  # MEMORY.DMP 缺失不算错误

    def test_unreadable_minidump_dir_records_error(self):
        def fake_list(pat):
            raise PermissionError("access denied")

        dumps, errors = environment._collect_dump_files(lister=fake_list)
        self.assertEqual(errors, ["minidump list: PermissionError"])


class BlueScreenReportTests(unittest.TestCase):
    """报告函数：两项独立降级、空列表≠unavailable、分派拒绝额外参数。"""

    def test_report_with_injected_readers(self):
        def dump_scanner():
            return ([{"name": "x.dmp", "size_bytes": 1, "modified": "t"}], [])

        def event_reader(hours, limit):
            return [environment._parse_blue_screen_event_xml(BUGCHECK_XML)]

        r = environment.blue_screen_report(
            dump_scanner=dump_scanner, event_reader=event_reader
        )
        self.assertFalse(r["unavailable"])
        self.assertTrue(r["dump_available"])
        self.assertTrue(r["events_available"])
        self.assertEqual(r["events"][0]["bugcheck_code"], "0x0000003b")

    def test_report_both_sources_fail(self):
        def fail_dump():
            raise RuntimeError("no permission")

        def fail_events(hours, limit):
            raise RuntimeError("log error")

        r = environment.blue_screen_report(
            dump_scanner=fail_dump, event_reader=fail_events
        )
        self.assertTrue(r["unavailable"])
        self.assertFalse(r["dump_available"])
        self.assertFalse(r["events_available"])
        self.assertEqual(len(r["errors"]), 2)

    def test_report_one_source_fails_other_ok(self):
        def good_dump():
            return ([], [])

        def fail_events(hours, limit):
            raise RuntimeError("log error")

        r = environment.blue_screen_report(
            dump_scanner=good_dump, event_reader=fail_events
        )
        self.assertFalse(r["unavailable"])
        self.assertTrue(r["dump_available"])
        self.assertFalse(r["events_available"])

    def test_empty_data_is_not_unavailable(self):
        # 真机干净机器场景：数据源可读但里面没东西——不是「查不到」
        r = environment.blue_screen_report(
            dump_scanner=lambda: ([], []), event_reader=lambda h, l: []
        )
        self.assertFalse(r["unavailable"])
        self.assertEqual(r["dump_files"], [])
        self.assertEqual(r["events"], [])

    def test_report_note_says_no_root_cause_guess(self):
        r = environment.blue_screen_report(
            dump_scanner=lambda: ([], []), event_reader=lambda h, l: []
        )
        self.assertIn("不解析", r["note"])
        self.assertIn("不猜根因", r["note"])

    def test_dispatcher_rejects_extra_arguments(self):
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("analyze_blue_screen", {"hours": 10})


class BlueScreenSurfaceTests(unittest.TestCase):
    """工具面：schema 无参数、中文标签、提示词指引、无副作用。"""

    def test_tool_schema_has_no_params(self):
        spec = next(
            item["function"] for item in prompts._READONLY_TOOLS
            if item["function"]["name"] == "analyze_blue_screen"
        )
        self.assertEqual(spec["parameters"]["properties"], {})
        self.assertFalse(spec["parameters"]["additionalProperties"])

    def test_label_and_guidance(self):
        self.assertEqual(prompts.TOOL_LABELS.get("analyze_blue_screen"), "分析蓝屏记录")
        self.assertIn("analyze_blue_screen", prompts.SYSTEM_PROMPT)

    def test_no_side_effect(self):
        self.assertNotIn("analyze_blue_screen", prompts.SIDE_EFFECT_TOOLS)


if __name__ == "__main__":
    unittest.main()
