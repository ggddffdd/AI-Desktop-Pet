# -*- coding: utf-8 -*-
"""v1.0.34 S4：六段计时 + 回放工具（纯标准库）。

判据：
1. begin/stamp/finish 一路记下 request/confirm/exec/verify/reply 各段毫秒；
2. 写独立 JSONL（按天文件），缺失阶段保持 null；prune 只删过期日期文件；
3. stage_durations 纯函数计算各段；replay_timings 输出 p50/p95 表；
4. ChatPanel.resolve_action 收到结果即收尾一条记录（旁路，异常静默）。
"""
import importlib.util
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from app import timing


def _load_replay():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "tools", "replay_timings.py")
    spec = importlib.util.spec_from_file_location("replay_timings", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TimingCoreTests(unittest.TestCase):
    def tearDown(self):
        with timing._lock:
            timing._active.clear()
        timing.unbind_current()

    def test_mark_is_int_monotonic(self):
        first = timing.mark()
        second = timing.mark()
        self.assertIsInstance(first, int)
        self.assertGreaterEqual(second, first)

    def test_full_stage_record_and_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            timing.begin("rid-1", "open_website", source="local", at=1000)
            timing.stamp("rid-1", "confirm_shown_at", at=1120)
            timing.stamp("rid-1", "confirm_decided_at", at=1620)
            timing.stamp("rid-1", "exec_start_at", at=1700)
            timing.stamp("rid-1", "exec_done_at", at=1900)
            timing.stamp("rid-1", "verify_done_at", at=1950)
            timing.stamp("rid-1", "reply_done_at", at=2000)
            record = timing.finish("rid-1", outcome="approved", status="completed",
                                   directory=tmp, now=1766160000)
            self.assertEqual(record["action"], "open_website")
            self.assertEqual(record["source"], "local")
            self.assertEqual(record["outcome"], "approved")
            durations = timing.stage_durations(record)
            self.assertEqual(durations["prep"], 120)
            self.assertEqual(durations["confirm"], 500)
            self.assertEqual(durations["exec"], 200)
            self.assertEqual(durations["verify"], 50)
            self.assertEqual(durations["reply"], 50)
            self.assertEqual(durations["total"], 1000)
            files = [n for n in os.listdir(tmp) if n.endswith(".jsonl")]
            self.assertEqual(len(files), 1)
            records = timing.read_records(os.path.join(tmp, files[0]))
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["request_id"], "rid-1")

    def test_stamp_writes_once_and_missing_stays_null(self):
        timing.begin("rid-2", "mouse_click", at=100)
        timing.stamp("rid-2", "exec_start_at", at=200)
        timing.stamp("rid-2", "exec_start_at", at=999)
        with timing._lock:
            live = dict(timing._active["rid-2"])
        self.assertEqual(live["exec_start_at"], 200)
        self.assertIsNone(live["confirm_shown_at"])
        self.assertIsNone(live["exec_done_at"])
        # finish 未给 directory 时走默认目录；这里只验证缺失阶段仍为 None
        with tempfile.TemporaryDirectory() as tmp:
            record = timing.finish("rid-2", outcome="approved", at=300, directory=tmp)
        self.assertIsNone(record["exec_done_at"])
        self.assertEqual(record["reply_done_at"], 300)
        durations = timing.stage_durations(record)
        self.assertIsNone(durations["confirm"])
        self.assertIsNone(durations["verify"])

    def test_unknown_request_stamp_is_noop(self):
        self.assertIsNone(timing.stamp("no-such-id", "exec_start_at"))
        self.assertIsNone(timing.finish("no-such-id", directory=""))

    def test_disabled_switch(self):
        self.assertTrue(timing.enabled({"system": {"timing_record": True}}))
        self.assertFalse(timing.enabled({"system": {"timing_record": False}}))
        self.assertTrue(timing.enabled({}))

    def test_prune_only_old_day_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("2020-01-01.jsonl", "2020-01-02.jsonl", "notes.txt"):
                with open(os.path.join(tmp, name), "w", encoding="utf-8") as handle:
                    handle.write("{}\n")
            now = time.mktime((2026, 12, 19, 12, 0, 0, 0, 0, -1))
            removed = timing.prune_timings(directory=tmp, keep_days=7, now=now)
            self.assertEqual(removed, 2)
            self.assertEqual(os.listdir(tmp), ["notes.txt"])
            self.assertEqual(timing.prune_timings(directory=os.path.join(tmp, "missing")), 0)

    def test_stage_durations_reply_falls_back_to_exec_done(self):
        record = {"request_at": 0, "exec_start_at": 10, "exec_done_at": 60,
                  "reply_done_at": 90}
        durations = timing.stage_durations(record)
        self.assertEqual(durations["exec"], 50)
        self.assertEqual(durations["reply"], 30)
        self.assertEqual(durations["total"], 90)
        self.assertIsNone(durations["confirm"])


