# -*- coding: utf-8 -*-
"""v0.52.0 真机实测：open_chat_conversation 自己滚动列表找会话。

和 v0.51 的关键区别：**E2E 不做前置滚动找目标**，而是故意把目标滚到列表深处，
验证动作自己「回顶 → 逐格滚 → 唯一命中 → 点开 → 标题栏验收」全链。

真机前置：微信已登录；会话「文件传输助手」在会话列表里（当前实测存在）。
用法：/c/Users/xyb/AppData/Local/Programs/Python/Python312/python.exe tools/e2e_v052_live.py
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import win32con
import win32gui
from pywinauto.mouse import scroll

from app import capabilities, screen_text, ui_actions

NAME = "文件传输助手"
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def find_wechat():
    found = []

    def cb(hwnd, _):
        txt = win32gui.GetWindowText(hwnd)
        if txt == "微信" and win32gui.IsWindowVisible(hwnd):
            found.append(hwnd)

    win32gui.EnumWindows(cb, None)
    if not found:
        return None
    return max(found, key=lambda h: (
        (win32gui.GetWindowRect(h)[2] - win32gui.GetWindowRect(h)[0])
        * (win32gui.GetWindowRect(h)[3] - win32gui.GetWindowRect(h)[1])
    ))


def scan_center(hwnd):
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    return left + int((right - left) * 0.19), top + int((bottom - top) * 0.55)


def main():
    hwnd = find_wechat()
    if not hwnd:
        print("RESULT 没找到微信主窗口（微信未登录或未运行）")
        return 2
    was_min = bool(win32gui.IsIconic(hwnd))
    print(f"WINDOW hwnd={hwnd} minimized_before={was_min}")
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(1.2)
        win32gui.SetForegroundWindow(hwnd)
        time.sleep(0.6)

        cx, cy = scan_center(hwnd)

        # 造现场：先把目标滚出可见区（往下滚多格）。动作必须自己回顶再逐格找回来。
        for _ in range(8):
            scroll(coords=(cx, cy), wheel_dist=-3)
            time.sleep(0.15)
        time.sleep(0.6)
        hidden = ui_actions._scan_window(hwnd)
        hidden_region = screen_text.relative_region(hidden["bounds"], "chat-list")
        before_found = screen_text.locate(hidden, NAME, region=hidden_region)["found"]
        check("前置：目标已滚出会话列可见区", not before_found,
              f"before_found={before_found}")

        # 权限闸 + validate（真配置）
        from app import config
        cfg = config.load() or {}
        policy = capabilities.policy_from_config(cfg)
        check("权限闸：allow_mouse_click 放行",
              bool((cfg.get("permissions") or {}).get("allow_mouse_click")))
        try:
            policy.check_toggle("open_chat_conversation")
            check("权限闸：动作放行", True)
        except capabilities.PermissionDenied as exc:
            check("权限闸：动作放行", False, str(exc))
        label, value = ui_actions.validate(
            "open_chat_conversation", {"title": "微信", "name": NAME}
        )
        check("validate 绑定真实窗口", value.get("hwnd") == hwnd, f"hwnd={value.get('hwnd')}")
        check("确认框写明只打开不发送", "不输入、不发送" in label)

        # 核心验证：动作自己滚列表找会话（E2E 不帮它找）
        result = ui_actions.execute("open_chat_conversation", dict(value))
        scrolled = result.get("scrolled", -1)
        check("动作自己滚动列表找回会话", scrolled > 0, f"scrolled={scrolled}")
        check("滚动后点开且标题栏验收通过", result.get("opened") is True,
              f"seen={result.get('seen_text')} center={result.get('center')} "
              f"note={result.get('title_note')}")
        check("截图留证", bool(result.get("evidence")))

        ok = all(v for _, v, _ in RESULTS)
        print(f"\nRESULT {'ALL_PASS' if ok else 'HAS_FAIL'}  ({sum(1 for _,v,_ in RESULTS if v)}/{len(RESULTS)})")
        return 0 if ok else 1
    finally:
        if was_min:
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)


if __name__ == "__main__":
    sys.exit(main())
