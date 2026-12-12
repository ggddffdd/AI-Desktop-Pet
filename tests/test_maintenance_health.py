"""v0.29.0 系统维护加强：只读体检、定向验收与验证语义（改坏必红）。

纯大脑边界：体检只采集证据并给建议，绝不自动修复、派单或发送；维护动作
完成后由大脑按 acceptance_note 选择对应只读回读，不能把未知当成功。
"""
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import actions, ai_client, maintenance, maintenance_health


def _healthy_signals():
    return {
        "cpu": {"percent": 18, "logical_cores": 8, "sample_seconds": 0.3},
        "memory": {"percent": 42, "used_gb": 6.0, "total_gb": 16.0},
        "disks": [
            {"drive": "C:", "used_percent": 55, "used_gb": 110.0,
             "total_gb": 200.0, "free_gb": 90.0},
        ],
        "processes": {"count": 120, "top_cpu": []},
        "startup_entry_count": 6,
        "network": {
            "active_nics": ["Ethernet"], "up_mb": 1.0, "down_mb": 2.0,
            "upload_kb_per_s": 3.0, "download_kb_per_s": 4.0,
            "sample_seconds": 0.5,
        },
        "recent_faults": {
            "lookback_hours": 24, "count": 0, "logs_unavailable": [],
        },
        "uptime": "2小时30分",
    }


def _tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


