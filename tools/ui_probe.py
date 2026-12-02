"""UI 实测探针：实例化真实面板，量出实际渲染出的几何与字体。

审计脚本只能看源码字符串，量不到"渲染出来到底是什么样"。这里真建控件、
真 show、真 processEvents，然后读出每个可见控件的实际字号、尺寸、位置，
用来看：
- 控件高度是否一致（按钮/输入框/下拉混排时最容易错位）；
- 边距是否对齐（左右不一致看着就歪）；
- 子标题、正文、按钮分别用了多少号字（层次是否清楚）。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QLabel, QLineEdit, QPushButton, QWidget,
)


def describe(widget):
    font = widget.font()
    geo = widget.geometry()
    return {
        "class": type(widget).__name__,
        "text": (widget.text()[:24].replace("\n", " ") if hasattr(widget, "text")
                 else (widget.currentText()[:24] if isinstance(widget, QComboBox) else "")),
        "font_size": font.pointSizeF() if font.pointSizeF() > 0 else font.pixelSize(),
        "bold": font.bold(),
        "weight": font.weight(),
        "h": geo.height(),
        "w": geo.width(),
        "x": geo.x(),
        "y": geo.y(),
        "style": "yes" if widget.styleSheet() else "",
    }


def dump_panel(name, panel, limit=60):
    print(f"\n{'=' * 70}\n{name}  实际尺寸 {panel.width()}x{panel.height()}\n{'=' * 70}")
    rows = []
    for child in panel.findChildren(QWidget):
        if not child.isVisible() or child.width() <= 1 or child.height() <= 1:
            continue
        rows.append(describe(child))

    # 控件高度分组：同一行里的按钮/输入框高度不一致就会错位
    from collections import Counter
    heights = Counter(row["h"] for row in rows
                      if isinstance_row(row))
    print(f"控件数: {len(rows)}")
    print(f"交互控件高度分布: {dict(heights.most_common())}")
    if len(heights) > 2:
        print("  ! 交互控件有 3 种以上高度，同行混排会错位")

    sizes = Counter(row["font_size"] for row in rows if row["font_size"])
    print(f"实际字号分布: {dict(sizes.most_common())}")

    print("\n前若干控件（class / 文本 / 字号 / 尺寸 / 位置）:")
    for row in rows[:limit]:
        print(f"  {row['class']:<14} {row['text'][:20]:<22} "
              f"{str(row['font_size']):>5}  {row['w']:>4}x{row['h']:<4} "
              f"@({row['x']},{row['y']}) {row['style']}")


def isinstance_row(row):
    return row["class"] in ("QPushButton", "QLineEdit", "QComboBox", "QSpinBox",
                            "QCheckBox", "QToolButton", "QTextEdit", "QPlainTextEdit")


def main():
    app = QApplication.instance() or QApplication([])
    from app import config as cfg

    conf = cfg.load()

    class FakeChat:
        config = conf
        memory = None

        def append_status(self, *_a, **_k):
            pass

    panels = []
    try:
        from app.memory_panel import MemoryPanel
        panels.append(("记忆面板", MemoryPanel(FakeChat())))
    except Exception as exc:  # noqa: BLE001
        print(f"[跳过] 记忆面板: {type(exc).__name__}: {exc}")

    try:
        from app.audit_panel import AuditPanel
        panels.append(("审计面板", AuditPanel(FakeChat())))
    except Exception as exc:  # noqa: BLE001
        print(f"[跳过] 审计面板: {type(exc).__name__}: {exc}")

    try:
        from app.project_panel import ProjectPanel
        panels.append(("项目面板", ProjectPanel(FakeChat())))
    except Exception as exc:  # noqa: BLE001
        print(f"[跳过] 项目面板: {type(exc).__name__}: {exc}")

    for name, panel in panels:
        panel.show()
        app.processEvents()
        dump_panel(name, panel)
        panel.hide()
    return 0


if __name__ == "__main__":
    sys.exit(main())
