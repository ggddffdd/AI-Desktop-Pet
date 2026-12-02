"""给大哥挑尺寸：渲染 18/22/26 三档（含字重对比），拼成一张对照图。

每档都带 136px 桌宠做比例参照，并标注占屏比例。
"""
import os
import sys

os.environ.pop("QT_QPA_PLATFORM", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

import app.speech_bubble as sb

DPR = app.primaryScreen().devicePixelRatio()
SCR_W, SCR_H = 1920, 1200
TEXT = "内存占到 92% 了，要不要清一清？"
PET = 136

VARIANTS = [
    (18, 340, QFont.Weight.Normal, "现状 v1.0.4", "14→18，只大 27%，你觉得没变"),
    (22, 400, QFont.Weight.Medium, "方案 A（推荐）", "22px + 中等字重，浅字发虚感减弱"),
    (26, 460, QFont.Weight.DemiBold, "方案 B", "26px + 半粗，远看也清楚"),
    (22, 400, QFont.Weight.Normal, "对照：22px 不加粗", "验证字重到底有没有用"),
]


def render(px, max_w, weight):
    old = (sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING, sb.TAIL_W, sb.TAIL_H, sb.RADIUS)
    sb.FONT_PX, sb.MAX_TEXT_WIDTH = px, max_w
    sb.PADDING, sb.TAIL_W, sb.TAIL_H, sb.RADIUS = 16, 18, 12, 14
    try:
        b = sb.SpeechBubble(idle_reader=lambda: 0.0)
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(px)
        f.setWeight(weight)
        b.setFont(f)
        b.text = TEXT
        wrapped, body = b._body_size(TEXT)
        b._wrapped = wrapped
        b._tail_down = True
        b.resize(body.width(), body.height() + sb.TAIL_H)
        b._tail_x = b.width() // 2
        pm = b.grab()
        b.dismiss()
        return pm, body, wrapped
    finally:
        sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.PADDING, sb.TAIL_W, sb.TAIL_H, sb.RADIUS = old


rows = []
print("字号  字重      气泡(逻辑)   设备px      占屏宽  占屏高  折行")
for px, max_w, weight, name, note in VARIANTS:
    pm, body, wrapped = render(px, max_w, weight)
    h = body.height() + 12
    dw, dh = int(body.width() * DPR), int(h * DPR)
    wn = {QFont.Weight.Normal: "Normal", QFont.Weight.Medium: "Medium",
          QFont.Weight.DemiBold: "DemiBold"}[weight]
    print("%-4d  %-9s %-11s %-11s %5.1f%%  %4.1f%%  %s" % (
        px, wn, "%dx%d" % (body.width(), h), "%dx%d" % (dw, dh),
        dw / SCR_W * 100, dh / SCR_H * 100,
        "单行" if wrapped == TEXT else "折行"))
    rows.append((px, max_w, weight, name, note, pm, body, h))

# 画对照图
pad = 26
label_h = 54
left_col = PET + pad
max_bw = max(r[5].width() for r in rows)
canvas_w = pad + left_col + pad + max_bw + pad
canvas_h = pad + sum(max(PET, r[5].height()) + label_h for r in rows)

canvas = QPixmap(canvas_w, canvas_h)
canvas.fill(QColor(233, 233, 237))
p = QPainter(canvas)
p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

title_f = QFont("Microsoft YaHei UI"); title_f.setBold(True); title_f.setPixelSize(16)
note_f = QFont("Microsoft YaHei UI"); note_f.setPixelSize(13)

y = pad
for px, max_w, weight, name, note, pm, body, h in rows:
    row_h = max(PET, pm.height())
    # 桌宠参照
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(126, 128, 136))
    p.drawRoundedRect(QRect(pad, y + (row_h - PET) // 2, PET, PET), 14, 14)
    p.setPen(QColor(255, 255, 255))
    p.setFont(note_f)
    p.drawText(QRect(pad, y + (row_h - PET) // 2, PET, PET),
               int(Qt.AlignmentFlag.AlignCenter), "桌宠\n136px")
    # 气泡
    bx = pad + left_col
    p.drawPixmap(bx, y + (row_h - pm.height()) // 2, pm)
    # 标注
    p.setPen(QColor(28, 28, 34))
    p.setFont(title_f)
    wn = {QFont.Weight.Normal: "Normal", QFont.Weight.Medium: "Medium",
          QFont.Weight.DemiBold: "DemiBold"}[weight]
    p.drawText(bx, y + row_h + 20,
               "%s — %dpx / %s" % (name, px, wn))
    p.setPen(QColor(88, 88, 96))
    p.setFont(note_f)
    dw, dh = int(body.width() * DPR), int(h * DPR)
    p.drawText(bx, y + row_h + 40,
               "%s　设备 %dx%d　占屏宽 %.1f%%　%s" % (note, dw, dh, dw / SCR_W * 100,
                                                    "单行" if px >= 22 else "单行"))
    y += row_h + label_h

p.end()
out = os.path.join(ROOT, "tools", "_size_choices.png")
canvas.save(out, "PNG")
print("\n对照图: %s  %dx%d" % (out, canvas.width(), canvas.height()))
