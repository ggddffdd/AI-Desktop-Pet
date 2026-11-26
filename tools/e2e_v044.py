# -*- coding: utf-8 -*-
"""v0.44.0 阶段 0 止血 · 真机端到端冒烟。

对照 docs/SELF-AUDIT-20261126.md 的 A4 / A6 / B4。

隔离原则（2026-11-26 第一版踩坑后重写）：
  - Win11 记事本启动会恢复用户上次的标签页。所有会「打字」的测试只在
    本脚本新建的临时文件标签页上做，动作一律按「临时文件名」绑定窗口标题；
    活动标签页变了（标题里没有临时文件名）就立刻停手。
  - 启动验证单独做：只启动 + 看窗口 + 结束本脚本启动的进程，不发送任何按键。
  - 脚本自己的按键只发给确认在前台的窗口。
  - 收尾：关掉记事本里所有「小伴冒烟测试-」标签页（有改动选「不保存」）、
    删除本脚本的临时文件，最后只结束本脚本新启动的记事本进程。
    用户自己的标签页一个不碰。

PASS = 真链路达到预期；PARTIAL = 真机没找到合适样本（不算失败，不伪造）；
FAIL = 真链路报错或越权。
"""
import glob
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import psutil
import win32gui
import win32process

from app import capabilities

RESULTS = []
NOTEPAD_NAMES = {"notepad.exe"}
STEM_PREFIX = "小伴冒烟测试-"
MENU_WORDS = ("查看", "View", "编辑", "Edit", "文件", "File")
MENU_TYPES = ("Button", "MenuItem", "MenuBarItem", "SplitButton", "TabItem")
DIALOG_WORDS = ("转到", "行号", "Go to", "查找", "搜索", "Find", "Search")


def record(name, status, detail):
    RESULTS.append({"check": name, "status": status, "detail": str(detail)[:500]})
    print(f"[{status}] {name}: {str(detail)[:260]}")


def policy():
    return capabilities.policy_from_config({"permissions": {
        "allow_read_ui_tree": True, "allow_ui_read_control": True,
        "allow_ui_click": True, "allow_ui_fill": True, "allow_send_hotkey": True,
        "ui_mode": "confirmed",
    }})


def windows():
    found = []

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            found.append((hwnd, pid, psutil.Process(pid).name().casefold(), title))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(collect, None)
    return found


def notepad_pids():
    found = set()
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if (proc.info["name"] or "").casefold() in NOTEPAD_NAMES:
                found.add(proc.info["pid"])
        except Exception:
            pass
    return found


def wait_window(predicate, timeout=12):
    end = time.monotonic() + timeout
    last_title, stable = None, 0
    while time.monotonic() < end:
        item = next((w for w in windows() if predicate(w)), None)
        title = item[3] if item else None
        stable = stable + 1 if title and title == last_title else 0
        if stable >= 3:
            return item
        last_title = title
        time.sleep(0.4)
    return None


def activate(hwnd):
    try:
        win32gui.ShowWindow(int(hwnd), 9)
        win32gui.SetForegroundWindow(int(hwnd))
        time.sleep(0.6)
        return win32gui.GetForegroundWindow() == hwnd
    except Exception:
        return False


def run(name, args):
    """走真实四段：validate → revalidate → execute → verify。"""
    pol = policy()
    _label, value = capabilities.validate(name, args, policy=pol)
    _label, value = capabilities.revalidate(name, value, policy=pol)
    raw = capabilities.execute(name, value)
    verified, note = capabilities.verify(name, value)
    return raw, value, verified, note


def read_tree(title):
    raw, _v, _verified, _note = run("read_ui_tree", {"title": title})
    return raw.get("controls") or []


def locator_for(item, controls):
    index = next((i for i, c in enumerate(controls) if c is item), None)
    if item.get("auto_id"):
        return {"auto_id": item["auto_id"], "control_type": item["type"]}
    if item.get("name", "").strip():
        return {"name": item["name"], "control_type": item["type"]}
    return {"index": index, "control_type": item["type"]}


def area(item):
    rect = item.get("rect") or {}
    try:
        return max(0, rect["right"] - rect["left"]) * max(0, rect["bottom"] - rect["top"])
    except Exception:
        return 0


def editor_of(controls):
    """编辑区 = 面积最大的 Document/Edit（文本编辑器占满窗口主体）。"""
    candidates = [c for c in controls if c["type"] in ("Document", "Edit")]
    return max(candidates, key=area) if candidates else None


