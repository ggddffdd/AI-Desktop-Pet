import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.voice import VoiceBar


class VoiceBarFlagsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_voice_bar_follows_pet_always_on_top(self):
        bar = VoiceBar({
            "pet": {"always_on_top": False},
            "system": {"enable_voice_input": False},
        })
        try:
            self.assertFalse(bool(bar.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            bar.set_always_on_top(True)
            self.assertTrue(bool(bar.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            bar.set_always_on_top(False)
            self.assertFalse(bool(bar.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        finally:
            bar.close()
            bar.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
