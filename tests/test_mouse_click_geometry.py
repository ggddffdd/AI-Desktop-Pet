"""mouse_click 三段链路几何护栏判据（改坏必红）。

判据：
1. validate 时采集几何基线 + 坐标红区校验；屏幕外/任务栏/窗口外拒绝。
2. revalidate：几何变化（分辨率/DPI/窗口移动）一律拒绝，绝不微调坐标。
3. execute：确认→执行间几何漂移也要拒绝。
4. 真机（_geometry_available=True）无基线 → fail closed；测试假环境兼容旧判据。
"""
import os
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ui_actions, coord_guard

_GEO = {
    "screen": [1920, 1080], "dpi": 96, "work_area": [0, 0, 1920, 1040],
    "window_rect": [100, 100, 500, 400], "monitor": 1,
}
_FP = {"hwnd": 12345, "pid": 4321, "process": "notepad.exe",
       "title": "记事本 - 测试.txt", "x": 300, "y": 250}


def _value(geometry=_GEO, x=300, y=250):
    value = dict(_FP, x=x, y=y)
    if geometry is not None:
        value["geometry"] = {"screen": list(geometry["screen"]), "dpi": geometry["dpi"],
                             "work_area": list(geometry["work_area"]),
                             "window_rect": list(geometry["window_rect"]),
                             "monitor": geometry["monitor"]}
    return value


class MouseClickGeometryTests(unittest.TestCase):
    def setUp(self):
        # 伪装成真机：_geometry_available=True，但探针注入为固定几何。
        # 指纹检查也 patch 掉：测试 hwnd 在真机上并不存在。
        fp = {k: v for k, v in _FP.items() if k in ("hwnd", "pid", "process", "title")}
        self.probe_patches = [
            patch.object(ui_actions, "_geometry_available", return_value=True),
            patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(_GEO)),
            patch.object(ui_actions, "_check_fingerprint", return_value=fp),
        ]
        for p in self.probe_patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.probe_patches])

    def _validate(self, x=300, y=250):
        with patch.object(ui_actions, "_find_window_by_title", return_value=12345), \
             patch.object(ui_actions, "_window_fingerprint",
                          return_value={k: v for k, v in _FP.items()
                                        if k in ("hwnd", "pid", "process", "title")}):
            return ui_actions._validate_mouse_click(
                {"title": _FP["title"], "x": x, "y": y}
            )

    def test_validate_records_geometry_baseline(self):
        label, value = self._validate()
        self.assertIn("geometry", value)
        self.assertEqual(value["geometry"]["window_rect"], [100, 100, 500, 400])
        self.assertEqual(value["x"], 300)

    def test_validate_rejects_point_outside_window(self):
        with self.assertRaises(ValueError):
            self._validate(x=900, y=250)

    def test_validate_rejects_taskbar_point(self):
        # 必须因「任务栏」被拒，而不是碰巧因「窗口外」被拒（否则任务栏闸门失效时漏检）。
        with self.assertRaises(ValueError) as ctx:
            self._validate(x=300, y=1060)
        self.assertIn("任务栏", str(ctx.exception))

    def _fp_patch(self):
        fp = {k: v for k, v in _FP.items() if k in ("hwnd", "pid", "process", "title")}
        return patch.object(ui_actions, "_check_fingerprint", return_value=fp)

    def test_revalidate_rejects_resolution_change(self):
        changed = dict(_GEO, screen=[2560, 1440])
        with self._fp_patch(), patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(changed)):
            with self.assertRaises(ValueError) as ctx:
                ui_actions.revalidate("mouse_click", _value())
        self.assertIn("分辨率", str(ctx.exception))

    def test_revalidate_rejects_window_move(self):
        changed = dict(_GEO, window_rect=[200, 200, 600, 500], work_area=[0, 0, 1920, 1080])
        with self._fp_patch(), patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(changed)):
            with self.assertRaises(ValueError) as ctx:
                ui_actions.revalidate("mouse_click", _value())
        self.assertIn("几何已变化", str(ctx.exception))

    def test_revalidate_rejects_dpi_change(self):
        changed = dict(_GEO, dpi=144)
        with self._fp_patch(), patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(changed)):
            with self.assertRaises(ValueError):
                ui_actions.revalidate("mouse_click", _value())

    def test_revalidate_accepts_same_geometry(self):
        # _check_fingerprint 需要真指纹；用假 fingerprint 打底。
        fp = {k: v for k, v in _FP.items() if k in ("hwnd", "pid", "process", "title")}
        with patch.object(ui_actions, "_check_fingerprint", return_value=fp):
            label, value = ui_actions.revalidate("mouse_click", _value())
        self.assertIn("geometry", value)

    def test_revalidate_rejects_missing_baseline_on_real_machine(self):
        with self.assertRaises(ValueError):
            ui_actions.revalidate("mouse_click", _value(geometry=None))

    def test_execute_rejects_geometry_drift(self):
        changed = dict(_GEO, window_rect=[150, 120, 550, 420], work_area=[0, 0, 1920, 1080])
        fp = {k: v for k, v in _FP.items() if k in ("hwnd", "pid", "process", "title")}
        with patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(changed)), \
             patch.object(ui_actions, "_check_fingerprint", return_value=fp), \
             patch.dict(sys.modules, {"pywinauto": types.SimpleNamespace(
                 mouse=types.SimpleNamespace(click=lambda coords: (_ for _ in ()).throw(
                     AssertionError("几何漂移时不应点击"))))}):
            with self.assertRaises(ValueError):
                ui_actions.execute("mouse_click", _value())

    def test_execute_rejects_no_baseline_on_real_machine(self):
        fp = {k: v for k, v in _FP.items() if k in ("hwnd", "pid", "process", "title")}
        with patch.object(ui_actions, "_check_fingerprint", return_value=fp):
            with self.assertRaises(ValueError):
                ui_actions.execute("mouse_click", _value(geometry=None))


if __name__ == "__main__":
    unittest.main()
