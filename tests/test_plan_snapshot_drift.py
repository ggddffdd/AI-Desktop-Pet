# -*- coding: utf-8 -*-
"""ROADMAP 第 11 项（v0.26.1）：计划步骤匹配对快照漂移的容错。

同文件多步 append/overwrite（或同工作簿多步写单元格）时，前一步写入会使
计划值里的 snapshot（size/mtime_ns/file_id）漂移。_match_planned_action 若把
snapshot 计入整值比对，后续步骤会被误判为计划外，丢失 plan_step 编号与工作流
依赖记账。修复：计划身份比对只忽略 snapshot，其余字段仍严格相等。

双向判据：
  A 容错——仅 snapshot 漂移仍判为计划内（文件族 + 办公族 + 非 dict 值）。
  B 严格——path/content/tool/is_dir/cells 等任一身份字段不同即不匹配（不误放）。
  C 下游未放宽——value_key 仍对 snapshot 敏感、revalidate 仍拒漂移（目标复核 intact）。
"""
import unittest
from unittest.mock import patch

from app import ai_client, capabilities, file_ops


def _worker():
    return ai_client.ChatWorker(
        {"ai": {"stream": False}, "agent": {"max_model_rounds": 4}},
        [{"role": "user", "content": "测试"}],
    )


def _step(tool, value):
    return {"tool": tool, "value": value, "value_key": capabilities.value_key(value),
            "risk": "high", "source_index": 1}


class PlanIdentityTests(unittest.TestCase):
    """_plan_identity 纯函数：只剔除 snapshot，其余原样。"""

    def test_strips_only_snapshot(self):
        v = {"path": "P", "content": "X", "snapshot": {"size": 1, "mtime_ns": 2, "file_id": 3}}
        self.assertEqual(ai_client.ChatWorker._plan_identity(v), {"path": "P", "content": "X"})

    def test_non_dict_passthrough(self):
        self.assertEqual(ai_client.ChatWorker._plan_identity("https://x"), "https://x")
        self.assertEqual(ai_client.ChatWorker._plan_identity(7), 7)

    def test_no_snapshot_dict_unchanged(self):
        v = {"path": "P", "is_dir": False}
        self.assertEqual(ai_client.ChatWorker._plan_identity(v), v)


