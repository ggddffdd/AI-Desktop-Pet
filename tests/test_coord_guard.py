"""L3 坐标几何护栏判据（改坏必红）。

覆盖：
1. collect 用注入探针拿快照；探针失败/字段不全必须 fail closed（抛错）。
2. still_valid：分辨率/DPI/工作区/窗口矩形/显示器任一变化即 False。
3. guard_point：屏幕外 / 任务栏 / 窗口矩形外 / 非整数坐标一律拒绝。
4. stability_check + tier_recommendation：漂移/变化/样本不足都不给默认档。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import coord_guard


def _geometry(screen=(1920, 1080), dpi=96, work=(0, 0, 1920, 1040),
              rect=(100, 100, 500, 400), monitor=1):
    return {
        "screen": list(screen), "dpi": dpi, "work_area": list(work),
        "window_rect": list(rect), "monitor": monitor,
    }


def _probe(geometry):
    return lambda hwnd: dict(geometry)


class CollectTests(unittest.TestCase):
    def test_collect_normalizes_injected_snapshot(self):
        raw = _geometry(screen=["1920", "1080"], rect=[100, 100, 500, 400])
        snap = coord_guard.collect(123, probe=_probe(raw))
        self.assertEqual(snap["screen"], [1920, 1080])
        self.assertEqual(snap["window_rect"], [100, 100, 500, 400])

    def test_collect_fails_closed_when_probe_errors(self):
        with self.assertRaises(coord_guard.GeometryUnavailable):
            coord_guard.collect(123, probe=lambda h: (_ for _ in ()).throw(RuntimeError("boom")))

    def test_collect_fails_closed_on_incomplete_fields(self):
        with self.assertRaises(coord_guard.GeometryUnavailable):
            coord_guard.collect(123, probe=lambda h: {"screen": [1920, 1080]})


class StillValidTests(unittest.TestCase):
    def test_identical_geometry_is_valid(self):
        self.assertTrue(
            coord_guard.still_valid(_geometry(), _geometry())
        )

    def test_any_field_change_is_rejected(self):
        base = _geometry()
        variants = {
            "分辨率变化": _geometry(screen=(2560, 1440)),
            "DPI 变化": _geometry(dpi=144),
            "任务栏变化": _geometry(work=(0, 0, 1920, 1000)),
            "窗口移动": _geometry(rect=(150, 120, 550, 420)),
            "窗口缩放": _geometry(rect=(100, 100, 600, 400)),
            "显示器变化": _geometry(monitor=2),
        }
        for label, current in variants.items():
            with self.subTest(label=label):
                self.assertFalse(coord_guard.still_valid(base, current), label)
                self.assertTrue(coord_guard.changed_fields(base, current), label)

    def test_damaged_input_is_invalid(self):
        self.assertFalse(coord_guard.still_valid(None, _geometry()))
        self.assertFalse(coord_guard.still_valid(_geometry(), {}))


class GuardPointTests(unittest.TestCase):
    def setUp(self):
        self.geo = _geometry()

    def test_point_inside_window_is_safe(self):
        self.assertIsNone(coord_guard.guard_point(300, 250, self.geo))

    def test_point_outside_screen_rejected(self):
        self.assertIn("屏幕之外", coord_guard.guard_point(-5, 250, self.geo))
        self.assertIn("屏幕之外", coord_guard.guard_point(300, 9999, self.geo))

    def test_point_in_taskbar_rejected(self):
        # 工作区底 1040，屏幕高 1080 → 1040..1080 是任务栏
        self.assertIn("任务栏", coord_guard.guard_point(300, 1060, self.geo))

    def test_point_outside_window_rejected(self):
        self.assertIn("窗口", coord_guard.guard_point(900, 250, self.geo))

    def test_non_integer_rejected(self):
        self.assertIn("整数", coord_guard.guard_point(1.5, 250, self.geo))
        self.assertIn("整数", coord_guard.guard_point(True, 250, self.geo))

    def test_missing_geometry_rejected(self):
        self.assertIn("几何", coord_guard.guard_point(300, 250, {}))


class StabilityTests(unittest.TestCase):
    def _samples(self, count=10, rect=(100, 100, 500, 400), point=(300, 250),
                 screen=(1920, 1080), dpi=96):
        return [{
            "screen": list(screen), "dpi": dpi, "window_rect": list(rect),
            "point": list(point),
        } for _ in range(count)]

    def test_stable_samples(self):
        stats = coord_guard.stability_check(self._samples())
        self.assertTrue(stats["stable"])
        self.assertEqual(stats["max_drift"], 0)
        rec = coord_guard.tier_recommendation(stats)
        self.assertTrue(rec["allow_default"])

    def test_drift_rejects_default(self):
        samples = self._samples()
        samples[-1]["window_rect"] = [140, 100, 540, 400]  # 漂移 40px
        stats = coord_guard.stability_check(samples)
        self.assertFalse(stats["stable"])
        self.assertFalse(coord_guard.tier_recommendation(stats)["allow_default"])

    def test_resolution_change_rejects_default(self):
        samples = self._samples()
        samples[-1]["screen"] = [2560, 1440]
        stats = coord_guard.stability_check(samples)
        self.assertEqual(stats["screen_changes"], 1)
        self.assertFalse(coord_guard.tier_recommendation(stats)["allow_default"])

    def test_dpi_change_rejects_default(self):
        samples = self._samples()
        samples[-1]["dpi"] = 144
        stats = coord_guard.stability_check(samples)
        self.assertEqual(stats["dpi_changes"], 1)
        self.assertFalse(coord_guard.tier_recommendation(stats)["allow_default"])

    def test_too_few_samples_rejects_default(self):
        stats = coord_guard.stability_check(self._samples(count=3))
        self.assertFalse(coord_guard.tier_recommendation(stats)["allow_default"])

    def test_empty_samples(self):
        stats = coord_guard.stability_check([])
        self.assertEqual(stats["samples"], 0)
        self.assertFalse(stats["stable"])
        self.assertFalse(coord_guard.tier_recommendation(stats)["allow_default"])


class MultiMonitorTests(unittest.TestCase):
    """v0.55.0 自检 B5：副屏坐标不再被主屏范围误杀。"""

    def setUp(self):
        # 主屏 1920x1080（任务栏到底 1040）+ 右侧副屏 x=1920..3840。
        self.geo_2mon = {
            "screen": [1920, 1080], "dpi": 96, "work_area": [0, 0, 1920, 1040],
            "window_rect": [2100, 100, 2500, 400], "monitor": 2,
            "virtual_screen": [0, 0, 3840, 1080],
        }

    def test_secondary_screen_point_not_rejected_as_outside(self):
        # 副屏坐标 x=2200 超出主屏宽，但在虚拟桌面内 → 不判屏幕外。
        self.assertIsNone(coord_guard.guard_point(2200, 250, self.geo_2mon))

    def test_secondary_screen_taskbar_not_false_positive(self):
        # 副屏 y=1060 越过主屏 work_area 底，但不是主屏 → 不判任务栏。
        geo = dict(self.geo_2mon, window_rect=[2100, 1000, 2500, 1070])
        self.assertIsNone(coord_guard.guard_point(2200, 1060, geo))

    def test_primary_screen_taskbar_still_enforced(self):
        # 主屏任务栏仍要拦（多屏不能把主屏护栏一起放宽）。
        geo = dict(self.geo_2mon, window_rect=[100, 1000, 500, 1075])
        self.assertIn("任务栏", coord_guard.guard_point(300, 1060, geo))

    def test_point_outside_all_monitors_rejected(self):
        self.assertIn(
            "显示器之外", coord_guard.guard_point(5000, 250, self.geo_2mon)
        )

    def test_virtual_screen_change_invalidates_baseline(self):
        base = _geometry()
        base["virtual_screen"] = [0, 0, 3840, 1080]
        current = _geometry()
        current["virtual_screen"] = [0, 0, 1920, 1080]  # 副屏被拔掉
        self.assertFalse(coord_guard.still_valid(base, current))
        self.assertIn("多屏", "".join(coord_guard.changed_fields(base, current)))

    def test_geometry_key_includes_virtual_screen(self):
        base = _geometry()
        base["virtual_screen"] = [0, 0, 3840, 1080]
        current = _geometry()
        current["virtual_screen"] = [0, 0, 5120, 1440]
        self.assertNotEqual(
            coord_guard.geometry_key(base), coord_guard.geometry_key(current)
        )

    def test_collect_keeps_optional_virtual_screen(self):
        raw = _geometry()
        raw["virtual_screen"] = [0, 0, 3840, 1080]
        snap = coord_guard.collect(1, probe=_probe(raw))
        self.assertEqual(snap["virtual_screen"], [0, 0, 3840, 1080])

    def test_old_snapshot_without_optional_field_still_valid(self):
        # 向后兼容：旧快照没有 virtual_screen，与同样旧的当前快照比对仍有效。
        self.assertTrue(coord_guard.still_valid(_geometry(), _geometry()))

    def test_negative_origin_virtual_screen(self):
        # 副屏在主屏左侧（虚拟桌面左边界为负）也要能点。
        geo = dict(
            self.geo_2mon, window_rect=[-1800, 100, -1400, 400],
            virtual_screen=[-1920, 0, 3840, 1080],
        )
        self.assertIsNone(coord_guard.guard_point(-1600, 250, geo))


if __name__ == "__main__":
    unittest.main()
