"""定时任务持久化判据：真 SQLite，跨实例重启与幂等标记。"""
import os
import tempfile
import unittest

from app import memory as memory_mod
from app import task_scheduler as ts


class ScheduledStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xiaoban-sched-")
        self.path = os.path.join(self.tmp, "memory.db")
        self.store = memory_mod.MemoryStore(path=self.path)
        self.addCleanup(self.store.close)

    def make_sched(self, now, config=None):
        return ts.TaskScheduler(self.store, config=config, clock=lambda: now)

    def test_default_config_exposes_background_section(self):
        defaults = memory_mod.cfg.DEFAULTS.get("background", {})
        self.assertTrue(defaults["enabled"])
        self.assertFalse(defaults["allow_resume"])
        self.assertEqual(defaults["missed_policy"], "skip")

    def test_create_read_update_delete_with_real_sqlite(self):
        sched = self.make_sched(now=1000)
        task = sched.add("每天九点检查今日计划", "daily", "09:00", note="先提醒不执行")
        self.assertIsNotNone(task)
        self.assertEqual(task["schedule_value"], "09:00")
        self.assertEqual(len(self.store.scheduled_tasks()), 1)
        changed = sched.update(task["id"], {"goal": "改成十点检查", "note": "改备注"})
        self.assertEqual(changed["goal"], "改成十点检查")
        self.assertTrue(sched.pause(task["id"]))
        self.assertEqual(self.store.scheduled_task(task["id"])["status"], "paused")
        self.assertTrue(sched.remove(task["id"]))
        self.assertIsNone(self.store.scheduled_task(task["id"]))

    def test_reopen_database_keeps_queue_and_fired_cursor(self):
        sched = self.make_sched(now=1000)
        task = sched.add("五分钟后提醒喝水", "once", 1300)
        events = sched.due(now=1301)
        self.assertEqual(len(events), 1)
        self.assertTrue(sched.mark_fired(task["id"], events[0]["slot"], now=1301))
        self.store.close()

        reopened = memory_mod.MemoryStore(path=self.path)
        self.addCleanup(reopened.close)
        again = ts.TaskScheduler(reopened, clock=lambda: 9000)
        self.assertEqual(len(again.due()), 0)
        row = reopened.scheduled_task(task["id"])
        self.assertEqual(row["last_fire_status"], "fired")
        self.assertEqual(row["status"], "done")

    def test_interval_task_fires_once_per_slot_even_after_restart(self):
        sched = self.make_sched(now=1000)
        task = sched.add("每小时整理下载目录", "interval", 3600)
        event = sched.due(now=3700)[0]
        self.assertTrue(sched.mark_fired(task["id"], event["slot"], now=3700))
        self.store.close()

        reopened = memory_mod.MemoryStore(path=self.path)
        self.addCleanup(reopened.close)
        again = ts.TaskScheduler(reopened, clock=lambda: 3701)
        self.assertEqual(again.due(), [])
        later = ts.TaskScheduler(reopened, clock=lambda: 7400)
        self.assertEqual(len(later.due()), 1)

    def test_scheduler_never_writes_task_actions_or_audits(self):
        sched = self.make_sched(now=1000)
        task = sched.add("到点提醒交电费", "once", 1300)
        for event in sched.due(now=1400):
            sched.mark_fired(task["id"], event["slot"], now=1400)
        self.assertEqual(self.store.task_actions(task["id"]), [])
        self.assertEqual(self.store.audit_rows(limit=20), [])

    def test_resume_target_must_be_real_interrupted_task_in_store(self):
        task = self.store.start_task("被中断的报告任务")
        self.store.finish_task(task, "interrupted")
        config = {"background": {"allow_resume": True}}
        sched = self.make_sched(now=1000, config=config)
        job = sched.add("定时续跑报告", "once", 1300, mode="resume", task_id=task)
        event = sched.due(now=1301)[0]
        self.assertEqual(event["mode"], "resume")
        self.assertEqual(event["task_id"], task)


if __name__ == "__main__":
    unittest.main()
