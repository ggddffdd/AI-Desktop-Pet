"""真机探针：确认全局字体真的落到了面板上（不是"设了没生效"）。

为什么不能只靠单元测试：``QApplication.setFont`` 是继承机制，控件如果自己
写了 ``font-family`` 就会盖掉全局设置；而 offscreen 平台拿不到字体列表，
测不出来。所以这里用真 Windows 平台实例化面板，读出**渲染后**的实际字体族
和字号。

判据：
1. 全局字体族 = Microsoft YaHei UI。
2. 各面板的按钮/输入框/下拉都继承了同一字体族（没有面板偷偷另设）。
3. 面板构造过程中不抛异常（改样式最容易在这里炸）。
"""
import os
import sys

os.environ.pop("QT_QPA_PLATFORM", None)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtGui import QFontDatabase  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QLabel, QLineEdit, QPushButton, QWidget,
)

from app import ui_theme  # noqa: E402

TARGET = "Microsoft YaHei UI"

results = []


def record(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("[PASS] " if ok else "[FAIL] ") + name + ("  " + detail if detail else ""))


def main():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)

    families = QFontDatabase.families()
    record("系统里有 %d 个字体" % len(families), len(families) > 0)
    picked = ui_theme.pick_font_family(families)
    record("挑中字体 = %s" % picked, picked == TARGET, "实际 %r" % picked)

    # 走产品真实路径：main._apply_ui_font（探针自己 setFont 只能证明"能生效"，
    # 证明不了"产品代码里确实调了"，所以必须调函数本身）
    import main as product_main

    product_main._apply_ui_font(app)

    inherited = app.font().family()
    record("QApplication 全局字体族 = %s" % inherited, inherited == TARGET)
    record(
        "全局字号 = %d" % app.font().pointSize(),
        app.font().pointSize() == ui_theme.FONT_BODY,
        "实际 %d" % app.font().pointSize(),
    )

    # 各面板构造 + 真实控件字体
    from app.memory_panel import MemoryPanel
    from app.audit_panel import AuditPanel
    from app.project_panel import ProjectPanel
    from app.task_panel import TaskPanel

    class FakeChat:
        memory = None

    panels = []
    for label, factory in (
        ("记忆面板", lambda: MemoryPanel(FakeChat())),
        ("审计面板", lambda: AuditPanel(FakeChat())),
        ("项目面板", lambda: ProjectPanel(FakeChat())),
    ):
        try:
            panel = factory()
            panels.append((label, panel))
            record("%s 构造成功" % label, True)
        except Exception as exc:                     # noqa: BLE001
            record("%s 构造成功" % label, False, repr(exc))

    # 真布局 + 真渲染
    bad = []
    checked = 0
    for label, panel in panels:
        panel.show()
        app.processEvents()
        for widget in panel.findChildren(QWidget):
            if not isinstance(widget, (QPushButton, QLineEdit, QComboBox, QLabel)):
                continue
            if not widget.isVisible():
                continue
            checked += 1
            family = widget.font().family()
            if family != TARGET:
                bad.append("%s / %s → %s" % (label, type(widget).__name__, family))
        panel.close()

    record(
        "可见控件都继承全局字体（检查 %d 个）" % checked,
        checked > 0 and not bad,
        "; ".join(bad[:5]) if bad else "",
    )

    # 硬伤复验：同一行控件高度一致
    try:
        audit = AuditPanel(FakeChat())
        audit.show()
        app.processEvents()
        heights = {}
        for widget in audit.findChildren(QWidget):
            if not isinstance(widget, (QPushButton, QLineEdit, QComboBox)):
                continue
            if not widget.isVisible():
                continue
            heights.setdefault(widget.y(), []).append(
                (type(widget).__name__, widget.height())
            )
        misaligned = [
            (y, items) for y, items in heights.items()
            if len({h for _n, h in items}) > 1
        ]
        record(
            "审计面板同一行控件高度一致",
            not misaligned,
            str(misaligned) if misaligned else "",
        )
        audit.close()
    except Exception as exc:                          # noqa: BLE001
        record("审计面板同一行控件高度一致", False, repr(exc))

    print()
    failed = [name for name, ok, _d in results if not ok]
    if failed:
        print("未通过 %d/%d：" % (len(failed), len(results)))
        for name in failed:
            print("  - " + name)
        return 1
    print("全部 %d 条通过。" % len(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