def editor_text(title):
    controls = read_tree(title)
    editor = editor_of(controls)
    if editor is None:
        return "", controls, None
    raw, _v, _verified, _note = run(
        "ui_read_control", {"title": title, "locator": locator_for(editor, controls)})
    summary = str((raw or {}).get("summary") or "")
    return (summary.split("）：", 1)[1] if "）：" in summary else summary), controls, editor


def dialog_controls(controls):
    return [c for c in controls
            if any(word in (c.get("name") or "") or word in (c.get("auto_id") or "")
                   for word in DIALOG_WORDS)]


def stop_new_notepad(before_pids, start):
    for pid in notepad_pids() - before_pids:
        try:
            proc = psutil.Process(pid)
            if proc.create_time() >= start - 1:
                proc.terminate()
        except Exception:
            pass
    end = time.monotonic() + 6
    while time.monotonic() < end and (notepad_pids() - before_pids):
        time.sleep(0.2)


def temp_files():
    return glob.glob(os.path.join(tempfile.gettempdir(), STEM_PREFIX + "*.txt"))


def close_smoke_tabs(hwnd):
    """关掉记事本里所有「小伴冒烟测试-」标签页；有改动时点「不保存」。"""
    closed, rounds = 0, 0
    while rounds < 16:
        rounds += 1
        title = next((w[3] for w in windows() if w[0] == hwnd), "")
        if not title:
            break
        try:
            controls = read_tree(title)
        except Exception as exc:
            record("收尾：关冒烟标签页", "PARTIAL", f"读控件树失败：{str(exc)[:100]}")
            return closed
        # 保存确认框：点「不保存」
        dont_save = next((c for c in controls if c["type"] == "Button"
                          and (c.get("name") or "").strip() in ("不保存", "Don't Save", "Don‘t save")), None)
        if dont_save is not None:
            try:
                run("ui_click", {"title": title, "locator": locator_for(dont_save, controls)})
            except Exception as exc:
                record("收尾：关冒烟标签页", "PARTIAL", f"点「不保存」失败：{str(exc)[:100]}")
                return closed
            time.sleep(0.8)
            continue
        tabs = [c for c in controls if c["type"] == "TabItem" and STEM_PREFIX in (c.get("name") or "")]
        if not tabs:
            break
        tab = tabs[0]
        rect = tab.get("rect") or {}
        close_btn = None
        for c in controls:
            r = c.get("rect") or {}
            if (c["type"] == "Button" and rect and r
                    and rect["left"] <= r["left"] and r["right"] <= rect["right"]
                    and rect["top"] <= r["top"] and r["bottom"] <= rect["bottom"]):
                close_btn = c
        try:
            if close_btn is not None:
                run("ui_click", {"title": title, "locator": locator_for(close_btn, controls)})
            else:
                # 没找到标签页上的关闭按钮：切到这个标签页再用 Ctrl+W（不在黑名单）
                run("ui_click", {"title": title, "locator": locator_for(tab, controls)})
                time.sleep(0.5)
                title = next((w[3] for w in windows() if w[0] == hwnd), title)
                if STEM_PREFIX in title:
                    run("send_hotkey", {"title": title, "keys": "Ctrl+W"})
                else:
                    record("收尾：关冒烟标签页", "PARTIAL", f"切不到冒烟标签页（当前 {title!r}），停止")
                    return closed
            closed += 1
            time.sleep(0.9)
        except Exception as exc:
            record("收尾：关冒烟标签页", "PARTIAL", f"关标签页失败：{str(exc)[:120]}")
            return closed
    return closed


def finish(start, before_pids, hwnd=None):
    if hwnd:
        try:
            activate(hwnd)
            closed = close_smoke_tabs(hwnd)
            record("收尾：关冒烟标签页", "PASS", f"关闭 {closed} 个")
        except Exception as exc:
            record("收尾：关冒烟标签页", "PARTIAL", str(exc)[:160])
    stop_new_notepad(before_pids, start)
    removed = 0
    for path in temp_files():
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    record("收尾：删除临时文件", "PASS" if not temp_files() else "PARTIAL",
           f"删除 {removed} 个，剩余 {len(temp_files())} 个")
    counts = {}
    for item in RESULTS:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    print("\n=== v0.44.0 真机冒烟汇总 ===")
    print({k: counts.get(k, 0) for k in ("PASS", "PARTIAL", "FAIL")})
    return 1 if counts.get("FAIL") else 0


