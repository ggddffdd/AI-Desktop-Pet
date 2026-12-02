"""v1.0.4 真机渲染验证：气泡尺寸/字号在当前屏幕上的实际效果。

在真平台（非 offscreen）渲染「改前 vs 改后」两张气泡图，
并量出文字墨迹的设备像素，作为「看得清」的客观依据。
"""
import os
import sys

os.environ.pop("QT_QPA_PLATFORM", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

import app.speech_bubble as sb

DPR = app.primaryScreen().devicePixelRatio()
TEXT = "就是这么个样子：需要我搭把手吗？"
checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print("  [%s] %s  %s" % ("PASS" if ok else "FAIL", name, detail))


def render(font_px, max_w, padding):
    """按给定参数渲染气泡，返回 pixmap 与尺寸。"""
    old = (sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING)
    sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING = font_px, max_w, padding
    try:
        b = sb.SpeechBubble(idle_reader=lambda: 0.0)
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(font_px)
        b.setFont(f)
        b.text = TEXT
        wrapped, body = b._body_size(TEXT)
        b._wrapped = wrapped
        b._tail_down = True
        b.resize(body.width(), body.height() + sb.TAIL_H)
        b._tail_x = b.width() // 2
        pm = b.grab()
        return pm, body, wrapped
    finally:
        sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING = old


def ink_bbox(pm):
    """量出 pixmap 里文字墨迹的包围盒（设备像素）。"""
    img = pm.toImage().convertToFormat(QImage.Format.Format_RGB32)
    # 文字色很亮（#F2F0FF），背景很暗（#2F2C3D）
    minx, maxx, miny, maxy = 10**9, -1, 10**9, -1
    for y in range(img.height()):
        for x in range(img.width()):
            c = QColor(img.pixel(x, y))
            if c.lightness() > 150:      # 亮字
                if x < minx:
                    minx = x
                if x > maxx:
                    maxx = x
                if y < miny:
                    miny = y
                if y > maxy:
                    maxy = y
    if maxy < 0:
        return None
    return (maxx - minx + 1, maxy - miny + 1)


print("=" * 74)
print("v1.0.4 气泡可读性：真机渲染验证")
print("屏幕 DPR = %.2f   逻辑区 = %s" % (DPR, app.primaryScreen().geometry().size()))
print("=" * 74)

print("\n--- A. 改动前后对比（真机渲染）---")
before_pm, before_body, before_wrapped = render(14, 240, 12)
after_pm, after_body, after_wrapped = render(sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING)

print("  改前 14px/240/12: 气泡 %dx%d 逻辑px（设备 %dx%d），折行 %d 行" % (
    before_body.width(), before_body.height() + 8,
    int(before_body.width() * DPR), int((before_body.height() + 8) * DPR),
    round(QFontMetrics(QFont("Microsoft YaHei UI")).lineSpacing() and 1)))
print("  改后 %dpx/%d/%d : 气泡 %dx%d 逻辑px（设备 %dx%d）" % (
    sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING,
    after_body.width(), after_body.height() + sb.TAIL_H,
    int(after_body.width() * DPR), int((after_body.height() + sb.TAIL_H) * DPR)))

before_ink = ink_bbox(before_pm)
after_ink = ink_bbox(after_pm)
print("  改前文字墨迹: %s" % (before_ink,))
print("  改后文字墨迹: %s" % (after_ink,))

check(
    "改后气泡宽度确实变大",
    after_body.width() > before_body.width(),
    "%d -> %d (逻辑px)" % (before_body.width(), after_body.width()),
)
check(
    "改后文字墨迹高度变大",
    after_ink and before_ink and after_ink[1] > before_ink[1],
    "%s -> %s (设备像素)" % (before_ink[1] if before_ink else "?", after_ink[1] if after_ink else "?"),
)

print("\n--- B. 典型句子在新尺寸下不被截断 ---")
scr = app.primaryScreen().availableGeometry()
pet = QRect(scr.center().x() - 68, scr.center().y() + 100, 136, 136)
b = sb.SpeechBubble(idle_reader=lambda: 0.0)
samples = [
    "就是这么个样子：需要我搭把手吗？",
    "内存占到 92% 了，要不要清一清？",
    "上午 10 点开周会，别忘了",
    "磁盘只剩 8G 了，要不要清一下缓存？",
]
for s in samples:
    b.show_hint(pet, s)
    truncated = "…" in b._wrapped
    lines = round(b.height() / (b.fontMetrics().lineSpacing() + 2 * sb.PADDING))
    check(
        "「%s」完整显示" % s[:14],
        not truncated and b._wrapped == s,
        "%dx%d 折行=%r" % (b.width(), b.height(), b._wrapped[:20]),
    )
b.dismiss()

print("\n--- C. 气泡不出屏（桌宠贴边时）---")
for name, rect in (
    ("桌宠在屏幕最左", QRect(scr.left(), scr.center().y(), 136, 136)),
    ("桌宠在屏幕最右", QRect(scr.right() - 136, scr.center().y(), 136, 136)),
    ("桌宠在屏幕顶部", QRect(scr.center().x(), scr.top(), 136, 136)),
    ("桌宠在屏幕底部", QRect(scr.center().x(), scr.bottom() - 136, 136, 136)),
):
    b = sb.SpeechBubble(idle_reader=lambda: 0.0)
    b.show_hint(rect, "内存占到 92% 了，要不要清一清？")
    g = b.geometry()
    inside = (
        g.left() >= scr.left()
        and g.right() <= scr.right()
        and g.top() >= scr.top()
        and g.bottom() <= scr.bottom()
    )
    check("%s 时气泡不出屏" % name, inside, "气泡(%d,%d,%d,%d)" % (g.x(), g.y(), g.width(), g.height()))
    b.dismiss()

print("\n--- D. 文字确实画出来了（截图像素里能找到亮字）---")
check("改后气泡里有文字墨迹", after_ink is not None and after_ink[0] > 100,
      "墨迹 %s" % (after_ink,))

# 存一张对比图供人工看
canvas = QPixmap(max(before_pm.width(), after_pm.width()) + 40,
                 before_pm.height() + after_pm.height() + 90)
canvas.fill(QColor(226, 226, 231))
p = QPainter(canvas)
p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
lf = QFont("Microsoft YaHei UI")
lf.setPixelSize(13)
p.setFont(lf)
p.setPen(QColor(40, 40, 46))
p.drawText(16, 20, "改前 v1.0.3（14px / 240 宽 / 内边距 12）")
p.drawPixmap(20, 28, before_pm)
p.drawText(16, before_pm.height() + 62, "改后 v1.0.4（%dpx / %d 宽 / 内边距 %d）"
           % (sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING))
p.drawPixmap(20, before_pm.height() + 70, after_pm)
p.end()

out = os.path.join(ROOT, "tools", "_v104_bubble_before_after.png")
canvas.save(out, "PNG")
print("\n对比图已存: %s (%dx%d)" % (out, canvas.width(), canvas.height()))

passed = sum(1 for _, ok, _ in checks if ok)
print("\n" + "=" * 74)
print("判据汇总：%d/%d PASS" % (passed, len(checks)))
print("=" * 74)
sys.exit(0 if passed == len(checks) else 1)