class MaintenanceCheckupEvaluationTests(unittest.TestCase):
    def test_healthy_sample_is_not_overclaimed_as_guarantee(self):
        report = maintenance_health.evaluate(_healthy_signals())
        self.assertEqual(report["overall"], "no_flagged_issues")
        self.assertEqual(report["findings"], [])
        self.assertIn("启发式", report["note"])
        self.assertNotIn("保证", report["note"])

    def test_report_is_read_only_and_marks_unchecked_areas(self):
        """没采到的项必须如实标「没查」，不能谎称已查。

        v1.0.17 语义变更：这三项现在会真采集，所以这条判据覆盖的是
        **采集失败/未提供数据**时仍如实标未查（真行为由
        test_coverage_v117.py 钉住）。判据保留、表达随语义更新，不删。
        """
        report = maintenance_health.evaluate(_healthy_signals())
        self.assertTrue(report["read_only"])
        self.assertFalse(report["auto_fix"])
        self.assertEqual(report["coverage"]["temp_cleanup"], "not_scanned")
        self.assertEqual(report["coverage"]["file_index"], "not_inspected")
        self.assertEqual(report["coverage"]["internet_reachability"], "not_tested")
        self.assertEqual(report["coverage"]["recycle_bin"], "not_inspected")

    def test_high_cpu_is_a_sampled_warning_not_a_diagnosis(self):
        signals = _healthy_signals()
        signals["cpu"]["percent"] = 93
        report = maintenance_health.evaluate(signals)
        finding = next(item for item in report["findings"] if item["code"] == "cpu_high")
        self.assertEqual(finding["severity"], "warning")
        self.assertIn("瞬时", finding["evidence"])
        self.assertIn("不等于持续故障", finding["evidence"])
        self.assertEqual(finding["next_tool"], "get_top_processes")
        self.assertFalse(finding["auto_fix"])

    def test_high_memory_points_to_process_readback(self):
        signals = _healthy_signals()
        signals["memory"]["percent"] = 91
        report = maintenance_health.evaluate(signals)
        finding = next(item for item in report["findings"] if item["code"] == "memory_high")
        self.assertEqual(finding["severity"], "warning")
        self.assertEqual(finding["next_tool"], "get_top_processes")

    def test_disk_free_space_and_percent_have_independent_critical_gates(self):
        signals = _healthy_signals()
        signals["disks"] = [
            {"drive": "C:", "used_percent": 80, "used_gb": 800.0,
             "total_gb": 1000.0, "free_gb": 9.0},
            {"drive": "D:", "used_percent": 96, "used_gb": 480.0,
             "total_gb": 500.0, "free_gb": 40.0},
        ]
        report = maintenance_health.evaluate(signals)
        finding = next(item for item in report["findings"] if item["code"] == "disk_low")
        self.assertEqual(finding["severity"], "critical")
        self.assertEqual(report["overall"], "critical")
        self.assertIn("C:", finding["evidence"])
        self.assertIn("D:", finding["evidence"])
        self.assertEqual(finding["next_tool"], "scan_temp_cleanup")

    def test_disk_warning_threshold_is_actionable_but_not_critical(self):
        signals = _healthy_signals()
        signals["disks"][0].update(used_percent=91, free_gb=18.0)
        finding = next(
            item for item in maintenance_health.evaluate(signals)["findings"]
            if item["code"] == "disk_low"
        )
        self.assertEqual(finding["severity"], "warning")

    def test_no_active_adapter_is_reported_without_claiming_internet_test(self):
        signals = _healthy_signals()
        signals["network"]["active_nics"] = []
        report = maintenance_health.evaluate(signals)
        finding = next(item for item in report["findings"] if item["code"] == "network_down")
        self.assertEqual(finding["next_tool"], "network_repair")
        self.assertEqual(report["coverage"]["internet_reachability"], "not_tested")

    def test_many_startup_entries_only_suggest_review(self):
        signals = _healthy_signals()
        signals["startup_entry_count"] = 24
        finding = next(
            item for item in maintenance_health.evaluate(signals)["findings"]
            if item["code"] == "startup_many"
        )
        self.assertEqual(finding["next_tool"], "get_startup_entries")
        self.assertIn("不要自动禁用", finding["next_step"])
        self.assertFalse(finding["auto_fix"])

    def test_top_process_high_cpu_requires_real_pid_before_any_action(self):
        signals = _healthy_signals()
        signals["processes"]["top_cpu"] = [{"name": "renderer.exe", "cpu_percent": 88.0}]
        finding = next(
            item for item in maintenance_health.evaluate(signals)["findings"]
            if item["code"] == "process_cpu_high"
        )
        self.assertEqual(finding["next_tool"], "get_top_processes")
        self.assertIn("PID", finding["next_step"])

    def test_recent_faults_are_counted_without_leaking_event_details(self):
        signals = _healthy_signals()
        signals["recent_faults"] = {
            "lookback_hours": 24, "count": 15,
            "events": [{"source": "private-event-source", "application": "private-app"}],
            "logs_unavailable": [{"log": "System", "error_type": "AccessDenied"}],
        }
        report = maintenance_health.evaluate(signals)
        finding = next(item for item in report["findings"] if item["code"] == "recent_faults")
        self.assertIn("至少 15", finding["evidence"])
        self.assertNotIn("events", report["signals"]["recent_faults"])
        self.assertNotIn("private-event-source", json.dumps(report, ensure_ascii=False))
        self.assertEqual(finding["next_tool"], "get_recent_fault_events")

    def test_core_collectors_all_missing_makes_overall_unknown(self):
        report = maintenance_health.evaluate(
            {"cpu": None, "memory": None, "disks": []},
            unavailable=["cpu", "memory", "disks"],
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertIn("无法判断", report["summary"])
        self.assertEqual(report["coverage"]["unavailable_sections"], ["cpu", "disks", "memory"])

    def test_findings_are_sorted_critical_before_warning(self):
        signals = _healthy_signals()
        signals["memory"]["percent"] = 95
        signals["disks"][0].update(used_percent=97, free_gb=5.0)
        report = maintenance_health.evaluate(signals)
        self.assertEqual(report["findings"][0]["code"], "disk_low")
        self.assertEqual(report["findings"][0]["severity"], "critical")


class MaintenanceCheckupCollectionTests(unittest.TestCase):
    def test_checkup_collects_real_sections_without_scanning_or_repairing(self):
        with patch.object(maintenance_health.environment, "cpu_detail", return_value=(12, 8)), \
             patch.object(maintenance_health.environment, "memory_usage", return_value={"percent": 35}), \
             patch.object(maintenance_health.environment, "disk_info", return_value=[("C:", 50, 100, 200)]), \
             patch.object(maintenance_health.environment, "process_count", return_value=99), \
             patch.object(maintenance_health.environment, "top_processes", return_value=[("x.exe", 4.0)]), \
             patch.object(maintenance_health.environment, "startup_count", return_value=5), \
             patch.object(maintenance_health.environment, "network_status", return_value={"active_nics": ["Wi-Fi"]}), \
             patch.object(maintenance_health.environment, "uptime", return_value="1小时"), \
             patch.object(maintenance_health.environment, "recent_fault_events", return_value={"events": [], "logs_unavailable": []}), \
             patch.object(maintenance_health.environment, "scan_temp_cleanup", side_effect=AssertionError("体检不得扫描并武装清理清单")), \
             patch.object(maintenance_health, "evaluate", wraps=maintenance_health.evaluate) as evaluate:
            report = maintenance_health.checkup()

        self.assertTrue(report["ok"])
        self.assertEqual(report["tool"], "maintenance_checkup")
        self.assertEqual(report["signals"]["cpu"]["percent"], 12)
        self.assertEqual(report["signals"]["disks"][0]["free_gb"], 100.0)
        self.assertEqual(report["signals"]["processes"]["top_cpu"][0]["name"], "x.exe")
        self.assertNotIn("pid", report["signals"]["processes"]["top_cpu"][0])
        evaluate.assert_called_once()
        self.assertTrue(report["generated_at"])

    def test_one_collector_failure_degrades_instead_of_failing_whole_report(self):
        with patch.object(maintenance_health.environment, "cpu_detail", side_effect=RuntimeError("boom")), \
             patch.object(maintenance_health.environment, "memory_usage", return_value={"percent": 35}), \
             patch.object(maintenance_health.environment, "disk_info", return_value=[("C:", 50, 100, 200)]), \
             patch.object(maintenance_health.environment, "process_count", return_value=99), \
             patch.object(maintenance_health.environment, "top_processes", return_value=[]), \
             patch.object(maintenance_health.environment, "startup_count", return_value=5), \
             patch.object(maintenance_health.environment, "network_status", return_value={"active_nics": ["Wi-Fi"]}), \
             patch.object(maintenance_health.environment, "uptime", return_value="1小时"), \
             patch.object(maintenance_health.environment, "recent_fault_events", return_value={"events": [], "logs_unavailable": []}):
            report = maintenance_health.checkup()

        self.assertTrue(report["ok"])
        self.assertIsNone(report["signals"]["cpu"])
        self.assertIn("cpu", report["coverage"]["unavailable_sections"])
        self.assertNotIn("boom", json.dumps(report, ensure_ascii=False))


class MaintenanceAcceptanceTests(unittest.TestCase):
    def test_cleanup_acceptance_rescans_and_explains_recycle_bin_space(self):
        note = maintenance_health.maintenance_acceptance_note(
            "clean_temp_files", {}, "completed"
        )
        self.assertIn("scan_temp_cleanup", note)
        self.assertIn("回收站", note)
        self.assertIn("清空回收站", note)

    def test_end_process_acceptance_uses_name_filter_not_cpu_ranking(self):
        note = maintenance_health.maintenance_acceptance_note(
            "end_process", {"pid": 7, "name": "chrome.exe"}, "completed"
        )
        self.assertIn("get_top_processes", note)
        self.assertIn("name=chrome.exe", note)
        self.assertIn("PID", note)

    def test_startup_acceptance_reads_back_and_mentions_undo(self):
        note = maintenance_health.maintenance_acceptance_note(
            "toggle_startup", {"name": "QQ"}, "completed"
        )
        self.assertIn("get_startup_entries", note)
        self.assertIn("撤销", note)

    def test_index_acceptance_uses_a_real_search_not_timestamp_alone(self):
        note = maintenance_health.maintenance_acceptance_note("rebuild_index", {}, "completed")
        self.assertIn("search_files", note)
        self.assertIn("时间戳", note)
        self.assertIn("不是唯一证据", note)

    def test_flush_dns_unknown_never_claims_network_recovery(self):
        note = maintenance_health.maintenance_acceptance_note(
            "network_repair", {"action": "flush_dns"}, "unknown"
        )
        self.assertIn("不要声称", note)
        self.assertIn("DNS", note)
        self.assertIn("不可自动验证", note)
        self.assertIn("不要声称网络已恢复", note)
        self.assertIn("需人工确认", note)
        self.assertIn("不要自动重放", note)

    def test_renew_ip_completed_only_verifies_adapter_not_internet(self):
        note = maintenance_health.maintenance_acceptance_note(
            "network_repair", {"action": "renew_ip"}, "completed"
        )
        self.assertIn("活动网卡", note)
        self.assertIn("未验证因特网", note)

    def test_open_settings_acceptance_observes_actual_page(self):
        note = maintenance_health.maintenance_acceptance_note(
            "open_settings", {"page": "display"}, "completed"
        )
        self.assertIn("observe_screen", note)
        self.assertIn("不代表已经修改", note)

    def test_non_maintenance_action_has_no_maintenance_note(self):
        self.assertEqual(
            maintenance_health.maintenance_acceptance_note("delegate_cli", {}, "completed"), ""
        )

    def test_prompt_requires_checkup_and_scoped_readback_without_auto_repair(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("maintenance_checkup", prompt)
        self.assertIn("体检不会自动修复", prompt)
        self.assertIn("acceptance_note", prompt)
        self.assertIn("flush_dns 只有命令退出码", prompt)
        self.assertIn("不要对所有非可视维护动作机械截图", prompt)

    @patch("app.ai_client.call_api")
    def test_rejected_maintenance_action_gets_no_acceptance_note(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [_tool_call("network_repair", {"action": "flush_dns"})]},
            {"role": "assistant", "content": "已取消，不执行"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 3, "max_actions_per_step": 2},
             "permissions": {"allow_network_repair": True}},
            [{"role": "user", "content": "刷新 DNS"}],
        )
        worker.action_requested.connect(
            lambda rid, _name, _args: worker.resolve_action(rid, False, "用户取消", status="failed")
        )
        worker.run()
        messages = mock_api.call_args_list[1].args[1]
        payload = json.loads(next(m["content"] for m in messages if m.get("role") == "tool"))
        self.assertFalse(payload["ok"])
        self.assertNotIn("acceptance_note", payload)

    @patch("app.ai_client.call_api")
    def test_worker_injects_unknown_network_acceptance_without_auto_replay(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [_tool_call("network_repair", {"action": "flush_dns"})]},
            {"role": "assistant", "content": "命令已执行，网络效果待确认"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 4, "max_actions_per_step": 2},
             "permissions": {"allow_network_repair": True}},
            [{"role": "user", "content": "刷新 DNS"}],
        )
        fired = []
        worker.action_requested.connect(
            lambda rid, name, args: (
                fired.append(name),
                worker.resolve_action(rid, True, "命令返回 0，效果未验证", status="unknown"),
            )
        )
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(fired, ["network_repair"])
        self.assertEqual(errors, [])
        self.assertEqual(ok, ["命令已执行，网络效果待确认"])
        messages = mock_api.call_args_list[1].args[1]
        payload = json.loads(next(m["content"] for m in messages if m.get("role") == "tool"))
        self.assertEqual(payload["status"], "unknown")
        self.assertFalse(payload["ok"])
        self.assertIn("不可自动验证", payload["acceptance_note"])
        self.assertIn("不要自动重放", payload["acceptance_note"])


