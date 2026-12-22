# -*- coding: utf-8 -*-
"""控件编号（v1.0.43 P1，Opensky show numbers / click N 借鉴）：纯函数部分。

- 口令：显示编号 / 隐藏编号 / 点击编号 N
- number_controls：把 read_ui_tree 的 controls 摘要筛成编号项（可见/可用/有矩形/有名字，最多 48 个）
- locator_for：编号项 → ui_click 的 locator（auto_id 优先，其次唯一名称，重名退回 index）
- table_valid / resolve_number：编号表有效期（20 秒 + 同一窗口）与按编号取项
"""
from __future__ import annotations

import re

MAX_NUMBERS = 48
TTL_MS = 20000

_SHOW_WORDS = frozenset({"显示编号", "显示控件编号", "显示控件号"})
_HIDE_WORDS = frozenset({"隐藏编号", "隐藏控件编号", "隐藏控件号"})
_CLICK_RE = re.compile(r"^(?:点击|点选|点)\s*编号\s*(\d{1,2})$")
_PREFIX = re.compile(r"^(?:(?:帮我|帮忙|请|麻烦|给我|替我)\s*)+")
_REJECT = re.compile(r"[?？]|吗|怎么|为什么|别|不要|不用|然后|接着|顺便|并且|[、和跟]")


def parse_numbers_command(text):
    """整句口令 → ``("show", None)`` / ``("hide", None)`` / ``("click", N)`` / None。"""
    raw = str(text or "").strip().strip("。.!！~～ ")
    value = _PREFIX.sub("", raw).strip().strip("。.!！~～ ")
    if not value or len(value) > 40:
        return None
    if _REJECT.search(value):
        return None
    if value in _SHOW_WORDS:
        return ("show", None)
    if value in _HIDE_WORDS:
        return ("hide", None)
    match = _CLICK_RE.match(value)
    if match is not None:
        number = int(match.group(1))
        if 1 <= number <= MAX_NUMBERS:
            return ("click", number)
    return None


def number_controls(controls, max_items=MAX_NUMBERS):
    """从控件摘要列表挑出可编号的项（纯函数）。"""
    try:
        limit = max(1, min(int(max_items or MAX_NUMBERS), MAX_NUMBERS))
    except Exception:
        limit = MAX_NUMBERS
    items = []
    for control in controls or []:
        if not isinstance(control, dict):
            continue
        if not control.get("visible") or not control.get("enabled"):
            continue
        rect = control.get("rect")
        if not isinstance(rect, dict):
            continue
        try:
            left, top = int(rect["left"]), int(rect["top"])
            right, bottom = int(rect["right"]), int(rect["bottom"])
        except Exception:
            continue
        if right <= left or bottom <= top:
            continue
        name = str(control.get("name") or "").strip()
        if not name:
            continue
        items.append({
            "n": len(items) + 1,
            "index": control.get("index"),
            "name": name[:120],
            "control_type": str(control.get("type") or ""),
            "auto_id": str(control.get("auto_id") or ""),
            "rect": [left, top, right, bottom],
        })
        if len(items) >= limit:
            break
    return items


def locator_for(item, items):
    """编号项 → ui_click 的 locator（auto_id 优先，其次唯一名称，重名退回 index）。"""
    item = item if isinstance(item, dict) else {}
    ctype = str(item.get("control_type") or "").strip()
    auto_id = str(item.get("auto_id") or "").strip()
    name = str(item.get("name") or "").strip()
    if auto_id:
        locator = {"auto_id": auto_id}
        if ctype:
            locator["control_type"] = ctype
        return locator
    same = 0
    for other in items or []:
        if isinstance(other, dict) and str(other.get("name") or "").strip() == name:
            same += 1
    if name and same == 1:
        locator = {"name": name}
        if ctype:
            locator["control_type"] = ctype
        return locator
    index = item.get("index")
    locator = {"index": int(index) if isinstance(index, int) else 0}
    if ctype:
        locator["control_type"] = ctype
    return locator


def table_valid(table, hwnd, now, ttl_ms=TTL_MS):
    """编号表是否仍有效：同一窗口句柄且未超过 ttl_ms（now 为单调秒）。"""
    if not isinstance(table, dict):
        return False
    try:
        if int(table.get("hwnd") or 0) != int(hwnd or 0):
            return False
        created = float(table.get("created", 0) or 0)
        return (float(now) - created) * 1000.0 <= float(ttl_ms)
    except Exception:
        return False


def resolve_number(table, number):
    if not isinstance(table, dict):
        return None
    for item in table.get("items") or []:
        if isinstance(item, dict) and item.get("n") == number:
            return item
    return None