class SnapshotDriftMatchTests(unittest.TestCase):
    """A 容错 + B 严格：_match_planned_action 真执行链路。"""

    def _match(self, step_tool, step_value, call_name, fresh_value):
        w = _worker()
        w._approved_plan_steps = [_step(step_tool, step_value)]
        with patch.object(capabilities, "validate", return_value=("label", fresh_value)):
            return w._match_planned_action(call_name, {"path": "P", "content": "X"})

    # ---- A 容错：仅 snapshot 漂移仍计划内 ----
    def test_append_drifted_snapshot_matches(self):
        plan = {"path": "P", "content": "X", "snapshot": {"size": 10, "mtime_ns": 1, "file_id": 9}}
        fresh = {"path": "P", "content": "X", "snapshot": {"size": 20, "mtime_ns": 2, "file_id": 9}}
        res = self._match("append_text_file", plan, "append_text_file", fresh)
        self.assertIsNotNone(res, "前步写入致快照漂移，仍应判为计划内")
        self.assertEqual(res[0], 0)

    def test_overwrite_drifted_snapshot_matches(self):
        plan = {"path": "P", "content": "X", "snapshot": {"size": 10, "mtime_ns": 1, "file_id": 9}}
        fresh = {"path": "P", "content": "X", "snapshot": {"size": 99, "mtime_ns": 5, "file_id": 9}}
        self.assertIsNotNone(self._match("overwrite_text_file", plan, "overwrite_text_file", fresh))

    def test_xlsx_cells_drifted_snapshot_matches(self):
        plan = {"path": "P", "cells": {"A1": 1}, "sheet": "S", "snapshot": {"size": 1, "mtime_ns": 1, "file_id": 2}}
        fresh = {"path": "P", "cells": {"A1": 1}, "sheet": "S", "snapshot": {"size": 8, "mtime_ns": 9, "file_id": 2}}
        self.assertIsNotNone(self._match("xlsx_write_cells", plan, "xlsx_write_cells", fresh))

    def test_non_dict_value_exact_match(self):
        self.assertIsNotNone(self._match("open_website", "https://x", "open_website", "https://x"))

    # ---- B 严格：身份字段不同即不匹配 ----
    def test_different_content_no_match(self):
        plan = {"path": "P", "content": "X", "snapshot": {"size": 10, "mtime_ns": 1, "file_id": 9}}
        fresh = {"path": "P", "content": "Y", "snapshot": {"size": 10, "mtime_ns": 1, "file_id": 9}}
        self.assertIsNone(self._match("append_text_file", plan, "append_text_file", fresh))

    def test_different_path_no_match(self):
        plan = {"path": "P", "content": "X", "snapshot": {"size": 10, "mtime_ns": 1, "file_id": 9}}
        fresh = {"path": "Q", "content": "X", "snapshot": {"size": 10, "mtime_ns": 1, "file_id": 9}}
        self.assertIsNone(self._match("append_text_file", plan, "append_text_file", fresh))

    def test_different_tool_no_match(self):
        plan = {"path": "P", "content": "X", "snapshot": {"size": 10, "mtime_ns": 1, "file_id": 9}}
        fresh = {"path": "P", "content": "X", "snapshot": {"size": 10, "mtime_ns": 1, "file_id": 9}}
        self.assertIsNone(self._match("overwrite_text_file", plan, "append_text_file", fresh))

    def test_is_dir_difference_no_match(self):
        plan = {"path": "P", "is_dir": False, "snapshot": {"size": 1, "mtime_ns": 1, "file_id": 2}}
        fresh = {"path": "P", "is_dir": True, "snapshot": {"size": 1, "mtime_ns": 1, "file_id": 2}}
        self.assertIsNone(self._match("delete_path", plan, "delete_path", fresh))

    def test_cells_difference_no_match(self):
        plan = {"path": "P", "cells": {"A1": 1}, "sheet": "S", "snapshot": {"size": 1, "mtime_ns": 1, "file_id": 2}}
        fresh = {"path": "P", "cells": {"A1": 2}, "sheet": "S", "snapshot": {"size": 1, "mtime_ns": 1, "file_id": 2}}
        self.assertIsNone(self._match("xlsx_write_cells", plan, "xlsx_write_cells", fresh))

    def test_non_dict_value_difference_no_match(self):
        self.assertIsNone(self._match("open_website", "https://x", "open_website", "https://y"))

    def test_empty_plan_no_match(self):
        w = _worker()
        w._approved_plan_steps = []
        with patch.object(capabilities, "validate", return_value=("l", {"path": "P"})):
            self.assertIsNone(w._match_planned_action("append_text_file", {}))


class DownstreamNotRelaxedTests(unittest.TestCase):
    """C 目标复核未放宽：value_key 仍含 snapshot、revalidate 仍拒漂移。"""

    def test_value_key_still_snapshot_sensitive(self):
        a = {"path": "P", "content": "X", "snapshot": {"size": 1, "mtime_ns": 1, "file_id": 2}}
        b = {"path": "P", "content": "X", "snapshot": {"size": 9, "mtime_ns": 9, "file_id": 2}}
        self.assertNotEqual(capabilities.value_key(a), capabilities.value_key(b),
                            "value_key 必须仍对 snapshot 敏感（下游目标闸未放宽）")

    def test_revalidate_still_rejects_drift(self):
        stale = {"path": "P", "content": "X", "snapshot": {"size": 1, "mtime_ns": 1, "file_id": 2}}
        with patch.object(file_ops, "check_in_whitelist", return_value="P"), \
             patch.object(file_ops, "_snapshot_matches", return_value=False):
            with self.assertRaises(ValueError):
                file_ops.revalidate("append_text_file", stale)


if __name__ == "__main__":
    unittest.main()