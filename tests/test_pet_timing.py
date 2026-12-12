# -*- coding: utf-8 -*-
"""v1.0.29：桌面宠物降帧规则（app/pet_timing.py）——纯函数，不碰 Qt。

判据：
1. 有交互 40ms、空闲 60s 后 500ms、睡觉 1s、隐藏停表；
2. 电池上更早降帧（15s），但睡觉和隐藏的规则不变；
3. 动画相位按真实时间换算，40ms 一帧时和旧实现逐帧相同；
4. 休眠回来单次跳变有上限，不会一瞬间跳完所有动画。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import pet_timing


class FrameIntervalTests(unittest.TestCase):
    def test_active_uses_the_old_40ms(self):
        self.assertEqual(pet_timing.frame_interval_ms(0), 40)
        self.assertEqual(pet_timing.frame_interval_ms(59.9), 40)

    def test_idle_slows_to_500ms(self):
        self.assertEqual(pet_timing.frame_interval_ms(60), 500)
        self.assertEqual(pet_timing.frame_interval_ms(3600), 500)

    def test_unknown_idle_stays_active(self):
        self.assertEqual(pet_timing.frame_interval_ms(None), 40)

    def test_sleep_always_slowest(self):
        self.assertEqual(pet_timing.frame_interval_ms(0, state="sleep"), 1000)
        self.assertEqual(pet_timing.frame_interval_ms(3600, state="sleep"), 1000)

    def test_hidden_stops_the_timer(self):
        self.assertEqual(pet_timing.frame_interval_ms(0, visible=False), 0)
        self.assertEqual(pet_timing.frame_interval_ms(3600, state="sleep", visible=False), 0)

    def test_battery_slows_earlier(self):
        self.assertEqual(pet_timing.frame_interval_ms(14.9, on_battery=True), 40)
        self.assertEqual(pet_timing.frame_interval_ms(15, on_battery=True), 500)
        # 不插电也照常：睡觉和隐藏不受影响。
        self.assertEqual(pet_timing.frame_interval_ms(0, state="sleep", on_battery=True), 1000)
        self.assertEqual(pet_timing.frame_interval_ms(0, visible=False, on_battery=True), 0)


class AnimationClockTests(unittest.TestCase):
    def test_40ms_tick_equals_one_unit(self):
        # 旧实现每 40 毫秒 self.t += 1；新实现按真实时间换算，必须逐帧相等。
        self.assertEqual(pet_timing.animation_units(0.04), 1.0)
        self.assertEqual(pet_timing.animation_units(0.2), 5.0)

    def test_slow_frames_advance_further_so_speed_is_unchanged(self):
        self.assertAlmostEqual(pet_timing.animation_units(0.5), 12.5)
        self.assertAlmostEqual(pet_timing.animation_units(1.0), 25.0)

    def test_elapsed_is_clamped_after_sleep_or_hang(self):
        self.assertEqual(pet_timing.clamp_elapsed(5.0), 1.0)
        self.assertEqual(pet_timing.clamp_elapsed(-1), 0.0)

    def test_bad_values_are_safe(self):
        for value in (None, "abc", float("nan"), object()):
            self.assertEqual(pet_timing.animation_units(value), 0.0)


if __name__ == "__main__":
    unittest.main()
