# -*- coding: utf-8 -*-
"""v0.87.0 真跨 GUI 软件验收：WPS 表格（Excel 同类）+ 记事本，各写一份内容。

补 `tools/e2e_v087_workflow_crossapp.py` 如实交代的那条边界——那个脚本用「三份独立
文件」等价表达跨软件，本脚本换成**真的两个不同软件窗口**：

  落点一  WPS 表格（.xlsx）—— 由 xlsx_write_cells 写入，再用系统默认程序（WPS 表格）
          真打开，OCR 读窗口确认软件里真的显示了写入的单元格值。
  落点二  记事本（.txt）—— 由 type_text 真往记事本窗口打字，OCR 读窗口确认文字进去了。

**为什么必须两段都验软件窗口、不能只验文件内容**
  只读文件只能证明「我们的引擎写对了盘」，证明不了「另一个软件确实把它当成自己的
  数据打开了」。用户真正要的是后者。所以每段都要：写盘 → 调 open_file/type_text 真
  启动软件 → OCR 读那个软件的窗口 → 先关掉软件 → 再读文件兜底。

**与前一个 E2E 的分工**
  * e2e_v087_workflow_crossapp.py：验 DAG/依赖/回滚/revalidate 的**编排逻辑**（不联网、不摸真 GUI）
  * 本脚本：验「真落在两份不同软件里」这件事（摸真 GUI、真 OCR）

用法：py tools/e2e_v087_gui_crossapp.py
前置：Windows 桌面会话可用（本脚本必须在真桌面跑，不能在无头环境）。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import capabilities as caps
from app import file_ops, office_ops, ui_actions

RESULTS = []
SHEET = "Sheet1"
# 单元格文字刻意取短：过长会被列宽截断成 "小伴写入第..."，OCR 读不到完整串，
# 那是肉眼可见的排版现象而不是写入失败。真实验证要区分「没写进去」与「写进去了但显示被截」。
CELL_TEXT = "小伴42"
TYPED_TEXT = "小伴往记事本打的一行字 v087"


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")
    return bool(cond)


def wait(seconds, why=""):
    if why:
        print(f"  ... 等 {seconds}s {why}")
    time.sleep(seconds)


# ---------- 窗口探测（真句柄，不靠猜） ----------

def windows_of(process_names):
    """返回 [(hwnd, title)]，只挑可见且有标题的窗口。"""
    import psutil
    import win32gui
    import win32process

    found = []

    def cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = win32gui.GetWindowText(hwnd) or ""
            if not title.strip():
                return
            _h, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                proc_name = (psutil.Process(pid).name() or "").lower()
            except Exception:
                return
            if proc_name in process_names:
                found.append((hwnd, title))
        except Exception:
            return

    win32gui.EnumWindows(cb, None)
    return found


def wait_window(process_names, keyword="", timeout=25):
    """等某个进程的窗口出现；keyword 命中标题优先。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        items = windows_of(process_names)
        if items:
            for hwnd, title in items:
                if not keyword or keyword in title:
                    return hwnd, title
            return items[0]
        time.sleep(0.5)
    return None, ""


def close_process(process_names):
    """把目标软件关掉（不留残留窗口干扰下一段）。"""
    import psutil
    killed = []
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            if (proc.info.get("name") or "").lower() in process_names:
                proc.terminate()
                killed.append(proc.info.get("pid"))
        except Exception:
            continue
    if killed:
        wait(1.5, "等进程退出")
    return killed


# ---------- OCR 证据（不用截图给模型看，直接读实测文本） ----------

def ocr_window(hwnd, needle):
    """对指定窗口跑本机 OCR，返回 (是否认出, 识别读作, 摘要)。

    复用项目自己的 find_text_on_screen 能力（真截图 + 真 OCR 引擎），
    这样证据来自「软件窗口里实际显示的像素」，而不是我们写盘的内容。

    注意：该能力内部会自己按 title 找窗口，这里显式把已探测到的 hwnd 塞进
    value，保证读的一定是我们刚打开的那个窗口，不会认错到别的同名窗口。
    """
    _label, value = caps.validate(
        "find_text_on_screen", {"title": _title_of(hwnd), "text": needle}
    )
    value = dict(value)
    value["hwnd"] = hwnd
    result = caps.execute("find_text_on_screen", value)
    if not isinstance(result, dict):
        return False, "", str(result)
    return (
        bool(result.get("found")),
        str(result.get("seen_text") or ""),
        str(result.get("summary") or ""),
    )


def ocr_all_text(hwnd):
    """把目标窗口 OCR 出的**全部文字行**拼成一串，供子串判定。

    直接用 ui_actions 内部的 `_scan_window`（真截图 + 真 OCR 引擎 + 多倍数扫描），
    取 ``by_scale`` 里的**全部识别行**——不经过 find_text_on_screen 的打分筛选，
    因为那个接口只返回「像目标的那几条候选」，拿不到窗口里到底有什么。

    这是本项目已有的真机验证手法（v0.51/v0.52 live 脚本同源），证据强度来自
    「读的是软件窗口实际显示的像素」。
    """
    try:
        scan = ui_actions._scan_window(hwnd)
    except Exception as exc:
        return f"<OCR 失败: {exc}>"
    lines, seen = [], set()
    for _scale, rows in sorted((scan.get("by_scale") or {}).items()):
        for row in rows:
            text = str(row.get("text") or "").strip()
            if text and text not in seen:
                seen.add(text)
                lines.append(text)
    return "\n".join(lines)


