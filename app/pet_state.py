# -*- coding: utf-8 -*-
"""桌宠活动状态归并（v1.0.34）。

把现有信号（发送中、模型生成、执行动作、确认框挂起、结果成功/失败、聆听）
折成一个稳定状态名，供桌宠窗口画徽标/边框色。纯函数、无 Qt 依赖、可单测。
"""
from __future__ import annotations

ACTIVITY_STATES = (
    "idle", "listening", "thinking", "working", "waiting_confirm", "error", "done",
)

# v1.0.35：「完成」状态绿环只保留这么久，随后自动回到 idle（避免长时间挂着完成色）。
DONE_HOLD_MS = 3000

# 进确认框的屏幕坐标动作（S3 瞄准环只接这些；click_text_in_window 确认期无坐标）。
TARGET_POINT_ACTIONS = frozenset({
    "mouse_click", "mouse_double_click", "mouse_right_click",
    "mouse_scroll", "mouse_drag",
})

# 皮肤动作名（pet_sprite._STATE_ASSET 的键）：有对应动作图就切图，没有就徽标降级。
_ACTIVITY_ASSET = {
    "idle": "idle",
    "listening": "listening",
    "thinking": "thinking",
    "working": "idle",
    "waiting_confirm": "idle",
    "error": "error",
    "done": "success",
}

# 徽标颜色（RGB）：等确认=琥珀、出错=红、完成=绿、思考=蓝、聆听/执行=蓝青。
ACTIVITY_COLORS = {
    "listening": (66, 165, 245),
    "thinking": (66, 133, 244),
    "working": (0, 172, 193),
    "waiting_confirm": (255, 176, 32),
    "error": (229, 57, 53),
    "done": (67, 160, 71),
}


def activity_state(events):
    """从一组布尔事件归并出活动状态（纯函数）。

    优先级：出错 > 等确认 > 执行 > 思考/发送中 > 聆听 > 完成 > 空闲。
    非 dict 或未知键一律忽略，拿不准返回 idle。
    """
    ev = events if isinstance(events, dict) else {}
    if ev.get("error"):
        return "error"
    if ev.get("confirm_pending"):
        return "waiting_confirm"
    if ev.get("executing"):
        return "working"
    if ev.get("thinking") or ev.get("sending"):
        return "thinking"
    if ev.get("listening"):
        return "listening"
    if ev.get("done"):
        return "done"
    return "idle"


def activity_asset(state):
    """活动状态 → 皮肤动作名（找不到返回 idle）。"""
    return _ACTIVITY_ASSET.get(str(state or "idle"), "idle")


def target_point_from_value(action_name, value):
    """从确认数据 value 里取屏幕坐标目标（纯函数）。

    返回 ``(x, y, w, h)`` 或 None：坐标缺失/非法/非坐标类动作一律 None，
    绝不猜、不移动鼠标。
    - mouse_click：value 顶层 x/y；
    - mouse_scroll / mouse_double_click / mouse_right_click：value["point"]；
    - mouse_drag：value["from_point"] 到 value["to_point"]（返回包围框）。
    """
    name = str(action_name or "")
    if name not in TARGET_POINT_ACTIONS or not isinstance(value, dict):
        return None

    def _point(item):
        if not isinstance(item, dict):
            return None
        x, y = item.get("x"), item.get("y")
        if isinstance(x, bool) or isinstance(y, bool):
            return None
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            return int(round(x)), int(round(y))
        return None

    if name == "mouse_click":
        point = _point(value)
        return (point[0], point[1], 0, 0) if point else None
    if name == "mouse_drag":
        start = _point(value.get("from_point"))
        end = _point(value.get("to_point"))
        if not start or not end:
            return None
        x0, x1 = sorted((start[0], end[0]))
        y0, y1 = sorted((start[1], end[1]))
        return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))
    point = _point(value.get("point"))
    return (point[0], point[1], 0, 0) if point else None
