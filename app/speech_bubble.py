"""桌宠说话气泡：吸附在桌宠头顶的一句话浮窗。

形态（v1.0.0）：
- 无边框 + 透明背景 + 置顶，**不抢焦点**（`WA_ShowWithoutActivating` + `WindowDoesNotAcceptFocus`），
  弹出时不打断用户正在打的字。
- 圆角矩形 + 小尾巴指向桌宠；桌面顶部放不下时自动翻到桌宠下方，尾巴朝上。
- 宽度按文字自适应，超过 `MAX_TEXT_WIDTH` 自动换行；气泡窗口最多显示 `MAX_LINES` 行，
  超出的行不截断，用鼠标滚轮在气泡内翻页看（v1.0.5）。
- 3~8 秒按字数淡出；鼠标悬停时暂停计时，鼠标移开再给 2.5 秒。
- 点击气泡 → emit `clicked(action)`，主程序据此打开对话（action 非空时预填提示词）。

本模块只负责"显示一段话"，不判断该不该说话——那是 `bubble_scheduler` 的事。
"""
from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from .idle_gate import read_idle_seconds

# 布局常量
#
# v1.0.4 修「气泡太小、字看不见」：原来字号 14px + 正文宽 240 是**双重偏小**——
# 14px 中文在 125% 缩放的屏上墨迹只有 ~17 设备像素（脚注级别），
# 而 240 宽又只够放 12 个汉字，一句普通的话就得折两行、被 MAX_LINES 截断。
# 现在按「正文」定位：18px 字 + 320 宽，一句 20 字以内的话能单行读完。
FONT_PX = 18          # 正文字号（逻辑像素，高 DPI 下 Qt 自动乘缩放比）
PADDING = 14          # 内边距（字号变大后同步放宽，否则字贴边）
# 340 这个数不是拍的：同一句「内存占到 92% 了，要不要清一清？」在
#   125% 缩放（DPR 1.25）下自然宽 282，100% 缩放（DPR 1.0）下要 324。
# 取 340 才能让两种缩放比例下都单行读完——按 320 会让 100% 缩放的机器折行。
MAX_TEXT_WIDTH = 340  # 正文最大宽度（约 18 个汉字一行）
MIN_BODY_WIDTH = 120  # 太窄看着不像话
TAIL_W = 16           # 尾巴宽
TAIL_H = 10           # 尾巴高
RADIUS = 12           # 圆角
EDGE_MARGIN = 8       # 距屏幕边缘最小留白
MAX_LINES = 3         # 屏幕窗口最多显示几行（超出的行用滚轮翻页看，不截断）

# v1.0.5：绘制区相对文字量出宽度的富余量。
# 存在的唯一理由是防「1px 舍入导致多折一行」——Qt 的 boundingRect 与 drawText
# 对像素对齐的处理不完全一致，宽度卡得太死时同一个字符串会量出一行、画出两行，
# 而高度是按量出来的行数算的，多出的那行就溢出到气泡外看不到。
TEXT_SLACK = 6

# v1.0.5 滚轮翻页：文字超过 MAX_LINES 行时不截断，改成气泡内翻页。
# 右侧留一条窄栏画 ▲/▼ 指示，让"还有更多内容"这件事可见。
SCROLL_HINT_PAD = 11   # 右侧指示栏宽度（从气泡右边缘算）
HINT_COLOR = QColor(150, 143, 200, 210)   # 指示三角，比正文暗，不抢注意力

# 停留时长：按字数给 3.2~8 秒
MIN_SHOW_MS = 3200
MAX_SHOW_MS = 8000
PER_CHAR_MS = 80
HOVER_LEAVE_MS = 2500
FADE_MS = 220

# v1.0.3「留到人回来」：气泡本来只在"人离开 idle_seconds 分钟以上"才允许说，
# 但旧实现说完 4 秒就淡出——人还没回到电脑前，话已经没了，等于永远看不到。
# 现在等人回来才计阅读时间：人不在就一直挂着，回来后再给 READ_DELAY_MS 读完。
RETURN_IDLE_SECONDS = 5.0    # 空闲掉到这个值以下 = 人回来了（正在动键鼠）
RETURN_POLL_MS = 2000        # 人不在时每 2 秒探一次
READ_DELAY_MS = 6000         # 人回来后至少给 6 秒看清楚再淡出
MAX_READ_MS = 14000          # 阅读时间上限（人回来后再长也不超过这个）
MAX_HOLD_MS = 30 * 60 * 1000  # 兜底：最长挂 30 分钟，避免挂一整夜

