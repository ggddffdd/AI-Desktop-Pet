# -*- coding: utf-8 -*-
"""v0.20.0 端到端：真 SQLite + 真调度器 + 真面板 + 真设置保存。

判据只验证「到点提醒 / 可见 / 不重复 / 不绕过确认」，不把通知当执行。
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication, QDialog

from app import config as cfg
from app import memory as memory_mod
from app import task_scheduler as ts
from app.settings_panel import SettingsPanel
from app.task_panel import TaskPanel


class FakePet:
    pet_size = 136
    opacity = 0.92
    always_on_top = True
    hotkey_ok = True
    pet_name = "xuegao"

    def apply_hotkey(self, value):
        return True, "已注册"

    def apply_appearance(self, **kwargs):
        pass

    def apply_skin(self, name):
        return True


class FakeChat:
    def __init__(self, store=None):
        self.memory = store
        self.prefilled = []

    def apply_config(self, value):
        self.config = value

    def log_audit_event(self, *args, **kwargs):
        return True

    def prefill(self, text):
        self.prefilled.append(text)


class FakeVoice:
    def set_enabled(self, value):
        pass

    def set_always_on_top(self, value):
        pass


class BackgroundQueueE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "memory.db")
        self.store = memory_mod.MemoryStore(path=self.path)
        self.addCleanup(self.store.close)
        self.now = time.mktime((2026, 11, 25, 8, 30, 0, 0, 0, -1))

    def scheduler(self, config=None):
        return ts.TaskScheduler(self.store, config=config, clock=lambda: self.now)

    def test_daily_queue_notifies_once_survives_restart_and_is_visible(self):
        sched = self.scheduler()
        job = sched.add("每天九点检查今日计划", "daily", "09:00", note="只提醒")
        self.assertIsNotNone(job)
        self.now = time.mktime((2026, 11, 25, 9, 2, 0, 0, 0, -1))
        events = sched.due()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "notify")
        self.assertNotIn("action", events[0])
        self.assertTrue(sched.mark_fired(job["id"], events[0]["slot"], now=self.now))
        self.assertEqual(sched.due(), [])

        self.store.close()
        reopened = memory_mod.MemoryStore(path=self.path)
        self.addCleanup(reopened.close)
        again = ts.TaskScheduler(reopened, clock=lambda: self.now + 7200)
        self.assertEqual(again.due(), [])

        panel = TaskPanel(FakeChat(reopened), scheduler=again)
        self.addCleanup(panel.close)
        self.assertEqual(panel.sched_table.rowCount(), 1)
        self.assertIn("上次已触发", panel.sched_table.item(0, 5).text())
        self.assertIn("不自动放行副作用", panel.sched_status.text())

    def test_no_tool_call_can_be_reached_from_due_event(self):
        sched = self.scheduler()
        sched.add("到点自动删文件", "once", int(self.now) + 60, mode="resume", task_id=999)
        events = sched.due(now=self.now + 120)
        self.assertEqual(len(events), 1)
        # 就算模型写入了危险的 goal 文本，事件也只有文本和目标 id，没有可执行字段。
        self.assertEqual(events[0]["mode"], "notify")
        self.assertFalse(any(key in events[0] for key in ("tool", "arguments", "action")))
        self.assertEqual(self.store.task_actions(1), [])
        self.assertEqual(self.store.audit_rows(limit=10), [])

    def test_settings_gate_is_applied_to_live_scheduler(self):
        old_paths = (cfg.CONFIG_PATH, cfg.APP_DATA_DIR, cfg.KEY_FILE, cfg.MEMORY_DB)
        cfg.CONFIG_PATH = os.path.join(self.tmp.name, "config.json")
        cfg.APP_DATA_DIR = self.tmp.name
        cfg.KEY_FILE = os.path.join(self.tmp.name, "key.dat")
        cfg.MEMORY_DB = self.path
        self.addCleanup(lambda: setattr(cfg, "CONFIG_PATH", old_paths[0]))
        self.addCleanup(lambda: setattr(cfg, "APP_DATA_DIR", old_paths[1]))
        self.addCleanup(lambda: setattr(cfg, "KEY_FILE", old_paths[2]))
        self.addCleanup(lambda: setattr(cfg, "MEMORY_DB", old_paths[3]))

        task = self.store.start_task("被中断的周报")
        self.store.finish_task(task, "interrupted")
        sched = self.scheduler()
        sched.add("到点续跑周报", "once", int(self.now) + 300,
                  mode="resume", task_id=task)
        chat = FakeChat(self.store)
        settings = SettingsPanel(
            FakePet(), chat, FakeVoice(), scheduler=sched,
        )
        self.addCleanup(settings.close)
        settings.background_resume_check.setChecked(True)
        settings.background_interval_spin.setValue(45)
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            settings._save()
        with open(cfg.CONFIG_PATH, encoding="utf-8") as fh:
            self.assertTrue(json.load(fh)["background"]["allow_resume"])
        self.assertEqual(sched.config["check_interval_seconds"], 45)

        self.now = int(self.now) + 400
        event = sched.due()[0]
        self.assertEqual(event["mode"], "resume")
        self.assertEqual(event["task_id"], task)
        self.assertTrue(sched.mark_fired(event["id"], event["slot"], now=self.now))
        self.assertEqual(sched.due(), [])

    def test_missed_whole_day_is_not_replayed(self):
        sched = self.scheduler()
        job = sched.add("曾约定九点的旧任务", "once", int(self.now) + 1800)
        self.assertIsNotNone(job)
        # 模拟进程关机一整天后重开：任务已在库里，时间点已过去。
        self.now = self.now + 86400
        events = sched.due()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "missed")
        self.assertIn("不补跑", events[0]["reason"])
        self.assertEqual(self.store.scheduled_task(job["id"])["last_fire_status"], "missed")
        self.assertEqual(sched.due(), [])

    def test_panel_start_signal_reaches_chat_without_skipping_confirmation(self):
        sched = self.scheduler()
        sched.add("十点交电费", "once", int(self.now) + 600)
        chat = FakeChat(self.store)
        panel = TaskPanel(chat, scheduler=sched)
        self.addCleanup(panel.close)
        received = []

        def on_start(goal, ref_id):
            # 与 main 的接线一致：只预填目标，不调用任何工具。
            if ref_id > 0:
                received.append(("resume", ref_id))
            else:
                chat.prefill(goal)
                received.append(("prefill", goal))

        panel.scheduled_start_requested.connect(on_start)
        panel.refresh_scheduled()
        panel.sched_table.selectRow(0)
        panel._start_scheduled()
        self.assertEqual(received, [("prefill", "十点交电费")])
        self.assertEqual(chat.prefilled, ["十点交电费"])
        self.assertEqual(self.store.task_actions(1), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
