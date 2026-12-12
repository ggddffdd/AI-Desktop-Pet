# -*- coding: utf-8 -*-
"""活动时间线的纯展示逻辑（v1.0.30）：合并、按应用汇总、给环境快照一行摘要。

数据库里存的是「窗口片段」（进程名 + 标题 + 起止时间）。这里不碰 SQLite：
- ``summarize_apps``：按进程合并时长，给「最近 30 分钟主要在用：…」；
- ``format_timeline``：给记忆面板看的「09:12–09:40 VS Code」文本行；
- ``group_fragments``：同一应用相邻片段合并，避免一分钟一行。

隐私边界：环境快照只用进程名，不把窗口标题发给模型；标题只在用户主动问
「我今天都在干什么」时（只读工具）返回。
"""
from datetime import datetime

MAX_APPS = 3


def _duration(row):
    try:
        return max(0.0, float(row.get("ended_at", 0)) - float(row.get("started_at", 0)))
    except (TypeError, ValueError):
        return 0.0


def _app_name(row):
    return str(row.get("process") or row.get("title") or "").strip()


def summarize_apps(rows, limit=MAX_APPS, min_seconds=30.0):
    """按应用合并时长，返回「微信（12 分钟）、Chrome（8 分钟）」这样的短句。

    只列前 ``limit`` 个应用；不足 ``min_seconds`` 的片段不算（切窗口的噪声）。
    没有任何有效片段时返回空串。
    """
    totals = {}
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if not isinstance(row, dict):
            continue
        app = _app_name(row)
        seconds = _duration(row)
        if not app or seconds < float(min_seconds):
            continue
        totals[app] = totals.get(app, 0.0) + seconds
    if not totals:
        return ""
    ordered = sorted(totals.items(), key=lambda item: (-item[1], item[0]))[:max(1, int(limit))]
    parts = []
    for app, seconds in ordered:
        minutes = max(1, int(round(seconds / 60.0)))
        parts.append(f"{app}（{minutes} 分钟）")
    return "、".join(parts)


def group_fragments(rows):
    """把同一应用相邻的片段合并成一条（标题不同也合并，标题取最近一个）。"""
    grouped = []
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if not isinstance(row, dict):
            continue
        app = _app_name(row)
        if not app:
            continue
        if grouped and grouped[-1]["process"] == app:
            grouped[-1]["ended_at"] = max(grouped[-1]["ended_at"], row.get("ended_at", 0))
            if str(row.get("title") or "").strip():
                grouped[-1]["title"] = str(row.get("title")).strip()
            continue
        grouped.append({
            "process": app,
            "title": str(row.get("title") or "").strip(),
            "started_at": float(row.get("started_at", 0) or 0),
            "ended_at": float(row.get("ended_at", 0) or 0),
        })
    return grouped


def format_timeline(rows, limit=40):
    """记忆面板用的文本行：``09:12–09:40  VS Code — 文件名``（新在前）。"""
    lines = []
    for item in group_fragments(rows)[:max(1, int(limit))]:
        try:
            start = datetime.fromtimestamp(item["started_at"]).strftime("%H:%M")
            end = datetime.fromtimestamp(item["ended_at"]).strftime("%H:%M")
        except (OverflowError, OSError, ValueError):
            start, end = "--:--", "--:--"
        title = item["title"][:80] if item["title"] else ""
        suffix = f" — {title}" if title and title != item["process"] else ""
        lines.append(f"{start}–{end}  {item['process']}{suffix}")
    return lines
