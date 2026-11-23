"""Read-only proactive reminders for low battery, low disk space and a daily note.

This module deliberately never performs an action: it only emits a notification.
The user still decides whether to plug in power, free space, or act on the note.
Thresholds, cooldowns and enabled state live in ``config.json``; last-fired
timestamps and the last daily date live in QSettings so a restart does not
immediately repeat the same notification.
"""
import ctypes
import sys
import time
from dataclasses import dataclass

from PySide6.QtCore import QObject, QSettings, QTimer, Signal

from . import environment


@dataclass(frozen=True)
class PowerStatus:
    supported: bool
    present: bool
    percent: object  # int or None
    ac_online: object  # True/False/None
    charging: bool = False


@dataclass(frozen=True)
class Reminder:
    key: str
    title: str
    message: str


class _PowerStatusStruct(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def read_power_status():
    """Return a small, privacy-free view of the current power state.

    Unknown values are represented as ``None`` and never trigger a reminder.
    Desktops without a battery are reported as ``present=False``.
    """
    if sys.platform != "win32":
        return PowerStatus(False, False, None, None)
    status = _PowerStatusStruct()
    try:
        ok = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))
    except Exception:
        return PowerStatus(False, False, None, None)
    if not ok:
        return PowerStatus(False, False, None, None)
    flag = int(status.BatteryFlag)
    no_battery = bool(flag & 128) or flag == 255
    percent = None if status.BatteryLifePercent == 255 else int(status.BatteryLifePercent)
    ac_online = None if status.ACLineStatus == 255 else bool(status.ACLineStatus)
    charging = bool(flag & 8)
    return PowerStatus(
        supported=True,
        present=not no_battery,
        percent=percent,
        ac_online=ac_online,
        charging=charging,
    )


def read_disk_snapshot():
    """Return fixed-disk tuples, or an empty list when unavailable."""
    try:
        return environment.disk_info()
    except Exception:
        return []


def _drive_label(drive):
    text = str(drive or "").strip()
    return text.rstrip("\\") or "磁盘"


def _valid_daily_time(value):
    parts = str(value or "").strip().split(":")
    if len(parts) != 2:
        return False
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return False
    return 0 <= hour <= 23 and 0 <= minute <= 59


