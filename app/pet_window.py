"""桌宠窗口：透明无边框、置顶、可拖动、可点击、可拖放文件、全局热键唤起。

这是"深度融合 Windows"的主界面：
- 无边框透明，趴在桌面上，不占任务栏
- 鼠标拖动移动位置
- 单击弹出功能菜单，双击打开对话
- 拖文件到身上 → 交给 AI 分析
- Ctrl+Alt+Q 全局唤起对话
"""
import ctypes
from ctypes import wintypes
import time

from PySide6.QtCore import Qt, QTimer, Signal, QSettings
from PySide6.QtGui import QCursor, QPainter
from PySide6.QtWidgets import QWidget, QMenu, QApplication

from . import hotkey, idle_gate, pet_timing, pet_sprite, pet_state, power
from .pet_sprite import draw, supports_animation
from .pet_sprite import reload_artwork as _reload_artwork
from . import skins

# nativeEvent 需要的 MSG 结构
class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt_x", wintypes.LONG),
        ("pt_y", wintypes.LONG),
    ]


class PetWindow(QWidget):
    chat_requested = Signal(str)
    region_requested = Signal()
    region_ocr_requested = Signal()
    panel_requested = Signal(int, int)  # 单击：请求弹出卡片面板，带屏幕坐标
    hotkey_pressed = Signal()
    selection_hotkey_pressed = Signal()
    interrupt_hotkey_pressed = Signal()  # 紧急刹车 Ctrl+Alt+End
    memory_requested = Signal()
    audit_requested = Signal()
    tasks_requested = Signal()
    settings_requested = Signal()
    undo_requested = Signal()
    projects_requested = Signal()
    file_dropped = Signal(list)
    quit_requested = Signal()
    moved = Signal()

    def __init__(self, config):
        super().__init__()
        self.config = config
        pet_cfg = config.get("pet", {})
        self.settings = QSettings("AI Desktop Pet", "Xiaoban")
        self.pet_size = int(self.settings.value("pet/size", pet_cfg.get("size", 136)))
        self.pet_size = max(104, min(208, self.pet_size))
        self.opacity = float(pet_cfg.get("opacity", 0.92))
        self.always_on_top = bool(pet_cfg.get("always_on_top", True))
        self.pet_name = pet_cfg.get("current", "xuegao")
        self.state = "idle"
        # v1.0.34：活动状态（独立于动画 state，用于徽标/边框色提示）。
        self.activity_state = "idle"
        # v1.0.35：done 状态定时回落 idle（只在这一处定时，不改动画定时器）。
        self._activity_done_timer = QTimer(self)
        self._activity_done_timer.setSingleShot(True)
        self._activity_done_timer.timeout.connect(self._clear_done_activity)
        self._happy_until = 0
        self._wave_until = 0
        self._last_active = 0
        self._has_wave = supports_animation(self.pet_name, "wave")
        self._has_sleep = supports_animation(self.pet_name, "sleep")
        self.blink = False
        self.t = 0
        self._drag_pos = None
        self._press_pos = None
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(QApplication.doubleClickInterval())
        self._click_timer.timeout.connect(self._on_click)

        self.setWindowTitle("AI Desktop Pet")
        flags = Qt.FramelessWindowHint | Qt.Tool
        if self.always_on_top:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowOpacity(self.opacity)
        self.setFixedSize(self.pet_size, self.pet_size)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        # 恢复上次位置；位置无效或首次运行时放在鼠标所在屏幕的右下角。
        start = self.settings.value("pet/pos")
        placed = False
        try:
            if start is not None and any(
                screen.availableGeometry().contains(start) for screen in QApplication.screens()
            ):
                self.move(start)
                placed = True
        except Exception:
            placed = False
        if not placed:
            screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            bounds = screen.availableGeometry()
            self.move(
                bounds.right() - self.pet_size - 40,
                bounds.bottom() - self.pet_size - 60,
            )

        self.setMouseTracking(True)

        # 动画定时器：呼吸、眨眼和交互姿态。
        # v1.0.29：不再固定 40 毫秒永不停——按系统空闲和电源状态降帧（见 pet_timing），
        # 隐藏时停表；动画相位按真实流逝时间换算，降帧后动作速度不变。
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self._last_frame_at = time.monotonic()
        self._power = power.PowerMonitor()
        self._movies_paused = False
        self.timer.start(pet_timing.ACTIVE_INTERVAL_MS)

        # 注册全局热键
        hk = config.get("system", {}).get("hotkey", "ctrl+alt+q")
        ok, msg = hotkey.register(self.winId(), hk)
        self.hotkey_str = hk
        self.hotkey_ok = ok
        self.hotkey_info = msg

        selection_preferred = str(config.get("system", {}).get(
            "selection_hotkey", "ctrl+alt+space"
        ) or "ctrl+alt+space").strip()
        selection_hk, selection_ok, selection_msg = hotkey.register_with_fallback(
            self.winId(),
            selection_preferred,
            "ctrl+alt+s",
            hotkey.SELECTION_HOTKEY_ID,
        )
        self.selection_hotkey_preferred = selection_preferred
        self.selection_hotkey_str = selection_hk
        self.selection_hotkey_ok = selection_ok
        self.selection_hotkey_info = selection_msg
        self.selection_hotkey_fallback = bool(
            selection_ok and selection_hk.lower() != selection_preferred.lower()
        )

        # 紧急刹车热键：Ctrl+Alt+End。固定组合，注册失败只记状态不阻塞启动。
        interrupt_hk, interrupt_ok, interrupt_msg = hotkey.register_with_fallback(
            self.winId(),
            "ctrl+alt+end",
            "ctrl+alt+pause",
            hotkey.INTERRUPT_HOTKEY_ID,
        )
        self.interrupt_hotkey_str = interrupt_hk
        self.interrupt_hotkey_ok = interrupt_ok
        self.interrupt_hotkey_info = interrupt_msg

    # ---------- 绘制 ----------
    def _tick(self):
        now = time.monotonic()
        elapsed = now - self._last_frame_at
        self._last_frame_at = now
        # 与旧实现「每 40 毫秒 self.t += 1」逐帧等价；降帧后每帧前进更多单位。
        self.t += pet_timing.animation_units(elapsed)
        # 每约 4 秒眨一次眼，持续 0.16 秒（仅 SVG 使用；GIF 自己眨眼）
        phase = self.t % 100
        self.blink = 96 <= phase <= 100
        if self.state == "happy" and self.t >= self._happy_until:
            self.state = "hover" if self.underMouse() else "idle"
        elif self.state == "wave" and self.t >= self._wave_until:
            self.state = "hover" if self.underMouse() else "idle"
        elif (self.state == "idle" and self._has_sleep
              and self.t - self._last_active >= 25 * 60 * 5):
            self.state = "sleep"
        self._apply_frame_rate()
        self.update()

    def _apply_frame_rate(self):
        """按空闲/电源/可见性调整下一帧的间隔；空闲或睡觉时暂停 GIF。"""
        interval = pet_timing.frame_interval_ms(
            idle_gate.read_idle_seconds(), self.state, self.isVisible(),
            self._power.on_battery(),
        )
        if interval <= 0:
            if self.timer.isActive():
                self.timer.stop()
            return
        if not self.timer.isActive():
            self.timer.start(interval)
        elif self.timer.interval() != interval:
            self.timer.setInterval(interval)
        paused = self.state == "sleep" or interval >= pet_timing.IDLE_INTERVAL_MS
        if paused != self._movies_paused:
            pet_sprite.set_paused(self.pet_name, paused)
            self._movies_paused = paused

    def showEvent(self, event):
        # 隐藏时停表；重新出现立刻恢复计时，避免动作卡在隐藏那一刻。
        super().showEvent(event)
        self._last_frame_at = time.monotonic()
        self._movies_paused = False
        pet_sprite.set_paused(self.pet_name, False)
        if not self.timer.isActive():
            self.timer.start(pet_timing.ACTIVE_INTERVAL_MS)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        draw(p, self.pet_size, self.state, self.blink, self.t, self.pet_name)
        try:
            self._paint_activity_badge(p)
        except Exception:
            pass
        p.end()

    def _clear_done_activity(self):
        """v1.0.35：done 的绿环到点自动回 idle（其他状态不碰）。"""
        if getattr(self, "activity_state", "idle") == "done":
            self.activity_state = "idle"
            self.update()

    def set_activity_state(self, state):
        """v1.0.34：设置桌宠活动状态（不改原有动画相位与降帧，只画徽标/边框色）。"""
        value = str(state or "idle")
        if value not in pet_state.ACTIVITY_STATES:
            value = "idle"
        if value == getattr(self, "activity_state", "idle"):
            return
        self.activity_state = value
        try:
            if value == "done":
                self._activity_done_timer.start(pet_state.DONE_HOLD_MS)
            else:
                self._activity_done_timer.stop()
        except Exception:
            pass
        self.update()

    def _paint_activity_badge(self, p):
        state = str(getattr(self, "activity_state", "idle") or "idle")
        if state == "idle":
            return
        pet_cfg = self.config.get("pet", {}) if isinstance(self.config, dict) else {}
        if not bool(pet_cfg.get("activity_states", True)):
            return
        color = pet_state.ACTIVITY_COLORS.get(state)
        if not color:
            return
        from PySide6.QtGui import QColor, QPen

        size = int(self.pet_size)
        p.save()
        pen = QPen(QColor(color[0], color[1], color[2], 220))
        pen.setWidth(3)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(3, 3, max(1, size - 6), max(1, size - 6))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color[0], color[1], color[2], 235))
        dot = max(10, size // 9)
        p.drawEllipse(size - dot - 6, size - dot - 6, dot, dot)
        p.restore()

    # ---------- 拖动 / 点击 ----------
    def mousePressEvent(self, event):
        self._last_active = self.t
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._press_pos = event.globalPosition().toPoint()
            self.state = "pressed"
            self.update()
            event.accept()

    def mouseMoveEvent(self, event):
        self._last_active = self.t
        if self.state == "sleep":
            self._wake_pet()
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event):
        self._last_active = self.t
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            moved = (event.globalPosition().toPoint() - self._press_pos).manhattanLength()
            if moved < 5:
                self._click_timer.start()
            elif self.state == "pressed":
                self.state = "idle"
        self._drag_pos = None
        self._press_pos = None
        self._save_pos()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.moved.emit()

    def enterEvent(self, event):
        super().enterEvent(event)
        self._last_active = self.t
        if self.state in ("idle", "sleep"):
            if self._has_wave:
                self.state = "wave"
                self._wave_until = self.t + 75
            else:
                self.state = "hover"

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self.state in ("hover", "pressed", "wave", "sleep") and self._drag_pos is None:
            self.state = "idle"

    def mouseDoubleClickEvent(self, event):
        self._last_active = self.t
        self._click_timer.stop()
        self._set_happy()
        self.chat_requested.emit("")
        event.accept()

    def wheelEvent(self, event):
        self._last_active = self.t
        delta = event.angleDelta().y()
        if not delta:
            event.ignore()
            return
        old_size = self.pet_size
        self.pet_size = max(104, min(208, old_size + (8 if delta > 0 else -8)))
        if self.pet_size != old_size:
            center = self.frameGeometry().center()
            self.setFixedSize(self.pet_size, self.pet_size)
            self.move(center.x() - self.pet_size // 2, center.y() - self.pet_size // 2)
            self.settings.setValue("pet/size", self.pet_size)
            self._save_pos()
            self.moved.emit()
        event.accept()

    def contextMenuEvent(self, event):
        self._last_active = self.t
        self._show_menu(event.globalPos())

    def _on_click(self):
        # 左键单击 = 摸摸交互（播放开心动画）；面板入口在右键菜单。
        self._play_happy()

    def _show_menu(self, pos):
        menu = QMenu(self)
        menu.addAction("🖥️  电脑管家面板", lambda: self.panel_requested.emit(
            self.mapToGlobal(self.rect().center()).x(),
            self.mapToGlobal(self.rect().center()).y(),
        ))
        menu.addAction("💬  AI 对话", lambda: self.chat_requested.emit(""))
        menu.addAction("📷  截屏问答", self.region_requested.emit)
        menu.addAction("🔎  截屏 OCR（本地）", self.region_ocr_requested.emit)
        menu.addAction("🐾  摸摸雪糕", self._play_happy)
        menu.addSeparator()
        menu.addAction("🧠  记忆", self.memory_requested.emit)
        menu.addAction("📁  项目", self.projects_requested.emit)
        menu.addAction("📋  操作审计", self.audit_requested.emit)
        menu.addAction("🗂️  任务记录", self.tasks_requested.emit)
        menu.addAction("⚙️  设置", self.settings_requested.emit)
        menu.addAction("↩️  撤销上次操作", self.undo_requested.emit)
        menu.addSeparator()
        menu.addAction("❌  退出", self.quit_requested.emit)
        menu.exec(pos)

    def _save_pos(self):
        try:
            self.settings.setValue("pet/pos", self.pos())
        except Exception:
            pass

    def apply_appearance(self, size=None, opacity=None, always_on_top=None):
        """Apply settings changes while the pet is running."""
        if size is not None:
            size = max(104, min(208, int(size)))
            if size != self.pet_size:
                center = self.frameGeometry().center()
                self.pet_size = size
                self.setFixedSize(size, size)
                self.move(center.x() - size // 2, center.y() - size // 2)
                self.settings.setValue("pet/size", size)
                self._save_pos()
                self.moved.emit()
        if opacity is not None:
            self.opacity = max(0.3, min(1.0, float(opacity)))
            self.setWindowOpacity(self.opacity)
        self.update()
        if always_on_top is not None and bool(always_on_top) != self.always_on_top:
            was_visible = self.isVisible()
            self.always_on_top = bool(always_on_top)
            self.setWindowFlag(Qt.WindowStaysOnTopHint, self.always_on_top)
            if was_visible:
                self.show()

    def apply_skin(self, name):
        """Switch the pet artwork at runtime; returns True on success."""
        if not skins.available(name):
            return False
        if name == self.pet_name:
            return True
        self.pet_name = name
        # Reset the cached artwork so the next paint loads the new pack.
        _reload_artwork(name)
        self._has_wave = supports_animation(self.pet_name, "wave")
        self._has_sleep = supports_animation(self.pet_name, "sleep")
        # A new skin may not have wave/sleep GIFs; end those states cleanly.
        self._wave_until = 0
        self._happy_until = 0
        if self.state in ("wave", "sleep"):
            self.state = "idle"
        self.update()
        return True

    def move_to_corner(self):
        """Move the pet to the bottom-right of the screen under the cursor."""
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if screen is None:
            return
        bounds = screen.availableGeometry()
        self.move(
            bounds.right() - self.pet_size - 40,
            bounds.bottom() - self.pet_size - 60,
        )
        self._save_pos()
        self.moved.emit()

    def apply_hotkey(self, hotkey_str):
        """Try a new global hotkey; restore the old one if registration fails."""
        hotkey_str = str(hotkey_str or "").strip()
        if not hotkey_str:
            return False, "热键不能为空"
        old = getattr(self, "hotkey_str", "")
        ok, msg = hotkey.register(self.winId(), hotkey_str)
        if ok:
            self.hotkey_str = hotkey_str
            self.hotkey_ok = True
            self.hotkey_info = msg
            return True, msg
        if old:
            hotkey.register(self.winId(), old)
        return False, msg

    def _play_happy(self):
        self._set_happy()

    def _set_happy(self):
        self._last_active = self.t
        self.state = "happy"
        self._happy_until = self.t + 65
        self.update()

    def _wake_pet(self):
        """Wake from sleep and, when available, play the greeting wave."""
        self._last_active = self.t
        if self._has_wave:
            self.state = "wave"
            self._wave_until = self.t + 75
        else:
            self.state = "hover" if self.underMouse() else "idle"

    # ---------- 拖放文件 ----------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()]
        if paths:
            self._last_active = self.t
            self._set_happy()
            self.file_dropped.emit(paths)

    # ---------- 全局热键 ----------
    def nativeEvent(self, eventType, message):
        if hotkey.is_windows_native_event(eventType) and ctypes.sizeof(MSG) >= 24:
            msg = MSG.from_address(int(message))
            if hotkey.is_hotkey_message(msg, hotkey.HOTKEY_ID):
                self.hotkey_pressed.emit()
                return True, 0
            if hotkey.is_hotkey_message(msg, hotkey.SELECTION_HOTKEY_ID):
                self.selection_hotkey_pressed.emit()
                return True, 0
            if hotkey.is_hotkey_message(msg, hotkey.INTERRUPT_HOTKEY_ID):
                self.interrupt_hotkey_pressed.emit()
                return True, 0
        return super().nativeEvent(eventType, message)

    def closeEvent(self, event):
        self._save_pos()
        hotkey.unregister(self.winId(), hotkey.HOTKEY_ID)
        hotkey.unregister(self.winId(), hotkey.SELECTION_HOTKEY_ID)
        hotkey.unregister(self.winId(), hotkey.INTERRUPT_HOTKEY_ID)
        super().closeEvent(event)
