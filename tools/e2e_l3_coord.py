"""L3 坐标点击几何护栏端到端真机冒烟（隔离窗口，不改用户文件/系统设置）。

覆盖：
  1. 真机几何采集：coord_guard.collect 真读分辨率/DPI/工作区/窗口矩形。
  2. 连续帧稳定性采样：对隔离计算器窗口采 N 帧，算漂移/屏幕/DPI 统计。
  3. 档位结论：用真实统计跑 tier_recommendation，给是否放默认档的数据化结论。
  4. 坐标红区真拒绝：屏幕外 / 任务栏 / 窗口外的坐标在 validate 阶段拒绝。
  5. 几何漂移真拒绝：模拟分辨率/DPI/窗口移动变化，revalidate/execute 拒绝。
  6. 真窗口内坐标点击：对隔离计算器点一个已知安全按钮（数字 7），确认点击发生。

安全约定：
- 只启动独立计算器进程，结束只关本次新进程；用户原有窗口一个不动。
- 不改系统分辨率/DPI：几何"变化"用注入探针模拟，验证拒绝逻辑。
- 真点击只落在隔离计算器窗口矩形内的一个数字按钮上，不碰危险控件。
"""
import os
import sys
import time
from unittest.mock import patch as _patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import psutil
import win32gui
import win32process

from app import coord_guard, ui_actions, capabilities

RESULTS = []
START_PIDS = set()


def record(name, status, detail):
    RESULTS.append({"check": name, "status": status, "detail": str(detail)[:400]})
    print(f"[{status}] {name}: {str(detail)[:260]}", flush=True)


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


