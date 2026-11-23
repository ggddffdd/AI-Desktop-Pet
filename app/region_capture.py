"""In-memory screen-region capture for the vision Q&A entry point.

The screenshot is captured before the selector is shown, cropped in memory and
encoded as a data URL.  Nothing is written to disk.  The selector covers one
screen at a time: by default the screen under the mouse cursor, with the
primary screen as a fallback.  A selection cannot span two monitors.
"""
import base64

from PySide6.QtCore import QBuffer, QIODevice, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

MIN_REGION = 8
MAX_IMAGE_SIDE = 1600


def image_to_data_url(image, max_side=MAX_IMAGE_SIDE):
    """Encode a QImage as a bounded JPEG data URL without touching the disk."""
    if image is None or image.isNull():
        raise ValueError("截图区域为空")
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    if max(image.width(), image.height()) > max_side:
        image = image.scaled(
            max_side,
            max_side,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise RuntimeError("无法创建内存截图缓冲区")
    try:
        if not image.save(buffer, "JPEG", 85):
            raise RuntimeError("无法编码截图")
        raw = bytes(buffer.data())
    finally:
        buffer.close()
    if not raw:
        raise RuntimeError("截图编码结果为空")
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def crop_data_url(pixmap, rect, device_ratio=1.0):
    """Crop a QPixmap with logical coordinates and return a JPEG data URL."""
    if pixmap is None or pixmap.isNull():
        raise ValueError("没有可用的屏幕截图")
    if isinstance(rect, (tuple, list)) and len(rect) == 4:
        rect = QRect(*[int(v) for v in rect])
    else:
        rect = QRect(rect)
    rect = rect.normalized()
    if rect.width() < MIN_REGION or rect.height() < MIN_REGION:
        raise ValueError("选区太小")
    ratio = float(device_ratio or 1.0)
    source = QRect(
        int(round(rect.x() * ratio)),
        int(round(rect.y() * ratio)),
        int(round(rect.width() * ratio)),
        int(round(rect.height() * ratio)),
    ).intersected(pixmap.rect())
    if source.width() < MIN_REGION or source.height() < MIN_REGION:
        raise ValueError("选区超出屏幕范围")
    return image_to_data_url(pixmap.copy(source).toImage())


class RegionSelector(QWidget):
    """One-screen drag-to-select overlay; emits a JPEG data URL."""

    selected = Signal(str)
    cancelled = Signal()

    def __init__(self, parent=None, screen=None):
        super().__init__(None)
        screen = (
            screen
            or QGuiApplication.screenAt(QCursor.pos())
            or QGuiApplication.primaryScreen()
        )
        if screen is None:
            raise RuntimeError("没有可用的屏幕")
        self._screen = screen
        self._pixmap = screen.grabWindow(0)
        if self._pixmap.isNull():
            raise RuntimeError("无法截取屏幕")
        self._ratio = float(self._pixmap.devicePixelRatio() or 1.0)
        self._start = None
        self._current = None
        self._done = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setGeometry(screen.geometry())
        self.setWindowTitle("小伴 · 框选区域")

    def _selection(self):
        if self._start is None or self._current is None:
            return QRect()
        return QRect(self._start, self._current).normalized().intersected(self.rect())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self._pixmap, self._pixmap.rect())
        painter.fillRect(self.rect(), QColor(0, 0, 0, 115))
        rect = self._selection()
        if rect.width() > 0 and rect.height() > 0:
            source = QRect(
                int(round(rect.x() * self._ratio)),
                int(round(rect.y() * self._ratio)),
                int(round(rect.width() * self._ratio)),
                int(round(rect.height() * self._ratio)),
            ).intersected(self._pixmap.rect())
            painter.drawPixmap(rect, self._pixmap, source)
            painter.setPen(QPen(QColor("#7C6AFF"), 2))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._cancel()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            self._start = point
            self._current = QPoint(point)
            self.update()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._start is not None:
            self._current = event.position().toPoint()
            self.update()
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._start is None:
            return
        self._current = event.position().toPoint()
        rect = self._selection()
        if rect.width() < MIN_REGION or rect.height() < MIN_REGION:
            self._cancel()
            return
        try:
            data_url = crop_data_url(self._pixmap, rect, self._ratio)
        except Exception:
            self._cancel()
            return
        self._done = True
        self.selected.emit(data_url)
        self.close()
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            return
        super().keyPressEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self.grabKeyboard()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def closeEvent(self, event):
        try:
            self.releaseKeyboard()
        except Exception:
            pass
        if not self._done:
            self._done = True
            self.cancelled.emit()
        super().closeEvent(event)

    def _cancel(self):
        if self._done:
            return
        self._done = True
        self.cancelled.emit()
        self.close()
