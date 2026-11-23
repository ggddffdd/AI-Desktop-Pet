"""Read the current text selection without keeping it on the clipboard.

UI Automation is tried first.  If the foreground control does not expose a
TextPattern, a temporary Ctrl+C is used and every clipboard format is restored
afterwards.  The selected text is returned only to the caller; nothing is
written to disk.
"""
import ctypes
import time

from PySide6.QtCore import QByteArray, QMimeData
from PySide6.QtWidgets import QApplication

VK_CONTROL = 0x11
VK_C = 0x43
KEYEVENTF_KEYUP = 0x0002
MAX_SELECTION_CHARS = 5000


def _uia_selection():
    """Return the UIA TextPattern selection, or an empty string."""
    try:
        import uiautomation as auto
    except ImportError:
        return ""
    try:
        control = auto.GetFocusedControl()
        if control is None:
            return ""
        pattern = control.GetPattern(auto.PatternId.TextPattern)
        if pattern is None:
            return ""
        ranges = pattern.GetSelection() or []
        text = "\n".join(str(item.GetText(-1) or "") for item in ranges)
        return text.strip()
    except Exception:
        return ""


def _snapshot_clipboard():
    """Copy every current clipboard format into memory."""
    board = QApplication.clipboard()
    mime = board.mimeData()
    if mime is None:
        return None
    saved = {}
    for fmt in mime.formats():
        data = mime.data(fmt)
        if data is not None:
            saved[str(fmt)] = QByteArray(data)
    return saved


def _restore_clipboard(saved):
    board = QApplication.clipboard()
    if saved is None:
        board.clear()
        return
    mime = QMimeData()
    for fmt, data in saved.items():
        mime.setData(fmt, data)
    board.setMimeData(mime)


def _send_copy():
    user32 = ctypes.windll.user32
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_C, 0, 0, 0)
    user32.keybd_event(VK_C, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)


def _clipboard_selection():
    """Temporarily copy the foreground selection, then restore the clipboard."""
    saved = _snapshot_clipboard()
    board = QApplication.clipboard()
    old_text = board.text() or ""
    try:
        _send_copy()
        QApplication.processEvents()
        for _ in range(6):
            text = board.text() or ""
            if text and text != old_text:
                return text.strip()
            time.sleep(0.04)
            QApplication.processEvents()
        return ""
    finally:
        _restore_clipboard(saved)


def read_selected_text(limit=MAX_SELECTION_CHARS):
    """Return ``(text, source)`` for the current selection.

    Raises RuntimeError when both UIA and the clipboard fallback see nothing.
    """
    text = _uia_selection()
    source = "uia"
    if not text:
        text = _clipboard_selection()
        source = "clipboard"
    text = (text or "").strip()
    if not text:
        raise RuntimeError("没有读到选中文字；请先在目标应用中选中一段文字，再按 Ctrl+Alt+Space。")
    return text[:max(1, int(limit))], source
