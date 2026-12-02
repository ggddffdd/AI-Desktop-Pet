"""桌宠说话气泡：吸附在桌宠头顶的一句话浮窗。

形态（v1.0.0）：
- 无边框 + 透明背景 + 置顶，**不抢焦点**（`WA_ShowWithoutActivating` + `WindowDoesNotAcceptFocus`），
  弹出时不打断用户正在打的字。
- 圆角矩形 + 小尾巴指向桌宠；桌面顶部放不下时自动翻到桌宠下方，尾巴朝上。
- 宽度按文字自适应，超过 `MAX_TEXT_WIDTH` 自动换行，最多 `MAX_LINES` 行（超出截断）。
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
MAX_LINES = 3         # 最多三行，再多就截断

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
    def _metrics_text_rect(self, text):
        """按最大宽度算换行后的正文矩形；超行数就截断。"""
        fm = QFontMetrics(self.font())
        wrapped = str(text or "")
        max_h = fm.lineSpacing() * MAX_LINES
        rect = fm.boundingRect(
            QRect(0, 0, MAX_TEXT_WIDTH, 10000),
            int(Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignVCenter),
            wrapped,
        )
        if rect.height() <= max_h:
            return wrapped, rect
        # 逐字回退，找到"塞进 MAX_LINES 行"的最长前缀，再补省略号。
        keep = wrapped
        while keep and fm.boundingRect(
            QRect(0, 0, MAX_TEXT_WIDTH, 10000),
            int(Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignVCenter),
            keep + "…",
        ).height() > max_h:
            keep = keep[:-1]
        keep = keep.rstrip() + "…"
        rect = fm.boundingRect(
            QRect(0, 0, MAX_TEXT_WIDTH, 10000),
            int(Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignVCenter),
            keep,
        )
        return keep, rect

    def _body_size(self, text):
        fm = QFontMetrics(self.font())
        wrapped, rect = self._metrics_text_rect(text)
        width = max(MIN_BODY_WIDTH, min(MAX_TEXT_WIDTH, rect.width()) + 2 * PADDING)
        height = rect.height() + 2 * PADDING
        return wrapped, QSize(width, height)

    # ---------------- 显示 ----------------
    def show_hint(self, pet_rect, text, action="", auto_hide=True):
        """在桌宠上方显示一句话。pet_rect 是桌宠在全局坐标里的矩形。"""
        text = " ".join(str(text or "").split())
        if not text:
            return False
        self._fade.stop()
        self.text = text
        self.action = str(action or "")
        wrapped, body = self._body_size(text)
        self._wrapped = wrapped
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
        text_rect = QRectF(
            body.left() + PADDING,
            body.top() + PADDING,
            body.width() - 2 * PADDING,
            body.height() - 2 * PADDING,
        )
        painter.drawText(
            text_rect,
            int(Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignVCenter),
            getattr(self, "_wrapped", self.text),
        )
        painter.end()


__all__ = ["SpeechBubble", "MAX_TEXT_WIDTH", "MAX_LINES"]