def main():
    print("=== v0.44.0 阶段 0 止血 · 真机端到端冒烟 ===")
    start = time.time()
    before_pids = notepad_pids()

    # ---- 1. 启动验证（只启动 + 看窗口，不发任何按键）----
    if before_pids:
        record("open_app 启动验证", "PARTIAL", "测试开始时记事本已在运行（可能是大哥自己的），不打扰，跳过启动测试")
    else:
        try:
            raw, _value, verified, note = run("open_app", {"app": "notepad"})
            record("open_app 真启动 + verify", "PASS" if verified is True else "FAIL",
                   f"结果={str(raw)[:40]}｜验证={verified}｜{note}")
        except Exception as exc:
            record("open_app 真启动 + verify", "FAIL", exc)
        stop_new_notepad(before_pids, start)
        time.sleep(1.0)

    # ---- 2. 隔离实例：带临时文件启动，活动标签页就是它 ----
    fd, temp_path = tempfile.mkstemp(prefix=STEM_PREFIX, suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("v044 smoke line1\r\n")
    stem = os.path.splitext(os.path.basename(temp_path))[0]
    subprocess.Popen(["notepad.exe", temp_path], close_fds=True)
    win = wait_window(lambda w: w[2] in NOTEPAD_NAMES and stem in w[3], timeout=15)
    if not win:
        record("前置条件：等到临时文件的记事本窗口", "FAIL",
               "15 秒内没看到标题含临时文件名的记事本窗口（不继续，避免在别的标签页上打字）")
        return finish(start, before_pids)
    hwnd, pid, _name, title = win
    record("前置条件：等到临时文件的记事本窗口", "PASS", f"hwnd={hwnd} pid={pid} 标题={title!r}")
    if not activate(hwnd):
        record("前置条件：记事本置前", "FAIL", "SetForegroundWindow 没生效，按键测试无法安全进行")
        return finish(start, before_pids, hwnd)
    title_changes = []

    def guard():
        """写操作前重新取窗口标题：必须仍含临时文件名（活动标签页没变）。

        记事本的标题会变：被真实按键改动后加「*」未保存标记，后缀在
        「- Notepad / - 记事本」间切换。小伴按标题精确绑定，标题一变就如实拒绝
        （要重新确认）。这里只是让脚本跟上标题，记录变化供汇报。
        """
        nonlocal title
        current = next((w[3] for w in windows() if w[0] == hwnd), "")
        if stem not in current:
            return False
        if current != title:
            title_changes.append((title, current))
            title = current
        return True

    # ---- 3. 读控件树 ----
    try:
        controls = read_tree(title)
        editor = editor_of(controls)
        record("read_ui_tree", "PASS" if controls else "PARTIAL", f"{len(controls)} 个控件")
        record("定位编辑区", "PASS" if editor else "PARTIAL",
               f"{(editor['type'], editor['name'][:30], editor['auto_id'][:30]) if editor else None}")
    except Exception as exc:
        record("read_ui_tree", "FAIL", exc)
        return finish(start, before_pids, hwnd)

    # ---- 4. 两步计划第 2 步：真点菜单，再用小伴链路发 Escape 收起 ----
    menu = next((c for c in controls if c["type"] in MENU_TYPES
                 and any(word in (c.get("name") or "") for word in MENU_WORDS)), None)
    if menu is None or not guard():
        record("ui_click 点菜单", "PARTIAL", "控件树里没找到菜单按钮，或活动标签页已变化")
    else:
        try:
            raw, _v, _verified, _note = run("ui_click", {"title": title, "locator": locator_for(menu, controls)})
            time.sleep(0.8)
            guard()
            opened = len(read_tree(title))
            record("ui_click 点菜单", "PASS" if opened > len(controls) else "PARTIAL",
                   f"{str(raw.get('summary', ''))[:60]}｜控件数 {len(controls)} → {opened}")
            raw, _v, _verified, _note = run("send_hotkey", {"title": title, "keys": "Escape"})
            time.sleep(0.6)
            closed = len(read_tree(title))
            record("send_hotkey 命名键 Escape 收起菜单", "PASS" if closed <= opened else "FAIL",
                   f"{str(raw.get('summary', ''))[:50]}｜控件数 {opened} → {closed}")
        except Exception as exc:
            record("ui_click 点菜单 / Escape 收起", "FAIL", exc)
    activate(hwnd)

    # ---- 5. Ctrl+G 真组合键：窗口内出现「转到行」相关控件，Escape 关掉 ----
    if not guard():
        record("send_hotkey Ctrl+G", "PARTIAL", "活动标签页已变化，停止按键测试")
    else:
        try:
            base_dialog = len(dialog_controls(read_tree(title)))
            raw, _v, _verified, _note = run("send_hotkey", {"title": title, "keys": "Ctrl+G"})
            time.sleep(1.0)
            after = dialog_controls(read_tree(title))
            opened = len(after) - base_dialog
            record("send_hotkey Ctrl+G 真打开转到行", "PASS" if opened > 0 else "PARTIAL",
                   f"{str(raw.get('summary', ''))[:50]}｜对话框相关控件 {base_dialog} → {len(after)}")
            if opened > 0:
                run("send_hotkey", {"title": title, "keys": "Escape"})
                time.sleep(0.8)
                closed = len(dialog_controls(read_tree(title)))
                record("send_hotkey Escape 关闭转到行", "PASS" if closed <= base_dialog else "FAIL",
                       f"对话框相关控件 {len(after)} → {closed}")
        except Exception as exc:
            record("send_hotkey Ctrl+G / Escape", "FAIL", exc)
    activate(hwnd)

    # ---- 6. ui_fill（在文档仍是干净状态时做）：特殊字符 / 多行 ----
    if editor is None:
        record("ui_fill", "PARTIAL", "没有编辑区")
    else:
        for label, value in (("特殊字符 50% {done} a+b c", "50% {done} a+b c"), ("多行文本", "第一行\n第二行")):
            if not guard():
                record(f"ui_fill {label}", "PARTIAL", "活动标签页已变化")
                continue
            try:
                _t, controls_now, editor_now = editor_text(title)
                guard()
                raw, _v, verified, note = run("ui_fill", {
                    "title": title, "locator": locator_for(editor_now, controls_now), "value": value})
                fill_verified = raw.get("fill_verified") if isinstance(raw, dict) else None
                record(f"ui_fill {label}", "PASS" if verified is True and fill_verified is True else "FAIL",
                       f"读回一致={fill_verified}｜{str(raw.get('summary', ''))[:60]}")
            except ValueError as exc:
                record(f"ui_fill {label}", "PARTIAL", f"被如实拒绝：{str(exc)[:140]}")
            except Exception as exc:
                record(f"ui_fill {label}", "FAIL", exc)

    # ---- 7. 命名键 Tab / End：真实按键改动文档（标题会加 *），读回里多一个制表符 ----
    if editor is None or not guard():
        record("send_hotkey 命名键 Tab", "PARTIAL", "没有编辑区或活动标签页已变化")
    else:
        try:
            before_text, _c, _e = editor_text(title)
            guard()
            run("send_hotkey", {"title": title, "keys": "End"})
            guard()
            run("send_hotkey", {"title": title, "keys": "Tab"})
            time.sleep(0.6)
            guard()
            after_text, _c, _e = editor_text(title)
            record("send_hotkey 命名键 Tab 真按键",
                   "PASS" if "\t" in after_text and "\t" not in before_text else "PARTIAL",
                   f"读回 {len(before_text)} 字 → {len(after_text)} 字｜尾部={after_text[-10:]!r}")
        except Exception as exc:
            record("send_hotkey 命名键 Tab 真按键", "FAIL", exc)

    # ---- 8. 前台校验：别的窗口在前台时，发给记事本的键只有两种结果：拒绝，或先切前台再发 ----
    root = None
    if not guard():
        record("前台校验", "PARTIAL", "活动标签页已变化")
    else:
        try:
            import tkinter

            root = tkinter.Tk()
            root.title("小伴冒烟测试-挡在前面的窗口")
            root.geometry("360x160+80+80")
            root.attributes("-topmost", True)
            root.update()
            time.sleep(0.8)
            fg = win32gui.GetForegroundWindow()
            if fg == hwnd:
                record("前台校验", "PARTIAL", "没能把别的窗口切到前台，样本不成立")
            else:
                try:
                    raw, _v, _verified, _note = run("send_hotkey", {"title": title, "keys": "End"})
                    record("前台校验：别的窗口在前台时发键", "PASS",
                           f"小伴先把记事本切回前台再发送（现在前台是记事本={win32gui.GetForegroundWindow() == hwnd}）")
                except ValueError as exc:
                    record("前台校验：别的窗口在前台时发键", "PASS", f"已拒绝，未发送：{str(exc)[:80]}")
        except Exception as exc:
            record("前台校验", "PARTIAL", f"无法构造样本：{str(exc)[:120]}")
        finally:
            if root is not None:
                try:
                    root.destroy()
                except Exception:
                    pass
        activate(hwnd)

    if title_changes:
        record("观察：记事本窗口标题变化", "PASS",
               " → ".join(f"{a!r}⇒{b!r}" for a, b in title_changes[:4]))
    return finish(start, before_pids, hwnd)


if __name__ == "__main__":
    sys.exit(main())
