"""v0.55.0 真机 E2E：稳定性收尾（B8 超时 + B5 多屏探针 + B7 进程别名）。

真系统调用、真计时，如实报数据；任何一项拿不到真数据就标 skip/失败，
绝不伪造通过。不写文件、不改配置、不弹窗。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import action_timeout, actions, coord_guard

PASS = 0
FAIL = 0


def check(label, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"[PASS] {label}: {detail}")
    else:
        FAIL += 1
        print(f"[FAIL] {label}: {detail}")


def main():
    print("=== v0.55.0 真机 E2E ===\n")

    # ---- B5 真虚拟桌面探针 ----
    print("--- B5 多屏几何探针（真 Win32 API）---")
    hwnd = int(os.environ.get("E2E_V055_HWND", "0") or 0)
    if not hwnd:
        # 用桌面窗口句柄做探针目标（永远存在）。
        import ctypes
        hwnd = int(ctypes.windll.user32.GetDesktopWindow())
    try:
        geo = coord_guard.collect(hwnd)
        check("真实几何采集", True, f"monitor={geo.get('monitor')} screen={geo.get('screen')}")
        virt = geo.get("virtual_screen")
        check("虚拟桌面字段存在", isinstance(virt, list) and len(virt) == 4, f"virtual_screen={virt}")
        if virt and len(virt) == 4:
            vl, vt, vw, vh = virt
            check("虚拟桌面覆盖主屏", vw >= geo["screen"][0] and vh >= geo["screen"][1],
                  f"virtual={vw}x{vh} primary={geo['screen']}")
            # 主屏中心点应安全（用窗口矩形约束，桌面窗口矩形覆盖全屏）
            center = (geo["screen"][0] // 2, min(geo["screen"][1] // 2, geo["window_rect"][3] - 1))
            reason = coord_guard.point_in_red_zone(center[0], center[1], geo)
            check("主屏中心不在屏幕外红区", reason is None or "任务栏" in (reason or ""),
                  f"point={center} reason={reason}")
            check("虚拟桌面外坐标被拒",
                  "显示器之外" in (coord_guard.point_in_red_zone(vl + vw + 100, vt + 10, geo) or ""),
                  f"x={vl + vw + 100}")
    except coord_guard.GeometryUnavailable as exc:
        check("真实几何采集", False, f"GeometryUnavailable: {exc}")

    # ---- B7 真进程名推断 ----
    print("\n--- B7 进程名别名（真函数）---")
    edge = actions.expected_process_names("Microsoft Edge", r"C:\x\Microsoft Edge.lnk")
    check("Edge 映射 msedge.exe", "msedge.exe" in edge, f"names={sorted(edge)}")
    check("Edge 不含伪进程名", "microsoft edge.exe" not in edge, f"names={sorted(edge)}")
    note = actions.expected_process_names("记事本", None)
    check("内置记事本仍识别", "notepad.exe" in note, f"names={sorted(note)}")

    # 真扫描：如果本机有已运行的 msedge / explorer 进程，find 函数应能检测到窗口
    try:
        import psutil
        running = {p.name().lower() for p in psutil.process_iter(["name"])}
        check("真进程快照可读", len(running) > 0, f"进程数={len(running)}")
        if "explorer.exe" in running:
            hit = actions.find_running_app_window("文件资源管理器", "explorer.exe")
            check("真 explorer 窗口检测", hit is not None,
                  f"hit={hit}" if hit else "explorer 在跑但没有可见顶层窗口（可能被隐藏，非代码问题）")
    except Exception as exc:
        check("真进程快照可读", False, str(exc))

    # ---- B8 真计时看门狗 ----
    print("\n--- B8 看门狗真计时 ---")
    fired = []

    def on_timeout(elapsed):
        fired.append(elapsed)

    wd = action_timeout.Watchdog(0.4, on_timeout=on_timeout)
    wd.start()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 0.2:
        wd.check()
    check("未到期不触发", not fired, f"fired={fired}")

    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and not fired:
        wd.check()
        time.sleep(0.02)
    check("到期触发一次", len(fired) == 1, f"elapsed={fired[0]:.3f}s" if fired else "未触发")
    wd.check()
    check("重复 check 不再触发", len(fired) == 1, f"触发次数={len(fired)}")

    # 真配置读取
    from app import config as cfg
    conf = cfg.load()
    secs = action_timeout.effective_timeout(conf.get("system", {}))
    check("配置里超时值可读取", secs > 0, f"effective_timeout={secs}s")

    print(f"\n=== 结果：{PASS} PASS / {FAIL} FAIL ===")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
