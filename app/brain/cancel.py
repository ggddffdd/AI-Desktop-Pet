"""取消令牌与可重试判定（v0.56 S1 自 ai_client 拆出，逻辑未改）。"""
import threading


class CancelToken:
    """Cooperative cancellation shared by the chat panel and the worker."""

    def __init__(self):
        self._event = threading.Event()

    def cancel(self):
        self._event.set()

    def is_cancelled(self):
        return self._event.is_set()


class RequestCancelled(Exception):
    """Raised when the user cancels an in-flight streaming request."""


def _is_retryable_readonly_error(exc):
    """Only retry transient I/O failures, never validation or permission errors."""
    if isinstance(
        exc,
        (ValueError, PermissionError, FileNotFoundError, IsADirectoryError, NotADirectoryError),
    ):
        return False
    return isinstance(exc, (OSError, TimeoutError, ConnectionError))
