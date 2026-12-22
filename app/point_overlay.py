# -*- coding: utf-8 -*-
"""确认阶段「将要点这里」瞄准环覆盖层（v1.0.34）。

透明、置顶、鼠标穿透、不抢焦点的独立顶层窗口；位置只取动作参数里的屏幕
坐标，不改真实鼠标。它属于小伴自身进程的可见顶层窗口，``environment`` 的
截图掩蔽（按自身 pid 枚举可见窗口涂块）会把它盖掉，不会进入截图证据。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QPoint, QRect, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

_RING_RADIUS = 26
_PAD = 14
_LABEL_HEIGHT = 22
_AMBER = (255, 176, 32)
_DEFAULT_DURATION_MS = 2500


def _screen_specs(screens=None):
    """[(left, top, width, height, dpr), ...]：各屏的 Qt 逻辑矩形与缩放。"""
    try:
        source = QGuiApplication.screens() if screens is None else screens
        specs = []
        for screen in source:
            geo = screen.geometry()
            specs.append((geo.left(), geo.top(), geo.width(), geo.height(),
                          float(screen.devicePixelRatio() or 1.0)))
        return specs
    except Exception:
        return []


def _screen_logical_coords(x, y, w, h, specs):
    """物理屏幕像素 → Qt 逻辑像素（纯函数）。

    specs 为 ``_screen_specs()`` 的返回值。按 x/dpr、y/dpr 落在哪块屏的逻辑
    矩形里选屏；都不在时退回第一块屏的 dpr（缺省 1.0）。宽高按同一 dpr 换算。
    """
    chosen = None
    for left, top, width, height, dpr in specs or []:
        try:
            dpr = float(dpr or 1.0)
        except Exception:
            dpr = 1.0
        if dpr <= 0:
            dpr = 1.0
        lx, ly = int(round(x / dpr)), int(round(y / dpr))
        if left <= lx < left + width and top <= ly < top + height:
            chosen = (lx, ly, dpr)
            break
    if chosen is None:
        dpr = 1.0
        if specs:
            try:
                dpr = float(specs[0][4] or 1.0) or 1.0
            except Exception:
                dpr = 1.0
        chosen = (int(round(x / dpr)), int(round(y / dpr)), dpr)
    lx, ly, dpr = chosen
    return lx, ly, int(round(w / dpr)), int(round(h / dpr))


def _map_on_monitor(x, y, w, h, monitor_origin, screen_origin, dpr):
    """把某块显示器物理矩形内的物理坐标映射为 Qt 逻辑坐标（纯函数）。

    v1.0.41：多屏混合 DPI 时各屏缩放不同，不能全局 x/dpr；先按所属显示器的物理
    起点与 Qt 逻辑起点做偏移，再按该屏 dpr 换算。
    monitor_origin = (left, top) 物理像素；screen_origin = (left, top) Qt 逻辑像素。
    """
    try:
        dpr = float(dpr or 1.0)
    except Exception:
        dpr = 1.0
    if dpr <= 0:
        dpr = 1.0
    mleft, mtop = int(monitor_origin[0]), int(monitor_origin[1])
    sleft, stop = int(screen_origin[0]), int(screen_origin[1])
    lx = sleft + int(round((x - mleft) / dpr))
    ly = stop + int(round((y - mtop) / dpr))
    lw = int(round(w / dpr))
    lh = int(round(h / dpr))
    return lx, ly, lw, lh


def _physical_to_logical(x, y, w=0, h=0):
    """物理屏幕像素 → Qt 逻辑坐标：优先 Win32 显示器物理矩形 + Qt 屏名匹配。

    失败（非 Windows / 匹配不到）时退回 `_screen_logical_coords` 的按屏 dpr 估计。
    """
    try:
        import win32api

        monitor = win32api.MonitorFromPoint((int(x), int(y)), 2)  # 最近显示器
        info = win32api.GetMonitorInfo(monitor)
        phys = info.get("Monitor")
        device = str(info.get("Device") or "").lower()
        screens = list(QGuiApplication.screens())
        target = None
        for screen in screens:
            try:
                if str(screen.name()).lower() == device:
                    target = screen
                    break
            except Exception:
                pass
        if target is None and screens:
            target = QGuiApplication.primaryScreen() or screens[0]
        if target is not None and phys:
            geo = target.geometry()
            return _map_on_monitor(
                int(x), int(y), max(0, int(w or 0)), max(0, int(h or 0)),
                (phys[0], phys[1]), (geo.left(), geo.top()),
                float(target.devicePixelRatio() or 1.0),
            )
    except Exception:
        pass
    return _screen_logical_coords(
        int(x), int(y), max(0, int(w or 0)), max(0, int(h or 0)), _screen_specs()
    )


class PointOverlay(QWidget):
    """透明置顶的瞄准环：``show_target(x, y, w=0, h=0, label, duration_ms)``。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._label = ""
        self._target = QRect()
        self._mode = "target"
        self._numbers = []
        self._fade = None
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._begin_hide)

    # ---------- 对外接口 ----------
    def show_target(self, x, y, w=0, h=0, label="将要点这里", duration_ms=_DEFAULT_DURATION_MS):
        """在屏幕坐标 (x, y) 处显示瞄准环；w/h>0 画矩形框，否则画圆环。

        v1.0.36：传入的是 Win32 物理像素（动作参数），Qt 窗口/绘制坐标是设备
        无关像素；先换算再定位，否则 125% 缩放下环会画偏（真机补验发现）。
        v1.0.41：多屏混合 DPI 改由 `_physical_to_logical` 按所属显示器物理矩形 +
        Qt 逻辑起点/该屏 dpr 映射。
        """
        try:
            x, y, w, h = int(x), int(y), max(0, int(w or 0)), max(0, int(h or 0))
            x, y, w, h = _physical_to_logical(x, y, w, h)
            box, target = self._target_geometry(x, y, w, h)
            screen = QGuiApplication.screenAt(QPoint(x, y)) or QGuiApplication.primaryScreen()
            if screen is not None:
                bounds = screen.availableGeometry()
                if box.width() <= bounds.width():
                    if box.left() < bounds.left():
                        box.moveLeft(bounds.left())
                    elif box.right() > bounds.right():
                        box.moveRight(bounds.right())
                if box.height() <= bounds.height():
                    if box.top() < bounds.top():
                        box.moveTop(bounds.top())
                    elif box.bottom() > bounds.bottom():
                        box.moveBottom(bounds.bottom())
            self.setGeometry(box)
            self._label = str(label or "")
            self._target = target
            self._mode = "target"
            self._numbers = []
            self.setWindowOpacity(0.0)
            self.show()
            self.raise_()
            self._fade_to(1.0, 120)
            self._hide_timer.start(max(50, int(duration_ms or _DEFAULT_DURATION_MS)))
            return True
        except Exception:
            return False

    def show_numbers(self, items, duration_ms=20000):
        """v1.0.43：给多个控件画编号徽标（items：``[{"n": 1, "rect": [l,t,r,b]}, ...]`` 物理像素）。"""
        try:
            entries = []
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                rect = item.get("rect")
                if not (isinstance(rect, (list, tuple)) and len(rect) == 4):
                    continue
                left, top, right, bottom = (int(v) for v in rect)
                if right <= left or bottom <= top:
                    continue
                lx, ly, lw, lh = _physical_to_logical(left, top, right - left, bottom - top)
                entries.append((int(item.get("n") or 0), QRect(lx, ly, max(1, lw), max(1, lh))))
            if not entries:
                return False
            union = QRect(entries[0][1])
            for _n, rect in entries[1:]:
                union = union.united(rect)
            self.setGeometry(union.adjusted(-10, -10, 10, 10))
            self._mode = "numbers"
            self._numbers = entries
            self._label = ""
            self.setWindowOpacity(0.0)
            self.show()
            self.raise_()
            self._fade_to(1.0, 120)
            self._hide_timer.start(max(50, int(duration_ms or 20000)))
            return True
        except Exception:
            return False

    def hide_numbers(self):
        """v1.0.43：立即收起编号（「隐藏编号」/ 切窗口失效）。"""
        try:
            self._hide_timer.stop()
            self._stop_fade()
            self._numbers = []
            self._mode = "target"
            self.hide()
        except Exception:
            pass

    def hide_overlay(self):
        """立即收起（确认/取消/超时/异常都走这里；幂等）。"""
        try:
            self._hide_timer.stop()
            self._stop_fade()
            self._numbers = []
            self._mode = "target"
            self.hide()
        except Exception:
            pass

    # ---------- 内部 ----------
    def _target_geometry(self, x, y, w, h):
        if w > 0 and h > 0:
            box = QRect(x - _PAD, y - _PAD - _LABEL_HEIGHT,
                        w + 2 * _PAD, h + 2 * _PAD + _LABEL_HEIGHT)
            target = QRect(x, y, w, h)
        else:
            radius = _RING_RADIUS
            box = QRect(x - radius - _PAD, y - radius - _PAD - _LABEL_HEIGHT,
                        (radius + _PAD) * 2, (radius + _PAD) * 2 + _LABEL_HEIGHT)
            target = QRect(x - radius, y - radius, radius * 2, radius * 2)
        return box, target

    def _stop_fade(self):
        if self._fade is not None:
            try:
                self._fade.stop()
            except Exception:
                pass
            self._fade = None

    def _fade_to(self, target, ms, on_done=None):
        self._stop_fade()
        try:
            anim = QVariantAnimation(self)
            anim.setStartValue(float(self.windowOpacity()))
            anim.setEndValue(float(target))
            anim.setDuration(max(1, int(ms)))
            anim.valueChanged.connect(lambda value: self.setWindowOpacity(float(value)))
            if on_done is not None:
                anim.finished.connect(on_done)
            self._fade = anim
            anim.start()
        except Exception:
            self.setWindowOpacity(float(target))
            if on_done is not None:
                on_done()

    def _begin_hide(self):
        # 停留结束：300ms 淡出后隐藏（不抢焦点、不影响确认框）。
        self._fade_to(0.0, 300, self._finish_hide)

    def _finish_hide(self):
        self._numbers = []
        self._mode = "target"
        self.hide()

    def _paint_numbers(self, painter):
        pen = QPen(QColor(_AMBER[0], _AMBER[1], _AMBER[2], 200))
        pen.setWidth(2)
        fill = QColor(_AMBER[0], _AMBER[1], _AMBER[2], 28)
        font = painter.font()
        font.setBold(True)
        font.setPixelSize(13)
        painter.setFont(font)
        for number, rect in self._numbers:
            local = rect.translated(-self.x(), -self.y())
            painter.setPen(pen)
            painter.setBrush(fill)
            painter.drawRoundedRect(local, 6, 6)
            badge = 20
            bx = local.left()
            by = local.top() - badge - 2
            if by < 0:
                by = local.top() + 2
            badge_rect = QRect(bx, by, badge, badge)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(_AMBER[0], _AMBER[1], _AMBER[2], 245))
            painter.drawEllipse(badge_rect)
            painter.setPen(QColor(30, 24, 10, 255))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, str(number))

    def paintEvent(self, event):
        try:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if self._mode == "numbers" and self._numbers:
                self._paint_numbers(painter)
                painter.end()
                return
            pen = QPen(QColor(_AMBER[0], _AMBER[1], _AMBER[2], 235))
            pen.setWidth(3)
            painter.setPen(pen)
            painter.setBrush(QColor(_AMBER[0], _AMBER[1], _AMBER[2], 36))
            local = self._target.translated(-self.x(), -self.y())
            if local.width() > 2 * _RING_RADIUS + 2 or local.height() > 2 * _RING_RADIUS + 2:
                painter.drawRoundedRect(local, 8, 8)
            else:
                painter.drawEllipse(local)
            if self._label:
                painter.setPen(QColor(_AMBER[0], _AMBER[1], _AMBER[2], 245))
                font = painter.font()
                font.setBold(True)
                painter.setFont(font)
                label_rect = QRect(0, 0, self.width(), _LABEL_HEIGHT)
                painter.drawText(label_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                                 self._label)
            painter.end()
        except Exception:
            pass
