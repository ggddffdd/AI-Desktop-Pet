import json
import os
import tempfile
import time
import unittest
import uuid

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import QApplication

from app.single_instance import SingleInstance, build_payload


class SingleInstanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = SingleInstance(
            f"AI-Desktop-Pet-test-{uuid.uuid4().hex}",
            lock_path=os.path.join(self.tmp.name, "instance.lock"),
        )
        self.assertTrue(self.server.acquire(build_payload([]), attempts=1))
        self.received = []
        self.server.message_received.connect(self.received.append)

    def tearDown(self):
        self.server.close()
        self.app.processEvents()
        self.tmp.cleanup()

    def _wait_until(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_build_payload_keeps_arguments_and_absolute_cwd(self):
        payload = build_payload(["--file", "note.txt"], cwd=os.getcwd())
        self.assertEqual(payload["args"], ["--file", "note.txt"])
        self.assertTrue(os.path.isabs(payload["cwd"]))

    def test_server_receives_one_json_line(self):
        client = QLocalSocket()
        client.connectToServer(self.server.key)
        self.assertTrue(
            self._wait_until(
                lambda: client.state() == QLocalSocket.LocalSocketState.ConnectedState
            )
        )
        payload = build_payload(["--settings"], cwd=os.getcwd())
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        client.write(data)
        client.flush()
        self.assertTrue(self._wait_until(lambda: bool(self.received)))
        self.assertEqual(self.received[0]["args"], ["--settings"])
        self.assertEqual(self.received[0]["cwd"], payload["cwd"])
        client.disconnectFromServer()
        client.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
