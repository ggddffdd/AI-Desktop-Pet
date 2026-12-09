# -*- coding: utf-8 -*-
"""v1.0.18 体检提速判据：原生进程快照（NtQuerySystemInformation）+ 回退护栏。

纪律（沿用前几轮踩坑换来的规矩）：
- **不查源码字符串**：每条都真调用、真断言返回值/副作用。
- 期望值不由被测方算：CPU% 的正确性用**构造的两帧快照**验证精确值，
  不靠「跑出来看着差不多」。
- 护栏单独钉：只读、失败必降级、绝不抛异常、回退路径与快速路径语义一致。
"""
import time
import unittest
from unittest import mock

from app import environment, proc_snapshot


def _frame(entries):
    """构造一帧快照：{pid: (name, user, kernel)}，时间单位 100ns。"""
    return {pid: {"name": name, "user": user, "kernel": kernel}
            for pid, (name, user, kernel) in entries.items()}


class SnapshotTests(unittest.TestCase):
    """原生快照本身：真跑、只读、失败降级。"""

    @unittest.skipUnless(proc_snapshot.available(),
                         "原生快照仅 64 位 Windows 可用")
    def test_snapshot_returns_real_processes(self):
        snap = proc_snapshot.snapshot()
        self.assertIsNotNone(snap, "64 位 Windows 上原生快照必须可用")
        self.assertGreater(len(snap), 30, "真机至少几十个进程")
        for pid, rec in list(snap.items())[:20]:
            self.assertIsInstance(pid, int)
            self.assertIn("name", rec)
            self.assertIn("user", rec)
            self.assertIn("kernel", rec)
            self.assertIsInstance(rec["user"], int)
            self.assertIsInstance(rec["kernel"], int)
        names = {r["name"] for r in snap.values()}
        self.assertTrue(any(n.lower().endswith(".exe") for n in names),
                        "快照里应能看到真实 exe 进程名")

    @unittest.skipUnless(proc_snapshot.available(),
                         "原生快照仅 64 位 Windows 可用")
    def test_snapshot_is_read_only(self):
        before = environment.process_count()
        snap = proc_snapshot.snapshot()
        after = environment.process_count()
        self.assertIsNotNone(snap)
        self.assertGreaterEqual(after, before - 2,
                                "快照只读：不应导致进程被结束")
        # 快照里出现的 PID 必须仍然活着（没被我们碰过）
        import psutil
        alive = 0
        for pid in list(snap)[:40]:
            if psutil.pid_exists(pid):
                alive += 1
        self.assertGreater(alive, 20, "快照不应影响进程存活")

    def test_snapshot_returns_none_when_api_raises(self):
        with mock.patch.object(proc_snapshot, "_ntdll") as fake:
            fake.NtQuerySystemInformation.side_effect = OSError("boom")
            self.assertIsNone(proc_snapshot.snapshot(),
                              "API 异常必须降级返回 None，绝不抛")

    def test_snapshot_returns_none_when_api_reports_failure(self):
        with mock.patch.object(proc_snapshot, "_ntdll") as fake:
            fake.NtQuerySystemInformation.return_value = 0xC0000001
            self.assertIsNone(proc_snapshot.snapshot())

    def test_snapshot_returns_none_on_32bit(self):
        with mock.patch.object(proc_snapshot, "_IS_64BIT", False), \
                mock.patch.object(proc_snapshot, "_tried", False), \
                mock.patch.object(proc_snapshot, "_ntdll", None):
            self.assertIsNone(proc_snapshot.snapshot(),
                              "非 64 位必须放弃原生路径走回退")

    def test_available_matches_snapshot(self):
        self.assertEqual(proc_snapshot.available(),
                         proc_snapshot.snapshot() is not None)


class CpuPercentMathTests(unittest.TestCase):
    """CPU% 换算必须精确——用构造快照钉死公式，不依赖真实负载。"""

    def test_cpu_percent_formula_is_exact(self):
        # 1 秒内 user+kernel 增加 0.5s → 相对单逻辑核 50%
        interval = 0.5
        first = _frame({100: ("a.exe", 0, 0)})
        second = _frame({100: ("a.exe", 2_500_000, 2_500_000)})  # +0.5s
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=[first, second]):
            out = environment._snapshot_cpu_percent(interval)
        self.assertIsNotNone(out)
        name, cpu = out[100]
        self.assertEqual(name, "a.exe")
        self.assertAlmostEqual(cpu, 0.5 / interval * 100.0, places=6)

    def test_multi_core_can_exceed_100_percent(self):
        interval = 0.5
        first = _frame({1: ("busy.exe", 0, 0)})
        second = _frame({1: ("busy.exe", 5_000_000, 5_000_000)})  # +1.0s
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=[first, second]):
            out = environment._snapshot_cpu_percent(interval)
        self.assertGreater(out[1][1], 100.0,
                           "多线程进程可超 100%（与 psutil 语义一致）")

    def test_zero_delta_process_is_dropped(self):
        first = _frame({1: ("idle.exe", 10, 10)})
        second = _frame({1: ("idle.exe", 10, 10)})
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=[first, second]):
            out = environment._snapshot_cpu_percent(0.2)
        self.assertNotIn(1, out)

    def test_process_without_baseline_is_dropped(self):
        first = _frame({1: ("old.exe", 0, 0)})
        second = _frame({1: ("old.exe", 1_000_000, 0),
                         2: ("new.exe", 9_000_000, 0)})
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=[first, second]):
            out = environment._snapshot_cpu_percent(0.2)
        self.assertIn(1, out)
        self.assertNotIn(2, out, "窗口内新建进程没有基线，不许猜")

    def test_idle_and_empty_names_are_excluded(self):
        first = _frame({
            0: ("", 0, 0),
            1: ("System Idle Process", 0, 0),
            2: ("idle", 0, 0),
            3: ("real.exe", 0, 0),
        })
        second = _frame({
            0: ("", 0, 9_000_000),
            1: ("System Idle Process", 0, 9_000_000),
            2: ("idle", 0, 9_000_000),
            3: ("real.exe", 1_000_000, 0),
        })
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=[first, second]):
            out = environment._snapshot_cpu_percent(0.2)
        self.assertEqual(set(out), {3}, "空闲进程与空名条目必须排除")

    def test_returns_none_when_either_snapshot_missing(self):
        with mock.patch.object(proc_snapshot, "snapshot", return_value=None):
            self.assertIsNone(environment._snapshot_cpu_percent(0.1))
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=[_frame({1: ("a", 0, 0)}), None]):
            self.assertIsNone(environment._snapshot_cpu_percent(0.1))

    def test_returns_none_when_snapshot_raises(self):
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=RuntimeError("boom")):
            self.assertIsNone(environment._snapshot_cpu_percent(0.1),
                              "快照意外抛错必须回退，不许把体检拖垮")


