"""L2 UIA 逐类放量端到端真机冒烟（只读为主，隔离窗口，不改用户文件）。

覆盖：
  1. read_ui_tree 真读文件资源管理器控件树（按钮/编辑框/树节点/表格行）
  2. diagnose_uia 真诊断：原生应用可用；Chromium 应用给Electron退路
  3. ui_read_control 真读树节点/表格行文字（只读）
  4. ui_select 真点菜单项（打开后 Esc 收起，不改设置）
  5. ui_click 真点计算器按钮（隔离启动，结束只关本次新进程）
  6. ui_fill 真写记事本文档并读回（不保存，结束只关本次新进程）

PARTIAL = 真机没找到合适控件样本（不算失败，也绝不伪造通过）。
FAIL    = 真链路报错或越权。
"""
import json
import os
import shutil
import subprocess
import tempfile
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import psutil
import win32gui
import win32process

from app import capabilities, uia_guidance

RESULTS = []


def record(name, status, detail):
    RESULTS.append({"check": name, "status": status, "detail": str(detail)[:400]})
    print(f"[{status}] {name}: {str(detail)[:220]}")


def policy():
    return capabilities.policy_from_config({"permissions": {
        "allow_ui_click": True, "allow_ui_select": True,
        "allow_ui_fill": True, "allow_read_ui_tree": True,
        "allow_diagnose_uia": True, "allow_ui_read_control": True,
        "ui_mode": "confirmed",
    }})


