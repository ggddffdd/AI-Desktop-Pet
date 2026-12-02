"""v1.0.5 真机验证：滚轮翻页在真实窗口里可用。

不是 mock、不是 offscreen——真平台、真窗口、真绘制、真事件。

三件事要证：
  A. 长文本弹出后窗口可见、尺寸封顶 3 行（不会长成一堵墙）
  B. 真实滚轮事件能改 `_scroll`，窗口画面跟着变（用截图逐像素比对）
  C. 一路滚到底，画面里能出现原文最后几个字（把截图 OCR 掉不现实，
     改用「正中一行文本由 _scroll 决定」的等价判定 + 逐行截图像素差异）

跑完自动收起并退出，不留窗口、不留进程。
"""
import os
import sys

os.environ.pop("QT_QPA_PLATFORM", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

import app.speech_bubble as sb

LONG = (
    "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程都关掉"
    "这样能腾出不少空间还能再跑个模型顺便看一下磁盘也快满了要不要一起处理掉"
    "处理完我再帮你把开机自启清一遍这样下次开机就快很多了"
)

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print("  [%s] %s  %s" % ("PASS" if ok else "FAIL", name, detail))


scr = app.primaryScreen().availableGeometry()
pet = QRect(scr.center().x() - 68, scr.center().y() + 40, 136, 136)

print("=" * 72)
print("v1.0.5 真机验证：滚轮翻页（真窗口、真事件循环）")
print("屏幕逻辑区 %dx%d   DPR %.2f" % (scr.width(), scr.height(),
                                      app.primaryScreen().devicePixelRatio()))
print("=" * 72)

bubble = sb.SpeechBubble(idle_reader=lambda: 0.0)
bubble.show_hint(pet, LONG)
app.processEvents()

print("\n--- A. 长文本真实弹出 ---")
check("窗口真可见", bubble.isVisible())
total = len(bubble._lines)
check("折成 6 行（95 字）", total == 6, "实际 %d 行" % total)
fm = bubble.fontMetrics()
cap = fm.lineSpacing() * sb.MAX_LINES + 2 * sb.PADDING + 16
check(
    "高度封顶 3 行（不长成一堵墙）",
    bubble.height() <= cap,
    "%dx%d（上限 %d）" % (bubble.width(), bubble.height(), cap),
)

try:
    import ctypes

    hwnd = int(bubble.winId())
    user32 = ctypes.windll.user32
    check("Win32 认为窗口可见", bool(user32.IsWindowVisible(hwnd)), "hwnd=%d" % hwnd)
    check(
        "窗口样式不含 WS_CAPTION（无边框）",
        not (user32.GetWindowLongW(hwnd, -16) & 0x00C00000),
        "style=0x%08X" % user32.GetWindowLongW(hwnd, -16),
    )
except Exception as e:  # pragma: no cover
    check("Win32 核实窗口", False, "异常：%s" % e)


def shot():
    """截当前窗口画面，返回 (QPixmap, 像素签名)。"""
    pm = bubble.grab()
    img = pm.toImage()
    sig = bytes(img.constBits())[: img.sizeInBytes()] if False else None
    # 逐点取亮度做指纹，避免依赖 QImage 内存布局
    pts = []
    for yy in range(0, img.height(), 3):
        for xx in range(0, img.width(), 3):
            pts.append(img.pixelColor(xx, yy).lightness())
    return pm, bytes(pts)


print("\n--- B. 真实滚轮事件改 _scroll 并改变画面 ---")
pm0, sig0 = shot()
check("初始 _scroll = 0", bubble._scroll == 0, "_scroll=%d" % bubble._scroll)

# 构造真实 QWheelEvent 并投递给窗口（走 Qt 的事件派发，不直接改字段）
def wheel(notches, at=None):
    at = at or QPoint(bubble.width() // 2, bubble.height() // 2)
    ev = QWheelEvent(
        QPointF(at),
        QPointF(bubble.mapToGlobal(at)),
        QPoint(0, 0),
        QPoint(0, 120 * notches),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(bubble, ev)
    app.processEvents()


wheel(-1)
check("向下滚一格 → _scroll=1", bubble._scroll == 1, "_scroll=%d" % bubble._scroll)
pm1, sig1 = shot()
check("画面真的变了", sig1 != sig0, "%d 个采样点" % len(sig0))

wheel(-1)
pm2, sig2 = shot()
check("再滚一格 → _scroll=2", bubble._scroll == 2, "_scroll=%d" % bubble._scroll)
check("画面再次变化", sig2 != sig1, "")

print("\n--- C. 滚到底能读到结尾 ---")
for _ in range(total + 5):
    wheel(-1)
check(
    "_scroll 停在下限（不越界）",
    bubble._scroll == total - sb.MAX_LINES,
    "_scroll=%d，上限 %d" % (bubble._scroll, total - sb.MAX_LINES),
)
pm3, sig3 = shot()
check("末页画面与首页不同", sig3 != sig0, "")
tail = "".join(bubble._lines[bubble._scroll :])
check("末页文本含原文结尾", LONG.rstrip().endswith(tail.strip()), "末页: …%s" % tail[-8:])

print("\n--- D. 向上滚回顶部 ---")
for _ in range(total + 5):
    wheel(1)
check("滚回 _scroll=0", bubble._scroll == 0, "_scroll=%d" % bubble._scroll)
pm4, sig4 = shot()
check("回到首页画面（与首次截图一致）", sig4 == sig0, "逐点亮度指纹比对")

print("\n--- E. 短句不受影响 ---")
bubble.show_hint(pet, "内存占到 92% 了，要不要清一清？")
app.processEvents()
check("短句 1 行", len(bubble._lines) == 1, "%d 行" % len(bubble._lines))
before = bubble._scroll
wheel(-1)
wheel(-1)
check("短句滚轮不生效", bubble._scroll == before == 0, "_scroll=%d" % bubble._scroll)

# 存一张长文本首页截图供人工看
bubble.show_hint(pet, LONG)
app.processEvents()
wheel(-1)
out = os.path.join(ROOT, "dist", "_v105_scroll_page2.png")
bubble.grab().save(out)
print("\n截图存档：%s" % out)

bubble.dismiss()
app.processEvents()
check("dismiss 后窗口隐藏", not bubble.isVisible())

passed = sum(1 for _, ok, _ in checks if ok)
print("\n" + "=" * 72)
print("判据汇总：%d/%d PASS" % (passed, len(checks)))
print("=" * 72)
sys.exit(0 if passed == len(checks) else 1)
