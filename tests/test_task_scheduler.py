"""后台任务队列调度器的行为判据：纯逻辑 + 假时钟 + 内存存储。"""
import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import task_scheduler as ts


class FakeStore:
    def __init__(self, rows=None, tasks=None):
        self.rows = list(rows or [])
        self.tasks = dict(tasks or {})
        self._next_id = max([int(r.get("id", 0)) for r in self.rows] + [0]) + 1

    def scheduled_tasks(self):
        return [dict(row) for row in self.rows]

    def scheduled_task(self, task_id):
        for row in self.rows:
            if int(row.get("id", 0)) == int(task_id):
                return dict(row)
        return None

    def insert_scheduled(self, task):
        row = dict(task)
        row["id"] = self._next_id
        self._next_id += 1
        self.rows.append(row)
        return row["id"]

    def update_scheduled(self, task_id, task):
        for index, row in enumerate(self.rows):
            if int(row.get("id", 0)) == int(task_id):
                merged = dict(row)
                merged.update(task)
                merged["id"] = int(task_id)
                self.rows[index] = merged
                return True
        return False

    def delete_scheduled(self, task_id):
        before = len(self.rows)
        self.rows = [r for r in self.rows if int(r.get("id", 0)) != int(task_id)]
        return len(self.rows) != before

    def task_row(self, task_id):
        return self.tasks.get(int(task_id))


def make_task(**changes):
    row = {
        "id": 1,
        "goal": "检查今日计划",
        "schedule_kind": "once",
        "schedule_value": 1000,
        "mode": "notify",
        "task_id": 0,
        "status": "active",
        "enabled": True,
        "created_at": 900,
        "last_fired_slot": "",
        "last_fired_at": 0.0,
        "last_fire_status": "",
    }
    row.update(changes)
    return row


def make_scheduler(rows=None, config=None, now=1000.0, tasks=None):
    store = FakeStore(rows=rows, tasks=tasks)
    sched = ts.TaskScheduler(store, config=config, clock=lambda: now)
    return sched, store


