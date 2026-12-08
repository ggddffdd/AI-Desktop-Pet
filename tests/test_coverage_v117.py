# -*- coding: utf-8 -*-
"""v1.0.17：补齐体检三项原来恒标「没查」的 coverage。

钉住的行为（改坏必红）：
1. 三项都**真采集**，coverage 如实改口（status_read / tested / sized_only）。
2. 采集失败/测不到时**仍如实标未查**，绝不谎称已查（测不到 ≠ 已测）。
3. 全程只读：索引不触发建索引扫描、回收站不清空、可达性不改网络设置、
   绝不武装清理清单（既有判据明令体检不得调 scan_temp_cleanup）。
4. 联网可达性**只测 DNS 不 ping**——ICMP 常被封禁，通了也会误报不可达。
5. 任一项失败降级，不拖垮整份体检。

⚠️ 判据写法纪律（v1.0.16 教训）：凡靠 assertIn/assertNotIn 源码字符串的判据
都要问「改坏了它会红吗」。本文件全部用**真调用 + 真断言返回值**，不查源码字符串。
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import environment, maintenance_health


def _signals(**overrides):
    base = {
        "cpu": {"percent": 18, "logical_cores": 8, "sample_seconds": 0.3},
        "memory": {"percent": 42, "used_gb": 6.0, "total_gb": 16.0},
        "disks": [{"drive": "C:", "used_percent": 55, "used_gb": 110.0,
                   "total_gb": 200.0, "free_gb": 90.0}],
        "processes": {"count": 120, "top_cpu": []},
        "startup_entry_count": 6,
        "network": {"active_nics": ["Ethernet"], "up_mb": 1.0, "down_mb": 2.0,
                    "upload_kb_per_s": 3.0, "download_kb_per_s": 4.0,
                    "sample_seconds": 0.5},
        "recent_faults": {"lookback_hours": 24, "count": 0, "logs_unavailable": []},
        "uptime": "2小时30分",
    }
    base.update(overrides)
    return base


class RecycleBinUsageTests(unittest.TestCase):
    """environment.recycle_bin_usage：独立统计，不依赖磁盘归因。"""

    def test_reports_size_and_stays_read_only(self):
        with mock.patch.object(environment, "_dir_size_limited",
                               return_value=(2 * 1024 ** 3, False)), \
             mock.patch.object(environment.psutil, "disk_partitions",
                               return_value=[mock.Mock(mountpoint="C:\\", opts="fixed")]), \
             mock.patch.object(environment.os.path, "isdir", return_value=True), \
             mock.patch.object(environment.os.path, "islink", return_value=False):
            result = environment.recycle_bin_usage()

        self.assertTrue(result["read_only"])
        self.assertFalse(result["emptied"], "绝不能清空回收站")
        self.assertFalse(result["armed_cleanup"], "绝不能武装清理清单")
        self.assertEqual(result["size_gb"], 2.0)
        self.assertFalse(result["truncated"])

    def test_never_arms_cleanup_preview(self):
        """这是与 scan_temp_cleanup 的根本区别：只统计，不备删除清单。"""
        before = environment._cleanup_preview
        environment.recycle_bin_usage()
        self.assertIs(environment._cleanup_preview, before,
                      "回收站统计不得写 _cleanup_preview")

    def test_partition_failure_degrades(self):
        with mock.patch.object(environment.psutil, "disk_partitions",
                               side_effect=RuntimeError("boom")):
            result = environment.recycle_bin_usage()
        self.assertIn("partitions", result["errors"])
        self.assertFalse(result["armed_cleanup"])

    def test_missing_recycle_dir_is_not_an_error(self):
        """盘上没有 $Recycle.Bin 属正常（空回收站），不该记成错误。"""
        with mock.patch.object(environment.psutil, "disk_partitions",
                               return_value=[mock.Mock(mountpoint="C:\\", opts="fixed")]), \
             mock.patch.object(environment.os.path, "isdir", return_value=False):
            result = environment.recycle_bin_usage()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["size_gb"], 0.0)


class InternetReachabilityTests(unittest.TestCase):
    """environment.internet_reachability：只测 DNS，不 ping。"""

    def test_resolved_means_reachable(self):
        with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("1.2.3.4", 0))]):
            result = environment.internet_reachability()
        self.assertTrue(result["available"])
        self.assertTrue(result["reachable"])
        self.assertEqual(result["domain"], environment._REACHABILITY_DOMAIN)

    def test_dns_failure_is_not_reachable(self):
        import socket as _socket
        with mock.patch("socket.getaddrinfo", side_effect=_socket.gaierror("nope")):
            result = environment.internet_reachability()
        self.assertFalse(result["available"], "解析失败必须标不可用")
        self.assertFalse(result["reachable"])
        self.assertIn("reason", result)

    def test_never_raises(self):
        """任何异常都降级，绝不能抛出去拖垮体检。"""
        with mock.patch("socket.getaddrinfo", side_effect=RuntimeError("boom")):
            try:
                result = environment.internet_reachability()
            except Exception as exc:  # noqa: BLE001
                self.fail("探测必须降级，却抛出了 %s: %s" % (type(exc).__name__, exc))
        self.assertFalse(result["available"])

    def test_target_is_hardcoded_not_caller_supplied(self):
        """目标域名写死，防止被当成内网扫描工具。"""
        import inspect
        sig = inspect.signature(environment.internet_reachability)
        default = sig.parameters["domain"].default
        self.assertEqual(default, environment._REACHABILITY_DOMAIN)
        self.assertTrue(default, "默认域名不能为空")

    def test_does_not_shell_out_to_ping(self):
        """只测 DNS：真调用时不得起 ping 子进程。"""
        with mock.patch("subprocess.run") as runner, \
             mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("1.2.3.4", 0))]):
            environment.internet_reachability()
        runner.assert_not_called()


class CoverageHonestyTests(unittest.TestCase):
    """coverage 必须如实：采到了标实况，采不到仍标未查。"""

    def test_collected_sections_are_reported_as_checked(self):
        signals = _signals(
            file_index={"indexed_count": 100, "last_scan": 1.0, "roots_count": 2,
                        "fts5": True, "content_files": 3, "content_chunks": 9},
            internet_reachability={"available": True, "reachable": True,
                                   "domain": "www.baidu.com", "elapsed_ms": 20.0,
                                   "reason": ""},
            recycle_bin={"size_gb": 1.5, "truncated": False, "drive_count": 2,
                         "emptied": False},
        )
        report = maintenance_health.evaluate(signals)
        self.assertEqual(report["coverage"]["file_index"], "status_read")
        self.assertEqual(report["coverage"]["internet_reachability"], "tested")
        self.assertEqual(report["coverage"]["recycle_bin"], "sized_only")

    def test_missing_sections_still_marked_unchecked(self):
        """没提供数据时不得谎称已查。"""
        report = maintenance_health.evaluate(_signals())
        self.assertEqual(report["coverage"]["file_index"], "not_inspected")
        self.assertEqual(report["coverage"]["internet_reachability"], "not_tested")
        self.assertEqual(report["coverage"]["recycle_bin"], "not_inspected")

    def test_probe_failure_is_not_reported_as_tested(self):
        """探测失败 ≠ 已测：必须标 test_failed，不能标 tested。"""
        signals = _signals(
            internet_reachability={"available": False, "reachable": False,
                                   "domain": "www.baidu.com", "elapsed_ms": None,
                                   "reason": "探测未完成：TimeoutError"},
        )
        report = maintenance_health.evaluate(signals)
        self.assertEqual(report["coverage"]["internet_reachability"], "test_failed")
        self.assertNotEqual(report["coverage"]["internet_reachability"], "tested")

    def test_recycle_bin_from_attribution_still_counts(self):
        """v1.0.14 归因顺带算过回收站时，仍算 sized_only（别退化）。"""
        signals = _signals(disk_attribution={
            "read_only": True, "deleted": False, "armed_cleanup": False,
            "sections": [{"drive": "D:", "top_dirs": [
                {"name": "X", "size_gb": 1.0, "truncated": False}]}],
            "user_temp": {"size_mb": 10.0, "truncated": False},
            "recycle_bin_gb": 1.2, "errors": [],
        })
        report = maintenance_health.evaluate(signals)
        self.assertEqual(report["coverage"]["recycle_bin"], "sized_only")

    def test_note_no_longer_claims_untested(self):
        """note 文案必须跟上：不能再写「未测试因特网可达性」。"""
        signals = _signals(
            internet_reachability={"available": True, "reachable": True,
                                   "domain": "www.baidu.com", "elapsed_ms": 20.0,
                                   "reason": ""},
        )
        report = maintenance_health.evaluate(signals)
        self.assertNotIn("未测试因特网可达性", report["note"])


class NormalizeTests(unittest.TestCase):
    """归一化层：坏输入一律降级为 None，不编造。"""

    def test_file_index_normalize_keeps_useful_fields_only(self):
        raw = {"indexed_count": 36613, "last_scan": 1796234566.4,
               "roots": ["C:\\a", "C:\\b"], "database": "C:\\secret\\idx.db",
               "fts5": True, "content_files": 2779, "content_chunks": 45373}
        out = maintenance_health._normalize_file_index(raw)
        self.assertEqual(out["indexed_count"], 36613)
        self.assertEqual(out["roots_count"], 2)
        self.assertTrue(out["fts5"])
        self.assertNotIn("database", out, "数据库路径属实现细节，不该外泄")

    def test_file_index_normalize_rejects_non_dict(self):
        self.assertIsNone(maintenance_health._normalize_file_index(None))
        self.assertIsNone(maintenance_health._normalize_file_index("x"))

    def test_file_index_normalize_rejects_bool_count(self):
        """bool 是 int 的子类，必须显式拒掉，否则 True 会被当成 1 条索引。"""
        self.assertIsNone(maintenance_health._normalize_file_index(
            {"indexed_count": True}))

    def test_reachability_normalize_never_claims_reachable_when_unavailable(self):
        out = maintenance_health._normalize_reachability(
            {"available": False, "reachable": True, "domain": "x"})
        self.assertFalse(out["reachable"],
                         "探测不可用时绝不能因为原始 reachable=True 就报可达")

    def test_recycle_normalize_requires_real_size(self):
        self.assertIsNone(maintenance_health._normalize_recycle_bin(
            {"size_gb": None}))
        self.assertIsNone(maintenance_health._normalize_recycle_bin({}))
        out = maintenance_health._normalize_recycle_bin(
            {"size_gb": 1.25, "truncated": True, "drives": [{}, {}]})
        self.assertEqual(out["size_gb"], 1.25)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["drive_count"], 2)
        self.assertFalse(out["emptied"])


class CollectIntegrationTests(unittest.TestCase):
    """collect 真接线：三项都采，失败降级不崩。"""

    def _patch_all(self, **overrides):
        defaults = {
            "cpu_detail": (12, 8),
            "memory_usage": {"percent": 35},
            "disk_info": [("C:", 50, 100, 200)],
            "process_count": 99,
            "top_processes": [("x.exe", 4.0)],
            "startup_count": 5,
            "network_status": {"active_nics": ["Wi-Fi"]},
            "uptime": "1小时",
            "recent_fault_events": {"events": [], "logs_unavailable": []},
        }
        defaults.update(overrides)
        stack = []
        for name, value in defaults.items():
            if isinstance(value, Exception):
                p = mock.patch.object(environment, name, side_effect=value)
            else:
                p = mock.patch.object(environment, name, return_value=value)
            stack.append(p)
        return stack

    def test_collect_gathers_all_three_sections(self):
        patches = self._patch_all()
        for p in patches:
            p.start()
        try:
            with mock.patch.object(maintenance_health, "_collect_file_index_status",
                                   return_value={"indexed_count": 42, "last_scan": 1.0,
                                                  "roots": ["C:\\"], "fts5": True,
                                                  "content_files": 1,
                                                  "content_chunks": 2}), \
                 mock.patch.object(environment, "internet_reachability",
                                   return_value={"available": True, "reachable": True,
                                                  "domain": "www.baidu.com",
                                                  "elapsed_ms": 12.0, "reason": ""}), \
                 mock.patch.object(environment, "recycle_bin_usage",
                                   return_value={"read_only": True, "emptied": False,
                                                  "armed_cleanup": False,
                                                  "size_gb": 0.5, "truncated": False,
                                                  "drives": [{}], "errors": []}):
                signals, errors = maintenance_health.collect()
        finally:
            for p in patches:
                p.stop()

        self.assertEqual(signals["file_index"]["indexed_count"], 42)
        self.assertTrue(signals["internet_reachability"]["reachable"])
        self.assertEqual(signals["recycle_bin"]["size_gb"], 0.5)
        self.assertEqual(errors, [])

    def test_file_index_failure_degrades_without_breaking_report(self):
        patches = self._patch_all()
        for p in patches:
            p.start()
        try:
            with mock.patch.object(maintenance_health, "_collect_file_index_status",
                                   side_effect=RuntimeError("库打不开")), \
                 mock.patch.object(environment, "internet_reachability",
                                   return_value={"available": True, "reachable": True,
                                                  "domain": "www.baidu.com",
                                                  "elapsed_ms": 12.0, "reason": ""}), \
                 mock.patch.object(environment, "recycle_bin_usage",
                                   return_value={"size_gb": 0.5, "truncated": False,
                                                  "drives": [{}], "errors": []}):
                signals, errors = maintenance_health.collect()
        finally:
            for p in patches:
                p.stop()

        self.assertIsNone(signals["file_index"])
        self.assertIn("file_index", errors)
        self.assertIsNotNone(signals["recycle_bin"], "一项失败不能拖垮其他项")

    def test_collect_never_calls_scan_temp_cleanup(self):
        """既有铁律：体检不得扫描并武装清理清单。三项新采集也一样。"""
        patches = self._patch_all()
        for p in patches:
            p.start()
        try:
            with mock.patch.object(environment, "scan_temp_cleanup",
                                   side_effect=AssertionError("体检不得武装清理清单")), \
                 mock.patch.object(maintenance_health, "_collect_file_index_status",
                                   return_value={"indexed_count": 1, "last_scan": 1.0,
                                                  "roots": [], "fts5": False,
                                                  "content_files": 0,
                                                  "content_chunks": 0}), \
                 mock.patch.object(environment, "internet_reachability",
                                   return_value={"available": True, "reachable": True,
                                                  "domain": "x", "elapsed_ms": 1.0,
                                                  "reason": ""}), \
                 mock.patch.object(environment, "recycle_bin_usage",
                                   return_value={"size_gb": 0.0, "truncated": False,
                                                  "drives": [], "errors": []}):
                signals, _errors = maintenance_health.collect()
        finally:
            for p in patches:
                p.stop()
        self.assertIsNotNone(signals["recycle_bin"])

    def test_file_index_status_does_not_trigger_indexing(self):
        """体检只读库计数，绝不能触发建索引扫描（全盘走目录）。"""
        from app import file_index as fi

        with mock.patch.object(fi.FileIndex, "index_roots",
                               side_effect=AssertionError("体检不得建索引")), \
             mock.patch.object(fi.FileIndex, "ensure_indexed",
                               side_effect=AssertionError("体检不得触发索引刷新")), \
             mock.patch.object(fi.FileIndex, "index_content",
                               side_effect=AssertionError("体检不得建内容索引")):
            try:
                maintenance_health._collect_file_index_status()
            except AssertionError as exc:
                self.fail("体检触发了建索引：%s" % exc)
            except Exception:
                pass  # 库打不开等真实环境问题与本判据无关


if __name__ == "__main__":
    unittest.main()