class MaintenanceToolSurfaceTests(unittest.TestCase):
    def test_checkup_is_registered_as_no_argument_readonly_tool(self):
        spec = next(item for item in ai_client.TOOLS if item["function"]["name"] == "maintenance_checkup")
        self.assertEqual(spec["function"]["parameters"]["properties"], {})
        self.assertFalse(spec["function"]["parameters"]["additionalProperties"])
        self.assertEqual(ai_client.tool_label("maintenance_checkup"), "电脑维护体检")
        self.assertNotIn("maintenance_checkup", ai_client.SIDE_EFFECT_TOOLS)

    def test_brain_surface_count_evolves_to_70_with_all_actions(self):
        # v0.54.0：48 动作（含 clipboard_write_files、find_text_on_screen、open_chat_conversation）
        # + 22 只读（含 site_lookup、network_diagnose）= 70；v0.58.0 加 app_profile → 23 只读 = 71；
        # v0.59.0 加 sfc_scan + firewall_rule_lookup 两个动作 → 50 动作 + 23 只读 = 73；
        # 同版本再加 get_boot_time_report、get_device_driver_status 两个只读诊断工具
        # → 50 动作 + 25 只读 = 75；v0.61.0 加 search_chat_conversation 动作
        # → 51 动作 + 25 只读 = 76；v0.62.0 加 click_text_in_window 看图点字动作
        # → 52 动作 + 25 只读 = 77；v0.63.0 加 set_power_plan 动作 + get_power_plan_report
        # 只读诊断工具 → 53 动作 + 26 只读 = 79；v0.64.0 加 restart_service 动作 +
        # get_service_status 只读诊断工具 → 54 动作 + 27 只读 = 81；
        # v0.65.0 加 analyze_blue_screen 只读诊断工具（无新动作）→ 54 动作 + 28 只读 = 82；
        # v0.66.0 加 dism_scan 提权动作（无新只读工具）→ 55 动作 + 28 只读 = 83；
        # v0.67.0 加 edit_hosts 提权动作 + view_hosts 只读工具 → 56 动作 + 29 只读 = 85；
        # v0.69.0 加 empty_recycle_bin 提权动作（无新只读工具）→ 57 动作 + 29 只读 = 86；
        # v0.70.0 加 recall_fact 只读查询工具（无新动作）→ 57 动作 + 30 只读 = 87；
        # v0.73.0 加 send_mail 动作 + list_mails/read_mail 两个只读工具（QQ 邮箱）
        # → 58 动作 + 32 只读 = 90；v0.74.0 加 create_calendar_event 动作 +
        # list_calendars/list_calendar_events 两个只读工具（QQ 邮箱日历 CalDAV）
        # → 59 动作 + 34 只读 = 93；v0.75.0 加 delete_calendar_event 动作
        # （QQ 邮箱日历删除日程，无新只读工具）→ 60 动作 + 34 只读 = 94；
        # v0.79.0 加 set_volume 动作（精确音量，无新只读工具）→ 61 动作 + 34 只读 = 95；
        # v0.80.0 加 web_search/fetch_page 两个只读工具 → 61 动作 + 36 只读 = 97；
        # v0.81.0 加 search_content 只读工具（文档正文全文检索）→ 61 动作 + 37 只读 = 98。
        # v0.82.0 加 list_windows 只读工具 + 4 个键鼠原语（scroll/drag/double/right）
        #        → 65 动作 + 38 只读 = 103。
        # v0.84.0 加 4 个新建文档动作（无新只读工具）→ 69 动作 + 38 只读 = 107。
        # v1.0.7 加 confirm_fact（候选记忆升级为已确认）→ 69 动作 + 39 只读 = 108。
        # v1.0.26 加 resolve_name（转写错字时按读音找本机名字，无新动作）→ 69 动作 + 40 只读 = 109。
        # v1.0.30 加 recent_activity（本机活动时间线）→ 69 动作 + 41 只读 = 110。
        names = {spec["function"]["name"] for spec in ai_client.TOOLS}
        self.assertEqual(len(ai_client.TOOLS), 110)
        self.assertEqual(len(names), 110)
        self.assertIn("maintenance_checkup", names)
        self.assertIn("network_diagnose", names)

    def test_dispatcher_rejects_extra_arguments(self):
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("maintenance_checkup", {"repair": True})

    def test_dispatcher_returns_checkup_and_never_requests_action(self):
        sentinel = {"ok": True, "tool": "maintenance_checkup", "overall": "unknown"}
        with patch.object(ai_client.maintenance_health, "checkup", return_value=sentinel) as checkup:
            result = ai_client.run_readonly_tool("maintenance_checkup", {})
        self.assertEqual(result, sentinel)
        checkup.assert_called_once_with()

    @patch("app.ai_client.call_api")
    def test_worker_runs_checkup_as_readonly_without_confirmation(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [_tool_call("maintenance_checkup")]},
            {"role": "assistant", "content": "体检完成"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 3, "max_actions_per_step": 2}},
            [{"role": "user", "content": "只体检不修复"}],
        )
        actions_requested = []
        worker.action_requested.connect(lambda *args: actions_requested.append(args))
        with patch.object(ai_client.maintenance_health, "checkup", return_value={"ok": True, "read_only": True}):
            worker.run()
        self.assertEqual(actions_requested, [])
        messages = mock_api.call_args_list[1].args[1]
        payload = json.loads(next(m["content"] for m in messages if m.get("role") == "tool"))
        self.assertTrue(payload["read_only"])


