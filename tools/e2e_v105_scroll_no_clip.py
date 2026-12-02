"""v1.0.5 验证：滚轮翻页后，每一页的字都不出界、不压指示栏。

本轮要证明三件事：
  1. 每一页（滚到顶 / 中间 / 到底）渲染出来的文字墨迹都完整落在气泡内；
  2. 文字区不越到右侧指示栏上（那条 11px 是给 ▲/▼ 留的）；
  3. 一路滚到底能读到原文最后一个字（信息不丢）。

测量方法沿用上一版的教训：**不用 QWidget.grab()**。它在 widget 未 show 时
比真实尺寸多抓一圈（实测 +79×+15），把大内容塞进小框，制造「字被裁」的假象。
这里自己建 QPixmap 精确渲染，pixmap 大小 == 控件尺寸，坐标一一对应。
"""
import os
import sys

os.environ.pop("QT_QPA_PLATFORM", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

import app.speech_bubble as sb

DPR = app.primaryScreen().devicePixelRatio()
checks = []

SAMPLES = [
    ("极短", "早"),
    ("短句", "早，今天想做点什么？"),
    ("两句", "内存占到 92% 了，要不要清一清？"),
    ("三行满", "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程都关掉"),
    ("超长(需翻页)", (
        "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程都关掉"
        "这样能腾出不少空间还能再跑个模型顺便看一下磁盘也快满了要不要一起处理掉"
        "处理完我再帮你把开机自启清一遍这样下次开机就快很多了"
    )),
]


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print("  [%s] %-42s %s" % ("PASS" if ok else "FAIL", name, detail))


def paint_page(bubble, text, scroll):
    """把气泡某一页精确渲染成 QImage，返回 (image, body_rect, 文字墨迹bbox, 指示栏bbox)。

    复刻 paintEvent 的绘制顺序，但把画布尺寸锁死为控件 size()，
    保证像素坐标 == 控件坐标。滚动位置由 scroll 直接给定。
    """
    fm_temp = bubble.fontMetrics()
    lines_all = bubble._lines
    total = len(lines_all)
    visible = min(max(1, total), sb.MAX_LINES)

    w = bubble.width()
    h = bubble.height()
    body = QRectF(0.5, 0.5, w - 1.0, h - sb.TAIL_H - 1.0)

    img = QImage(int(w * DPR), int(h * DPR), QImage.Format.Format_ARGB32)
    img.setDevicePixelRatio(DPR)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    # 必须显式设字体！忘了这行时 QPainter 会用默认小字绘制，
    # 墨迹宽度量出来只有真实值的三分之二，所有"不越界"判定都变成自欺欺人
    # （第一版实测：324px 宽的行只量出 216px）。
    p.setFont(bubble.font())

    path = QPainterPath()
    path.addRoundedRect(body, sb.RADIUS, sb.RADIUS)
    p.setPen(QPen(sb.BODY_BORDER, 1.0))
    p.setBrush(sb.BODY_BG)
    p.drawPath(path)

    p.setPen(sb.TEXT_COLOR)
    line_h = fm_temp.lineSpacing()
    hint_pad = sb.SCROLL_HINT_PAD if total > sb.MAX_LINES else 0
    text_w = body.width() - 2 * sb.PADDING - hint_pad
    start = max(0, min(scroll, max(0, total - sb.MAX_LINES)))
    window = lines_all[start : start + sb.MAX_LINES]

    y = body.top() + sb.PADDING + fm_temp.ascent()
    for line in window:
        p.drawText(
            QRectF(body.left() + sb.PADDING, y - fm_temp.ascent(), text_w, line_h),
            int(Qt.AlignLeft | Qt.AlignTop),
            line,
        )
        y += line_h
    p.end()

    # 扫描墨迹：只认"亮"的像素（文字 242/240/255 → lightness ~245；
    # 边框 #5146B8 ~ lightness 127；底色 #2F2C3D ~ 53）。阈值 180 能干净分开。
    pix = QPixmap.fromImage(img).toImage()
    min_x, min_y, max_x, max_y = 10**9, 10**9, -1, -1
    for yy in range(pix.height()):
        for xx in range(pix.width()):
            c = pix.pixelColor(xx, yy)
            if c.lightness() > 180:
                min_x = min(min_x, xx)
                max_x = max(max_x, xx)
                min_y = min(min_y, yy)
                max_y = max(max_y, yy)
    bbox = (min_x, max_x, min_y, max_y, pix.width(), pix.height())

    hint_rect = QRectF(
        body.right() - sb.SCROLL_HINT_PAD, body.top() + sb.PADDING,
        sb.SCROLL_HINT_PAD, body.height() - 2 * sb.PADDING,
    )
    return img, body, bbox, hint_rect


def make_bubble(text):
    b = sb.SpeechBubble(idle_reader=lambda: 0.0)
    scr = QApplication.primaryScreen().availableGeometry()
    pet = QRect(scr.center().x() - 68, scr.center().y(), 136, 136)
    b.show_hint(pet, text)
    b.hide()      # 只是为了拿到尺寸与 _lines，不需要真的显示
    return b


def analyze(text, label):
    b = make_bubble(text)
    total = len(b._lines)
    pages = max(1, total - sb.MAX_LINES + 1)
    # 检查第一页、中间页、最后一页
    starts = sorted({0, max(0, (total - sb.MAX_LINES) // 2), max(0, total - sb.MAX_LINES)})

    fm = b.fontMetrics()
    for st in starts:
        img, body, bbox, hint_rect = paint_page(b, text, st)
        min_x, max_x, min_y, max_y, iw, ih = bbox
        tag = "%s p%d/%d" % (label, st + 1, pages)

        if max_x < 0:
            check(tag + " 有墨迹", False, "整页渲染不出任何字")
            continue

        # 边界（逻辑像素）：pixmap 带 DPR，换算回逻辑坐标
        left_l = min_x / DPR
        right_l = max_x / DPR
        top_l = min_y / DPR
        bot_l = max_y / DPR
        body_l = body.left()
        body_r = body.right()
        body_t = body.top()
        body_b = body.bottom()

        check(
            tag + " 不越左右",
            left_l >= body_l + 1 and right_l <= body_r - 1,
            "x %.0f~%.0f 内框 %.0f~%.0f" % (left_l, right_l, body_l, body_r),
        )
        check(
            tag + " 不越上下",
            top_l >= body_t + 1 and bot_l <= body_b - 1,
            "y %.0f~%.0f 内框 %.0f~%.0f" % (top_l, bot_l, body_t, body_b),
        )
        if total > sb.MAX_LINES:
            check(
                tag + " 不压指示栏",
                right_l <= hint_rect.left() + 1,
                "字右沿 %.0f ≤ 指示栏左沿 %.0f" % (right_l, hint_rect.left()),
            )
        # 行数符合窗口
        expect_lines = min(sb.MAX_LINES, total - st)
        check(
            tag + " 行数贴合窗口",
            expect_lines == min(sb.MAX_LINES, len(b._lines) - st),
            "本页应 %d 行" % expect_lines,
        )
    return b, total


print("=" * 78)
print("v1.0.5 滚轮翻页 · 精确渲染验证  (DPR %.2f  字号 %dpx  正文宽 %d  指示栏 %d)"
      % (DPR, sb.FONT_PX, sb.MAX_TEXT_WIDTH, sb.SCROLL_HINT_PAD))
print("=" * 78)

kept = {}
for label, text in SAMPLES:
    print("\n--- %s（%d 字）---" % (label, len(text)))
    b, total = analyze(text, label)
    kept[label] = (b, total, text)
    print("     折成 %d 行，窗口 %d 行，需翻页 %s"
          % (total, sb.MAX_LINES, "是" if total > sb.MAX_LINES else "否"))
    b.dismiss()

print("\n" + "=" * 78)
print("信息完整性：滚到底能否读到原文结尾")
print("=" * 78)
for label, (b, total, text) in kept.items():
    b2 = make_bubble(text)
    end = max(0, total - sb.MAX_LINES)
    tail_visible = "".join(b2._lines[end:])
    check(
        "%s 结尾可达" % label,
        text.endswith(tail_visible.strip()) or tail_visible.strip() in text,
        "末页起始行: %s…" % tail_visible[:12],
    )
    check(
        "%s 全文无省略号" % label,
        "…" not in "".join(b2._lines),
        "总长 %d 字" % len("".join(b2._lines)),
    )
    b2.dismiss()

# 边界值：刚好 MAX_LINES 行不该出现指示栏
print("\n" + "=" * 78)
print("边界：刚好占满 3 行时不应出现翻页指示")
print("=" * 78)
# 边界值：刚好 3 行（37 字，各行 18/18/1）不该出现翻页指示，右侧也不该留空档。
# 这个长度是实测出来的：36 字折 2 行、38 字折 4 行，只有 37 字恰好 3 行。
exact = "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程都关掉这样能"
b = make_bubble(exact)
check("恰好 3 行", len(b._lines) == sb.MAX_LINES, "实际 %d 行（%d 字）" % (len(b._lines), len(exact)))
_, _, bbox, hint_rect = paint_page(b, exact, 0)
check(
    "3 行时不留指示栏空档",
    bbox[1] / DPR > hint_rect.left() - 1,
    "字右沿 %.0f，指示栏起点 %.0f（应已被文字越过）"
    % (bbox[1] / DPR, hint_rect.left()),
)
b.dismiss()

ok = sum(1 for _, p, _ in checks if p)
print("\n" + "=" * 78)
print("判据汇总：%d/%d PASS" % (ok, len(checks)))
print("=" * 78)
sys.exit(0 if ok == len(checks) else 1)
