import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import config as cfg
from app import reminders
from app.reminders import PowerStatus, Reminder, ReminderMonitor


class FakeSettings:
    def __init__(self):
        self.data = {}

    def value(self, key, default=None):
        return self.data.get(key, default)

    def setValue(self, key, value):
        self.data[key] = value

    def remove(self, key):
        self.data.pop(key, None)


class ReminderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def make_monitor(self, power=None, disks=None, now=1000.0, config=None):
        clock = lambda: now
        base = {
            "reminders": {
                "enabled": True,
                "battery_enabled": True,
                "battery_threshold": 20,
                "disk_enabled": True,
                "disk_threshold_gb": 10,
                "cooldown_minutes": 30,
            }
        }
        if config:
            base["reminders"].update(config)
        monitor = ReminderMonitor(
            base,
            power_reader=lambda: power,
            disk_reader=lambda: disks or [],
            clock=clock,
            settings=FakeSettings(),
        )
        self.addCleanup(monitor.stop)
        return monitor

    def test_default_config_contains_reminders(self):
        defaults = cfg.DEFAULTS["reminders"]
        self.assertTrue(defaults["enabled"])
        self.assertEqual(defaults["battery_threshold"], 20)
        self.assertEqual(defaults["disk_threshold_gb"], 10)
        self.assertFalse(defaults["daily_enabled"])
        self.assertEqual(defaults["daily_time"], "09:00")

    def test_battery_low_on_discharge_emits_once_per_cooldown(self):
        monitor = self.make_monitor(power=PowerStatus(True, True, 15, False))
        found = monitor.check_once()
        self.assertEqual(len(found), 1)
        self.assertIn("15%", found[0].message)
        self.assertEqual(monitor.check_once(), [])
        monitor.clock = lambda: 2801.0
        found = monitor.check_once()
        self.assertEqual(len(found), 1)

    def test_battery_charging_or_above_threshold_does_not_alert(self):
        charging = self.make_monitor(power=PowerStatus(True, True, 10, True))
        self.assertEqual(charging.check_once(), [])
        normal = self.make_monitor(power=PowerStatus(True, True, 21, False))
        self.assertEqual(normal.check_once(), [])

    def test_unknown_or_absent_battery_is_silent(self):
        unknown = self.make_monitor(power=PowerStatus(True, False, None, None))
        self.assertEqual(unknown.check_once(), [])
        desktop = self.make_monitor(power=PowerStatus(True, False, 15, False))
        self.assertEqual(desktop.check_once(), [])

    def test_disk_low_emits_and_cooldown_prevents_spam(self):
        monitor = self.make_monitor(disks=[("C:", 95, 95, 100)])
        found = monitor.check_once()
        self.assertEqual(len(found), 1)
        self.assertIn("5.0 GB", found[0].message)
        self.assertEqual(monitor.check_once(), [])
        monitor.clock = lambda: 2801.0
        self.assertEqual(len(monitor.check_once()), 1)

    def test_disk_above_threshold_is_silent(self):
        monitor = self.make_monitor(disks=[("C:", 40, 40, 100)])
        self.assertEqual(monitor.check_once(), [])

    def test_fullscreen_quiet_mode_suppresses_notification(self):
        monitor = self.make_monitor(power=PowerStatus(True, True, 12, False))
        monitor.set_quiet(True)
        self.assertEqual(monitor.check_once(), [])
        monitor.set_quiet(False)
        self.assertEqual(len(monitor.check_once()), 1)

    def test_signal_emits_only_notifications(self):
        monitor = self.make_monitor(
            power=PowerStatus(True, True, 12, False),
            disks=[("D:", 97, 97, 100)],
        )
        received = []
        monitor.reminder.connect(lambda title, message: received.append((title, message)))
        found = monitor.check_once()
        self.assertEqual(len(found), 2)
        self.assertEqual(len(received), 2)
        self.assertTrue(all(isinstance(item, Reminder) for item in found))

    def test_power_reader_returns_dataclass(self):
        self.assertIsInstance(reminders.read_power_status(), PowerStatus)

    def test_daily_reminder_fires_once_within_grace_and_next_day(self):
        now = time.mktime((2026, 11, 23, 9, 5, 0, 0, 0, -1))
        monitor = self.make_monitor(
            now=now,
            config={"daily_enabled": True, "daily_time": "09:00", "daily_message": "检查今日计划"},
        )
        found = monitor.check_once()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].key, "daily")
        self.assertIn("检查今日计划", found[0].message)
        self.assertEqual(monitor.check_once(), [])
        monitor.clock = lambda: now + 86400
        self.assertEqual(len(monitor.check_once()), 1)

    def test_daily_reminder_quiet_mode_does_not_mark_fired(self):
        now = time.mktime((2026, 11, 23, 9, 5, 0, 0, 0, -1))
        monitor = self.make_monitor(
            now=now,
            config={"daily_enabled": True, "daily_time": "09:00", "daily_message": "喝水"},
        )
        monitor.set_quiet(True)
        self.assertEqual(monitor.check_once(), [])
        monitor.set_quiet(False)
        self.assertEqual(len(monitor.check_once()), 1)

    def test_daily_reminder_invalid_time_is_disabled(self):
        monitor = self.make_monitor(
            config={"daily_enabled": True, "daily_time": "25:99", "daily_message": "x"}
        )
        self.assertFalse(monitor.daily_enabled)
        self.assertEqual(monitor.check_once(), [])


if __name__ == "__main__":
    unittest.main()
