"""v0.55.0 自检 B8：动作级超时护栏判据（改坏必红）。

覆盖：
1. effective_timeout 优先级 / 非法值回退 / 显式 0 关闭。
2. is_expired 纯函数：边界、时钟倒流、非法值。
3. Watchdog：到期只触发一次、可注入时钟、禁用时不触发。
4. ActionWorker：超时信号只发一次、executor 完成后 stop（如实记账）、
   _finished 后不再触发、超时文案如实（不谎报取消/回滚）。
"""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import importlib.util

from app import action_timeout


def _load_main():
    if "pet_main_mod" in sys.modules:
        return sys.modules["pet_main_mod"]
    spec = importlib.util.spec_from_file_location(
        "pet_main_mod", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules["pet_main_mod"] = mod
    return mod


class EffectiveTimeoutTests(unittest.TestCase):
    def test_default_when_missing(self):
        self.assertEqual(
            action_timeout.effective_timeout({}),
            action_timeout.DEFAULT_TIMEOUT_SECONDS,
        )

    def test_system_value_used(self):
        self.assertEqual(action_timeout.effective_timeout({"action_timeout_seconds": 45}), 45)

    def test_explicit_zero_disables(self):
        self.assertEqual(action_timeout.effective_timeout({"action_timeout_seconds": 0}), 0)

    def test_negative_falls_back_to_default(self):
        self.assertEqual(
            action_timeout.effective_timeout({"action_timeout_seconds": -5}),
            action_timeout.DEFAULT_TIMEOUT_SECONDS,
        )

    def test_per_action_override(self):
        cfg = {
            "action_timeout_seconds": 30,
            "action_timeout_overrides": {"delegate_cli": 600},
        }
        self.assertEqual(action_timeout.effective_timeout(cfg, "delegate_cli"), 600)
        self.assertEqual(action_timeout.effective_timeout(cfg, "open_app"), 30)

    def test_non_dict_config_is_safe(self):
        self.assertEqual(action_timeout.effective_timeout(None), action_timeout.DEFAULT_TIMEOUT_SECONDS)


class IsExpiredTests(unittest.TestCase):
    def test_boundary_inclusive(self):
        self.assertTrue(action_timeout.is_expired(100, 130, 30))

    def test_before_limit(self):
        self.assertFalse(action_timeout.is_expired(100, 129.9, 30))

    def test_clock_going_backwards_is_safe(self):
        self.assertFalse(action_timeout.is_expired(100, 50, 30))

    def test_disabled_never_expires(self):
        self.assertFalse(action_timeout.is_expired(0, 99999, 0))

    def test_garbage_input_is_safe(self):
        self.assertFalse(action_timeout.is_expired("bad", 130, 30))


class WatchdogTests(unittest.TestCase):
    def test_fires_once_at_deadline(self):
        fired = []
        wd = action_timeout.Watchdog(10, on_timeout=lambda elapsed: fired.append(elapsed))
        wd.start(now=100)
        self.assertFalse(wd.check(now=109))
        self.assertTrue(wd.check(now=110))
        self.assertEqual(len(fired), 1)
        self.assertAlmostEqual(fired[0], 10)
        self.assertFalse(wd.check(now=200))
        self.assertEqual(len(fired), 1)

    def test_injected_clock(self):
        now = [100]
        fired = []
        wd = action_timeout.Watchdog(5, on_timeout=lambda e: fired.append(e), clock=lambda: now[0])
        wd.start()
        now[0] = 104
        self.assertFalse(wd.check())
        now[0] = 105
        self.assertTrue(wd.check())

    def test_disabled_never_fires(self):
        fired = []
        wd = action_timeout.Watchdog(0, on_timeout=lambda e: fired.append(e))
        wd.start(now=0)
        self.assertFalse(wd.check(now=99999))
        self.assertFalse(wd.fired)

    def test_restart_resets_fired(self):
        fired = []
        wd = action_timeout.Watchdog(5, on_timeout=lambda e: fired.append(e))
        wd.start(now=0)
        self.assertTrue(wd.check(now=5))
        wd.start(now=100)
        self.assertTrue(wd.check(now=105))
        self.assertEqual(len(fired), 2)


class TimeoutMessageTests(unittest.TestCase):
    def test_message_honest_about_background_run(self):
        text = action_timeout.timeout_message("写文件", 120)
        self.assertIn("写文件", text)
        self.assertIn("120", text)
        self.assertIn("仍在后台", text)
        self.assertIn("没有替你回滚", text)


class ActionWorkerTimeoutTests(unittest.TestCase):
    def _worker(self, timeout_seconds, executor=None):
        main = _load_main()
        worker = main.ActionWorker(
            "open_app",
            {"label": "打开 记事本", "value": {"app": "notepad"}},
            policy=None,
            executor=executor or (lambda n, v: ("ok", "completed", None)),
            timeout_seconds=timeout_seconds,
        )
        return worker

    def test_check_timeout_emits_once(self):
        worker = self._worker(10)
        timed = []
        worker.timed_out.connect(lambda label, seconds, batch: timed.append((label, seconds)))
        worker.start_timeout()
        # 直接操纵看门狗的 started_at 模拟时间流逝（不依赖真实 sleep）。
        worker._watchdog._started_at = worker._watchdog._clock() - 11
        self.assertTrue(worker.check_timeout())
        self.assertFalse(worker.check_timeout())
        self.assertEqual(len(timed), 1)
        self.assertEqual(timed[0][0], "打开 记事本")
        self.assertTrue(worker._timed_out)

    def test_finished_worker_does_not_timeout(self):
        worker = self._worker(10)
        timed = []
        worker.timed_out.connect(lambda *a: timed.append(a))
        worker.start_timeout()
        worker._finished = True
        worker._watchdog._started_at = worker._watchdog._clock() - 99
        self.assertFalse(worker.check_timeout())
        self.assertEqual(timed, [])

    def test_timeout_then_executor_returns_still_records_ok(self):
        """超时只是解除等待，不否定随后完成的动作——如实记账。"""
        worker = self._worker(10)
        ok = []
        worker.ok.connect(lambda *a: ok.append(a))
        timed = []
        worker.timed_out.connect(lambda *a: timed.append(a))
        worker.start_timeout()
        worker._watchdog._started_at = worker._watchdog._clock() - 11
        worker.check_timeout()
        worker.run()
        self.assertEqual(len(timed), 1)
        self.assertEqual(len(ok), 1)
        self.assertTrue(worker._finished)

    def test_disabled_worker_never_times_out(self):
        worker = self._worker(0)
        timed = []
        worker.timed_out.connect(lambda *a: timed.append(a))
        worker.start_timeout()
        worker._watchdog._started_at = worker._watchdog._clock() - 9999
        self.assertFalse(worker.check_timeout())
        self.assertEqual(timed, [])


if __name__ == "__main__":
    unittest.main()
