"""First-run setup dialog.

It is intentionally non-destructive: no app is opened, no file is written
outside the DPAPI key file, and every default permission stays as shipped.
The user can skip the key and configure it later in Settings.
"""
import os

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from . import config as cfg
from . import ui_theme


class FirstRunDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("第一次见面 · 小伴")
        self.setMinimumWidth(560)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("sk-...（可留空，稍后在设置里填写）")
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setObjectName("firstRunStatus")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        title = QLabel("你好，我是小伴")
        title.setStyleSheet(ui_theme.font_css(ui_theme.FONT_TITLE, ui_theme.WEIGHT_SEMI))
        layout.addWidget(title)

        intro = QLabel(
            "我会先待机在桌面右下角。电脑操作、文件读取和网页操作都有独立权限；"
            "打开文件、输入文字、创建文件、清理临时文件、剪贴板写入、浏览器点击/填表等"
            "高风险动作始终要你单独确认，计划批准不能替代确认。"
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        privacy = QLabel(
            "只有你主动发送对话、附加文件或使用语音时，相关内容才会发给 DeepSeek；"
            "截图默认只留在内存。API Key 会用 Windows DPAPI 加密保存，"
            "只有当前 Windows 账户能解开。"
        )
        privacy.setWordWrap(True)
        layout.addWidget(privacy)

        key_label = QLabel("DeepSeek API Key（可选）")
        key_label.setStyleSheet("font-weight: %d;" % ui_theme.WEIGHT_SEMI)
        layout.addWidget(key_label)
        layout.addWidget(self.key_edit)

        hint = QLabel(
            "没有 Key 也可以先使用本地窗口、文件搜索、OCR、提醒和任务记录；"
            "需要模型回答时再到「设置 → AI」填写。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(ui_theme.muted_label_style())
        layout.addWidget(hint)

        layout.addWidget(self.status)
        layout.addStretch(1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.later_btn = QPushButton("稍后设置")
        self.later_btn.clicked.connect(self.reject)
        self.start_btn = QPushButton("开始使用")
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self._start)
        buttons.addWidget(self.later_btn)
        buttons.addWidget(self.start_btn)
        ui_theme.apply_control_height(self.later_btn, self.start_btn)
        layout.addLayout(buttons)

    def showEvent(self, event):
        super().showEvent(event)
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        frame = self.frameGeometry()
        frame.moveCenter(available.center())
        self.move(frame.topLeft())

    def _start(self):
        key = self.key_edit.text().strip()
        if not key:
            self.status.setText("已跳过 Key。需要时可随时在设置中填写。")
            self.accept()
            return
        try:
            cfg.save_protected_key(key)
        except Exception as exc:
            QMessageBox.warning(self, "Key 保存失败", f"未写入磁盘：{exc}")
            return
        self.key_edit.clear()
        self.status.setText("Key 已用 DPAPI 加密保存。")
        self.accept()


def should_show(created_config_path):
    """Only show when this launch created a brand-new config."""
    return bool(created_config_path) and os.path.exists(created_config_path)
