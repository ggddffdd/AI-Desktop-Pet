"""v1.0.4 真机可视化验证：把新气泡真显示在桌面上，截图存档供人工确认。

不是 mock、不是 offscreen——真平台、真窗口、真绘制。
跑完自动收起并退出，不留窗口、不留进程。
"""
import os
import sys
import time

os.environ.pop("QT_QPA_PLATFORM", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

import app.speech_bubble as sb

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print("  [%s] %s  %s" % ("PASS" if ok else "FAIL", name, detail))


scr = app.primaryScreen().availableGeometry()
pet = QRect(scr.center().x() - 68, scr.center().y() + 40, 136, 136)

print("=" * 72)
print("v1.0.4 真机显示验证（真窗口、真事件循环）")
print("屏幕逻辑区 = %dx%d   DPR = %.2f" % (scr.width(), scr.height(), app.primaryScreen().devicePixelRatio()))
print("=" * 72)

bubble = sb.SpeechBubble(idle_reader=lambda: 0.0)

print("\n--- A. 真实弹出 ---")
ok = bubble.show_hint(pet, "内存占到 92% 了，要不要清一清？")
check("show_hint 返回 True", ok is True)
check("窗口真可见", bubble.isVisible() is True)
w, h = bubble.width(), bubble.height()
print("  气泡 %dx%d 逻辑px（设备 %dx%d），位置 (%d,%d)" % (
    w, h, int(w * 1.25), int(h * 1.25), bubble.x(), bubble.y()))

# 用真实 Win32 核实窗口存在且可见（不只是 Qt 自己说可见）
try:
    import ctypes
    hwnd = int(bubble.winId())
    user32 = ctypes.windll.user32
    check("Win32 认为窗口可见", bool(user32.IsWindowVisible(hwnd)), "hwnd=%d" % hwnd)
    rect = ctypes.wintypes.RECT() if hasattr(ctypes, "wintypes") else None
    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    check("Win32 窗口尺寸 > 300 x 60",
          (r.right - r.left) >= 300 and (r.bottom - r.top) >= 60,
          "%dx%d 设备像素" % (r.right - r.left, r.bottom - r.top))
except Exception as exc:  # noqa: BLE001
    check("Win32 核实", False, "%s: %s" % (type(exc).__name__, exc))

print("\n--- B. 真跑 3 秒事件循环（确认不被意外收掉）---")
t0 = time.time()
while time.time() - t0 < 3.0:
    app.processEvents()
    time.sleep(0.05)
check("3 秒后仍在显示", bubble.isVisible() is True, "%.1f 秒" % (time.time() - t0))

print("\n--- C. 截图存档 ---")
try:
    shot = bubble.grab()
    out = os.path.join(ROOT, "tools", "_v104_bubble_live.png")
    shot.save(out, "PNG")
    check("截图已保存", os.path.exists(out), "%s %dx%d" % (out, shot.width(), shot.height()))
except Exception as exc:  # noqa: BLE001
    check("截图", False, "%s: %s" % (type(exc).__name__, exc))

print("\n--- D. 干净退出 ---")
bubble.dismiss()
check("dismiss 后不可见", bubble.isVisible() is False)
bubble.close()

passed = sum(1 for _, ok, _ in checks if ok)
print("\n" + "=" * 72)
print("判据汇总：%d/%d PASS" % (passed, len(checks)))
print("=" * 72)
sys.exit(0 if passed == len(checks) else 1)
