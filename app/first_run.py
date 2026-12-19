"""First-run setup dialog.

It writes one thing: the capability profile the user picks (see
``capability_profiles``), plus the optional DPAPI-encrypted API key.  Every
permission not owned by the profile keeps its shipped value; the wizard never
turns on the browser, whole-plan approval, mail or calendar.  The user can skip
the key and configure it later in Settings.
"""
import os

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from . import capability_profiles, permission_audit
from . import config as cfg
from . import ui_theme


class FirstRunDialog(QDialog):
    def __init__(self, parent=None, audit=None):
        super().__init__(parent)
        self.setWindowTitle("第一次见面 · 小伴")
        self.setMinimumWidth(560)
        self.audit = audit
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

        # v1.0.28：先选「小伴能直接做多少事」。三档都只是把常用权限配好，
        # 浏览器、整条流水线授权、邮箱日历不在此列——那些只能之后去设置里手动开。
        profile_label = QLabel("先选一个用法档位（之后随时能在设置里逐项改）")
        profile_label.setStyleSheet("font-weight: %d;" % ui_theme.WEIGHT_SEMI)
        layout.addWidget(profile_label)
        self.profile_combo = QComboBox()
        for key, label, _summary in capability_profiles.choices():
            self.profile_combo.addItem(label, key)
        default = capability_profiles.DEFAULT_PROFILE
        index = self.profile_combo.findData(default)
        if index >= 0:
            self.profile_combo.setCurrentIndex(index)
        layout.addWidget(self.profile_combo)
        self.profile_summary = QLabel("")
        self.profile_summary.setWordWrap(True)
        self.profile_summary.setStyleSheet(ui_theme.muted_label_style())
        layout.addWidget(self.profile_summary)
        self.profile_combo.currentIndexChanged.connect(self._update_profile_summary)
        self._update_profile_summary()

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
            "需要模型回答时再到「设置 → AI」填写，或勾选「离线演示模式」用本地假模型看一轮。"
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

    def selected_profile(self):
        return str(self.profile_combo.currentData() or capability_profiles.DEFAULT_PROFILE)

    def suggested_task(self):
        """向导结束后预填给用户的引导任务；仅问答档不给。"""
        return capability_profiles.guided_task(self.selected_profile())

    def _update_profile_summary(self):
        profile = capability_profiles.get(self.selected_profile())
        self.profile_summary.setText(profile.summary if profile is not None else "")

    def _start(self):
        # 1) 能力档案：写进配置，并按设置页同一口径记一条 permission_change 审计。
        try:
            before = cfg.load()
            after = capability_profiles.apply_to_config(before, self.selected_profile())
            changes = permission_audit.diff(
                permission_audit.snapshot(before.get("permissions", {})),
                permission_audit.snapshot(after.get("permissions", {})),
            )
            cfg.save(after)
        except Exception as exc:
            QMessageBox.warning(self, "档案保存失败", f"未写入磁盘：{exc}")
            return
        if changes and callable(self.audit):
            try:
                self.audit(permission_audit.format_change(changes))
            except Exception:
                # 审计写不进去不能反过来把已经落盘的档案说成失败。
                pass
        # 2) Key（可选）。v1.0.37：首次启用云模型先看数据去向说明，需明确点「继续」。
        key = self.key_edit.text().strip()
        if key:
            try:
                from . import data_notice
                if not data_notice.confirm_notice(self, after):
                    self.status.setText("未确认数据去向，Key 没有保存。")
                    return
                after = data_notice.ack_config(after)
                cfg.save(after)
            except Exception as exc:
                QMessageBox.warning(self, "数据去向说明", f"未保存：{exc}")
                return
            try:
                cfg.save_protected_key(key)
            except Exception as exc:
                QMessageBox.warning(self, "Key 保存失败", f"未写入磁盘：{exc}")
                return
            self.key_edit.clear()
            self.status.setText("档案已应用；Key 已用 DPAPI 加密保存。")
        else:
            self.status.setText("档案已应用。没有 Key 也能先用本地功能，需要时在设置里填。")
        self.accept()


def should_show(created_config_path):
    """Only show when this launch created a brand-new config."""
    return bool(created_config_path) and os.path.exists(created_config_path)
