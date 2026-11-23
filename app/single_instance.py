"""单实例与本地命令行 IPC。

第一个进程监听一个 QLocalServer；后续启动的进程把 argv 以 JSON 发给它，然后退出。
只转发 UI 请求和文件路径，不执行命令，也不把参数当作系统指令。

Windows 上 QLocalServer 底层是命名管道；用用户名哈希隔离不同账户。
"""
import hashlib
import json
import os
import time

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

MAX_MESSAGE_BYTES = 64 * 1024


def server_key():
    """A stable per-user local pipe name."""
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    digest = hashlib.sha1(user.encode("utf-8", "ignore")).hexdigest()[:12]
    return f"AI-Desktop-Pet-{digest}"


def default_lock_path():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or os.path.expanduser("~")
    return os.path.join(base, "AI-Desktop-Pet", "instance.lock")


def build_payload(argv, cwd=None):
    """Serialize command-line arguments for the primary instance."""
    return {
        "args": [str(arg) for arg in (argv or [])],
        "cwd": os.path.abspath(cwd or os.getcwd()),
    }


class SingleInstance(QObject):
    """Primary-instance IPC server plus a one-shot client for later launches."""

    message_received = Signal(dict)

    def __init__(self, key=None, lock_path=None, parent=None):
        super().__init__(parent)
        self.key = key or server_key()
        self._lock_path = lock_path or default_lock_path()
        self._lock = None
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._accept)
        self._buffers = {}

    def acquire(self, payload, attempts=5):
        """Become the primary instance, or forward payload and return False.

        QLocalServer on Windows can allow two listeners with the same pipe name,
        so a lock file, not listen() failure, is the single-instance authority.
        """
        os.makedirs(os.path.dirname(self._lock_path), exist_ok=True)
        if self._lock is None:
            self._lock = QLockFile(self._lock_path)
            self._lock.setStaleLockTime(10_000)
        if self._lock.tryLock(0):
            try:
                QLocalServer.removeServer(self.key)
                if not self._server.listen(self.key):
                    raise RuntimeError(f"无法监听本地 IPC：{self._server.errorString()}")
                return True
            except Exception:
                self._lock.unlock()
                raise

        # A live primary may still be starting its event loop. Retry forwarding
        # before assuming the lock is stale.
        for _ in range(attempts):
            if self.forward(payload, timeout_ms=1500):
                return False
            time.sleep(0.2)

        # The lock holder crashed before it could listen. Only take over if the
        # lock is actually stale; otherwise report a real connection failure.
        if self._lock.removeStaleLockFile() and self._lock.tryLock(0):
            try:
                QLocalServer.removeServer(self.key)
                if self._server.listen(self.key):
                    return True
            except Exception:
                pass
            self._lock.unlock()
        raise RuntimeError("检测到另一个小伴实例，但无法连接到它。请稍后重试。")

    def forward(self, payload, timeout_ms=500):
        """Send one JSON line to the primary instance. No UI is created here."""
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        if len(data) > MAX_MESSAGE_BYTES:
            raise ValueError("启动参数过长")
        socket = QLocalSocket(self)
        socket.connectToServer(self.key)
        if not socket.waitForConnected(timeout_ms):
            socket.abort()
            socket.deleteLater()
            return False
        try:
            if socket.write(data) != len(data):
                socket.abort()
                return False
            socket.flush()
            if not socket.waitForBytesWritten(timeout_ms):
                socket.abort()
                return False
            socket.disconnectFromServer()
            if socket.state() != QLocalSocket.LocalSocketState.UnconnectedState:
                socket.waitForDisconnected(timeout_ms)
            return True
        finally:
            socket.deleteLater()

    def close(self):
        self._server.close()
        QLocalServer.removeServer(self.key)
        if self._lock is not None:
            self._lock.unlock()
            self._lock = None
        for socket in list(self._buffers):
            try:
                socket.abort()
                socket.deleteLater()
            except Exception:
                pass
        self._buffers.clear()

    # ---------- server side ----------
    def _accept(self):
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:
                continue
            self._buffers[socket] = bytearray()
            socket.readyRead.connect(lambda s=socket: self._read(s))
            socket.disconnected.connect(lambda s=socket: self._finish(s))
            socket.errorOccurred.connect(lambda _error, s=socket: self._finish(s))
            if socket.bytesAvailable():
                self._read(socket)

    def _read(self, socket):
        buffer = self._buffers.get(socket)
        if buffer is None:
            return
        buffer.extend(bytes(socket.readAll()))
        if len(buffer) > MAX_MESSAGE_BYTES:
            self._finish(socket, drop=True)
            return
        while b"\n" in buffer:
            line, _, remainder = buffer.partition(b"\n")
            buffer[:] = remainder
            self._dispatch(line)

    def _finish(self, socket, drop=False):
        buffer = self._buffers.pop(socket, None)
        if buffer and not drop:
            for line in bytes(buffer).splitlines():
                if line:
                    self._dispatch(line)
        socket.deleteLater()

    def _dispatch(self, data):
        try:
            payload = json.loads(bytes(data).decode("utf-8"))
        except Exception:
            return
        if isinstance(payload, dict):
            self.message_received.emit(payload)
