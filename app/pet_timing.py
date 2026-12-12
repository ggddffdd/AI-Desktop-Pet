# -*- coding: utf-8 -*-
"""桌面宠物动画的降帧规则（v1.0.29）。

以前定时器固定 40 毫秒、永不停：一直画同一张静止的图，轻薄本上白烧 CPU。
这里把「多久画一帧」抽成纯函数，由窗口按系统空闲时间和电源状态决定：

- 有交互：40 毫秒（25 帧/秒，和以前一样快）；
- 系统空闲超过 60 秒：500 毫秒（2 帧/秒，呼吸动作照样看得到）；
- 睡觉状态：1 秒一帧；
- 窗口隐藏：0（停表）。

用电池时更早降帧（空闲 15 秒就降），因为轻薄本靠电池时风扇和续航最敏感。

动画相位按真实流逝时间换算：40 毫秒一帧时每帧 1 个单位，所以
``ANIMATION_UNITS_PER_SECOND = 25``。降帧后每帧前进更多单位，动作速度不变。
"""
ACTIVE_INTERVAL_MS = 40
IDLE_INTERVAL_MS = 500
SLEEP_INTERVAL_MS = 1000
IDLE_AFTER_SECONDS = 60.0
BATTERY_IDLE_AFTER_SECONDS = 15.0

# 和原来的 40 毫秒一帧对齐：1 单位 = 40 毫秒 = 1/25 秒。
ANIMATION_UNITS_PER_SECOND = 25.0
# 单次跳变上限：机器休眠/定时器被系统挂起后，回来不能一瞬间跳完所有动画。
MAX_TICK_SECONDS = 1.0


def frame_interval_ms(idle_seconds, state="idle", visible=True, on_battery=False):
    """这一帧之后隔多久再画下一帧（毫秒）；0 表示停表。"""
    if not visible:
        return 0
    if state == "sleep":
        return SLEEP_INTERVAL_MS
    threshold = BATTERY_IDLE_AFTER_SECONDS if on_battery else IDLE_AFTER_SECONDS
    if idle_seconds is not None and idle_seconds >= threshold:
        return IDLE_INTERVAL_MS
    return ACTIVE_INTERVAL_MS


def clamp_elapsed(seconds):
    """把「距离上一帧过了多久」夹在 0～1 秒；读不到时间按 0 处理。"""
    try:
        value = float(seconds)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if value != value:  # NaN
        return 0.0
    return max(0.0, min(MAX_TICK_SECONDS, value))


def animation_units(seconds):
    """真实秒数 → 动画相位单位（和旧实现「每 40 毫秒 +1」完全对齐）。"""
    return clamp_elapsed(seconds) * ANIMATION_UNITS_PER_SECOND
