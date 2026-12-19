# -*- coding: utf-8 -*-
"""v1.0.34 S6：确定性 E2E 夹具窗口（tools/fixture_app.py）。"""
import importlib.util
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _load_fixture():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "tools", "fixture_app.py")
    spec = importlib.util.spec_from_file_location("fixture_app", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FixtureAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)
        cls.fixture = _load_fixture()

    def test_click_updates_label_and_count(self):
        window = self.fixture.build_window()
        try:
            self.assertEqual(window.windowTitle(), "小伴夹具窗口")
            self.assertEqual(window.input.objectName(), "fixture_input")
            self.assertEqual(window.button.objectName(), "fixture_button")
            self.assertEqual(window.label.objectName(), "fixture_result")
            self.assertEqual(window.label.text(), "未点击")
            window.input.setText("你好小伴")
            window.button.click()
            self.assertEqual(window.clicks, 1)
            self.assertEqual(window.label.text(), "已点击 1 次：你好小伴")
            window.input.setText("")
            window.button.click()
            self.assertEqual(window.label.text(), "已点击 2 次：（空）")
        finally:
            window.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
