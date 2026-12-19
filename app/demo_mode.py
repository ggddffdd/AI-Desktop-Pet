# -*- coding: utf-8 -*-
"""离线演示模式（v1.0.37，S6-a）。

目的：不配 API Key、不联网，也能用「本地假模型 + 本地只读观察」跑一轮对话，
方便新机演示与自检。只替换模型回复本身——任何动作仍走现有确认闸门，这里
不产生工具调用（tool_calls 恒为空），所以不会越过确认弹窗。
"""
from __future__ import annotations

import os
import platform
import time

DEMO_TAG = "【离线演示模式】"


def is_enabled(config) -> bool:
    try:
        ai = (config or {}).get("ai", {}) if isinstance(config, dict) else {}
        return bool(ai.get("demo_mode"))
    except Exception:
        return False


def local_snapshot() -> dict:
    """只读本机观察（时间 / 系统 / 内存 / 前台窗口）；失败项省略，绝不抛。"""
    snap = {}
    try:
        snap["time"] = time.strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    try:
        snap["os"] = platform.platform()
    except Exception:
        pass
    try:
        import psutil

        snap["mem"] = "内存占用 %d%%" % int(psutil.virtual_memory().percent)
        snap["cpu"] = "%d 核" % (os.cpu_count() or 0)
    except Exception:
        pass
    try:
        from . import environment

        title, proc, _pid = environment.foreground_app()
        if title:
            snap["foreground"] = "%s（%s）" % (title, proc or "?")
    except Exception:
        pass
    return snap


def demo_reply(messages=None, config=None) -> str:
    """生成假模型回复文本（纯本地，不进网络、不调用工具）。"""
    snap = local_snapshot()
    lines = [
        DEMO_TAG + "这条回复由本地假模型生成：没有连接任何云端模型，"
        "也没有发起任何电脑操作或工具调用。",
    ]
    details = []
    if snap.get("time"):
        details.append("时间 " + snap["time"])
    if snap.get("os"):
        details.append("系统 " + snap["os"])
    if snap.get("mem"):
        details.append(snap["mem"])
    if snap.get("foreground"):
        details.append("前台窗口 " + snap["foreground"])
    if details:
        lines.append("本地只读观察：" + "；".join(details) + "。")
    lines.append(
        "演示模式只展示本地只读信息；要让我真正回答或操作，请配置 API Key，"
        "并在设置里关闭「离线演示模式」。"
    )
    return "\n".join(lines)


def demo_message(messages=None, config=None):
    """ChatWorker._call_model 用：演示模式开启时返回假 assistant 消息，否则 None。"""
    if not is_enabled(config):
        return None
    return {"role": "assistant", "content": demo_reply(messages, config)}
