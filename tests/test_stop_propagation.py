"""v0.32.0 普通停止传播：模型、未执行动作、已派 CLI 进程都收到叫停。"""
import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main
from app.chat_panel import ChatPanel
from PySide6.QtWidgets import QApplication


class StopPropagationTests(unittest.TestCase):
    def test_stop_current_cancels_chat_actions_and_delegate_processes(self):
        chat = MagicMock()
        chat.worker.cancel = MagicMock()
        action = MagicMock()
        delegate = MagicMock()
        delegate.stop.return_value = ["dsh"]
        stopped = main.stop_current_task(chat, [action], delegate)
        chat.worker.cancel.assert_called_once()
        action.cancel.assert_called_once()
        delegate.stop.assert_called_once_with(None)
        self.assertEqual(stopped, ["dsh"])

    def test_stop_without_workers_is_safe_and_idempotent(self):
        chat = MagicMock()
        chat.worker = None
        self.assertEqual(main.stop_current_task(chat, [], None), [])

    def test_stop_button_also_requests_full_stop_propagation(self):
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        chat = ChatPanel({"ai": {}, "agent": {"max_model_rounds": 2}})
        chat._busy = True
        chat.worker = MagicMock()
        received = []
        chat.stop_requested.connect(lambda: received.append("stop"))
        try:
            chat._on_send_clicked()
            chat.worker.cancel.assert_called_once()
            self.assertEqual(received, ["stop"])
        finally:
            chat.shutdown()
            chat.deleteLater()
            app.processEvents()
    def test_stop_signal_carries_chat_action_and_delegate_to_main_handler(self):
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        chat = ChatPanel({"ai": {}, "agent": {"max_model_rounds": 2}})
        chat._busy = True
        chat.worker = MagicMock()
        action = MagicMock()
        delegate = MagicMock()
        received = []
        try:
            with patch("main.stop_current_task", return_value=["dsh"]) as propagate:
                def on_stop():
                    received.append(propagate(chat, [action], delegate))

                chat.stop_requested.connect(on_stop)
                chat._on_send_clicked()
            propagate.assert_called_once_with(chat, [action], delegate)
            chat.worker.cancel.assert_called_once()
            self.assertEqual(received, [["dsh"]])
        finally:
            chat.shutdown()
            chat.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
