# -*- coding: utf-8 -*-
"""电源状态与省电策略（v1.0.29，轻薄本适配）。

只回答三个问题，全部带缓存、绝不阻塞：
1. 现在是不是在用电池（``PowerMonitor.on_battery``，60 秒看一次）；
2. 环境采样该几秒一次（插电 5 秒，电池 15 秒）；
3. 语音是否该在电池上自动暂停（配置 ``system.voice_pause_on_battery``，默认关）。

电池状态复用 ``reminders.read_power_status``（GetSystemPowerStatus），不读任何
隐私数据。没有电池的台式机、读不到状态时一律按「插电」处理——省电策略不能
反过来把功能关掉。
"""
import time

from . import reminders

DEFAULT_TTL_SECONDS = 60.0
ENV_SAMPLE_SECONDS = 5.0
BATTERY_ENV_SAMPLE_SECONDS = 15.0


class PowerMonitor:
    """电源状态的短缓存：同一分钟内反复问不会反复调 Win32。"""

    def __init__(self, ttl=DEFAULT_TTL_SECONDS, reader=None, clock=None):
        self._ttl = max(0.0, float(ttl))
        self._reader = reader or reminders.read_power_status
        self._clock = clock or time.monotonic
        self._at = None
        self._status = None

    def status(self):
        now = self._clock()
        if self._status is None or self._at is None or now - self._at >= self._ttl:
            try:
                self._status = self._reader()
            except Exception:
                self._status = None
            self._at = now
        return self._status

    def on_battery(self):
        """在用电池才返回 True；没电池/交流供电/读不到都是 False。"""
        status = self.status()
        if status is None:
            return False
        if not bool(getattr(status, "present", False)):
            return False
        return getattr(status, "ac_online", None) is False

    def env_sample_seconds(self):
        """环境采样间隔：插电 5 秒，电池 15 秒。"""
        return BATTERY_ENV_SAMPLE_SECONDS if self.on_battery() else ENV_SAMPLE_SECONDS


def voice_pause_on_battery(config):
    """配置开关：默认关。只认明确的 True，读不到配置按关处理。"""
    if not isinstance(config, dict):
        return False
    system = config.get("system")
    if not isinstance(system, dict):
        return False
    return system.get("voice_pause_on_battery", False) is True


def should_pause_voice(config, on_battery):
    """电池上且用户开了开关时才暂停语音。"""
    return bool(on_battery) and voice_pause_on_battery(config)