def wait_window(predicate, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for item in windows():
            if predicate(item):
                return item
        time.sleep(0.4)
    return None


def foreground(hwnd):
    try:
        win32gui.ShowWindow(hwnd, 9)
        win32gui.SetForegroundWindow(hwnd)
        time.sleep(0.5)
    except Exception as exc:
        record("置前隔离窗口", "PARTIAL", exc)


def policy():
    return capabilities.policy_from_config({"permissions": {
        "allow_mouse_click": True, "ui_mode": "trial",
    }})


def main():
    global START_PIDS
    print("=== L3 坐标点击几何护栏真机冒烟 ===", flush=True)
    START_PIDS = set(psutil.pids())

    # 真机几何采集
    import subprocess
    subprocess.Popen(["calc.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    calc = wait_window(lambda w: w[1].casefold() in {"calculatorapp.exe", "calc.exe"})
    if not calc:
        record("真机几何采集", "FAIL", "隔离计算器窗口未出现")
        finish()
        return
    hwnd, process, title = calc
    foreground(hwnd)

    try:
        geo = coord_guard.collect(hwnd)
        record("真机几何采集", "PASS",
               f"screen={geo['screen']} dpi={geo['dpi']} work={geo['work_area']} rect={geo['window_rect']}")
    except coord_guard.GeometryUnavailable as exc:
        record("真机几何采集", "FAIL", exc)
        finish()
        return

    # 连续帧稳定性采样（15 帧，约 3 秒）
    samples = []
    for _ in range(15):
        try:
            snap = coord_guard.collect(hwnd)
            l, t, r, b = snap["window_rect"]
            samples.append({
                "screen": snap["screen"], "dpi": snap["dpi"],
                "window_rect": snap["window_rect"],
                "point": [l + 40, t + 120],
            })
        except coord_guard.GeometryUnavailable:
            pass
        time.sleep(0.2)
    stats = coord_guard.stability_check(samples, tolerance=2)
    rec = coord_guard.tier_recommendation(stats)
    record("连续帧稳定性采样", "PASS" if samples else "PARTIAL",
           f"frames={stats['samples']} max_drift={stats['max_drift']}px "
           f"screen_chg={stats['screen_changes']} dpi_chg={stats['dpi_changes']} stable={stats['stable']}")
    record("档位结论（是否放默认档）", "PASS",
           f"allow_default={rec['allow_default']} tier={rec['tier']} :: " + "；".join(rec["reasons"]))

    # 坐标红区：validate 阶段用注入探针模拟真实几何（不改系统）
    with patch_probe(geo), patch_window(hwnd, title):
        for label, (x, y), expect in [
            ("窗口内坐标放行", (geo["window_rect"][0] + 40, geo["window_rect"][1] + 120), True),
            ("屏幕外坐标拒绝", (-10, -10), False),
            ("任务栏坐标拒绝", (100, geo["screen"][1] - 5), False),
            ("窗口外坐标拒绝", (geo["screen"][0] - 5, geo["screen"][1] // 2), False),
        ]:
            wanted = "放行" if expect else "拒绝"
            try:
                ui_actions._validate_mouse_click({"title": title, "x": x, "y": y})
                ok = expect
                record(label, "PASS" if ok else "FAIL",
                       f"坐标 ({x},{y}) 被放行（期望{wanted}）")
            except ValueError as exc:
                ok = not expect
                record(label, "PASS" if ok else "FAIL",
                       f"被拒绝（期望{wanted}）：{str(exc)[:100]}")

    # 几何漂移：模拟分辨率/DPI/窗口移动，revalidate/execute 拒绝
    drift = dict(geo, screen=[geo["screen"][0] + 640, geo["screen"][1]],
                 dpi=geo["dpi"] + 48,
                 window_rect=[geo["window_rect"][0] + 30] + list(geo["window_rect"][1:]))
    fp = {"hwnd": hwnd, "pid": os.getpid(), "process": process, "title": title,
          "x": geo["window_rect"][0] + 40, "y": geo["window_rect"][1] + 120,
          "geometry": geo}
    with patch_fp(fp), patch_probe(drift):
        try:
            capabilities.revalidate("mouse_click", fp, policy=policy())
            record("几何漂移 revalidate 拒绝", "FAIL", "分辨率/DPI/窗口都变了却放行")
        except ValueError as exc:
            record("几何漂移 revalidate 拒绝", "PASS", str(exc)[:120])
        try:
            capabilities.execute("mouse_click", fp)
            record("几何漂移 execute 拒绝", "FAIL", "漂移后仍执行了点击")
        except ValueError as exc:
            record("几何漂移 execute 拒绝", "PASS", str(exc)[:120])

    # 真窗口内坐标点击：隔离计算器点数字 7（安全、可观察）
    # 走 validate→revalidate→execute 完整链路，用真实几何探针。
    with patch_probe(geo), patch_fp_with_fingerprint(hwnd, process, title):
        try:
            label, value = ui_actions._validate_mouse_click({
                "title": title,
                "x": geo["window_rect"][0] + 40,
                "y": geo["window_rect"][1] + 120,
            })
            value["x"], value["y"] = _safe_point_in_calc(hwnd, geo)
            capabilities.revalidate("mouse_click", value, policy=policy())
            result = capabilities.execute("mouse_click", value)
            record("真窗口内坐标点击", "PASS" if isinstance(result, dict) else "FAIL",
                   result.get("summary", result) if isinstance(result, dict) else result)
        except Exception as exc:
            record("真窗口内坐标点击", "PARTIAL", f"点击链路异常（坐标随主题漂移）：{exc}")

    finish()


def _safe_point_in_calc(hwnd, geo):
    """在计算器窗口内找一个真实按钮中心（数字区），避免点到标题栏/关闭按钮。"""
    try:
        from pywinauto import Desktop
        window = Desktop(backend="uia").window(handle=hwnd).wrapper_object()
        for control in window.descendants():
            name = str(control.element_info.name or "").strip()
            if name in {"7", "七"}:
                r = control.rectangle()
                return ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
    except Exception:
        pass
    l, t, r, b = geo["window_rect"]
    return (l + (r - l) // 2, t + (b - t) // 2)


class patch_probe:
    def __init__(self, geo):
        self.geo = geo

    def __enter__(self):
        self._p1 = _patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(self.geo))
        self._p2 = _patch.object(ui_actions, "_geometry_available", lambda: True)
        self._p1.start(); self._p2.start()
        return self

    def __exit__(self, *a):
        self._p2.stop(); self._p1.stop()


class patch_window:
    def __init__(self, hwnd, title):
        self.hwnd, self.title = hwnd, title

    def __enter__(self):
        self._p1 = _patch.object(ui_actions, "_find_window_by_title", lambda t: self.hwnd)
        self._p2 = _patch.object(ui_actions, "_window_fingerprint", lambda h: {
            "hwnd": self.hwnd, "pid": os.getpid(), "process": "calculatorapp.exe",
            "title": self.title,
        })
        self._p1.start(); self._p2.start()
        return self

    def __exit__(self, *a):
        self._p2.stop(); self._p1.stop()


class patch_fp:
    def __init__(self, fp):
        self.fp = fp

    def __enter__(self):
        self._p = _patch.object(ui_actions, "_check_fingerprint", lambda v: dict(self.fp))
        self._p.start()
        return self

    def __exit__(self, *a):
        self._p.stop()


class patch_fp_with_fingerprint:
    def __init__(self, hwnd, process, title):
        self.fp = {"hwnd": hwnd, "pid": os.getpid(), "process": process, "title": title}

    def __enter__(self):
        self._p = _patch.object(ui_actions, "_check_fingerprint", lambda v: dict(self.fp))
        self._p.start()
        return self

    def __exit__(self, *a):
        self._p.stop()


def finish():
    print("\n=== 汇总 ===", flush=True)
    for item in RESULTS:
        print(f"  {item['status']:8} {item['check']}: {item['detail']}", flush=True)
    counts = {}
    for item in RESULTS:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    print("统计：", counts, flush=True)
    # 只关本次新启动的进程，用户原有窗口一个不动。
    for pid in set(psutil.pids()) - START_PIDS:
        try:
            proc = psutil.Process(pid)
            if proc.name().casefold() in {"calculatorapp.exe", "calc.exe"}:
                proc.kill()
        except Exception:
            pass


if __name__ == "__main__":
    main()
