import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import fullscreen


class FakePet:
    def __init__(self):
        self.visible = True
        self.raised = False

    def hide(self):
        self.visible = False

    def show(self):
        self.visible = True

    def raise_(self):
        self.raised = True


class FullscreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_detection_uses_shell_or_foreground_fallback(self):
        with patch("app.fullscreen._shell_fullscreen", return_value=False):
            with patch("app.fullscreen._foreground_fullscreen", return_value=True):
                self.assertTrue(fullscreen.is_fullscreen_foreground())
        with patch("app.fullscreen._shell_fullscreen", return_value=True):
            with patch("app.fullscreen._foreground_fullscreen", return_value=False):
                self.assertTrue(fullscreen.is_fullscreen_foreground())
        with patch("app.fullscreen._shell_fullscreen", return_value=False):
            with patch("app.fullscreen._foreground_fullscreen", return_value=False):
                self.assertFalse(fullscreen.is_fullscreen_foreground())

    def test_watcher_hides_then_restores_pet(self):
        pet = FakePet()
        watcher = fullscreen.FullscreenWatcher(pet, enabled=False)
        try:
            with patch("app.fullscreen.is_fullscreen_foreground", return_value=True):
                watcher.set_enabled(True)
            self.assertTrue(watcher.hidden)
            self.assertFalse(pet.visible)
            with patch("app.fullscreen.is_fullscreen_foreground", return_value=False):
                watcher._check()
            self.assertFalse(watcher.hidden)
            self.assertTrue(pet.visible)
        finally:
            watcher.stop()

    def test_disabling_restores_hidden_pet(self):
        pet = FakePet()
        watcher = fullscreen.FullscreenWatcher(pet, enabled=False)
        try:
            with patch("app.fullscreen.is_fullscreen_foreground", return_value=True):
                watcher.set_enabled(True)
            self.assertTrue(watcher.hidden)
            watcher.set_enabled(False)
            self.assertFalse(watcher.hidden)
            self.assertTrue(pet.visible)
        finally:
            watcher.stop()

    def test_watcher_does_nothing_when_disabled(self):
        pet = FakePet()
        watcher = fullscreen.FullscreenWatcher(pet, enabled=False)
        try:
            with patch("app.fullscreen.is_fullscreen_foreground", return_value=True):
                watcher._check()
            self.assertFalse(watcher.hidden)
            self.assertTrue(pet.visible)
        finally:
            watcher.stop()


if __name__ == "__main__":
    unittest.main()
