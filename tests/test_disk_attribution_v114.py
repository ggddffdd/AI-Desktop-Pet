"""v1.0.14 磁盘占用归因：只读、零副作用、不武装清理清单（改坏必红）。

核心纪律（每条都有判据钉住）：
1. 归因只统计体积，**绝不写 `_cleanup_preview`** —— 体检顺手武装删除清单
   等于把「只读体检」变成「待执行清理」，这是原判据明令禁止的。
2. 绝不删除、绝不移动任何文件。
3. 限深度、限时间、限条目数 —— 全盘扫描会拖垮体检。
4. 任何一段失败都降级，不让归因把体检带崩。
5. 归因是近似值，**不等于可释放空间**，不得在文案里承诺。
6. 磁盘健康时不采归因（不白花 3 秒）。
7. `next_tool` 护栏保持 `scan_temp_cleanup`，归因不得替换或绕过它。
"""
import os
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import environment, maintenance_health


def _tight_signals(with_attribution=True):
    signals = {
        "disks": [
            {"drive": "D:", "used_percent": 93, "used_gb": 180.0,
             "total_gb": 200.0, "free_gb": 14.0},
        ],
    }
    if with_attribution:
        signals["disk_attribution"] = {
            "read_only": True,
            "deleted": False,
            "armed_cleanup": False,
            "sections": [{
                "drive": "D:",
                "scanned_depth": 2,
                "top_dirs": [
                    {"name": "BigDir", "size_gb": 3.97, "truncated": False},
                    {"name": "MidDir", "size_gb": 1.61, "truncated": False},
                ],
            }],
            "user_temp": {"size_mb": 7453.5, "truncated": False},
            "recycle_bin_gb": 1.37,
            "errors": [],
        }
    return signals


class AttributionReadOnlyTests(unittest.TestCase):
    """归因必须零副作用。"""

    def test_attribution_never_arms_cleanup_preview(self):
        """最关键一条：归因不得写 _cleanup_preview（否则体检就武装了删除清单）。"""
        before = environment._cleanup_preview
        result = environment.disk_usage_attribution(drive="D:")
        self.assertIs(environment._cleanup_preview, before,
                      "归因写入了清理清单，违反只读体检纪律")
        self.assertFalse(result["armed_cleanup"])

    def test_attribution_declares_itself_read_only(self):
        result = environment.disk_usage_attribution(drive="D:")
        self.assertTrue(result["read_only"])
        self.assertFalse(result["deleted"])
        self.assertFalse(result["armed_cleanup"])

    def test_attribution_never_deletes_files(self):
        """真建临时目录，跑完必须一个文件都不少。"""
        with tempfile.TemporaryDirectory() as root:
            sub = os.path.join(root, "payload")
            os.makedirs(sub)
            for index in range(5):
                with open(os.path.join(sub, f"f{index}.bin"), "wb") as handle:
                    handle.write(b"x" * 2048)
            before = sorted(os.listdir(sub))
            result = environment.disk_usage_attribution(drive=root[:2])
            self.assertFalse(result["deleted"])
            self.assertEqual(sorted(os.listdir(sub)), before,
                             "归因删除了文件")

    def test_attribution_note_never_promises_reclaimable_space(self):
        """近似值不得被说成可释放空间。"""
        result = environment.disk_usage_attribution(drive="D:")
        self.assertIn("近似值", result["note"])
        self.assertIn("不等于可释放空间", result["note"])
        self.assertIn("未生成可执行清理清单", result["note"])


