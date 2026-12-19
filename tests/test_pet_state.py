# -*- coding: utf-8 -*-
"""v1.0.34 S3：桌宠活动状态归并 + 瞄准环覆盖层（offscreen）。

判据：
1. activity_state 优先级：出错 > 等确认 > 执行 > 思考 > 聆听 > 完成 > 空闲；
2. 坐标动作的确认数据能取到目标点（click_text_in_window 确认期无坐标 → None）；
3. PointOverlay：透明置顶/穿透/不抢焦点属性正确，show_target 可见，hide_overlay 隐藏；
4. PetWindow.set_activity_state 不改动画 state，非法值回退 idle。
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app import pet_state, point_overlay
from app.pet_window import PetWindow
from app.point_overlay import PointOverlay


class ActivityStateTests(unittest.TestCase):
    def test_priority_order(self):
        self.assertEqual(pet_state.activity_state({}), "idle")
        self.assertEqual(pet_state.activity_state(None), "idle")
        self.assertEqual(pet_state.activity_state({"done": True}), "done")
        self.assertEqual(pet_state.activity_state({"listening": True, "done": True}), "listening")
        self.assertEqual(
            pet_state.activity_state({"listening": True, "thinking": True}), "thinking"
        )
        self.assertEqual(
            pet_state.activity_state({"thinking": True, "executing": True}), "working"
        )
        self.assertEqual(
            pet_state.activity_state({"executing": True, "confirm_pending": True}),
            "waiting_confirm",
        )
        self.assertEqual(
            pet_state.activity_state({"confirm_pending": True, "error": True}), "error"
        )
        self.assertEqual(pet_state.activity_state({"sending": True}), "thinking")

    def test_asset_names_exist_in_sprite_map(self):
        from app import pet_sprite
        for state in pet_state.ACTIVITY_STATES:
            asset = pet_state.activity_asset(state)
            self.assertIn(asset, pet_sprite._STATE_ASSET)

    def test_target_point_from_value(self):
        tp = pet_state.target_point_from_value
        self.assertEqual(tp("mouse_click", {"x": 10, "y": 20}), (10, 20, 0, 0))
        self.assertEqual(tp("mouse_scroll", {"point": {"x": 5, "y": 6}}), (5, 6, 0, 0))
        self.assertEqual(
            tp("mouse_double_click", {"point": {"x": 7, "y": 8}}), (7, 8, 0, 0)
        )
        self.assertEqual(
            tp("mouse_right_click", {"point": {"x": 9, "y": 11}}), (9, 11, 0, 0)
        )
        self.assertEqual(
            tp("mouse_drag", {"from_point": {"x": 100, "y": 50},
                              "to_point": {"x": 20, "y": 80}}),
            (20, 50, 80, 30),
        )
        # click_text_in_window 确认期没有坐标：绝不瞎画
        self.assertIsNone(tp("click_text_in_window", {"title": "记事本", "text": "保存"}))
        self.assertIsNone(tp("mouse_click", {"x": True, "y": 2}))
        self.assertIsNone(tp("mouse_click", {}))
        self.assertIsNone(tp("open_app", {"x": 1, "y": 2}))
        self.assertIsNone(tp("mouse_drag", {"from_point": {"x": 1, "y": 2}}))


class PointOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def test_window_flags_make_it_click_through_and_non_focus(self):
        overlay = PointOverlay()
        try:
            flags = overlay.windowFlags()
            self.assertTrue(flags & Qt.WindowType.FramelessWindowHint)
            self.assertTrue(flags & Qt.WindowType.Tool)
            self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
            self.assertTrue(flags & Qt.WindowType.WindowTransparentForInput)
            self.assertTrue(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
            self.assertTrue(overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            self.assertTrue(overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        finally:
            overlay.hide_overlay()
            overlay.deleteLater()
            self.app.processEvents()

    def test_physical_coords_are_converted_to_qt_logical(self):
        coords = point_overlay._screen_logical_coords
        # 1920×1200、125% 缩放：物理 (959,538) → 逻辑 (767,430)
        specs = [(0, 0, 1536, 960, 1.25)]
        self.assertEqual(coords(959, 538, 0, 0, specs), (767, 430, 0, 0))
        # 拖拽矩形的宽高一起换算
        self.assertEqual(coords(800, 400, 250, 125, specs), (640, 320, 200, 100))
        # 双屏同缩放：右屏物理 2000 → 逻辑 1600
        specs = [(0, 0, 1536, 960, 1.25), (1536, 0, 1536, 960, 1.25)]
        self.assertEqual(coords(2000, 500, 0, 0, specs), (1600, 400, 0, 0))
        # 100% 缩放原样
        self.assertEqual(coords(959, 538, 80, 30, [(0, 0, 1920, 1200, 1.0)]),
                         (959, 538, 80, 30))
        # 没有屏幕信息按 1.0
        self.assertEqual(coords(100, 50, 10, 10, []), (100, 50, 10, 10))

    def test_map_on_monitor_handles_mixed_dpi(self):
        # v1.0.41 多屏混合 DPI：按显示器物理起点 + Qt 逻辑起点 + 该屏 dpr 映射
        fn = point_overlay._map_on_monitor
        self.assertEqual(fn(959, 538, 0, 0, (0, 0), (0, 0), 1.25), (767, 430, 0, 0))
        # 副屏 100% 在主屏右侧：物理从 x=1920 起，Qt 逻辑从 x=1536 起
        self.assertEqual(
            fn(2500, 500, 200, 100, (1920, 0), (1536, 0), 1.0),
            (2116, 500, 200, 100),
        )
        # 副屏在左侧负坐标（物理 -1920 起、逻辑 -1536 起、125%）：-100 → -80
        self.assertEqual(
            fn(-100, 200, 0, 0, (-1920, 0), (-1536, 0), 1.25),
            (-80, 160, 0, 0),
        )
        # 拖拽矩形宽高随所在屏 dpr 缩放
        self.assertEqual(fn(800, 400, 250, 125, (0, 0), (0, 0), 1.25),
                         (640, 320, 200, 100))

    def test_show_target_then_hide(self):
        overlay = PointOverlay()
        try:
            self.assertTrue(overlay.show_target(120, 90, label="将要点这里", duration_ms=5000))
            self.app.processEvents()
            self.assertTrue(overlay.isVisible())
            geometry = overlay.geometry()
            self.assertLessEqual(geometry.x(), 120)
            self.assertLessEqual(geometry.y(), 90)
            self.assertGreater(geometry.x() + geometry.width(), 120)
            self.assertGreater(geometry.y() + geometry.height(), 90)
            self.assertTrue(overlay.show_target(100, 100, 80, 30, label="点这里"))
            self.app.processEvents()
            self.assertTrue(overlay.isVisible())
            overlay.hide_overlay()
            self.app.processEvents()
            self.assertFalse(overlay.isVisible())
            overlay.hide_overlay()  # 幂等
        finally:
            overlay.deleteLater()
            self.app.processEvents()


class PetWindowActivityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def test_set_activity_state_does_not_touch_animation_state(self):
        pet = PetWindow({
            "pet": {"size": 136, "opacity": 0.92, "always_on_top": False,
                    "current": "xuegao", "activity_states": True},
            "system": {"hotkey": "ctrl+alt+q"},
        })
        try:
            pet.show()
            self.app.processEvents()
            self.assertEqual(pet.activity_state, "idle")
            pet.set_activity_state("waiting_confirm")
            self.assertEqual(pet.activity_state, "waiting_confirm")
            self.assertEqual(pet.state, "idle", "活动状态不能改动画 state")
            pet.set_activity_state("not-a-state")
            self.assertEqual(pet.activity_state, "idle")
            # 触发一次绘制，确认徽标绘制不抛异常（offscreen 下 grab 会走 paintEvent）
            pet.set_activity_state("thinking")
            self.app.processEvents()
            pixmap = pet.grab()
            self.assertFalse(pixmap.isNull())
        finally:
            pet.timer.stop()
            pet.hide()
            pet.deleteLater()
            self.app.processEvents()

    def test_done_activity_returns_to_idle_after_hold(self):
        pet = PetWindow({
            "pet": {"size": 136, "opacity": 0.92, "always_on_top": False,
                    "current": "xuegao", "activity_states": True},
            "system": {"hotkey": "ctrl+alt+q"},
        })
        try:
            pet.set_activity_state("done")
            self.assertEqual(pet.activity_state, "done")
            self.assertTrue(pet._activity_done_timer.isActive())
            self.assertEqual(pet._activity_done_timer.interval(),
                             pet_state.DONE_HOLD_MS)
            pet._clear_done_activity()
            self.assertEqual(pet.activity_state, "idle")
            # 非 done 状态会停掉回落定时器
            pet.set_activity_state("done")
            pet.set_activity_state("thinking")
            self.assertFalse(pet._activity_done_timer.isActive())
            self.assertEqual(pet.activity_state, "thinking")
        finally:
            pet.timer.stop()
            pet.hide()
            pet.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
