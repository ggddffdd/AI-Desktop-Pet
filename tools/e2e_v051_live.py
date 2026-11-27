# -*- coding: utf-8 -*-
"""v0.51.0 真机实测：open_chat_conversation 打开微信「文件传输助手」。

用真实微信窗口 + 真实截图 + 真实 OCR + 真实点击，验证全链：
 1. 找到微信主窗口（标题「微信」）
 2. validate 绑定窗口 + 确认框文案（只打开、不发送）
 3. 权限闸：allow_mouse_click 开 → 放行
 4. execute：只在左侧会话列找「文件传输助手」→ 唯一命中 → 几何护栏 → 点开
 5. 点完标题栏验收：认出「文件传输助手」→ opened=True
 6. 全程不输入、不发送任何消息；跑完把窗口恢复原状（原本最小化则再最小化）

前置：微信已登录、主窗口在（最小化也行，脚本会临时恢复）。
用法：/c/Users/xyb/AppData/Local/Programs/Python/Python312/python.exe tools/e2e_v051_live.py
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
        cls = win32gui.GetClassName(hwnd)
        txt = win32gui.GetWindowText(hwnd)
        if txt == "微信" and win32gui.IsWindowVisible(hwnd):
            found.append((hwnd, cls))

    win32gui.EnumWindows(cb, None)
    if not found:
        return None, None
    # 主窗口通常是可见且有会话列表的那个；取矩形最大的。
    def area(item):
        try:
            l, t, r, b = win32gui.GetWindowRect(item[0])
            return (r - l) * (b - t)
        except Exception:
            return 0
    hwnd, cls = max(found, key=area)
    return hwnd, cls


def main():
    hwnd, cls = find_wechat()
    if not hwnd:
        print("RESULT 没找到微信主窗口（微信未登录或未运行）")
        return 2
    was_min = bool(win32gui.IsIconic(hwnd))
    print(f"WINDOW hwnd={hwnd} class={cls} minimized_before={was_min}")
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(1.5)
        win32gui.SetForegroundWindow(hwnd)
        time.sleep(0.5)

        # 前置：实测时文件传输助手可能被滚到列表下方。先滚到顶部固定起点，再逐格
        # 往下滚到它可见（滚动不是本动作的职责，只为此条实测准备画面）。
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        sx, sy = left + int((right - left) * 0.35), top + int((bottom - top) * 0.55)
        scroll(coords=(sx, sy), wheel_dist=60)  # 回顶部，保证每次起点一致
        time.sleep(0.8)
        scrolled = False
        for _ in range(25):
            pre = ui_actions._scan_window(hwnd)
            region = screen_text.relative_region(pre["bounds"], "chat-list")
            hit = screen_text.locate(pre, NAME, region=region)
            if hit["found"]:
                break
            scroll(coords=(sx, sy), wheel_dist=-2)
            scrolled = True
            time.sleep(0.5)
        # 停稳后再确认一次（惯性滚动落地需要时间）
        time.sleep(0.6)
        probe = ui_actions._scan_window(hwnd)
        probe_region = screen_text.relative_region(probe["bounds"], "chat-list")
        visible = screen_text.locate(probe, NAME, region=probe_region)["found"]
        check("前置：文件传输助手已滚进会话列可见区", visible, f"滚动过={scrolled}")

        # 权限闸：真读配置，确认 allow_mouse_click 开着（默认源码配置是开的）。
        from app import config
        cfg = config.load() or {}
        perms = cfg.get("permissions", {})
        policy = capabilities.policy_from_config(cfg)
        check("权限闸：坐标点击开关已开", bool(perms.get("allow_mouse_click")),
              f"allow_mouse_click={perms.get('allow_mouse_click')}")
        try:
            policy.check_toggle("open_chat_conversation")
            check("权限闸：open_chat_conversation 放行", True)
        except capabilities.PermissionDenied as exc:
            check("权限闸：open_chat_conversation 放行", False, str(exc))

        # validate：绑定真实窗口 + 确认框文案
        label, value = ui_actions.validate(
            "open_chat_conversation", {"title": "微信", "name": NAME}
        )
        check("validate 绑定窗口与会话名", value.get("name") == NAME and value.get("hwnd") == hwnd,
              f"hwnd={value.get('hwnd')} name={value.get('name')}")
        check("确认框写明只打开不发送", "不输入、不发送" in label, label)

        # execute：真扫描 + 真 OCR + 真点击 + 标题栏验收
        result = ui_actions.execute("open_chat_conversation", dict(value))
        check("执行：会话列唯一命中并点开", result.get("opened") is True,
              f"opened={result.get('opened')} seen={result.get('seen_text')} "
              f"center={result.get('center')} note={result.get('title_note')}")
        check("执行：确认框文案附截图留证", bool(result.get("evidence")),
              f"evidence={type(result.get('evidence')).__name__}")

        ok = all(v for _, v, _ in RESULTS)
        print(f"\nRESULT {'ALL_PASS' if ok else 'HAS_FAIL'}  ({sum(1 for _,v,_ in RESULTS if v)}/{len(RESULTS)})")
        return 0 if ok else 1
    finally:
        if was_min:
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)


if __name__ == "__main__":
    sys.exit(main())
