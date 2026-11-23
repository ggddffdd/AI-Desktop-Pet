"""Detect a foreground full-screen app and hide the desktop pet while it runs.

The primary signal is Windows' shell notification state, which covers D3D games
and presentation mode. A rectangle/style fallback catches borderless and video
full-screen windows when the shell does not report them. The checker is
read-only and only observes the foreground window.
"""
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal

# SHQueryUserNotificationState values.
QUNS_RUNNING_D3D_FULL_SCREEN = 3
QUNS_PRESENTATION_MODE = 4

MONITOR_DEFAULTTONEAREST = 2
GWL_STYLE = -16
WS_CAPTION = 0x00C00000


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _shell_fullscreen():
    try:
        state = ctypes.c_int()
        result = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        return result == 0 and state.value in (
            QUNS_RUNNING_D3D_FULL_SCREEN,
            QUNS_PRESENTATION_MODE,
        )
    except Exception:
        return False


def _rect_covers(rect, bounds, tolerance=2):
    return (
        rect.left <= bounds.left + tolerance
        and rect.top <= bounds.top + tolerance
        and rect.right >= bounds.right - tolerance
        and rect.bottom >= bounds.bottom - tolerance
    )


def _foreground_fullscreen():
    """Conservative fallback for windows that cover a complete monitor."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd or hwnd == user32.GetShellWindow():
            return False
        buffer = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, buffer, len(buffer))
        if buffer.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
            return False
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return False
        monitor = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return False
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return False
        monitor_rect = info.rcMonitor
        if not _rect_covers(rect, monitor_rect):
            return False
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        # A normal maximized window stops at the work area (taskbar remains
        # visible), so covering the monitor is already a strong signal. Popup
        # windows without captions are additionally treated as full-screen.
        if not (style & WS_CAPTION):
            return True
        work = info.rcWork
        return not _rect_covers(rect, work, tolerance=8)
    except Exception:
        return False


def is_fullscreen_foreground():
    if not hasattr(ctypes, "windll"):
        return False
    return _shell_fullscreen() or _foreground_fullscreen()


class FullscreenWatcher(QObject):
    """Poll full-screen state and hide/restore the pet.

    ``enabled`` is persisted by the settings panel. The watcher never changes
    the pet's permanent position/visibility setting; it just hides it while a
    full-screen foreground window is active.
    """

    hidden_changed = Signal(bool)

    def __init__(self, pet, enabled=True, interval_ms=700, parent=None):
        super().__init__(parent)
        self.pet = pet
        self.enabled = bool(enabled)
        self.hidden = False
        self.timer = QTimer(self)
        self.timer.setInterval(max(250, int(interval_ms)))
        self.timer.timeout.connect(self._check)
        if self.enabled:
            self.timer.start()
            QTimer.singleShot(0, self._check)

    def set_enabled(self, enabled):
        enabled = bool(enabled)
        if enabled == self.enabled:
            return
        self.enabled = enabled
        if enabled:
            self.timer.start()
            self._check()
        else:
            self.timer.stop()
            self._restore()

    def _restore(self):
        if not self.hidden:
            return
        self.hidden = False
        try:
            self.pet.show()
            self.pet.raise_()
        except Exception:
            pass
        self.hidden_changed.emit(False)

    def _check(self):
        if not self.enabled:
            return
        try:
            fullscreen = is_fullscreen_foreground()
        except Exception:
            fullscreen = False
        if fullscreen and not self.hidden:
            self.hidden = True
            try:
                self.pet.hide()
            except Exception:
                pass
            self.hidden_changed.emit(True)
        elif not fullscreen and self.hidden:
            self._restore()

    def stop(self):
        self.timer.stop()
        self._restore()