# 配色沿用项目既有暗色卡片风格（与 selection.py 同一套）
BODY_BG = QColor(47, 44, 61, 244)      # #2F2C3D
BODY_BORDER = QColor(81, 70, 184, 180)  # #5146B8
TEXT_COLOR = QColor(242, 240, 255)      # #F2F0FF


class SpeechBubble(QWidget):
    """一句话气泡。外部只需 `show_hint(pet_rect, text, action)`。"""

    clicked = Signal(str)   # action
    dismissed = Signal()

    def __init__(self, parent=None, idle_reader=None):
        super().__init__(parent)
        flags = (
            Qt.FramelessWindowHint
            | Qt.Tool
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(FONT_PX)
        self.setFont(font)

        self.text = ""
        self.action = ""
        self._wrapped = ""
        self._lines = []
        self._scroll = 0          # 当前顶部行号（滚轮翻页用）
        self._tail_down = True
        self._anchor = None       # 锚定的桌宠矩形（全局坐标），用于跟随
        self._press_pos = None
        self._tail_x = 0
        self._idle_reader = idle_reader or read_idle_seconds
        self._holding = False     # True = 人还没回来，气泡挂着不收

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._start_fade)

        # 人不在时每 RETURN_POLL_MS 探一次"回来没有"
        self._return_timer = QTimer(self)
        self._return_timer.setInterval(RETURN_POLL_MS)
        self._return_timer.timeout.connect(self._poll_return)

        # 兜底闹钟：挂太久也要收，免得一整夜挂在那儿
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._start_fade)

        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(FADE_MS)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.setEasingCurve(QEasingCurve.Type.InQuad)
        self._fade.finished.connect(self._on_faded)

        self.hide()

    # ---------------- 尺寸计算 ----------------
    def _wrap_lines(self, text, width):
        """把文字按像素宽度折成行列表。

        v1.0.5 的关键改动：**折行自己算，不再交给 Qt**。

        旧实现量尺寸用 `QFontMetrics.boundingRect(..., TextWordWrap)`，绘制用
        `QPainter.drawText(..., TextWordWrap)`。这两个 API 的折行判定并不完全一致
        （boundingRect 对边界更保守，同样宽度下会多折一行），于是出现
        「量出来 1 行、画成 2 行」——而气泡高度是按 1 行算的，第 2 行直接溢出到底边外，
        看起来就是「框小字大、上下被遮」。

        现在两边共用这一份折行结果：量尺寸数行数、绘制逐行画，物理上不可能不一致。
        """
        fm = QFontMetrics(self.font())
        raw = str(text or "")
        if not raw:
            return []
        lines = []
        cur = ""
        cur_w = 0.0
        for ch in raw:
            w = fm.horizontalAdvance(ch)
            if cur and cur_w + w > width:
                lines.append(cur)
                cur = ch
                cur_w = w
            else:
                cur += ch
                cur_w += w
        if cur:
            lines.append(cur)
        return lines

    def _metrics_text_rect(self, text):
        """返回 (全部折行结果, 文字块宽, 行数)。

        v1.0.5：**不再在这里截断**。原来的 `_truncate_lines` 把超过 MAX_LINES 的行
        直接砍掉补省略号，用户永远看不到后半句——而 AI 建议、热榜标题经常超过
        54 字（3 行上限）。现在全量保留，气泡只显示 MAX_LINES 行窗口，
        超出的部分用鼠标滚轮翻页看（见 `wheelEvent`）。

        宽度上限取 `MAX_TEXT_WIDTH`；实际文字宽取各行最宽的那行。
        """
        fm = QFontMetrics(self.font())
        lines = self._wrap_lines(text, MAX_TEXT_WIDTH)
        if not lines:
            return [], 0, 0
        text_w = max(fm.horizontalAdvance(ln) for ln in lines)
        return lines, text_w, len(lines)

    def _body_size(self, text):
        """算气泡主体尺寸。

        v1.0.5 修「字被上下裁掉」：旧实现用 `boundingRect` 量、`drawText` 画，
        两者折行判定不一致会多折一行，而高度按量出的行数算死 → 多出的行溢出被裁。
        现在量、画共用 `_wrap_lines` 的结果，行数天然一致。

        高度用 `lineSpacing * 可见行数 + 2*PADDING`：lineSpacing 已含 ascent+descent，
        比 boundingRect 的高度更可靠（后者对部分字号会少 1~2px，多行会累积）。

        v1.0.5 滚轮翻页：高度只按 **MAX_LINES 封顶**，不管文字折成多少行。
        完整行列表放在 `self._lines`，`self._scroll` 记录当前顶部行号，
        滚轮改 `_scroll` 就能翻页——气泡不会因为字多而长成一堵墙。
        """
        fm = QFontMetrics(self.font())
        lines, text_w, n = self._metrics_text_rect(text)
        visible = min(max(1, n), MAX_LINES)
        # v1.0.5：需要翻页时，气泡右侧要多让出一条指示栏，否则文字会压到 ▲/▼ 上。
        # 注意这里加的是**气泡整体宽度**，`MAX_TEXT_WIDTH` 那侧的折行宽度不变——
        # 若改成缩小折行宽度，行数会变多，反而把本来 3 行的内容撑成 4 行。
        hint_pad = SCROLL_HINT_PAD if n > MAX_LINES else 0
        width = max(MIN_BODY_WIDTH, min(MAX_TEXT_WIDTH, text_w + TEXT_SLACK) + 2 * PADDING) + hint_pad
        height = fm.lineSpacing() * visible + 2 * PADDING
        return lines, QSize(width, height)

    # ---------------- 显示 ----------------
    def show_hint(self, pet_rect, text, action="", auto_hide=True):
        """在桌宠上方显示一句话。pet_rect 是桌宠在全局坐标里的矩形。"""
        text = " ".join(str(text or "").split())
        if not text:
            return False
        self._fade.stop()
        self.text = text
        self.action = str(action or "")
        lines, body = self._body_size(text)
        self._lines = lines
        self._scroll = 0          # 每次显示都从头开始看
        # `_wrapped` 保留为「折行后的整串」：测试与旧调用方仍按字符串判断是否截断。
        self._wrapped = "".join(lines)
        self.resize(body.width(), body.height() + TAIL_H)
        self._anchor = QRect(pet_rect)
        self._place()
        self.setWindowOpacity(1.0)
        self.show()
        self.raise_()
        self.update()
        if auto_hide:
            self._arm_hide()
        return True

    def follow(self, pet_rect=None):
        """桌宠移动或缩放时跟着走；不可见时什么都不做。"""
        if pet_rect is not None:
            self._anchor = QRect(pet_rect)
        if not self.isVisible() or self._anchor is None:
            return
        self._place()

    def dismiss(self):
        """立即收起（换对话/退出时用）。"""
        self._hide_timer.stop()
        self._return_timer.stop()
        self._hold_timer.stop()
        self._holding = False
        self._fade.stop()
        if self.isVisible():
            self.hide()
            self.dismissed.emit()

    def is_showing(self):
        return self.isVisible()

    # ---------------- 定位 ----------------
    def _place(self):
        anchor = self._anchor
        if anchor is None:
            return
        screen = QApplication.screenAt(anchor.center()) or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        w, h = self.width(), self.height()
        # 优先放头顶：气泡底边略微压住桌宠顶部，尾巴正好贴上去。
        top = anchor.top() + 2 - h
        tail_down = True
        if top < avail.top() + EDGE_MARGIN:
            # 上面放不下 → 翻到下方，尾巴朝上。
            top = anchor.bottom() - 2
            tail_down = False
        self._tail_down = tail_down
        left = anchor.center().x() - w // 2
        left = max(avail.left() + EDGE_MARGIN, min(left, avail.right() - w - EDGE_MARGIN))
        top = max(avail.top() + EDGE_MARGIN, min(top, avail.bottom() - h - EDGE_MARGIN))
        # 尾巴尽量对准桌宠中心，但不越过圆角。
        tail_x = anchor.center().x() - left
        lo = RADIUS + TAIL_W
        hi = w - RADIUS - TAIL_W
        self._tail_x = max(lo, min(tail_x, hi)) if hi > lo else w // 2
        self.move(QPoint(left, top))

    # ---------------- 自动收起 ----------------
    def _arm_hide(self):
        """决定这条气泡怎么收。

        说话时机是「人离开 ≥ idle_seconds」，所以弹出来的那一刻人几乎必然不在。
        旧实现当场起一个 4 秒的收表 → 人还没回来就淡完了。现在分两种：
        - 人确实不在（空闲 ≥ RETURN_IDLE_SECONDS）→ 先挂着，等人回来再给阅读时间；
        - 人就在跟前（手动触发 / 空闲阈值设得很小）→ 照常按时长收。
        """
        self._hide_timer.stop()
        self._return_timer.stop()
        self._hold_timer.stop()

        idle = self._safe_idle()
        if idle is not None and idle >= RETURN_IDLE_SECONDS:
            self._holding = True
            self._return_timer.start()
            self._hold_timer.start(MAX_HOLD_MS)
            return
        self._holding = False
        self._start_reading()

    def _safe_idle(self):
        """读空闲秒数；测不出来返回 None（按"人在跟前"处理，宁可正常收起）。"""
        try:
            return self._idle_reader()
        except Exception:
            return None

    def _start_reading(self):
        """人已经回来 → 给足阅读时间再淡出。

        人回来后的阅读时间必须**长于**旧实现的 3.2~8 秒：说话时机是人刚离开过，
        回来时往往先扫一眼桌面，3 秒根本来不及看到。这里至少 READ_DELAY_MS。
        """
        shown = int(READ_DELAY_MS + len(self.text) * PER_CHAR_MS)
        self._hide_timer.start(max(READ_DELAY_MS, min(MAX_READ_MS, shown)))

    def _poll_return(self):
        """人不在时的轮询：一旦检测到键鼠活动，就切到"阅读倒计时"。"""
        if not self.isVisible() or not self._holding:
            self._return_timer.stop()
            return
        idle = self._safe_idle()
        if idle is None:
            # 测不出来就当人回来了，别无限期挂着。
            idle = 0.0
        if idle < RETURN_IDLE_SECONDS:
            self._holding = False
            self._return_timer.stop()
            self._hold_timer.stop()
            self._start_reading()

    def is_holding(self):
        """当前是否处于"等人回来"的挂起状态（供测试与排查）。"""
        return bool(self._holding and self.isVisible())

    def _release_hold(self):
        """有人明确在看（悬停 / 手动操作）→ 立刻退出挂起态。"""
        if self._holding:
            self._holding = False
            self._return_timer.stop()
            self._hold_timer.stop()

    def _start_fade(self):
        if not self.isVisible():
            return
        self._fade.stop()
        self._fade.setStartValue(float(self.windowOpacity()))
        self._fade.start()

    def _on_faded(self):
        self._return_timer.stop()
        self._hold_timer.stop()
        self._holding = False
        self.hide()
        self.setWindowOpacity(1.0)
        self.dismissed.emit()

    # ---------------- 交互 ----------------
    def enterEvent(self, event):
        super().enterEvent(event)
        # 鼠标停在气泡上时别收，等它看完。
        self._release_hold()
        self._hide_timer.stop()
        self._fade.stop()
        self.setWindowOpacity(1.0)

    def wheelEvent(self, event):
        """滚轮翻页：文字超过 MAX_LINES 行时，用它看完剩下的内容。

        为什么是滚轮而不是自动变高：说话时机是人刚回到电脑前，一条提醒如果
        长成一堵墙，反而会挡住他正在看的东西。滚轮是「想看才看」，成本最低。

        悬停本身已经停了收起计时（`enterEvent`），所以慢慢翻不会被半路收掉。
        """
        total = len(getattr(self, "_lines", None) or [])
        if total <= MAX_LINES:
            super().wheelEvent(event)
            return
        # 一格滚轮 = 一行；向上滚看前面，向下滚看后面。
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        step = -1 if delta > 0 else 1
        max_start = max(0, total - MAX_LINES)
        new_start = max(0, min(max_start, getattr(self, "_scroll", 0) + step))
        if new_start != getattr(self, "_scroll", 0):
            self._scroll = new_start
            self.update()
        event.accept()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self.isVisible():
            self._hide_timer.start(HOVER_LEAVE_MS)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            moved = (event.globalPosition().toPoint() - self._press_pos).manhattanLength()
            self._press_pos = None
            if moved < 5:
                action = self.action
                self.dismiss()
                self.clicked.emit(action)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def closeEvent(self, event):
        self._hide_timer.stop()
        self._return_timer.stop()
        self._hold_timer.stop()
        self._holding = False
        self._fade.stop()
        super().closeEvent(event)

    # ---------------- 绘制 ----------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        if self._tail_down:
            body = QRectF(0.5, 0.5, w - 1.0, h - TAIL_H - 1.0)
        else:
            body = QRectF(0.5, TAIL_H + 0.5, w - 1.0, h - TAIL_H - 1.0)

        path = QPainterPath()
        path.addRoundedRect(body, RADIUS, RADIUS)

        # 尾巴：与主体同色，靠圆角处融合。
        tail = QPainterPath()
        cx = float(self._tail_x)
        if self._tail_down:
            base_y = body.bottom() - 1.0
            tail.moveTo(cx - TAIL_W / 2.0, base_y)
            tail.lineTo(cx, base_y + TAIL_H)
            tail.lineTo(cx + TAIL_W / 2.0, base_y)
        else:
            base_y = body.top() + 1.0
            tail.moveTo(cx - TAIL_W / 2.0, base_y)
            tail.lineTo(cx, base_y - TAIL_H)
            tail.lineTo(cx + TAIL_W / 2.0, base_y)
        tail.closeSubpath()
        path = path.united(tail)

        painter.setPen(QPen(BODY_BORDER, 1.0))
        painter.setBrush(BODY_BG)
        painter.drawPath(path)

        painter.setPen(TEXT_COLOR)
        # v1.0.5：逐行画，不再交给 drawText 自己折行。
        # 折行结果来自 `_wrap_lines`（与量尺寸同一份），行高固定 lineSpacing，
        # 所以「画几行」和「留了几行的高度」永远对得上，不会再有多出的行溢出被裁。
        #
        # 滚轮翻页：只画 [_scroll, _scroll+MAX_LINES) 这一段窗口，
        # 完整行在 self._lines 里，滚轮改 _scroll 即可翻页。
        all_lines = getattr(self, "_lines", None) or [getattr(self, "_wrapped", self.text)]
        fm = QFontMetrics(self.font())
        line_h = fm.lineSpacing()
        total = len(all_lines)
        start = max(0, min(getattr(self, "_scroll", 0), max(0, total - MAX_LINES)))
        window = all_lines[start : start + MAX_LINES]
        # 有翻页指示时，文字区右侧要减去指示栏宽度，否则长行会压住 ▲/▼。
        hint_pad = SCROLL_HINT_PAD if total > MAX_LINES else 0
        text_w = body.width() - 2 * PADDING - hint_pad

        y = body.top() + PADDING + fm.ascent()
        for line in window:
            painter.drawText(
                QRectF(
                    body.left() + PADDING,
                    y - fm.ascent(),
                    text_w,
                    line_h,
                ),
                int(Qt.AlignLeft | Qt.AlignTop),
                line,
            )
            y += line_h

        # 还有未显示的行 → 在右侧画滚动指示（小三角 + 位置数字），
        # 让用户知道"上面/下面还有"，否则翻页功能等于不可发现。
        if total > MAX_LINES:
            self._paint_scroll_hint(painter, body, fm, start, total)
        painter.end()

    def _paint_scroll_hint(self, painter, body, fm, start, total):
        """右侧滚动指示：▲/▼ 表示还有更多，数字表示当前页。"""
        painter.save()
        painter.setPen(QPen(HINT_COLOR, 1.4))
        hint_f = QFont(self.font())
        hint_f.setPixelSize(max(8, int(fm.height() * 0.52)))
        painter.setFont(hint_f)

        has_above = start > 0
        has_below = start + MAX_LINES < total
        cx = body.right() - SCROLL_HINT_PAD
        top_y = body.top() + PADDING + 2
        bot_y = body.bottom() - PADDING - 2

        if has_above:
            painter.drawText(
                QRectF(cx - 10, top_y - 2, 20, 12),
                int(Qt.AlignCenter),
                "▲",
            )
        if has_below:
            painter.drawText(
                QRectF(cx - 10, bot_y - 10, 20, 12),
                int(Qt.AlignCenter),
                "▼",
            )
        painter.restore()


__all__ = ["SpeechBubble", "MAX_TEXT_WIDTH", "MAX_LINES"]