class MaintenanceVerificationSemanticsTests(unittest.TestCase):
    def test_rebuild_verification_rejects_preexisting_fresh_timestamp(self):
        class FakeIndex:
            def __init__(self, last_scan):
                self.last_scan = last_scan
                self.closed = False

            def status(self):
                return {"indexed_count": 3, "last_scan": self.last_scan}

            def index_roots(self, incremental=False):
                self.last_scan = time.time() - 3600  # 模拟没有更新成功
                return {}

            def close(self):
                self.closed = True

        fake = FakeIndex(time.time() - 5)
        value = {}
        with patch.object(maintenance.file_index, "FileIndex", return_value=fake):
            maintenance.execute("rebuild_index", value)
            verified, note = maintenance.verify("rebuild_index", value)
        self.assertFalse(verified)
        self.assertIn("本次重建", note)
        self.assertIn("_rebuild_started_at", value)
        self.assertTrue(fake.closed)

    def test_rebuild_verification_accepts_timestamp_after_this_execution(self):
        class FakeIndex:
            def __init__(self):
                self.last_scan = time.time() - 3600

            def status(self):
                return {"indexed_count": 3, "last_scan": self.last_scan}

            def index_roots(self, incremental=False):
                self.last_scan = time.time()
                return {}

            def close(self):
                pass

        fake = FakeIndex()
        value = {}
        with patch.object(maintenance.file_index, "FileIndex", return_value=fake):
            maintenance.execute("rebuild_index", value)
            verified, note = maintenance.verify("rebuild_index", value)
        self.assertTrue(verified)
        self.assertIn("本次重建", note)

    def test_flush_dns_returns_unverifiable_with_honest_note(self):
        verified, note = maintenance.verify("network_repair", "flush_dns")
        self.assertIsNone(verified)
        self.assertIn("退出码", note)
        self.assertIn("不能据此断言", note)

    def test_renew_ip_note_limits_claim_to_active_adapter(self):
        with patch.object(maintenance_health.environment, "network_status", return_value={"active_nics": ["Wi-Fi"]}):
            verified, note = maintenance.verify("network_repair", "renew_ip")
        self.assertTrue(verified)
        self.assertIn("未验证因特网", note)

    def test_partial_temp_cleanup_does_not_say_complete(self):
        with tempfile.TemporaryDirectory() as root:
            existing = os.path.join(root, "old.tmp")
            with open(existing, "wb") as handle:
                handle.write(b"1234")
            info = os.lstat(existing)
            now = time.time() - 10 * 86400
            os.utime(existing, (now, now))
            info = os.lstat(existing)
            value = {
                "root": os.path.realpath(root),
                "files": [
                    {"path": existing, "size": info.st_size, "mtime_ns": info.st_mtime_ns,
                     "file_id": info.st_ino},
                    {"path": os.path.join(root, "missing.tmp"), "size": 1,
                     "mtime_ns": 0, "file_id": 0},
                ],
            }
            with patch.object(actions, "_trash_file", side_effect=lambda path: os.remove(path)):
                result = actions.execute("clean_temp_files", value)
            self.assertTrue(result.startswith("清理部分完成"))
            self.assertIn("跳过 1", result)
            self.assertIn("移入回收站失败 0", result)


if __name__ == "__main__":
    unittest.main()