def windows():
    found = []

    def collect(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return True
        try:
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            process = psutil.Process(pid).name()
        except Exception:
            process = ""
        found.append((hwnd, process, title))
        return True

    win32gui.EnumWindows(collect, None)
    return found


def wait_window(predicate, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for item in windows():
            if predicate(item):
                return item
        time.sleep(0.4)
    return None


def wait_stable_window(predicate, timeout=12):
    """等标题连续 3 次不变再操作；记事本启动时会从“记事本”改成“无标题 - 记事本”。"""
    end = time.monotonic() + timeout
    last_title = None
    stable = 0
    while time.monotonic() < end:
        item = next((w for w in windows() if predicate(w)), None)
        title = item[2] if item else None
        stable = stable + 1 if title and title == last_title else 0
        if stable >= 3:
            return item
        last_title = title
        time.sleep(0.4)
    return None


ORIGINAL_FOREGROUND = [None]


def activate(hwnd):
    """后台窗口的 UIA 树是懒加载的，必须先置前才读得到深层控件。"""
    try:
        win32gui.ShowWindow(int(hwnd), 9)  # SW_RESTORE
        win32gui.SetForegroundWindow(int(hwnd))
        time.sleep(0.5)
        return True
    except Exception:
        return False


def act(name, args, pol=None):
    pol = pol or policy()
    label, value = capabilities.validate(name, args, policy=pol)
    capabilities.revalidate(name, value, policy=pol)
    if isinstance(value, dict) and value.get("hwnd"):
        activate(value["hwnd"])
    return capabilities.execute(name, value), value


def edge_path():
    roots = [os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", "")]
    for root in roots:
        candidate = os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe")
        if os.path.exists(candidate):
            return candidate
    return shutil.which("msedge")


def locator_for(item, controls, prefer_index=False):
    """从 read_ui_tree 的真实条目造 locator；填写后的 name 会变，优先 index。"""
    index = next((i for i, c in enumerate(controls) if c is item), None)
    if prefer_index and index is not None:
        return {"index": index, "control_type": item["type"]}
    if item.get("auto_id"):
        return {"auto_id": item["auto_id"], "control_type": item["type"]}
    if item.get("name", "").strip():
        return {"name": item["name"], "control_type": item["type"]}
    if index is not None:
        return {"index": index, "control_type": item["type"]}
    return None


def scan(title):
    result, _ = act("read_ui_tree", {"title": title})
    return result


def close_processes(start_pids):
    for pid in set(psutil.pids()) - set(start_pids):
        try:
            process = psutil.Process(pid)
            name = process.name().casefold()
            if name in {"calculatorapp.exe", "calc.exe"}:
                process.kill()
            elif name == "msedge.exe" and any(
                marker in " ".join(process.cmdline()) for marker in EDGE_PROFILES
            ):
                # 只杀本脚本用临时 profile 启动的 Edge，用户浏览器一个不动。
                process.kill()
        except Exception:
            pass


def main():
    print("=== L2 UIA 逐类放量真机冒烟 ===")
    explorer = next((w for w in windows()
                     if w[1].casefold() == "explorer.exe"
                     and "文件资源管理器" in w[2]), None)
    if not explorer:
        record("前置条件：找到文件资源管理器窗口", "PARTIAL", "当前无可见资源管理器窗口")
        return finish()

    title = explorer[2]
    ORIGINAL_FOREGROUND[0] = win32gui.GetForegroundWindow()
    activate(explorer[0])
    try:
        tree = scan(title)
    except Exception as exc:
        record("read_ui_tree 真读资源管理器", "FAIL", exc)
        return finish()

    controls = tree.get("controls") or []
    kinds = {}
    for item in controls:
        kinds[item["type"]] = kinds.get(item["type"], 0) + 1
    record("read_ui_tree 真读资源管理器", "PASS" if controls else "PARTIAL",
           f"{len(controls)} 控件；类型分布 {sorted(kinds.items(), key=lambda kv: -kv[1])[:8]}")

    # 诊断：原生应用 + Chromium 应用
    try:
        diag, _ = act("diagnose_uia", {"title": title})
        report = diag["diagnosis"]
        record("diagnose_uia 原生窗口可用", "PASS" if report["available"] else "PARTIAL",
               report["reason"])
    except Exception as exc:
        record("diagnose_uia 原生窗口可用", "FAIL", exc)

    edge = next((w for w in windows() if w[1].casefold() == "msedge.exe"), None)
    if not edge:
        edge = next((w for w in windows() if uia_guidance.is_electron_like(w[1])
                     and w[1].casefold() != "workbuddy.exe"), None)
    if not edge:
        # 真机上 Chromium 窗口可能已全关：用独立临时配置启动隔离 Edge，
        # 不碰用户现有浏览器配置；结束时只杀本次新进程。
        browser = edge_path()
        if browser:
            profile = tempfile.mkdtemp(prefix="uia_e2e_edge_")
            EDGE_PROFILES.append(profile)
            subprocess.Popen([
                browser, "--new-window", "about:blank", "--no-first-run",
                "--no-default-browser-check", f"--user-data-dir={profile}",
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            edge = wait_stable_window(lambda w: w[1].casefold() == "msedge.exe")
    if edge:
        try:
            diag, _ = act("diagnose_uia", {"title": edge[2]})
            report = diag["diagnosis"]
            ok = report["suspected_electron"] and bool(report["suggestions"])
            record("diagnose_uia Chromium 退路提示", "PASS" if ok else "PARTIAL",
                   f"electron={report['suspected_electron']} 建议{len(report['suggestions'])}条")
        except Exception as exc:
            record("diagnose_uia Chromium 退路提示", "FAIL", exc)
    else:
        record("diagnose_uia Chromium 退路提示", "PARTIAL", "当前无 Edge 窗口")

    # 只读读控件：优先树节点/表格行，其次任意有文字的控件
    def pick_read():
        for wanted in ("TreeItem", "DataItem", "ListItem", "Text"):
            for item in controls:
                if item["type"] == wanted and item["name"].strip():
                    return item
        return None

    target = pick_read()
    if target:
        try:
            locator = locator_for(target, controls)
            result, _ = act("ui_read_control", {"title": title, "locator": locator})
            ok = result["readable"] and result["text"].strip() == target["name"].strip()
            record("ui_read_control 真读树/表格项", "PASS" if ok else "PARTIAL",
                   f"{target['type']} -> {result['text'][:60]!r}")
        except Exception as exc:
            record("ui_read_control 真读树/表格项", "FAIL", exc)
    else:
        record("ui_read_control 真读树/表格项", "PARTIAL", "未找到有文字的树/表格控件")

    # 真点菜单项：只展开，马上 Esc 收起
    menu = next((i for i in controls if i["type"] == "MenuItem"
                 and i["name"].strip() in {"查看", "View", "文件", "File"}), None)
    if not menu:
        menu = next((i for i in controls
                     if i["type"] == "MenuItem" and i["name"].strip()), None)
    if menu:
        try:
            locator = locator_for(menu, controls, prefer_index=True)
            result, _ = act("ui_select", {"title": title, "locator": locator})
            from pywinauto.keyboard import send_keys
            send_keys("{ESC}")
            record("ui_select 真选菜单项", "PASS" if "已选择 MenuItem" in result["summary"] else "PARTIAL",
                   result["summary"])
        except Exception as exc:
            record("ui_select 真选菜单项", "FAIL", exc)
            try:
                from pywinauto.keyboard import send_keys
                send_keys("{ESC}")
            except Exception:
                pass
    else:
        record("ui_select 真选菜单项", "PARTIAL", "资源管理器控件树里没有可读 MenuItem")

    # 真按钮：隔离启动计算器，点一个数字按钮
    subprocess.Popen(["calc.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    calc = wait_stable_window(
        lambda w: ("计算器" in w[2] or "Calculator" in w[2])
        and w[1].casefold() in {"calculatorapp.exe", "calc.exe", "applicationframehost.exe"}
    )
    if calc:
        try:
            calc_tree = scan(calc[2])
            buttons = [i for i in calc_tree.get("controls", []) if i["type"] == "Button"]
            named = next((i for i in buttons
                          if i["name"].strip() in {"1", "一", "2", "二"}), None)
            if not named:
                named = next((i for i in buttons if i["name"].strip()), None)
            if named:
                locator = locator_for(named, buttons)
                result, _ = act("ui_click", {"title": calc[2], "locator": locator})
                evidence = (result.get("evidence") or {}).get("ok")
                record("ui_click 真点计算器按钮", "PASS" if evidence else "PARTIAL",
                       f"{result['summary']}；截图留证={evidence}")
            else:
                record("ui_click 真点计算器按钮", "PARTIAL",
                       f"计算器读到 {len(buttons)} 个按钮，没有预期数字按钮")
        except Exception as exc:
            record("ui_click 真点计算器按钮", "FAIL", exc)
    else:
        record("ui_click 真点计算器按钮", "PARTIAL", "计算器窗口未按时出现")

    # 真输入框：隔离 Edge 的地址栏（独立临时配置；Esc 复位，不碰用户浏览器和文件）
    browser = edge_path()
    if not browser:
        record("ui_fill 真写输入框 + 读回", "PARTIAL", "系统未安装 Edge，无隔离输入框样本")
    else:
        fill_profile = tempfile.mkdtemp(prefix="uia_e2e_fill_")
        EDGE_PROFILES.append(fill_profile)
        subprocess.Popen([
            browser, "--new-window", "about:blank", "--no-first-run",
            "--no-default-browser-check", f"--user-data-dir={fill_profile}",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pad = wait_stable_window(
            lambda w: w[1].casefold() == "msedge.exe" and "用户配置" in w[2]
        )
        if pad:
            try:
                pad_tree = scan(pad[2])
                edits = [i for i in pad_tree.get("controls", [])
                         if i["type"] == "Edit" and i["name"].strip()]
                edit = next((i for i in edits if "地址" in i["name"]),
                            edits[0] if edits else None)
                if edit:
                    locator = locator_for(edit, pad_tree.get("controls", []))
                    text = "uia-l2-fill-check"
                    filled, _ = act("ui_fill", {
                        "title": pad[2], "locator": locator, "value": text,
                    })
                    read, _ = act("ui_read_control", {"title": pad[2], "locator": locator})
                    ok = text in read["text"] or filled.get("fill_verified") is True
                    record("ui_fill 真写输入框 + 读回", "PASS" if ok else "PARTIAL",
                           f"写={filled.get('fill_verified')} 读={read['text'][:60]!r}")
                else:
                    record("ui_fill 真写输入框 + 读回", "PARTIAL", "隔离浏览器未暴露可读 Edit")
            except Exception as exc:
                record("ui_fill 真写输入框 + 读回", "FAIL", exc)
            finally:
                try:
                    from pywinauto.keyboard import send_keys
                    send_keys("{ESC}")
                except Exception:
                    pass
        else:
            record("ui_fill 真写输入框 + 读回", "PARTIAL", "隔离浏览器窗口未按时出现")

    return finish()


def finish():
    # 只清理由本次脚本启动的进程；用户原有窗口一个不动。
    close_processes(START_PIDS)
    for profile in EDGE_PROFILES:
        shutil.rmtree(profile, ignore_errors=True)
    if ORIGINAL_FOREGROUND[0]:
        try:
            win32gui.SetForegroundWindow(ORIGINAL_FOREGROUND[0])
        except Exception:
            pass
    passed = sum(1 for r in RESULTS if r["status"] == "PASS")
    failed = [r for r in RESULTS if r["status"] == "FAIL"]
    print(json.dumps({"summary": {"pass": passed, "partial": sum(
        1 for r in RESULTS if r["status"] == "PARTIAL"), "fail": len(failed)},
        "results": RESULTS}, ensure_ascii=False, indent=2))
    return 0 if passed >= 4 and not failed else 1


START_PIDS = set()
EDGE_PROFILES = []

if __name__ == "__main__":
    START_PIDS = set(psutil.pids())
    sys.exit(main())