class TopProcessesTests(unittest.TestCase):
    """top_processes / top_processes_with_pid：快速路径与回退路径。"""

    @unittest.skipUnless(proc_snapshot.available(),
                         "原生快照仅 64 位 Windows 可用")
    def test_fast_path_result_shape_and_order(self):
        first = _frame({i: (f"p{i}.exe", 0, 0) for i in range(1, 6)})
        second = _frame({
            1: ("p1.exe", 1_000_000, 0),
            2: ("p2.exe", 5_000_000, 0),
            3: ("p3.exe", 3_000_000, 0),
            4: ("p4.exe", 0, 0),
            5: ("p5.exe", 4_000_000, 0),
        })
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=[first, second]):
            out = environment.top_processes(3, interval=0.1)
        self.assertEqual([n for n, _ in out], ["p2.exe", "p5.exe", "p3.exe"])
        for _, cpu in out:
            self.assertIsInstance(cpu, float)
        cpus = [c for _, c in out]
        self.assertEqual(cpus, sorted(cpus, reverse=True), "必须降序")

    def test_fallback_path_used_when_snapshot_unavailable(self):
        with mock.patch.object(proc_snapshot, "snapshot", return_value=None):
            out = environment.top_processes(5, interval=0.2)
        self.assertIsInstance(out, list)
        for item in out:
            self.assertIsInstance(item, tuple)
            self.assertEqual(len(item), 2)
            self.assertIsInstance(item[0], str)
            self.assertIsInstance(item[1], float)
        cpus = [c for _, c in out]
        self.assertEqual(cpus, sorted(cpus, reverse=True))

    def test_fast_and_fallback_agree_on_semantics(self):
        fast = environment.top_processes(5, interval=0.2)
        with mock.patch.object(proc_snapshot, "snapshot", return_value=None):
            slow = environment.top_processes(5, interval=0.2)
        for out in (fast, slow):
            self.assertLessEqual(len(out), 5)
            for name, cpu in out:
                self.assertNotIn(name.lower(), ("system idle process", "idle"))
                self.assertGreater(cpu, 0)

    def test_top_processes_never_raises(self):
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=RuntimeError("boom")):
            out = environment.top_processes(5, interval=0.1)
        self.assertIsInstance(out, list)

    @unittest.skipUnless(proc_snapshot.available(),
                         "原生快照仅 64 位 Windows 可用")
    def test_with_pid_fast_path_carries_real_pid(self):
        first = _frame({4242: ("target.exe", 0, 0)})
        second = _frame({4242: ("target.exe", 4_000_000, 0)})
        with mock.patch.object(proc_snapshot, "snapshot",
                               side_effect=[first, second]):
            out = environment.top_processes_with_pid(5, interval=0.1)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["pid"], 4242)
        self.assertEqual(out[0]["name"], "target.exe")
        self.assertIsInstance(out[0]["cpu_percent"], float)

    def test_with_pid_name_filter_path_untouched(self):
        out = environment.top_processes_with_pid(5, name_filter="python")
        self.assertIsInstance(out, list)
        for item in out:
            self.assertIn("python", item["name"].lower())
            self.assertIsNone(item["cpu_percent"])

    def test_fast_path_is_not_slower_than_fallback(self):
        """性能判据用相对比较，避免机器负载波动造成假红。"""
        t0 = time.perf_counter()
        environment.top_processes(5, interval=0.25)
        fast = time.perf_counter() - t0
        t0 = time.perf_counter()
        with mock.patch.object(proc_snapshot, "snapshot", return_value=None):
            environment.top_processes(5, interval=0.25)
        slow = time.perf_counter() - t0
        self.assertLessEqual(fast, slow * 1.5 + 0.3,
                             f"快速路径 {fast:.3f}s 不应慢于回退 {slow:.3f}s")


if __name__ == "__main__":
    unittest.main()