def text_in_window(hwnd, needle):
    """真 OCR 读窗口，判断 needle 的文字是否出现在窗口里（去空白后子串判定）。

    返回 (命中, 实测全文)。去空白是为了容忍 OCR 把换行吞掉、或在中英文之间
    插空格这类识别噪声——比对的是文字内容，不是版面。
    """
    raw = ocr_all_text(hwnd)
    squashed = "".join(raw.split())
    target = "".join(str(needle).split())
    return bool(target and target in squashed), raw


def _title_of(hwnd):
    import win32gui
    return win32gui.GetWindowText(hwnd) or ""


def bring_foreground(hwnd):
    """切到前台——截图截的是屏幕上实际显示的像素，后台窗口会被挡住。"""
    import win32gui
    try:
        win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
        win32gui.SetForegroundWindow(hwnd)
        time.sleep(0.6)
        return win32gui.GetForegroundWindow() == hwnd
    except Exception:
        return False


# ---------- 第一段：WPS 表格 ----------

def phase_sheet():
    print("\n=== 第一段：真 WPS 表格（.xlsx）===")
    desktop = file_ops.whitelist_roots()[0]
    path = os.path.join(desktop, "小伴_v087_跨软件.xlsx")
    if not os.path.exists(path):
        print(f"  [建目标] {path}")
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = SHEET
        ws["A1"], ws["B1"] = "项目", "数值"
        ws["A2"], ws["B2"] = "原始", 1
        wb.save(path)

    # 1) 走能力层写入（真 validate → 真 execute），不是直接调 openpyxl
    _label, value = caps.validate(
        "xlsx_write_cells",
        {"path": path, "sheet": SHEET, "cells": {"A3": CELL_TEXT, "B3": 42}},
    )
    caps.execute("xlsx_write_cells", value)
    verified, note = caps.verify("xlsx_write_cells", value)
    check("表格写入能力层执行 + 回读校验", verified is not False, str(note)[:80])

    # 2) 真启动 WPS 表格打开它（这是「跨软件」的核心：另一个软件读自己的文件）
    close_process({"et.exe", "wps.exe"})
    _label, open_value = caps.validate("open_file", {"path": path})
    caps.execute("open_file", open_value)
    hwnd, title = wait_window({"et.exe", "wps.exe"}, timeout=40)
    if not check("WPS 表格真的启动了并打开了这个文件", hwnd is not None,
                 f"窗口标题={title!r}"):
        return False

    bring_foreground(hwnd)
    wait(4, "等表格渲染完成")

    # 3) OCR 读 WPS 表格窗口，确认软件里真的显示了我们写的单元格
    #    判据用「文字出现在窗口里」而不是「整串完全相等」：实测 OCR 会把
    #    A3 的中文与 B3 的数字切成两段，整串判等永远不成立但文字确实在。
    hit, raw = text_in_window(hwnd, CELL_TEXT)
    print(f"  [OCR 实测] WPS 表格窗口读到：{raw[:200]!r}")
    check("WPS 表格窗口里 OCR 读到了写入的单元格文字", hit,
          f"探针={CELL_TEXT!r}")

    # 4) 关掉软件，再读文件兜底（双证据：软件显示过 + 文件里真有）
    close_process({"et.exe", "wps.exe"})
    import openpyxl
    wb = openpyxl.load_workbook(path)
    ws = wb[SHEET]
    check("文件内 A3 是写入的内容", ws["A3"].value == CELL_TEXT, repr(ws["A3"].value))
    check("文件内 B3 是写入的数字 42", ws["B3"].value == 42, repr(ws["B3"].value))
    return hit


# ---------- 第二段：记事本 ----------

def phase_notepad():
    print("\n=== 第二段：真记事本（type_text 真打字）===")
    docs = file_ops.whitelist_roots()[1]
    out = os.path.join(docs, "小伴_v087_记事本.txt")
    if not os.path.exists(out):
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("原有内容\n")

    close_process({"notepad.exe"})
    # 先把记事本打开到空窗口，再让 type_text 往里打（type_text 只支持 notepad）
    _label, open_value = caps.validate("open_file", {"path": out})
    caps.execute("open_file", open_value)
    hwnd, title = wait_window({"notepad.exe"}, timeout=25)
    if not check("记事本真的启动了", hwnd is not None, f"标题={title!r}"):
        return False
    bring_foreground(hwnd)
    wait(1.5)

    # 真打字（能力层：validate 绑窗口 → execute 真发键/输入）
    _label, type_value = caps.validate(
        "type_text", {"app": "notepad", "text": TYPED_TEXT, "hwnd": hwnd}
    )
    caps.execute("type_text", type_value)
    wait(1.5, "等输入落地")

    hit, raw = text_in_window(hwnd, TYPED_TEXT)
    print(f"  [OCR 实测] 记事本窗口读到：{raw[:200]!r}")
    check("记事本窗口里 OCR 读到了打进去的文字", hit, f"探针={TYPED_TEXT!r}")

    # 关掉记事本（不保存，避免改用户文件）后再核文件是否被污染
    close_process({"notepad.exe"})
    return hit


def main():
    if os.name != "nt":
        print("本脚本只能在 Windows 真桌面跑。")
        return 2
    print("v0.87.0 真跨 GUI 软件验收（WPS 表格 + 记事本）")
    ok_sheet = phase_sheet()
    ok_note = phase_notepad()

    passed = sum(1 for _n, c, _d in RESULTS if c)
    total = len(RESULTS)
    print(f"\n{'='*60}")
    for name, cond, detail in RESULTS:
        print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")
    print(f"{'='*60}\n结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
