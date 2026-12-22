# -*- coding: utf-8 -*-
"""只读窗口控件快照辅助（v1.0.42）：读窗口控件摘要、按名称精确查找。

P4「指出/标出」与 P1「编号」共用：只读、不点击、不输入、不弹确认框。
"""
from __future__ import annotations


def read_controls(hwnd):
    """读取窗口 UIA 控件摘要列表（复用 ui_actions 的只读读取）。

    返回 ``(controls, error)``；读取失败时 controls 为空、error 为原因。
    """
    try:
        from . import ui_actions

        with ui_actions._uia_context():
            window = ui_actions._uia_window(int(hwnd))
            raw = ui_actions._descendants(window, int(hwnd), "read")
            items = []
            for index, control in enumerate(raw[: ui_actions._MAX_CONTROLS]):
                try:
                    items.append(ui_actions._serialize_control(control, index))
                except Exception:
                    continue
            return items, ""
    except Exception as exc:
        return [], str(exc)[:200]


def match_by_name(controls, name):
    """按名称精确匹配（去首尾空白、忽略大小写）可见且有矩形区域的控件。纯函数。"""
    wanted = str(name or "").strip().casefold()
    if not wanted:
        return []
    out = []
    for item in controls or []:
        if not isinstance(item, dict):
            continue
        if not item.get("visible") or not item.get("enabled"):
            continue
        rect = item.get("rect")
        if not isinstance(rect, dict):
            continue
        try:
            if int(rect["right"]) <= int(rect["left"]) or int(rect["bottom"]) <= int(rect["top"]):
                continue
        except Exception:
            continue
        if str(item.get("name") or "").strip().casefold() == wanted:
            out.append(item)
    return out


def rect_center(item):
    """控件摘要 → 屏幕物理像素 (x, y, w, h)；无有效矩形返回 None。纯函数。"""
    if not isinstance(item, dict):
        return None
    rect = item.get("rect")
    if not isinstance(rect, dict):
        return None
    try:
        left, top = int(rect["left"]), int(rect["top"])
        right, bottom = int(rect["right"]), int(rect["bottom"])
    except Exception:
        return None
    if right <= left or bottom <= top:
        return None
    return (left + right) // 2, (top + bottom) // 2, right - left, bottom - top
