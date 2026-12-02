"""重画尺寸对照图 —— 这次用精确渲染，不用 QWidget.grab()。

上一版图的关键缺陷：`grab()` 在窗口未 show 时比真实尺寸多出 79~91px 宽、
15~26px 高，把 395x76 的内容塞进 316x61 的框里显示，**字当然被裁**。
那是画图脚本的错，不是产品缺陷。

这一版直接构造 QPixmap(w, h) 并复刻 paintEvent，
pixmap 尺寸 == 气泡真实尺寸，像素坐标 == 控件坐标。
"""
import os
import sys

os.environ.pop("QT_QPA_PLATFORM", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

import app.speech_bubble as sb

DPR = app.primaryScreen().devicePixelRatio()
SCR_W, SCR_H = 1920, 1200
TEXT = "内存占到 92% 了，要不要清一清？"
PET = 136


def render_exact(px, max_w, padding, weight):
    """按参数精确渲染气泡，返回 (QPixmap, 宽, 高)。"""
    saved = (sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING, sb.TAIL_H, sb.RADIUS, sb.TAIL_W)
    sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING = px, max_w, padding
    sb.TAIL_H, sb.RADIUS, sb.TAIL_W = 12, 14, 18
    try:
        b = sb.SpeechBubble(idle_reader=lambda: 0.0)
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(px)
        f.setWeight(weight)
        b.setFont(f)
        b.text = TEXT
        lines, body = sb.SpeechBubble._body_size.__get__(b)(TEXT)
        b._lines = lines
        w, h = body.width(), body.height() + sb.TAIL_H
        b.resize(w, h)

        pm = QPixmap(w, h)
        pm.fill(QColor(0, 0, 0, 0))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 主体 + 尾巴（与产品 paintEvent 同参数）
        body_rect = QRectF(0.5, 0.5, w - 1.0, h - sb.TAIL_H - 1.0)
        path = QPainterPath()
        path.addRoundedRect(body_rect, sb.RADIUS, sb.RADIUS)
        cx = w / 2.0
        base_y = body_rect.bottom() - 1.0
        tail = QPainterPath()
        tail.moveTo(cx - sb.TAIL_W / 2.0, base_y)
        tail.lineTo(cx, base_y + sb.TAIL_H)
        tail.lineTo(cx + sb.TAIL_W / 2.0, base_y)
        tail.closeSubpath()
        path = path.united(tail)

        p.setPen(QPen(sb.BODY_BORDER, 1.0))
        p.setBrush(sb.BODY_BG)
        p.drawPath(path)

        # 文字（逐行，与产品一致）
        p.setPen(sb.TEXT_COLOR)
        fm = QFontMetrics(f)
        line_h = fm.lineSpacing()
        y = body_rect.top() + padding + fm.ascent()
        for line in lines:
            p.drawText(
                QRectF(body_rect.left() + padding, y - fm.ascent(),
                       body_rect.width() - 2 * padding, line_h),
                int(Qt.AlignLeft | Qt.AlignTop), line,
            )
            y += line_h
        p.end()
        b.dismiss()
        return pm, w, h, len(lines)
    finally:
        (sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING,
         sb.TAIL_H, sb.RADIUS, sb.TAIL_W) = saved


VARIANTS = [
    (18, 340, 14, QFont.Weight.Normal, "现状 v1.0.4"),
    (22, 400, 16, QFont.Weight.Medium, "方案 A（推荐）"),
    (26, 460, 16, QFont.Weight.DemiBold, "方案 B"),
]

rows = []
print("方案          字号 字重      逻辑px     设备px     占屏宽  占屏高  行数")
for px, max_w, pad, weight, name in VARIANTS:
    pm, w, h, n = render_exact(px, max_w, pad, weight)
    dw, dh = int(w * DPR), int(h * DPR)
    wn = {QFont.Weight.Normal: "Normal", QFont.Weight.Medium: "Medium",
          QFont.Weight.DemiBold: "DemiBold"}[weight]
    print("%-13s %4d %-9s %-10s %-10s %5.1f%%  %4.1f%%  %d" % (
        name, px, wn, "%dx%d" % (w, h), "%dx%d" % (dw, dh),
        dw / SCR_W * 100, dh / SCR_H * 100, n))
    rows.append((name, px, wn, pm, w, h, dw, dh))

# 拼图
pad_x = 28
label_h = 46
left_col = PET + pad_x + 10
max_w_pm = max(r[3].width() for r in rows)
canvas_w = pad_x + left_col + pad_x + max_w_pm + pad_x
canvas_h = pad_x + sum(max(PET, r[3].height()) + label_h for r in rows) + 10

canvas = QPixmap(canvas_w, canvas_h)
canvas.fill(QColor(236, 236, 240))
p = QPainter(canvas)
p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

title_f = QFont("Microsoft YaHei UI"); title_f.setBold(True); title_f.setPixelSize(16)
note_f = QFont("Microsoft YaHei UI"); note_f.setPixelSize(13)

y = pad_x
for name, px, wn, pm, w, h, dw, dh in rows:
    row_h = max(PET, h)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(130, 132, 140))
    p.drawRoundedRect(QRect(pad_x, y + (row_h - PET) // 2, PET, PET), 14, 14)
    p.setPen(QColor(255, 255, 255))
    p.setFont(note_f)
    p.drawText(QRect(pad_x, y + (row_h - PET) // 2, PET, PET),
               int(Qt.AlignmentFlag.AlignCenter), "桌宠\n136px")

    bx = pad_x + left_col
    p.drawPixmap(bx, y + (row_h - h) // 2, pm)

    p.setPen(QColor(24, 24, 30))
    p.setFont(title_f)
    p.drawText(bx, y + row_h + 20, "%s — %dpx / %s" % (name, px, wn))
    p.setPen(QColor(86, 86, 94))
    p.setFont(note_f)
    p.drawText(bx, y + row_h + 38,
               "气泡 %dx%d 逻辑 / %dx%d 设备　占屏宽 %.1f%%" % (
                   w, h, dw, dh, dw / SCR_W * 100))
    y += row_h + label_h

p.end()
out = os.path.join(ROOT, "tools", "_size_choices_v2.png")
canvas.save(out, "PNG")
print("\n对照图（精确渲染）: %s  %dx%d" % (out, canvas.width(), canvas.height()))
