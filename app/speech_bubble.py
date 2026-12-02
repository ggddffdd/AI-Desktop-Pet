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

# 布局常量
PADDING = 12          # 内边距
MAX_TEXT_WIDTH = 240  # 正文最大宽度（约 12~14 个汉字一行）
MIN_BODY_WIDTH = 96   # 太窄看着不像话
TAIL_W = 14           # 尾巴宽
TAIL_H = 8            # 尾巴高
RADIUS = 10           # 圆角
EDGE_MARGIN = 8       # 距屏幕边缘最小留白
MAX_LINES = 3         # 最多三行，再多就截断

# 停留时长：按字数给 3.2~8 秒
MIN_SHOW_MS = 3200
MAX_SHOW_MS = 8000
PER_CHAR_MS = 80
HOVER_LEAVE_MS = 2500
FADE_MS = 220

# 配色沿用项目既有暗色卡片风格（与 selection.py 同一套）
BODY_BG = QColor(47, 44, 61, 244)      # #2F2C3D
BODY_BORDER = QColor(81, 70, 184, 180)  # #5146B8
TEXT_COLOR = QColor(242, 240, 255)      # #F2F0FF


class SpeechBubble(QWidget):
    """一句话气泡。外部只需 `show_hint(pet_rect, text, action)`。"""

    clicked = Signal(str)   # action
    dismissed = Signal()

    def __init__(self, parent=None):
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

        font = QFont("Microsoft YaHei UI", 10)
        font.setPixelSize(14)
        self.setFont(font)

        self.text = ""
        self.action = ""
        self._tail_down = True
        self._anchor = None       # 锚定的桌宠矩形（全局坐标），用于跟随
        self._press_pos = None
        self._tail_x = 0

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._start_fade)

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
        shown = int(MIN_SHOW_MS + len(self.text) * PER_CHAR_MS)
        self._hide_timer.start(max(MIN_SHOW_MS, min(MAX_SHOW_MS, shown)))

    def _start_fade(self):
        if not self.isVisible():
            return
        self._fade.stop()
        self._fade.setStartValue(float(self.windowOpacity()))
        self._fade.start()

    def _on_faded(self):
        self.hide()
        self.setWindowOpacity(1.0)
        self.dismissed.emit()

    # ---------------- 交互 ----------------
    def enterEvent(self, event):
        super().enterEvent(event)
        # 鼠标停在气泡上时别收，等它看完。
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
