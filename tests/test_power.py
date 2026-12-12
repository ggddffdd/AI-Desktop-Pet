# -*- coding: utf-8 -*-
"""v1.0.29：电源状态与省电策略（app/power.py）——纯逻辑，读状态可注入。

判据：
1. 电池状态 60 秒缓存一次；读失败/没电池/交流供电都按「插电」处理；
2. 环境采样插电 5 秒、电池 15 秒；
3. 语音自动暂停只在「电池上 + 配置明确 true」时生效，默认关；
4. 台式机（无电池）永远不触发任何省电降级。
"""
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import power


def _status(present=True, ac_online=False, percent=40):
    return SimpleNamespace(supported=True, present=present, percent=percent,
                           ac_online=ac_online, charging=False)


class PowerMonitorTests(unittest.TestCase):
    def test_battery_detected(self):
        monitor = power.PowerMonitor(reader=lambda: _status(present=True, ac_online=False))
        self.assertTrue(monitor.on_battery())
        self.assertEqual(monitor.env_sample_seconds(), 15.0)

    def test_ac_online_and_no_battery_are_not_on_battery(self):
        for status in (_status(present=True, ac_online=True),
                       _status(present=False, ac_online=None)):
            monitor = power.PowerMonitor(reader=lambda s=status: s)
            self.assertFalse(monitor.on_battery(), status)
            self.assertEqual(monitor.env_sample_seconds(), 5.0)

    def test_unknown_ac_state_is_treated_as_ac(self):
        monitor = power.PowerMonitor(reader=lambda: _status(present=True, ac_online=None))
        self.assertFalse(monitor.on_battery())

    def test_reader_failure_is_safe(self):
        def boom():
            raise OSError("power api down")
        monitor = power.PowerMonitor(reader=boom)
        self.assertFalse(monitor.on_battery())
        self.assertIsNone(monitor.status())

    def test_status_is_cached_for_the_ttl(self):
        calls = []
        now = [1000.0]

        def reader():
            calls.append(now[0])
            return _status(present=True, ac_online=False)

        monitor = power.PowerMonitor(ttl=60, reader=reader, clock=lambda: now[0])
        self.assertTrue(monitor.on_battery())
        now[0] += 59.0
        self.assertTrue(monitor.on_battery())
        self.assertEqual(len(calls), 1, "60 秒内不该反复问系统")
        now[0] += 2.0
        self.assertTrue(monitor.on_battery())
        self.assertEqual(len(calls), 2)

    def test_zero_ttl_refreshes_every_time(self):
        calls = []
        monitor = power.PowerMonitor(ttl=0, reader=lambda: (calls.append(1), _status())[1])
        monitor.status()
        monitor.status()
        self.assertEqual(len(calls), 2)


class VoicePauseRuleTests(unittest.TestCase):
    def test_default_off(self):
        self.assertFalse(power.voice_pause_on_battery({}))
        self.assertFalse(power.voice_pause_on_battery({"system": {}}))
        self.assertFalse(power.voice_pause_on_battery(None))
        # 只认明确的 True：字符串 "true"、1 都不算，避免配置手滑把语音关掉。
        self.assertFalse(power.voice_pause_on_battery({"system": {"voice_pause_on_battery": "true"}}))
        self.assertFalse(power.voice_pause_on_battery({"system": {"voice_pause_on_battery": 1}}))

    def test_pauses_only_on_battery_and_when_enabled(self):
        config = {"system": {"voice_pause_on_battery": True}}
        self.assertTrue(power.should_pause_voice(config, on_battery=True))
        self.assertFalse(power.should_pause_voice(config, on_battery=False))
        self.assertFalse(power.should_pause_voice({}, on_battery=True))


class MainWiringTests(unittest.TestCase):
    """接线判据：主程序真的按电源策略动语音、真的有省电计时器。"""

    @classmethod
    def setUpClass(cls):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "main.py")
        with open(path, encoding="utf-8") as handle:
            cls.source = handle.read()

    def test_voice_battery_policy_is_wired(self):
        self.assertIn("power.should_pause_voice", self.source)
        self.assertIn("power_monitor.on_battery()", self.source)
        self.assertIn("power_timer.start(60_000)", self.source)

    def test_config_ships_both_switches_off_by_default(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "config.example.json"), encoding="utf-8") as handle:
            import json

            example = json.load(handle)
        self.assertIs(example["system"]["voice_pause_on_battery"], False)
        self.assertEqual(example["system"]["asr_idle_unload_seconds"], 600)


if __name__ == "__main__":
    unittest.main()
