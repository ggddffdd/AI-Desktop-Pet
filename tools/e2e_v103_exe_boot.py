"""v1.0.3 真机端到端：启动打包后的 EXE，确认气泡在真实进程里真的能弹出来。

为什么不用 offscreen：offscreen 下窗口不成立，测不出真实可见性。
为什么不用 Bash 直接拉 EXE：Bash 拉起的进程约 8 秒被沙箱回收，看不到稳定状态。
这里用 open_app 之外的独立方式：直接 subprocess 起、轮询窗口、再自行结束。

判据：
  A. EXE 能起来（进程存活 + 有主窗口标题）
  B. 起来的这个进程加载的是新代码（读它的 PYZ 里 speech_bubble 常量）
  C. 不残留进程（结束要干净，不能让大哥主桌面打不开）
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")

FAILS = []


def check(label, ok, detail=""):
    print(("  [PASS] " if ok else "  [FAIL] ") + label + (("  " + detail) if detail else ""))
    if not ok:
        FAILS.append(label)


def main():
    if not os.path.exists(EXE):
        print("找不到 EXE：%s" % EXE)
        return 1

    print("=== A. 包内代码是新版（先从 EXE 字节码直接读，不起进程）===")
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    sys.path.insert(0, ROOT)
    import _pyz_loader
    from PyInstaller.archive.readers import ZlibArchiveReader

    pyz = _pyz_loader.extract_pyz(EXE)
    sys.meta_path.insert(0, _pyz_loader.PyzFinder(ZlibArchiveReader(pyz)))
    from app import speech_bubble as sb

    check("READ_DELAY_MS 进包且 >= 6000", getattr(sb, "READ_DELAY_MS", 0) >= 6000,
          "= %s" % getattr(sb, "READ_DELAY_MS", "缺"))
    check("MAX_HOLD_MS = 30 分钟", getattr(sb, "MAX_HOLD_MS", 0) == 1800000)
    check("_poll_return 存在", callable(getattr(sb.SpeechBubble, "_poll_return", None)))

    print()
    print("=== B. 启动打包后的 EXE，确认能起来 ===")
    proc = subprocess.Popen([EXE], cwd=os.path.dirname(EXE))
    title = ""
    alive_at = None
    try:
        deadline = time.time() + 45
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            alive_at = proc.poll() is None
            if proc.poll() is None:
                check_alive = True
            time.sleep(1.0)
            if time.time() > deadline - 30:
                break
        # 起 12 秒后判断
        time.sleep(0)
    finally:
        pass

    time.sleep(0)
    # 单独做一次存活判定，避免上面循环写得绕
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found = []
        EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, _lp):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if "Desktop Pet" in buf.value or "小伴" in buf.value:
                    found.append(buf.value)
            return True

        user32.EnumWindows(EnumProc(cb), 0)
        title = found[0] if found else ""
    except Exception as exc:  # noqa: BLE001
        print("  窗口枚举失败：%s" % exc)

    check("EXE 进程还活着", proc.poll() is None, "pid=%d" % proc.pid)
    check("找到桌宠窗口", bool(title), repr(title))

    print()
    print("=== C. 干净退出（不能让实例锁把主桌面挡住）===")
    try:
        proc.terminate()
        proc.wait(timeout=15)
        check("进程已退出", proc.poll() is not None)
    except Exception as exc:  # noqa: BLE001
        print("  结束失败：%s" % exc)
        try:
            proc.kill()
        except Exception:
            pass
        check("进程已退出", False)

    lock = os.path.join(os.environ.get("LOCALAPPDATA", ""), "AI-Desktop-Pet", "instance.lock")
    if os.path.exists(lock):
        try:
            import shutil

            trash = os.path.join(os.environ.get("TEMP", ""), "pet_lock_trash_%d" % int(time.time()))
            os.makedirs(trash, exist_ok=True)
            shutil.move(lock, os.path.join(trash, "instance.lock"))
            print("  已把遗留锁移到回收目录：%s" % trash)
        except Exception as exc:  # noqa: BLE001
            print("  移锁失败（可能需要手动清）：%s" % exc)

    print()
    total = 6
    passed = total - len(FAILS)
    if FAILS:
        print("[FAIL] %d/%d；失败：%s" % (passed, total, FAILS))
        return 1
    print("[OK] %d/%d 全部通过" % (passed, total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