class ReplayToolTests(unittest.TestCase):
    def test_percentile(self):
        replay = _load_replay()
        self.assertIsNone(replay.percentile([], 0.5))
        self.assertEqual(replay.percentile([5], 0.95), 5)
        self.assertEqual(replay.percentile([10, 20, 30, 40, 50], 0.5), 30)
        self.assertEqual(replay.percentile(list(range(1, 101)), 0.95), 95)

    def test_summarize_and_format(self):
        replay = _load_replay()
        records = []
        for index in range(10):
            base = 1000 * (index + 1)
            records.append({
                "action": "send_hotkey", "request_at": base,
                "confirm_shown_at": base + 100, "confirm_decided_at": base + 400,
                "exec_start_at": base + 450, "exec_done_at": base + 500 + index,
                "verify_done_at": base + 520 + index, "reply_done_at": base + 600,
            })
        records.append({"action": "open_app", "request_at": 0, "reply_done_at": 700})
        summary = replay.summarize(records)
        self.assertIn("send_hotkey", summary)
        self.assertEqual(summary["send_hotkey"]["exec"]["count"], 10)
        self.assertIsNotNone(summary["send_hotkey"]["exec"]["p50"])
        self.assertIsNotNone(summary["send_hotkey"]["exec"]["p95"])
        self.assertIsNone(summary["open_app"].get("confirm"))
        table = replay.format_table(summary)
        self.assertIn("总计", table)
        self.assertIn("确认等待", table)
        self.assertIn("send_hotkey", table)
        self.assertEqual(replay.format_table({}), "（没有计时记录）")

    def test_load_records_respects_since_and_last(self):
        replay = _load_replay()
        with tempfile.TemporaryDirectory() as tmp:
            for day, rid in (("2026-12-17", "a"), ("2026-12-18", "b"), ("2026-12-19", "c")):
                with open(os.path.join(tmp, day + ".jsonl"), "w", encoding="utf-8") as handle:
                    handle.write(json.dumps({"request_id": rid, "action": "x"}) + "\n")
                    handle.write("not-json\n")
            files = replay.collect_files(tmp)
            self.assertEqual(len(files), 3)
            records = replay.load_records(files, since="2026-12-18")
            self.assertEqual([r["request_id"] for r in records], ["b", "c"])
            all_records = replay.load_records(files)
            self.assertEqual(len(all_records), 3)
            self.assertEqual(replay.collect_files(os.path.join(tmp, "nope")), [])


class TimingHookTests(unittest.TestCase):
    def test_chat_resolve_action_finishes_record(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        from app.chat_panel import ChatPanel
        from app import config as cfg

        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as data:
            old_db = cfg.MEMORY_DB
            old_env = os.environ.get("PET_TIMINGS_DIR")
            cfg.MEMORY_DB = os.path.join(data, "memory.db")
            os.environ["PET_TIMINGS_DIR"] = tmp
            chat = None
            try:
                chat = ChatPanel({"ai": {}, "system": {"enable_env_awareness": False}})
                chat.append_status = lambda *_a: None
                timing.begin("rid-hook", "open_website", source="local", at=10)
                chat.resolve_action("rid-hook", True, "已打开。", status="completed")
                app.processEvents()
            finally:
                if chat is not None:
                    chat.shutdown()
                    app.processEvents()
                cfg.MEMORY_DB = old_db
                if old_env is None:
                    os.environ.pop("PET_TIMINGS_DIR", None)
                else:
                    os.environ["PET_TIMINGS_DIR"] = old_env
            files = [n for n in os.listdir(tmp) if n.endswith(".jsonl")]
            self.assertEqual(len(files), 1)
            record = timing.read_records(os.path.join(tmp, files[0]))[0]
            self.assertEqual(record["request_id"], "rid-hook")
            self.assertEqual(record["outcome"], "approved")
            self.assertEqual(record["status"], "completed")
            self.assertIsNotNone(record["reply_done_at"])


if __name__ == "__main__":
    unittest.main()