class TaskSchedulerTests(unittest.TestCase):
    def test_config_is_clamped_and_bad_policy_falls_back(self):
        cfg = ts.normalize_config({
            "background": {
                "enabled": False, "check_interval_seconds": 1,
                "grace_seconds": 999999, "missed_policy": "run_all",
                "allow_resume": True, "max_tasks": 999,
            }
        })
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["check_interval_seconds"], 5)
        self.assertEqual(cfg["grace_seconds"], 86400)
        self.assertEqual(cfg["missed_policy"], "skip")
        self.assertTrue(cfg["allow_resume"])
        self.assertEqual(cfg["max_tasks"], 100)

    def test_bad_tasks_are_rejected(self):
        self.assertIsNone(ts.normalize_task(make_task(schedule_kind="weekly")))
        self.assertIsNone(ts.normalize_task(make_task(schedule_kind="once", schedule_value=0)))
        self.assertIsNone(ts.normalize_task(make_task(schedule_kind="daily", schedule_value="25:99")))
        self.assertIsNone(ts.normalize_task(make_task(schedule_kind="interval", schedule_value=1)))
        self.assertIsNone(ts.normalize_task(make_task(goal="")))
        self.assertIsNone(ts.normalize_task(make_task(mode="auto_execute")))

    def test_slots_are_stable_for_each_schedule_kind(self):
        daily = make_task(schedule_kind="daily", schedule_value="09:00")
        stamp = time.mktime((2026, 11, 25, 9, 0, 0, 0, 0, -1))
        slot, due_at, next_at = ts.slot_for(daily, stamp + 60)
        self.assertTrue(slot.startswith("daily:2026-11-25:09:00"))
        self.assertEqual(due_at, stamp)
        self.assertEqual(next_at, time.mktime((2026, 11, 26, 9, 0, 0, 0, 0, -1)))
        once = make_task(schedule_kind="once", schedule_value=1234)
        self.assertEqual(ts.slot_for(once, 1500)[0], "once:1234")
        periodic = make_task(schedule_kind="interval", schedule_value=600, created_at=100)
        slot_a, due_a, next_a = ts.slot_for(periodic, 700)
        slot_b, due_b, _ = ts.slot_for(periodic, 701)
        self.assertEqual(slot_a, slot_b)
        self.assertEqual((due_a, next_a), (700, 1300))

    def test_notify_is_default_and_resume_needs_explicit_switch(self):
        self.assertEqual(ts.effective_mode(make_task(), {}), ("notify", ""))
        mode, reason = ts.effective_mode(make_task(mode="resume"), {})
        self.assertEqual(mode, "notify")
        self.assertIn("未开启", reason)
        allowed = {"background": {"allow_resume": True}}
        target = {"status": "interrupted"}
        self.assertEqual(
            ts.effective_mode(make_task(mode="resume"), allowed, target)[0], "resume"
        )
        mode, reason = ts.effective_mode(
            make_task(mode="resume"), allowed, {"status": "completed"}
        )
        self.assertEqual(mode, "notify")
        self.assertIn("不是已中断", reason)
        mode, reason = ts.effective_mode(make_task(mode="resume"), allowed, None)
        self.assertEqual(mode, "notify")
        self.assertIn("不存在", reason)

    def test_disabled_scheduler_never_emits(self):
        sched, _store = make_scheduler(
            [make_task()], config={"background": {"enabled": False}}, now=1200
        )
        self.assertEqual(sched.due(), [])

    def test_due_emits_once_and_survives_restart(self):
        sched, store = make_scheduler([make_task()], now=1005)
        events = sched.due()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["goal"], "检查今日计划")
        self.assertTrue(sched.mark_fired(1, events[0]["slot"], now=1005))
        self.assertEqual(sched.due(), [])
        # 用同一份持久化数据重建调度器，仍不重复触发。
        restarted, _ = make_scheduler(store.rows, now=2000)
        self.assertEqual(restarted.due(), [])
        self.assertFalse(restarted.mark_fired(1, "once:1000", now=2000))

    def test_fired_slot_deduplicates_even_when_task_stays_active(self):
        sched, _ = make_scheduler([make_task(schedule_kind="interval",
                                             schedule_value=60, created_at=1000)], now=1061)
        first = sched.due()
        self.assertEqual(len(first), 1)
        # 上层未确认前，重复 tick 本来会重报；调用 mark_fired 是上层契约。
        self.assertTrue(sched.mark_fired(1, first[0]["slot"], now=1061))
        self.assertEqual(sched.due(), [])

    def test_missed_run_is_skipped_not_replayed_by_default(self):
        sched, store = make_scheduler([make_task()], now=1000 + 7200)
        events = sched.due()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "missed")
        self.assertIn("不补跑", events[0]["reason"])
        self.assertEqual(store.rows[0]["last_fire_status"], "missed")
        self.assertEqual(sched.due(), [])

    def test_missed_run_can_be_reported_when_policy_allows(self):
        sched, _ = make_scheduler(
            [make_task()],
            config={"background": {"missed_policy": "latest"}},
            now=1000 + 7200,
        )
        events = sched.due()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "notify")
        self.assertIn("补跑", events[0]["reason"])
        self.assertTrue(sched.mark_fired(1, events[0]["slot"], now=8200))
        self.assertEqual(sched.due(), [])

    def test_resume_mode_degrades_in_event_when_switch_is_off(self):
        sched, _ = make_scheduler(
            [make_task(mode="resume", task_id=7)],
            now=1005,
            tasks={7: {"id": 7, "status": "interrupted", "goal": "写报告"}},
        )
        event = sched.due()[0]
        self.assertEqual(event["mode"], "notify")
        self.assertIn("未开启", event["reason"])

    def test_resume_mode_reaches_ui_when_all_gates_pass(self):
        config = {"background": {"allow_resume": True}}
        sched, _ = make_scheduler(
            [make_task(mode="resume", task_id=7)],
            config=config, now=1005,
            tasks={7: {"id": 7, "status": "interrupted", "goal": "写报告"}},
        )
        event = sched.due()[0]
        self.assertEqual(event["mode"], "resume")
        self.assertEqual(event["task_id"], 7)
        self.assertEqual(event["reason"], "")

    def test_add_validates_and_respects_limit(self):
        sched, store = make_scheduler(now=1000)
        self.assertIsNone(sched.add("空计划", "once", 900))
        self.assertIsNone(sched.add("", "once", 2000))
        self.assertIsNone(sched.add("坏间隔", "interval", 5))
        task = sched.add("三小时后提醒交报告", "once", 1000 + 3 * 3600, note="给小臭")
        self.assertIsNotNone(task)
        self.assertEqual(task["goal"], "三小时后提醒交报告")
        self.assertEqual(len(store.rows), 1)
        config = {"background": {"max_tasks": 1}}
        limited, _ = make_scheduler(store.rows, config=config, now=1000)
        self.assertIsNone(limited.add("再建一个", "once", 3000))

    def test_pause_resume_cancel_and_remove(self):
        sched, _ = make_scheduler([make_task()], now=1005)
        self.assertTrue(sched.pause(1))
        self.assertEqual(sched.due(), [])
        self.assertTrue(sched.resume(1))
        self.assertEqual(len(sched.due()), 1)
        self.assertTrue(sched.cancel(1))
        self.assertEqual(sched.due(), [])
        self.assertTrue(sched.remove(1))
        self.assertIsNone(sched.get(1))

    def test_cannot_escalate_to_resume_by_update(self):
        sched, store = make_scheduler([make_task()], now=1005)
        self.assertIsNone(sched.update(1, {"mode": "resume"}))
        self.assertEqual(store.rows[0]["mode"], "notify")
        self.assertIsNotNone(sched.update(1, {"goal": "改过的目标", "note": "备注"}))
        self.assertEqual(store.rows[0]["goal"], "改过的目标")

    def test_next_run_text_uses_readable_local_time(self):
        sched, _ = make_scheduler([make_task()], now=999)
        text = sched.next_run_text(sched.get(1))
        self.assertRegex(text, r"\d{2}-\d{2} \d{2}:\d{2}")
        sched.cancel(1)
        self.assertEqual(sched.next_run_text(sched.get(1)), "已结束")

    def test_event_never_carries_executable_tool_calls(self):
        sched, _ = make_scheduler([make_task(mode="resume")], now=1005)
        event = sched.due()[0]
        self.assertEqual(
            set(event),
            {"id", "goal", "note", "slot", "due_at", "mode", "reason",
             "task_id", "schedule_kind"},
        )
        self.assertNotIn("action", str(event).lower())


if __name__ == "__main__":
    unittest.main()