class ReminderMonitor(QObject):
    """QTimer-driven checker; emits only notifications, never actions."""

    reminder = Signal(str, str)  # title, message

    def __init__(
        self,
        config,
        parent=None,
        power_reader=read_power_status,
        disk_reader=read_disk_snapshot,
        clock=time.time,
        settings=None,
    ):
        super().__init__(parent)
        self.power_reader = power_reader
        self.disk_reader = disk_reader
        self.clock = clock
        self.settings = settings or QSettings("AI Desktop Pet", "Xiaoban")
        self._started = False
        self.enabled = False
        self.battery_enabled = True
        self.disk_enabled = True
        self.battery_threshold = 20
        self.disk_threshold_gb = 10.0
        self.cooldown_seconds = 1800
        self.daily_enabled = False
        self.daily_time = ""
        self.daily_message = ""
        self.quiet = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_once)
        self.apply_config(config)

    # ---------- configuration ----------
    def _reminder_config(self, config):
        reminders = (config or {}).get("reminders", {})
        return reminders if isinstance(reminders, dict) else {}

    def apply_config(self, config):
        cfg = self._reminder_config(config)
        self.enabled = bool(cfg.get("enabled", True))
        self.battery_enabled = bool(cfg.get("battery_enabled", True))
        self.disk_enabled = bool(cfg.get("disk_enabled", True))
        self.battery_threshold = max(1, min(100, int(cfg.get("battery_threshold", 20) or 20)))
        self.disk_threshold_gb = max(0.5, float(cfg.get("disk_threshold_gb", 10) or 10))
        self.cooldown_seconds = max(
            60, int(float(cfg.get("cooldown_minutes", 30) or 30) * 60)
        )
        self.daily_enabled = bool(cfg.get("daily_enabled", False))
        self.daily_time = str(cfg.get("daily_time", "") or "").strip()
        if not _valid_daily_time(self.daily_time):
            self.daily_enabled = False
            self.daily_time = ""
        self.daily_message = str(cfg.get("daily_message", "") or "").strip()[:200]
        interval = max(15, int(cfg.get("check_interval_seconds", 60) or 60))
        self.timer.setInterval(interval * 1000)
        if self.enabled:
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()

    def start(self):
        if not self.enabled:
            return
        if not self.timer.isActive():
            self.timer.start()
        if not self._started:
            self._started = True
            QTimer.singleShot(5000, self.check_once)

    def set_quiet(self, quiet):
        """Suppress notifications while a full-screen app is active."""
        self.quiet = bool(quiet)

    def stop(self):
        self.timer.stop()

    # ---------- persistence ----------
    def _last(self, key):
        try:
            raw = self.settings.value("reminders/" + key, 0)
            return float(raw or 0)
        except Exception:
            return 0.0

    def _mark(self, key, now):
        try:
            self.settings.setValue("reminders/" + key, float(now))
        except Exception:
            pass

    def _clear(self, key):
        try:
            self.settings.remove("reminders/" + key)
        except Exception:
            pass

    # ---------- checks ----------
    def _battery_check(self, now):
        status = self.power_reader()
        if not isinstance(status, PowerStatus):
            return None
        if not status.present:
            self._clear("battery")
            return None
        if status.percent is None or status.ac_online is not False:
            # Plugged in or unknown power state: re-arm the next discharge.
            if status.ac_online is True or status.percent is None:
                self._clear("battery")
            return None
        percent = int(status.percent)
        if percent <= self.battery_threshold:
            last = self._last("battery")
            if last and now - last < self.cooldown_seconds:
                return None
            self._mark("battery", now)
            return Reminder(
                "battery",
                "小伴提醒 · 电量偏低",
                f"电量只剩 {percent}%，建议接上电源。",
            )
        if percent > self.battery_threshold + 5:
            self._clear("battery")
        return None

    def _disk_check(self, now):
        try:
            disks = self.disk_reader() or []
        except Exception:
            return None
        due = []
        for item in disks:
            try:
                drive, _used_pct, used_gb, total_gb = item
                free_gb = max(0.0, float(total_gb) - float(used_gb))
            except Exception:
                continue
            label = _drive_label(drive)
            key = "disk_" + label
            if free_gb <= self.disk_threshold_gb:
                last = self._last(key)
                if not last or now - last >= self.cooldown_seconds:
                    due.append((label, free_gb, key))
            elif free_gb > self.disk_threshold_gb + 2:
                self._clear(key)
        if not due:
            return None
        for _label, _free, key in due:
            self._mark(key, now)
        details = "；".join(f"{label} 盘只剩 {free:.1f} GB" for label, free, _key in due)
        return Reminder(
            "disk",
            "小伴提醒 · 磁盘空间不足",
            details + "，建议清理临时文件或转移大文件。",
        )

    def _daily_check(self, now):
        if not self.daily_enabled or not self.daily_message or not self.daily_time:
            return None
        hour, minute = (int(part) for part in self.daily_time.split(":", 1))
        local = time.localtime(now)
        due = time.mktime((
            local.tm_year, local.tm_mon, local.tm_mday, hour, minute, 0, 0, 0, -1
        ))
        if now < due or now - due > 3600:
            return None
        today = time.strftime("%Y-%m-%d", local)
        try:
            last_date = str(self.settings.value("reminders/daily_date", "") or "")
        except Exception:
            last_date = ""
        if last_date == today:
            return None
        try:
            self.settings.setValue("reminders/daily_date", today)
        except Exception:
            pass
        return Reminder("daily", "小伴提醒 · 每日提醒", self.daily_message)

    def check_once(self):
        """Run one read-only check and emit at most one battery/disk reminder."""
        if not self.enabled or self.quiet:
            return []
        now = float(self.clock())
        found = []
        if self.battery_enabled:
            item = self._battery_check(now)
            if item is not None:
                found.append(item)
        if self.disk_enabled:
            item = self._disk_check(now)
            if item is not None:
                found.append(item)
        item = self._daily_check(now)
        if item is not None:
            found.append(item)
        for item in found:
            self.reminder.emit(item.title, item.message)
        return found