class AttributionBoundsTests(unittest.TestCase):
    """归因必须有界，不能拖垮体检。"""

    def test_time_budget_is_respected(self):
        started = time.monotonic()
        environment.disk_usage_attribution(drive="D:", time_budget=0.5)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 8.0, "归因超出时间预算过多")

    def test_depth_is_limited_not_full_scan(self):
        # 不依赖真实 D 盘（非 Windows 没有 D 盘 → sections 为空 → 断言空转，
        # M6「把默认深度 2 放开成 64」就抓不住）。用临时目录造夹具：
        # 默认深度下 scanned_depth 报 2，改坏默认常量后报 64，稳定区分。
        root = tempfile.mkdtemp(prefix="pet_depth_")
        try:
            for rel in ("a/b/c/d/e/f", "a/b/c/x", "top"):
                os.makedirs(os.path.join(root, rel), exist_ok=True)
            # 关键：不显式传 max_depth，否则测的是传入值而不是默认常量，M6 抓不到。
            result = environment.disk_usage_attribution(drive=root)
            self.assertTrue(result["sections"],
                            "夹具目录应至少产生一个分区段（空 sections = 断言空转，不算数）")
            for section in result["sections"]:
                self.assertIn("scanned_depth", section)
                self.assertLessEqual(section["scanned_depth"], 2)
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)

    def test_top_n_is_capped(self):
        result = environment.disk_usage_attribution(drive="D:", top_n=3)
        for section in result["sections"]:
            self.assertLessEqual(len(section["top_dirs"]), 3)

    def test_top_dirs_sorted_descending(self):
        result = environment.disk_usage_attribution(drive="D:", top_n=5)
        for section in result["sections"]:
            sizes = [item["size_gb"] for item in section["top_dirs"]]
            self.assertEqual(sizes, sorted(sizes, reverse=True),
                             "Top 目录未按体积降序，报告会给用户错的优先级")


class AttributionDegradeTests(unittest.TestCase):
    """任何一段失败都降级，不得把体检带崩。"""

    def test_partition_failure_returns_errors_not_raise(self):
        with patch.object(environment.psutil, "disk_partitions",
                          side_effect=RuntimeError("boom")):
            result = environment.disk_usage_attribution()
        self.assertTrue(result["read_only"])
        self.assertIn("partitions", result["errors"])

    def test_bad_drive_degrades(self):
        result = environment.disk_usage_attribution(drive="Z:")
        self.assertTrue(result["read_only"])
        self.assertFalse(result["armed_cleanup"])


