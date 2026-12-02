"""空闲闸门：判断"现在这个时刻适不适合让桌宠主动开口"。

设计原则（v1.0.0）：
- **只有用户空闲时才打扰**。人正在专心打字/操作时，任何主动气泡都是噪音。
- 纯判定，不显示任何东西。生产端（BubbleScheduler）拿到 True 才开口。
- 空闲秒数用 Win32 `GetLastInputInfo` + `GetTickCount64` 真实测量；非 Windows
  或调用失败时降级为 `None`（调用方按"不知道就闭嘴"处理）。
- 夜间与全屏静默也在这里判，避免各调用点各写一套。

时间来源全部可注入（`clock`/`idle_reader`），方便单测，不依赖真实等待。
"""
import ctypes
import sys
import time
from ctypes import wintypes

_WIN = sys.platform == "win32"

# Win32 GetTickCount64 是 64 位，GetLastInputInfo 里 dwTime 是 32 位毫秒。
# 直接用 GetTickCount64 算差，避免 49.7 天回绕问题。
_DEFAULT_IDLE_UNKNOWN = None


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


def read_idle_seconds():
    """返回真实空闲秒数；非 Windows 或调用失败返回 None（调用方应视为"不知道"）。"""
    if not _WIN:
        return None
    try:
        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        tick_now = int(ctypes.windll.kernel32.GetTickCount64())
        last = int(info.dwTime)
        # GetTickCount64 是 64 位，dwTime 是低 32 位；取低 32 位对齐再算差。
        now_low = tick_now & 0xFFFFFFFF
        delta = now_low - last
        if delta < 0:
            # 低 32 位回绕（极少见）：加上 2^32 再算。
            delta += 0x100000000
        return max(0.0, delta / 1000.0)
    except Exception:
        return None


def parse_hhmm(value):
    """把 "23:00" 解析成分钟数；非法返回 None。"""
    parts = str(value or "").strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def in_quiet_hours(now_local_minutes, start_hhmm, end_hhmm):
    """判断当前时刻是否落在静默时段内。支持跨零点（如 23:00 → 08:00）。

    参数是"当天第几分钟"（0~1439）以及 "HH:MM" 字符串。
    时段非法或起止相同 → 视为不静默（宁可不静默，也不要意外全线闭嘴）。
    """
    start = parse_hhmm(start_hhmm)
    end = parse_hhmm(end_hhmm)
    if start is None or end is None or start == end:
        return False
    now_local_minutes = int(now_local_minutes) % 1440
    if start < end:
        return start <= now_local_minutes < end
    # 跨零点：如 23:00-08:00 → [start, 1440) ∪ [0, end)
    return now_local_minutes >= start or now_local_minutes < end


class IdleGate:
    """决定"现在能不能开口"的纯逻辑闸门。

    参数全部来自 config.bubble，缺省值保守（宁可少说，不要多说）。
    """

    DEFAULTS = {
        "idle_seconds": 600,        # 空闲满 10 分钟才算"人不在"
        "quiet_start": "23:00",     # 夜间静默起
        "quiet_end": "08:00",       # 夜间静默止
    }

    def __init__(self, idle_reader=read_idle_seconds, clock=time.time, config=None):
        self._idle_reader = idle_reader
        self._clock = clock
        self._config = dict(self.DEFAULTS)
        self.update_config(config)

    def update_config(self, config):
        raw = {}
        if isinstance(config, dict):
            # 兼容直接传 bubble 段或整份 config
            raw = config.get("bubble") if "bubble" in config else config
        if not isinstance(raw, dict):
            raw = {}
        merged = dict(self.DEFAULTS)
        try:
            merged["idle_seconds"] = max(0, min(int(raw.get("idle_seconds", 600)), 24 * 3600))
        except (TypeError, ValueError):
            merged["idle_seconds"] = self.DEFAULTS["idle_seconds"]
        for key in ("quiet_start", "quiet_end"):
            value = str(raw.get(key, self.DEFAULTS[key]) or "").strip()
            merged[key] = value if parse_hhmm(value) is not None else self.DEFAULTS[key]
        self._config = merged
        return merged

    def config(self):
        return dict(self._config)

    def idle_seconds(self):
        return self._idle_reader()

    def is_quiet_time(self, now=None):
        """是否处于夜间静默时段。now 为 epoch 秒，默认取真实时钟。"""
        stamp = self._clock() if now is None else now
        local = time.localtime(stamp)
        minutes = local.tm_hour * 60 + local.tm_min
        return in_quiet_hours(minutes, self._config["quiet_start"], self._config["quiet_end"])

    def evaluate(self, now=None, fullscreen=False):
        """返回 (allowed: bool, reason: str)。

        reason 用于日志与单测断言，永远非空；allowed=False 时说明被哪条闸门挡住。
        """
        if fullscreen:
            return False, "fullscreen"
        if self.is_quiet_time(now):
            return False, "quiet_hours"
        idle = self.idle_seconds()
        if idle is None:
            # 测不出来就别打扰——宁可沉默，不要误弹。
            return False, "idle_unknown"
        need = self._config["idle_seconds"]
        if idle < need:
            return False, "busy"
        return True, "idle"
