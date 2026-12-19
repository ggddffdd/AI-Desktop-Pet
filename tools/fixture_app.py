# -*- coding: utf-8 -*-
"""确定性 E2E 夹具窗口（v1.0.34，S6）：1 个输入框 + 1 个按钮 + 1 个结果标签。

给鼠标/键盘/读控件类 E2E 用：输入文字 → 点按钮 → 结果标签变成
「已点击 N 次：文字」。独立脚本，可单测，不依赖小伴主程序::

    python tools/fixture_app.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def build_window():
    """构造夹具窗口（需要已有 QApplication）。"""
    from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

    class FixtureWindow(QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("小伴夹具窗口")
            self.resize(360, 160)
            column = QVBoxLayout(self)
            self.input = QLineEdit(self)
            self.input.setObjectName("fixture_input")
            self.input.setPlaceholderText("输入文字")
            self.button = QPushButton("点击", self)
            self.button.setObjectName("fixture_button")
            self.label = QLabel("未点击", self)
            self.label.setObjectName("fixture_result")
            column.addWidget(self.input)
            column.addWidget(self.button)
            column.addWidget(self.label)
            self.clicks = 0
            self.button.clicked.connect(self._on_click)

        def _on_click(self):
            self.clicks += 1
            text = self.input.text().strip() or "（空）"
            self.label.setText("已点击 %d 次：%s" % (self.clicks, text))

    return FixtureWindow()


def main():
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    window = build_window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