class AttributionWiringTests(unittest.TestCase):
    """归因接进体检时不得破坏既有护栏。"""

    def test_next_tool_guard_is_preserved(self):
        """归因不得替换或绕过 next_tool 护栏。"""
        report = maintenance_health.evaluate(_tight_signals())
        finding = next(item for item in report["findings"] if item["code"] == "disk_low")
        self.assertEqual(finding["next_tool"], "scan_temp_cleanup")

    def test_attribution_is_attached_to_disk_low(self):
        report = maintenance_health.evaluate(_tight_signals())
        finding = next(item for item in report["findings"] if item["code"] == "disk_low")
        self.assertIn("attribution", finding)
        self.assertTrue(finding["attribution"]["read_only"])
        self.assertFalse(finding["attribution"]["armed_cleanup"])

    def test_evidence_mentions_top_dirs_and_temp_and_recycle(self):
        report = maintenance_health.evaluate(_tight_signals())
        finding = next(item for item in report["findings"] if item["code"] == "disk_low")
        self.assertIn("BigDir", finding["evidence"])
        self.assertIn("7453.5MB", finding["evidence"])
        self.assertIn("回收站", finding["evidence"])
        self.assertIn("只读近似值", finding["evidence"])

    def test_missing_attribution_does_not_crash(self):
        report = maintenance_health.evaluate(_tight_signals(with_attribution=False))
        finding = next(item for item in report["findings"] if item["code"] == "disk_low")
        self.assertNotIn("attribution", finding)
        self.assertEqual(finding["next_tool"], "scan_temp_cleanup")

    def test_healthy_disk_has_no_attribution_and_no_finding(self):
        signals = {"disks": [{"drive": "C:", "used_percent": 55, "used_gb": 110.0,
                              "total_gb": 200.0, "free_gb": 90.0}]}
        report = maintenance_health.evaluate(signals)
        self.assertEqual(report["findings"], [])

    def test_collect_skips_attribution_when_disk_is_healthy(self):
        """磁盘健康时不采归因——不白花 3 秒。"""
        with patch.object(environment, "disk_info",
                          return_value=[("C:", 55, 110.0, 200.0)]), \
             patch.object(environment, "disk_usage_attribution") as attribution:
            signals, _errors = maintenance_health.collect()
        attribution.assert_not_called()
        self.assertIsNone(signals["disk_attribution"])

    def test_collect_gathers_attribution_when_disk_is_tight(self):
        with patch.object(environment, "disk_info",
                          return_value=[("D:", 93, 180.0, 200.0)]), \
             patch.object(environment, "disk_usage_attribution",
                          return_value={"sections": [{"drive": "D:", "top_dirs": []}],
                                        "read_only": True}) as attribution:
            signals, _errors = maintenance_health.collect()
        attribution.assert_called_once()
        self.assertIsNotNone(signals["disk_attribution"])

    def test_collect_degrades_when_attribution_raises(self):
        """归因抛异常时 collect 仍要返回，不拖垮体检。"""
        with patch.object(environment, "disk_info",
                          return_value=[("D:", 93, 180.0, 200.0)]), \
             patch.object(environment, "disk_usage_attribution",
                          side_effect=RuntimeError("boom")):
            signals, errors = maintenance_health.collect()
        self.assertIsNone(signals["disk_attribution"])
        self.assertIn("disk_attribution", errors)

    def test_checkup_still_never_calls_scan_temp_cleanup(self):
        """原判据的红线：体检不得调 scan_temp_cleanup。归因上线后仍必须成立。"""
        with patch.object(environment, "scan_temp_cleanup",
                          side_effect=AssertionError("体检不得扫描并武装清理清单")):
            report = maintenance_health.checkup()
        self.assertEqual(report["tool"], "maintenance_checkup")
        self.assertTrue(report["read_only"])


class AttributionCoverageHonestyTests(unittest.TestCase):
    """coverage 必须如实反映有没有真扫，不能谎称。"""

    def test_coverage_reports_sized_only_when_attribution_present(self):
        report = maintenance_health.evaluate(_tight_signals())
        self.assertEqual(report["coverage"]["temp_cleanup"], "sized_only")
        self.assertEqual(report["coverage"]["recycle_bin"], "sized_only")

    def test_coverage_stays_not_scanned_without_attribution(self):
        report = maintenance_health.evaluate(_tight_signals(with_attribution=False))
        self.assertEqual(report["coverage"]["temp_cleanup"], "not_scanned")
        self.assertEqual(report["coverage"]["recycle_bin"], "not_inspected")

    def test_note_disclaims_attribution_is_not_reclaimable(self):
        report = maintenance_health.evaluate(_tight_signals())
        self.assertIn("不等于可释放空间", report["note"])
        self.assertIn("没有生成清理清单", report["note"])


class AttributionNotOverclaimedTests(unittest.TestCase):
    """归因不得被当成故障诊断或自动修复。"""

    def test_report_level_flags_unchanged(self):
        report = maintenance_health.evaluate(_tight_signals())
        self.assertTrue(report["read_only"])
        self.assertFalse(report["auto_fix"])

    def test_empty_sections_do_not_fabricate_attribution(self):
        """归因回来了但没有 sections 时，不能硬挂 attribution。"""
        signals = _tight_signals()
        signals["disk_attribution"] = {"read_only": True, "sections": []}
        report = maintenance_health.evaluate(signals)
        finding = next(item for item in report["findings"] if item["code"] == "disk_low")
        self.assertNotIn("attribution", finding)
        self.assertEqual(report["coverage"]["temp_cleanup"], "not_scanned")


if __name__ == "__main__":
    unittest.main()
