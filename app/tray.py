"""系统托盘：右键菜单常驻，桌宠隐藏后仍可从托盘找回。"""
from PySide6.QtGui import QIcon, QPainter, QColor
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSystemTrayIcon, QMenu


def make_icon():
    """用代码画一个柯基色圆形图标，省去素材依赖。"""
    from PySide6.QtGui import QPixmap
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#E8A24B"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(4, 4, 56, 56)
    p.setBrush(QColor("#FFF6E8"))
    p.drawEllipse(14, 26, 36, 26)
    p.setBrush(QColor("#2B231E"))
    p.drawEllipse(22, 28, 6, 8)
    p.drawEllipse(36, 28, 6, 8)
    p.drawEllipse(29, 38, 6, 5)
    p.end()
    return QIcon(pm)


class Tray(QSystemTrayIcon):
    def __init__(self, parent=None):
        super().__init__(make_icon(), parent)
        self.setToolTip("小伴 · AI 桌宠")

    def build(self, actions):
        """actions: dict of label -> callable

        v1.0.30：可重复调用（菜单文案随配置变化时重建），但 activated 只接一次，
        否则双击托盘会弹出多个菜单。
        """
        menu = QMenu()
        for label, handler in actions.items():
            if label == "---":
                menu.addSeparator()
            else:
                menu.addAction(label, handler)
        self._menu = menu
        self.setContextMenu(menu)
        if not getattr(self, "_activated_connected", False):
            self.activated.connect(self._on_activated)
            self._activated_connected = True

    def _on_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.contextMenu().exec(self.geometry().topLeft())
