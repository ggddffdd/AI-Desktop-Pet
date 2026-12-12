# -*- coding: utf-8 -*-
"""v1.0.29：桌宠降帧与 GIF 暂停的窗口接线（app/pet_window.py + pet_sprite）。

判据：
1. 有交互 40ms；系统空闲 60s 后 500ms；睡觉 1s；隐藏停表、重新出现恢复；
2. 电池上 15s 就降帧（复用 power.PowerMonitor）；
3. 动画相位按真实流逝时间前进：40ms 一帧前进 1 个单位，500ms 一帧前进 12.5；
4. 空闲/睡觉时 GIF 暂停，回到活跃后恢复。
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import pet_sprite
from app.pet_window import PetWindow


class PetIdleFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.pet = PetWindow({"pet": {"size": 136, "opacity": 0.92, "always_on_top": False,
                                      "current": "xuegao"},
                              "system": {"hotkey": "ctrl+alt+q"}})
        self.pet.show()
        self.app.processEvents()

    def tearDown(self):
        self.pet.timer.stop()
        self.pet.hide()
        self.pet.deleteLater()
        self.app.processEvents()

    def _tick_at(self, monotonic_value, idle=0.0, on_battery=False):
        with patch("app.pet_window.time.monotonic", return_value=monotonic_value), \
             patch("app.pet_window.idle_gate.read_idle_seconds", return_value=idle), \
             patch.object(self.pet._power, "on_battery", return_value=on_battery):
            self.pet._tick()

    def test_active_window_keeps_40ms(self):
        self.pet._last_frame_at = 100.0
        self._tick_at(100.04, idle=0.0)
        self.assertEqual(self.pet.timer.interval(), 40)
        self.assertTrue(self.pet.timer.isActive())

    def test_idle_window_slows_to_500ms_and_pauses_gif(self):
        self.pet._last_frame_at = 100.0
        self._tick_at(100.5, idle=61.0)
        self.assertEqual(self.pet.timer.interval(), 500)
        self.assertTrue(pet_sprite._get_artwork(self.pet.pet_name)._paused)

    def test_sleep_is_slowest_and_paused(self):
        self.pet.state = "sleep"
        self.pet._last_frame_at = 100.0
        self._tick_at(101.0, idle=0.0)
        self.assertEqual(self.pet.timer.interval(), 1000)
        self.assertTrue(pet_sprite._get_artwork(self.pet.pet_name)._paused)

    def test_battery_slows_earlier(self):
        self.pet._last_frame_at = 100.0
        self._tick_at(100.04, idle=15.0, on_battery=True)
        self.assertEqual(self.pet.timer.interval(), 500)

    def test_hidden_stops_and_showing_resumes(self):
        self.pet.hide()
        self.assertFalse(self.pet.timer.isActive())
        self.pet.show()
        self.assertTrue(self.pet.timer.isActive())
        self.assertEqual(self.pet.timer.interval(), 40)

    def test_animation_phase_follows_real_time(self):
        art = pet_sprite._get_artwork(self.pet.pet_name)
        art._paused = False
        self.pet._last_frame_at = 100.0
        before = self.pet.t
        self._tick_at(100.04, idle=0.0)
        self.assertAlmostEqual(self.pet.t - before, 1.0)
        self.pet._last_frame_at = 200.0
        before = self.pet.t
        self.pet.timer.stop()   # 避免真实事件循环干扰手动 tick
        self._tick_at(200.5, idle=0.0)
        self.assertAlmostEqual(self.pet.t - before, 12.5)

    def test_long_hang_does_not_jump_the_animation(self):
        self.pet._last_frame_at = 100.0
        before = self.pet.t
        self._tick_at(1000.0, idle=0.0)   # 休眠回来：至少不超 1 秒的量
        self.assertAlmostEqual(self.pet.t - before, 25.0)


if __name__ == "__main__":
    unittest.main()
