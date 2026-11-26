# -*- coding: utf-8 -*-
"""v0.50 真微信只读实测：把最小化的微信主窗口恢复出来，截图 + 带坐标识别。

只读：不点击、不输入、不发送。只打印会话列表一列（窗口左侧）的文字和坐标，
聊天内容不打印。跑完把窗口恢复成最小化。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import win32con
import win32gui

from app import ocr, screen_text, ui_actions

MAIN_CLASS = "Qt51514QWindowIcon"


def find_main():
    found = []

    def cb(hwnd, _):
        if win32gui.GetClassName(hwnd) == MAIN_CLASS and win32gui.GetWindowText(hwnd) == "微信":
            found.append(hwnd)

    win32gui.EnumWindows(cb, None)
    return found[0] if found else None


def main():
    hwnd = find_main()
    if not hwnd:
        print("RESULT 没找到微信主窗口（微信可能没登录或没在运行）")
        return 2
    was_min = bool(win32gui.IsIconic(hwnd))
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(2.0)
        rect = win32gui.GetWindowRect(hwnd)
        print("WINDOW hwnd=%d rect=%s foreground=%s" % (hwnd, rect, win32gui.GetForegroundWindow() == hwnd))
        scan = ui_actions._scan_window(hwnd)
        bx, by, bw, bh = scan["bounds"]
        print("BOUNDS", scan["bounds"])
        print("LINES_PER_SCALE", {k: len(v) for k, v in scan["by_scale"].items()})
        merged = []
        for lines in scan["by_scale"].values():
            merged.extend(lines)
        # 只看会话列表一列：窗口左侧 38% 宽、搜索框以下
        left_w = int(bw * 0.38)
        col = [l for l in screen_text.cluster_lines(merged)]
        rows = []
        for group in col:
            best = max(group, key=lambda l: l["w"])
            rows.append(best)
        rows.sort(key=lambda l: (l["y"], l["x"]))
        print("--- 左侧一列（窗口内相对坐标 x,y,w,h / 读数） ---")
        for l in rows:
            if l["x"] - bx > left_w:
                continue
            if l["y"] - by > bh * 0.95:
                continue
            rel = (l["x"] - bx, l["y"] - by, l["w"], l["h"])
            print("  rel=%s  len=%d  %s" % (rel, len(l["text"]), l["text"]))
        print("--- 三个倍数各自的原文（前 40 行，只左侧列） ---")
        for scale, lines in scan["by_scale"].items():
            picked = [l for l in lines if l["x"] - bx <= left_w][:40]
            print(" scale=%d n=%d" % (scale, len(picked)))
            for l in picked:
                print("    (%d,%d,%d,%d) %s" % (l["x"] - bx, l["y"] - by, l["w"], l["h"], l["text"]))
        for target in ("搜索", "文件传输助手", "聊天"):
            loc = screen_text.locate(scan, target)
            print("LOCATE %s -> found=%s ambiguous=%s score=%s votes=%s best=%s" % (
                target, loc["found"], loc["ambiguous"], loc["score"], loc["votes"],
                (loc["best"] or {}).get("text")))
        return 0
    finally:
        if was_min:
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)


if __name__ == "__main__":
    sys.exit(main())
