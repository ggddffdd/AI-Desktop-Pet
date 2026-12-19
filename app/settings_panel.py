"""设置窗口：把 config.json 里的常用项做成可编辑界面，保存后尽量即时应用。

设计原则：
- 密钥永远不写进 config.json；这里只负责调用 DPAPI 保存。
- 保存前先校验热键/地址，注册失败会保留原热键，不留下半套配置。
- 窗口是非模态的，可以一边看桌宠一边改。
"""
import os
import re
import urllib.parse

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from . import ui_theme
from . import (
    agent_loop_guard,
    autostart,
    batch_presentation,
    config as cfg,
    explorer_menu,
    hotkey,
    net,
    permission_audit,
    providers,
    skins,
)


def parse_web_domains(text):
    """Parse a comma/space separated domain allowlist without accepting URLs."""
    parts = re.split(r"[,，;；\s]+", str(text or "").strip())
    domains = []
    for part in parts:
        part = part.strip().lower()
        if not part:
            continue
        if part.startswith("*."):
            part = part[2:]
        elif part.startswith("."):
            part = part[1:]
        if "://" in part or "/" in part or ":" in part:
            raise ValueError(f"域名格式无效：{part}")
        if not re.fullmatch(r"[a-z0-9.-]+", part):
            raise ValueError(f"域名格式无效：{part}")
        if part.startswith(".") or part.endswith(".") or ".." in part or len(part) > 253:
            raise ValueError(f"域名格式无效：{part}")
        if part not in domains:
            domains.append(part)
    return domains


class KeyDialog(QDialog):
    """只收集 Key，不在界面或日志里回显。"""

    def __init__(self, parent=None, title="设置 API Key"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        tip = QLabel("Key 会用 Windows DPAPI 加密后保存到本机，不写入 config.json。")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        self.edit = QLineEdit()
        self.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit.setPlaceholderText("sk-...")
        layout.addWidget(self.edit)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("加密保存")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(save)
        layout.addLayout(row)

    def key(self):
        return self.edit.text().strip()


class QQMailDialog(QDialog):
    """收集 QQ 邮箱地址 + 授权码（不是 QQ 密码）。两者一起 DPAPI 加密落盘。"""

    def __init__(self, parent=None, current_address=""):
        super().__init__(parent)
        self.setWindowTitle("配置 QQ 邮箱")
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        tip = QLabel(
            "授权码不是 QQ 密码——到网页版 QQ 邮箱（mail.qq.com）设置 -> 账户 -> "
            "开启 IMAP/SMTP 服务 -> 生成授权码，把那段 16 位代码填在这里。\n"
            "地址 + 授权码会用 Windows DPAPI 加密后保存到本机，不写入 config.json。"
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)

        form = QFormLayout()
        self.address_edit = QLineEdit(current_address)
        self.address_edit.setPlaceholderText("your_name@qq.com")
        form.addRow("邮箱地址", self.address_edit)
        self.code_edit = QLineEdit()
        self.code_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.code_edit.setPlaceholderText("16 位授权码")
        form.addRow("授权码", self.code_edit)
        layout.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("加密保存")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(save)
        layout.addLayout(row)

    def credentials(self):
        return self.address_edit.text().strip(), self.code_edit.text().strip()


class _LocatorDialog(QDialog):
    """人工补全 GUI Agent 的输入框 locator（绝不猜，只收用户填写的值）。"""

    def __init__(self, agent_name, current=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"补全输入框 locator · {agent_name}")
        self.setMinimumWidth(420)
        current = current if isinstance(current, dict) else {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)
        tip = QLabel(
            "填写目标软件输入框的 UIA 定位信息（auto_id / name / index 至少一项）。"
            "可用「诊断 UIA」或控件树读取工具查看真实控件；雪糕不会替你猜测。"
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)
        form = QFormLayout()
        self.auto_id_edit = QLineEdit(str(current.get("auto_id", "") or ""))
        self.name_edit = QLineEdit(str(current.get("name", "") or ""))
        self.index_edit = QLineEdit(
            str(current["index"]) if isinstance(current.get("index"), int) else ""
        )
        self.control_type_edit = QLineEdit(str(current.get("control_type", "") or ""))
        form.addRow("auto_id：", self.auto_id_edit)
        form.addRow("name：", self.name_edit)
        form.addRow("index（整数）：", self.index_edit)
        form.addRow("control_type：", self.control_type_edit)
        layout.addLayout(form)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存 locator")
        ok.setDefault(True)
        ok.clicked.connect(self._on_accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        layout.addLayout(row)

    def _on_accept(self):
        loc = self.locator()
        has = any(loc.get(k) for k in ("auto_id", "name")) or isinstance(loc.get("index"), int)
        if not has:
            QMessageBox.warning(self, "无法保存", "auto_id / name / index 至少要填一项。")
            return
        self.accept()

    def locator(self):
        loc = {}
        auto_id = self.auto_id_edit.text().strip()
        name = self.name_edit.text().strip()
        control_type = self.control_type_edit.text().strip()
        if auto_id:
            loc["auto_id"] = auto_id[:200]
        if name:
            loc["name"] = name[:200]
        if control_type:
            loc["control_type"] = control_type[:200]
        index_text = self.index_edit.text().strip()
        if index_text:
            try:
                loc["index"] = int(index_text)
            except ValueError:
                pass
        return loc


class RosterDialog(QDialog):
    """Agent 名册管理：查看/启用/停用/删除已登记项、补全 GUI locator、只读扫描候选。

    红线：扫描只提示，入册由用户在对话里点名确认（agent_register 逐项确认）；
    本对话框不提供「一键入册」，绝不自动登记/启用/停用/删除扫描候选。
    """

    def __init__(self, registry, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.setWindowTitle("Agent 名册管理")
        self.setMinimumSize(560, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        layout.addWidget(QLabel("已登记的 Agent（点名就派；停用/待配置的不可派）："))
        self.list = QListWidget()
        layout.addWidget(self.list, 1)

        row = QHBoxLayout()
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self.reload)
        self.toggle_button = QPushButton("启用/停用")
        self.toggle_button.clicked.connect(self._toggle_selected)
        self.locator_button = QPushButton("补全 GUI locator")
        self.locator_button.clicked.connect(self._complete_locator)
        self.remove_button = QPushButton("删除")
        self.remove_button.clicked.connect(self._remove_selected)
        for button in (
            self.refresh_button, self.toggle_button,
            self.locator_button, self.remove_button,
        ):
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)

        scan_row = QHBoxLayout()
        self.scan_button = QPushButton("只读扫描本机候选")
        self.scan_button.clicked.connect(self._scan_candidates)
        scan_row.addWidget(self.scan_button)
        scan_row.addStretch(1)
        layout.addLayout(scan_row)
        self.scan_output = QTextEdit()
        self.scan_output.setReadOnly(True)
        self.scan_output.setPlaceholderText(
            "扫描结果只在这里提示；要入册请在对话里点名「把 X 入册」（逐项确认）。"
        )
        self.scan_output.setMaximumHeight(150)
        layout.addWidget(self.scan_output)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        close_row.addWidget(close)
        layout.addLayout(close_row)
        self.reload()

    def _selected_id(self):
        item = self.list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def reload(self):
        self.list.clear()
        if self.registry is None:
            self.list.addItem(QListWidgetItem("（派单未开启，名册不可用）"))
            return
        try:
            records = self.registry.list()
        except Exception as exc:
            self.list.addItem(QListWidgetItem(f"读取名册失败：{exc}"))
            return
        for record in sorted(records, key=lambda r: str(r.get("name", "")).lower()):
            channel = str(record.get("channel", "cli"))
            state = "启用" if record.get("enabled") else "停用"
            pending = " · 待配置" if record.get("pending") else ""
            label = f"{record.get('name', '')} · {channel} · {state}{pending}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, record.get("id"))
            self.list.addItem(item)

    def _toggle_selected(self):
        agent_id = self._selected_id()
        if not agent_id or self.registry is None:
            return
        try:
            record = self.registry.get(agent_id)
            self.registry.set_enabled(agent_id, not record.get("enabled"))
        except Exception as exc:
            QMessageBox.warning(self, "操作失败", str(exc))
            return
        self.reload()

    def _remove_selected(self):
        agent_id = self._selected_id()
        if not agent_id or self.registry is None:
            return
        answer = QMessageBox.question(
            self, "确认删除", f"从名册删除 Agent「{agent_id}」？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.registry.remove(agent_id)
        except Exception as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        self.reload()

    def _complete_locator(self):
        agent_id = self._selected_id()
        if not agent_id or self.registry is None:
            return
        try:
            record = self.registry.get(agent_id)
        except Exception as exc:
            QMessageBox.warning(self, "读取失败", str(exc))
            return
        if record.get("channel") != "gui":
            QMessageBox.information(self, "无需补全", "只有 GUI Agent 需要补全输入框 locator。")
            return
        dialog = _LocatorDialog(record.get("name", agent_id), record.get("input_locator"), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        updated = dict(record)
        updated["input_locator"] = dialog.locator()
        updated["pending"] = False
        try:
            self.registry.register(updated)
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.reload()

    def _scan_candidates(self):
        from . import agent_scanner
        try:
            report = agent_scanner.scan(self.registry)
        except Exception as exc:
            self.scan_output.setPlainText(f"扫描失败：{exc}")
            return
        lines = []
        counts = report.get("counts", {})
        lines.append(
            f"新增 CLI 候选 {counts.get('new_cli', 0)} 个 · "
            f"新增 GUI 候选 {counts.get('new_gui', 0)} 个 · "
            f"失效记录 {counts.get('stale', 0)} 条"
        )
        for item in report.get("new_cli", []):
            lines.append(f"[CLI 候选] {item.get('name')} ← {item.get('command')}")
        for item in report.get("new_gui", []):
            lines.append(f"[GUI 候选] {item.get('name')}（入册后待配置 locator）")
        for item in report.get("stale", []):
            lines.append(
                f"[失效] {item.get('agent_name')}（{item.get('channel')}）：{item.get('reason')}"
            )
        if len(lines) == 1:
            lines.append("没有发现新增候选或失效记录。")
        lines.append("提示：要入册请在对话里点名「把 X 入册」，逐项确认后才会登记。")
        self.scan_output.setPlainText("\n".join(lines))


class SettingsPanel(QDialog):
    def __init__(
        self, pet, chat, voice_bar, fullscreen_watcher=None,
        reminder_monitor=None, scheduler=None, delegate_reconfigure=None,
        roster_watch=None, bubble_scheduler=None, parent=None,
    ):
        super().__init__(parent)
        self.pet = pet
        self.chat = chat
        self.voice_bar = voice_bar
        self.fullscreen_watcher = fullscreen_watcher
        self.reminder_monitor = reminder_monitor
        self.scheduler = scheduler
        self.delegate_reconfigure = delegate_reconfigure
        self.roster_watch = roster_watch
        self.bubble_scheduler = bubble_scheduler
        self.config = cfg.load()

        self.setWindowTitle("小伴 · 设置")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(580, 600)
        self.resize(640, 640)
        self._build()
        self._load()

    # ---------- 构建界面 ----------
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(12)

        title = QLabel("设置")
        title.setStyleSheet(ui_theme.font_css(ui_theme.FONT_TITLE, ui_theme.WEIGHT_SEMI))
        root.addWidget(title)

        subtitle = QLabel("改动保存在 config.json；API Key 单独加密存放。")
        subtitle.setStyleSheet(ui_theme.muted_label_style())
        root.addWidget(subtitle)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_ai_tab(), "AI")
        self.tabs.addTab(self._build_pet_tab(), "桌宠")
        self.tabs.addTab(self._build_voice_tab(), "语音与感知")
        self.tabs.addTab(self._build_permissions_tab(), "权限")
        self.tabs.addTab(self._build_startup_tab(), "启动与数据")
        self.tabs.addTab(self._build_cost_tab(), "费用")
        root.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setStyleSheet(ui_theme.muted_label_style())
        footer.addWidget(self.status_label, 1)

        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存并应用")
        save.setDefault(True)
        save.clicked.connect(self._save)
        footer.addWidget(cancel)
        footer.addWidget(save)
        ui_theme.apply_control_height(cancel, save)
        root.addLayout(footer)

    @staticmethod
    def _section(text):
        label = QLabel(text)
        label.setStyleSheet("font-weight: %d; margin-top: 4px;" % ui_theme.WEIGHT_SEMI)
        return label

    @staticmethod
    def _hint(text):
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet(ui_theme.muted_label_style())
        return label

    def _open_roster_dialog(self):
        from . import delegate_cli
        client = delegate_cli.client()
        registry = getattr(client, "registry", None)
        if registry is None:
            QMessageBox.information(
                self, "名册不可用",
                "派单尚未开启（或未注入通信录）。请先在上方勾选「允许派单给点名的命令行 Agent」并保存。",
            )
            return
        dialog = RosterDialog(registry, self)
        dialog.exec()

    @staticmethod
    def _key_text(source, state):
        if source == "未配置":
            return "未配置"
        return f"{state} · {source}"

    @staticmethod
    def _form(tab):
        form = QFormLayout(tab)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        return form

    def _build_ai_tab(self):
        tab = QWidget()
        form = self._form(tab)

        form.addRow(self._section("模型与连接"))
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        for preset in providers.PRESETS:
            self.model_combo.addItem(preset["label"], preset["id"])
        self.model_combo.addItem("自定义（自己填模型名与地址）", None)
        form.addRow("模型", self.model_combo)
        self.model_note = QLabel("")
        self.model_note.setWordWrap(True)
        self.model_note.setStyleSheet(ui_theme.muted_label_style())
        form.addRow("", self.model_note)
        self.model_combo.currentIndexChanged.connect(self._sync_model_preset)
        form.addRow(
            self._hint(
                "列出的都是本机实测过的通道：DeepSeek 收费但最稳；"
                "智谱 GLM-4-Flash 免费且支持工具调用，适合小任务兜底。"
            )
        )
        form.addRow(
            self._hint("需要多步工具调用时建议使用 deepseek-chat；其他模型可能不支持 function calling。")
        )

        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("https://api.deepseek.com/v1")
        form.addRow("API 地址", self.base_url_edit)

        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("留空=直连；system=跟随系统；http://127.0.0.1:7890")
        self.proxy_edit.setToolTip(
            "默认直连，避免系统里失效的本地代理拦住请求；"
            "需要代理时填 URL，或填 system 跟随 Windows 代理设置。"
        )
        form.addRow("网络代理", self.proxy_edit)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(10, 300)
        self.timeout_spin.setSuffix(" 秒")
        form.addRow("请求超时", self.timeout_spin)

        self.stream_check = QCheckBox("流式输出（SSE，逐字显示）")
        form.addRow("", self.stream_check)
        self.demo_check = QCheckBox("离线演示模式（不配 Key，用本地假模型 + 本地只读信息回一轮）")
        self.demo_check.setToolTip("开启后不连接任何云模型；任何动作仍走现有确认框。")
        form.addRow("", self.demo_check)

        key_widget = QWidget()
        key_row = QHBoxLayout(key_widget)
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(8)
        self.key_status = QLabel("")
        self.key_status.setWordWrap(True)
        key_row.addWidget(self.key_status, 1)
        key_button = QPushButton("设置/更换 Key")
        key_button.clicked.connect(self._change_key)
        key_row.addWidget(key_button)
        form.addRow("API Key", key_widget)

        form.addRow(
            self._hint(
                "Key 优先级：环境变量 DEEPSEEK_API_KEY > 本机 DPAPI 加密文件 > config.json。"
                "为了让配置可安全同步，保存设置时不会把 Key 写进 config.json。"
            )
        )

        form.addRow(self._section("Agent"))
        self.steps_spin = QSpinBox()
        # v0.47.0：这是「模型最多轮数」，上限 12 → 64；到顶会文字收尾并记「已中断」。
        self.steps_spin.setRange(1, 64)
        self.steps_spin.setToolTip("一次请求最多调用模型多少轮。用完会自动文字收尾并记「已中断」，不会报错丢结论")
        form.addRow("模型最多轮数", self.steps_spin)

        self.actions_spin = QSpinBox()
        # v0.47.0：动作总数单独计（以前是「每步最多动作」，与轮数相乘）。
        self.actions_spin.setRange(1, 500)
        self.actions_spin.setToolTip("一次请求最多执行多少个电脑操作（与模型轮数分开计）")
        form.addRow("最多动作数", self.actions_spin)

        self.history_spin = QSpinBox()
        self.history_spin.setRange(4000, 200000)
        self.history_spin.setSingleStep(2000)
        self.history_spin.setSuffix(" 字符")
        form.addRow("历史预算", self.history_spin)
        form.addRow(
            self._hint(
                "历史预算控制发给模型的上文长度；越大越连贯，但 token 成本也越高。"
            )
        )
        return tab

    def _build_pet_tab(self):
        tab = QWidget()
        form = self._form(tab)

        # 形象选择：下拉列出 pets/ 下所有可用形象，支持导入角色包 zip
        self.skin_combo = QComboBox()
        self._refresh_skins()
        form.addRow("桌宠形象", self.skin_combo)

        skin_buttons = QHBoxLayout()
        import_btn = QPushButton("导入角色包…")
        import_btn.setToolTip("支持 zip 角色包（pet.png + gif 五状态），导入后不会覆盖同名形象")
        import_btn.clicked.connect(self._on_import_skin)
        skin_buttons.addWidget(import_btn)
        self.delete_skin_btn = QPushButton("删除角色包")
        self.delete_skin_btn.setToolTip("删除当前选中的角色包，移入回收站可还原；内置形象和正在使用的形象不能删")
        self.delete_skin_btn.clicked.connect(self._on_delete_skin)
        skin_buttons.addWidget(self.delete_skin_btn)
        skin_buttons.addStretch(1)
        form.addRow("", skin_buttons)

        self.size_spin = QSpinBox()
        self.size_spin.setRange(104, 208)
        self.size_spin.setSingleStep(8)
        self.size_spin.setSuffix(" px")
        form.addRow("桌宠大小", self.size_spin)

        self.opacity_spin = QDoubleSpinBox()
        self.opacity_spin.setRange(0.30, 1.00)
        self.opacity_spin.setSingleStep(0.02)
        self.opacity_spin.setDecimals(2)
        form.addRow("不透明度", self.opacity_spin)

        self.always_on_top_check = QCheckBox("始终显示在其他窗口上方")
        form.addRow("", self.always_on_top_check)

        self.auto_hide_fullscreen_check = QCheckBox("全屏游戏 / 视频 / 会议时自动隐藏桌宠")
        form.addRow("", self.auto_hide_fullscreen_check)

        position_widget = QWidget()
        position_row = QHBoxLayout(position_widget)
        position_row.setContentsMargins(0, 0, 0, 0)
        position_button = QPushButton("移到屏幕右下角")
        position_button.clicked.connect(self._move_corner)
        position_row.addWidget(position_button)
        position_row.addStretch(1)
        form.addRow("桌宠位置", position_widget)

        form.addRow(
            self._hint(
                "修改后立即应用。大小和位置会同时写入本机窗口状态，下次启动沿用；"
                "也可以直接拖动桌宠。"
            )
        )
        return tab

    # ---------- 形象（skins） ----------
    def _refresh_skins(self):
        """Rebuild the skin combo from pets/ and keep the current choice."""
        current = getattr(self.pet, "pet_name", "") or self.config.get("pet", {}).get("current", "")
        self.skin_combo.blockSignals(True)
        self.skin_combo.clear()
        for name in skins.list_skins():
            info = skins.skin_info(name)
            suffix = ""
            if info:
                missing = [s for s in ("wave", "happy", "sleep", "think") if s not in info["states"]]
                if missing:
                    suffix = "（缺%s）" % "/".join(missing)
            self.skin_combo.addItem(skins.display_name(name) + suffix, name)
        self._select_skin(current)
        self.skin_combo.blockSignals(False)

    def _select_skin(self, name):
        """Preselect a skin by name; fall back to the first entry."""
        if not name:
            index = 0
        else:
            index = self.skin_combo.findData(name)
        if index < 0:
            index = 0
        self.skin_combo.setCurrentIndex(max(0, index))

    def _on_import_skin(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择角色包 zip", "", "角色包 (*.zip)"
        )
        if not path:
            return
        try:
            name = skins.install_skin_zip(path)
        except ValueError as exc:
            QMessageBox.critical(self, "导入失败", str(exc))
            return
        except Exception as exc:  # unexpected, but never crash the panel
            QMessageBox.critical(self, "导入失败", f"未知错误：{exc}")
            return
        self._refresh_skins()
        self._select_skin(name)
        QMessageBox.information(
            self, "导入成功",
            f"形象「{skins.display_name(name)}」已导入。\n"
            "点「保存并应用」即可切换（或重启桌宠自动生效）。",
        )

    def _on_delete_skin(self):
        name = self.skin_combo.currentData()
        if not name:
            QMessageBox.warning(self, "删除失败", "请先选中一个角色包。")
            return
        answer = QMessageBox.question(
            self, "确认删除",
            f"删除角色包「{skins.display_name(name)}」？\n"
            "会移入回收站（可还原），内置形象和正在使用的形象不能删。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            skins.uninstall_skin(name)
        except ValueError as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        except Exception as exc:  # 回收站不可用等：如实报，不谎称删成功
            QMessageBox.critical(self, "删除失败", f"未知错误：{exc}")
            return

        # 删掉的可能正是下拉里选中的项：重建列表并回退到当前在用的形象。
        current = getattr(self.pet, "pet_name", "") or self.config.get("pet", {}).get("current", "")
        self._refresh_skins()
        self._select_skin(current)
        QMessageBox.information(
            self, "已删除",
            f"角色包「{skins.display_name(name)}」已移入回收站。\n"
            "如果想恢复，去回收站还原即可；如需彻底切换形象，点「保存并应用」。",
        )

    def _build_voice_tab(self):
        tab = QWidget()
        form = self._form(tab)

        self.voice_check = QCheckBox("启用语音输入（麦克风 + 本机唤醒词）")
        form.addRow("", self.voice_check)

        self.continuous_voice_check = QCheckBox("连续对话（回复后继续聆听，可直接接话）")
        form.addRow("", self.continuous_voice_check)
        self.continuous_listen_spin = QSpinBox()
        self.continuous_listen_spin.setRange(3, 60)
        self.continuous_listen_spin.setSuffix(" 秒")
        form.addRow("回复后聆听时长", self.continuous_listen_spin)

        # v0.45.0 语音控制面
        self.voice_autostart_check = QCheckBox(
            "启动后自动打开麦克风（需先启用语音输入；麦克风开着时按聊天热键可直接说话）"
        )
        form.addRow("", self.voice_autostart_check)
        self.confirm_timeout_spin = QSpinBox()
        self.confirm_timeout_spin.setRange(0, 600)
        self.confirm_timeout_spin.setSuffix(" 秒")
        self.confirm_timeout_spin.setSpecialValueText("一直等")
        self.confirm_timeout_spin.setToolTip(
            "操作确认框弹出后，这么久没有点按钮也没有语音回答，就按「不允许」处理。0 表示一直等。"
        )
        form.addRow("确认等待超时", self.confirm_timeout_spin)

        self.intent_check = QCheckBox("结构化意图识别（低置信度只追问一个关键点）")
        form.addRow("", self.intent_check)

        # v0.78.0 语音转写引擎：本地 SenseVoice（默认，离线零费用、不依赖 Key）
        # 或云端 DeepSeek（需 Key）。朗读音色是 TTS，与转写引擎互相独立。
        self.asr_engine_combo = QComboBox()
        self.asr_engine_combo.addItem("本地识别（离线、免费，推荐）", "local")
        self.asr_engine_combo.addItem("云端识别（需 DeepSeek Key）", "cloud")
        self.asr_engine_combo.setToolTip(
            "本地识别用 SenseVoice ONNX 模型在电脑上完成转写：不联网、不花 API 费、\n"
            "断网也能用，且与模型供应商无关。云端识别走 DeepSeek，需配一把 Key。"
        )
        form.addRow("语音转写引擎", self.asr_engine_combo)

        self.tts_voice_combo = QComboBox()
        self.tts_voice_combo.addItem("男声（低沉，tide）", "tide")
        self.tts_voice_combo.addItem("女声（stella）", "stella")
        form.addRow("朗读音色", self.tts_voice_combo)

        # 声纹确认：唤醒后只听主人的话，挡掉旁人/电视声。
        self.voiceprint_check = QCheckBox("声纹确认（唤醒后只响应主人，防旁人/电视干扰）")
        form.addRow("", self.voiceprint_check)
        enroll_row = QHBoxLayout()
        self.enroll_voiceprint_btn = QPushButton("录入我的声纹…")
        self.enroll_voiceprint_btn.setToolTip(
            "分 3 段录入，每段说 3 秒话（内容可以不同，自然说话就好），"
            "多段样本能让识别更准、更不容易误拒绝你自己的声音"
        )
        enroll_row.addWidget(self.enroll_voiceprint_btn)
        self.voiceprint_status = QLabel("")
        enroll_row.addWidget(self.voiceprint_status)
        enroll_row.addStretch(1)
        form.addRow("主人声纹", enroll_row)
        self.enroll_voiceprint_btn.clicked.connect(self._on_enroll_voiceprint)

        self.voiceprint_threshold_spin = QDoubleSpinBox()
        self.voiceprint_threshold_spin.setRange(0.20, 0.90)
        self.voiceprint_threshold_spin.setSingleStep(0.05)
        self.voiceprint_threshold_spin.setDecimals(2)
        self.voiceprint_threshold_spin.setToolTip(
            "声纹比对的通过门槛，默认 0.50。总觉得「明明是我说的话却被忽略」，\n"
            "调低一点（比如 0.35～0.40）更容易通过；调太低会增加旁人/电视声被误认成"
            "主人的风险。\n每次「不是主人声音，已忽略」的提示里会带上这次实际算出的"
            "相似度分数，可参考着调。"
        )
        form.addRow("声纹通过门槛", self.voiceprint_threshold_spin)

        self.env_check = QCheckBox("允许读取前台窗口标题等环境信息")
        form.addRow("", self.env_check)

        self.recall_check = QCheckBox(
            "历史对话召回（跨会话记住早前聊过的内容，自动注入上下文作参考；关掉即不注入）"
        )
        form.addRow("", self.recall_check)

        form.addRow(self._section("主动提醒（只提醒，不自动执行）"))
        self.reminders_check = QCheckBox("启用系统提醒")
        form.addRow("", self.reminders_check)

        self.battery_reminder_check = QCheckBox("电量低时提醒")
        form.addRow("", self.battery_reminder_check)
        self.battery_threshold_spin = QSpinBox()
        self.battery_threshold_spin.setRange(5, 50)
        self.battery_threshold_spin.setSuffix(" %")
        form.addRow("电量阈值", self.battery_threshold_spin)

        self.disk_reminder_check = QCheckBox("磁盘剩余空间不足时提醒")
        form.addRow("", self.disk_reminder_check)
        self.disk_threshold_spin = QSpinBox()
        self.disk_threshold_spin.setRange(1, 200)
        self.disk_threshold_spin.setSuffix(" GB")
        form.addRow("磁盘阈值", self.disk_threshold_spin)

        self.reminder_cooldown_spin = QSpinBox()
        self.reminder_cooldown_spin.setRange(5, 240)
        self.reminder_cooldown_spin.setSuffix(" 分钟")
        form.addRow("同类提醒冷却", self.reminder_cooldown_spin)

        self.daily_reminder_check = QCheckBox("每日固定提醒（只通知，不执行操作）")
        form.addRow("", self.daily_reminder_check)
        self.daily_time_edit = QTimeEdit()
        self.daily_time_edit.setDisplayFormat("HH:mm")
        self.daily_time_edit.setTime(QTime(9, 0))
        form.addRow("提醒时间", self.daily_time_edit)
        self.daily_message_edit = QLineEdit()
        self.daily_message_edit.setMaxLength(200)
        self.daily_message_edit.setPlaceholderText("例如：站起来活动一下，检查今天的计划")
        form.addRow("提醒内容", self.daily_message_edit)

        form.addRow(self._section("后台任务队列（到点提醒，不自动放行副作用）"))
        self.background_lesson_label = self._hint(
            "① 开启：打开下面的队列开关；② 添加：桌宠右键 → 任务记录 → 定时任务 → 新增任务，"
            "填目标、一次性/每天/间隔、到点方式；③ 验证：到点看系统通知，再回定时任务页看"
            "“上次已触发”；点“立即开始”才会把目标送进对话。"
        )
        form.addRow(self.background_lesson_label)
        self.background_guard_label = self._hint(
            "护栏：默认只提醒，绝不自动点确认、不自动打开软件；“定时续跑”还要额外开启，"
            "且只对已中断任务生效，高风险步骤仍逐项确认。错过时间默认不补跑，避免重复副作用。"
        )
        form.addRow(self.background_guard_label)
        self.background_check = QCheckBox("启用后台任务队列")
        form.addRow("", self.background_check)
        self.background_resume_check = QCheckBox(
            "允许定时续跑已中断任务（默认关，高风险步骤仍逐项确认）"
        )
        form.addRow("", self.background_resume_check)
        self.background_interval_spin = QSpinBox()
        self.background_interval_spin.setRange(5, 3600)
        self.background_interval_spin.setSuffix(" 秒")
        form.addRow("队列检查间隔", self.background_interval_spin)
        self.background_missed_combo = QComboBox()
        self.background_missed_combo.addItem("错过不补跑（推荐）", "skip")
        self.background_missed_combo.addItem("错过按最近一次补提醒", "latest")
        form.addRow("错过策略", self.background_missed_combo)

        form.addRow(self._section("主动提示（在你做事的那一刻才开口，不后台轮询）"))
        self.proactive_check = QCheckBox("启用主动提示")
        form.addRow("", self.proactive_check)
        self.proactive_clipboard_check = QCheckBox("复制文字后提示：解释 / 翻译 / 总结")
        form.addRow("", self.proactive_clipboard_check)
        self.proactive_drop_check = QCheckBox("拖入文件后提示：总结 / 解释")
        form.addRow("", self.proactive_drop_check)
        self.proactive_cooldown_spin = QSpinBox()
        self.proactive_cooldown_spin.setRange(10, 600)
        self.proactive_cooldown_spin.setSuffix(" 秒")
        form.addRow("同类提示冷却", self.proactive_cooldown_spin)
        self.proactive_check.toggled.connect(self._sync_proactive_controls)
        self.proactive_clipboard_check.toggled.connect(self._sync_proactive_controls)
        self.proactive_drop_check.toggled.connect(self._sync_proactive_controls)

        # v1.0.0 说话气泡：与上面的「主动提示」是两套机制——这块会定时检查，
        # 但只在真的没人用电脑时才开口，所以放在同一个页面里但单独成段。
        form.addRow(self._section("说话气泡（桌宠头顶的一句话，只在没人用时才开口）"))
        form.addRow(
            self._hint(
                "打开后雪糕会在你离开电脑时，偶尔在头顶冒一句话：系统状态、时段问候、"
                "一条新闻或一句建议。点气泡直接打开对话。"
            )
        )
        self.bubble_check = QCheckBox("启用说话气泡")
        form.addRow("", self.bubble_check)

        self.bubble_idle_spin = QSpinBox()
        self.bubble_idle_spin.setRange(1, 120)
        self.bubble_idle_spin.setSuffix(" 分钟")
        form.addRow("空闲多久才开口", self.bubble_idle_spin)

        self.bubble_hourly_spin = QSpinBox()
        self.bubble_hourly_spin.setRange(0, 10)
        self.bubble_hourly_spin.setSuffix(" 条 / 小时")
        form.addRow("每小时最多", self.bubble_hourly_spin)

        self.bubble_kind_cooldown_spin = QSpinBox()
        self.bubble_kind_cooldown_spin.setRange(0, 1440)
        self.bubble_kind_cooldown_spin.setSuffix(" 分钟")
        form.addRow("同来源冷却", self.bubble_kind_cooldown_spin)

        self.bubble_quiet_start_edit = QTimeEdit()
        self.bubble_quiet_start_edit.setDisplayFormat("HH:mm")
        self.bubble_quiet_start_edit.setTime(QTime(23, 0))
        form.addRow("夜间静默起", self.bubble_quiet_start_edit)
        self.bubble_quiet_end_edit = QTimeEdit()
        self.bubble_quiet_end_edit.setDisplayFormat("HH:mm")
        self.bubble_quiet_end_edit.setTime(QTime(8, 0))
        form.addRow("夜间静默止", self.bubble_quiet_end_edit)

        self.bubble_system_check = QCheckBox("说说本机状态（内存 / 磁盘偏紧时）")
        form.addRow("", self.bubble_system_check)
        self.bubble_greeting_check = QCheckBox("时段问候 + 今天的日程")
        form.addRow("", self.bubble_greeting_check)
        self.bubble_news_check = QCheckBox("联网热榜（标题一条，失败就自动不说）")
        form.addRow("", self.bubble_news_check)
        self.bubble_news_query_edit = QLineEdit()
        self.bubble_news_query_edit.setMaxLength(60)
        self.bubble_news_query_edit.setPlaceholderText("今日热点新闻")
        form.addRow("热榜检索词", self.bubble_news_query_edit)
        self.bubble_ai_check = QCheckBox("AI 生成一句建议（会花 API 额度）")
        form.addRow("", self.bubble_ai_check)

        # v1.0.3：加「现在试一句」。气泡的真实触发条件是人已离开 10 分钟，
        # 用户想验证它到底长什么样、会不会弹，不必真的离开电脑等一轮。
        # 这里只走"显示"这一段，不经过闸门，也不占用每小时配额。
        self.bubble_preview_btn = QPushButton("现在试一句")
        self.bubble_preview_btn.setToolTip(
            "立刻在桌宠头顶显示一个示例气泡，只为看效果，不发消息、不花额度"
        )
        self.bubble_preview_btn.clicked.connect(self._preview_bubble)
        form.addRow("", self.bubble_preview_btn)

        form.addRow(
            self._hint(
                "护栏：全屏看视频/开会时一律不弹；夜间静默时段完全闭嘴；"
                "默认一小时最多一条、同一来源三小时内不重复。"
            )
        )
        self.bubble_check.toggled.connect(self._sync_bubble_controls)
        self.bubble_news_check.toggled.connect(self._sync_bubble_controls)
        self.bubble_ai_check.toggled.connect(self._sync_bubble_controls)

        self.reminders_check.toggled.connect(self._sync_reminder_controls)
        self.battery_reminder_check.toggled.connect(self._sync_reminder_controls)
        self.disk_reminder_check.toggled.connect(self._sync_reminder_controls)
        self.daily_reminder_check.toggled.connect(self._sync_reminder_controls)

        form.addRow(
            self._hint(
                "语音待机时在本机识别“小伴小伴”；唤醒后的语音按上面的「语音转写引擎」处理："
                "本地档用 SenseVoice 在电脑上直接转写，离线免费、不需要任何 Key；"
                "云端档才发给 DeepSeek（需配 DeepSeek Key）。朗读优先走免费 edge-tts，"
                "聊天模型可在 AI 页换成智谱/Agnes 等，互不影响。"
            )
        )
        form.addRow(
            self._hint(
                "系统提醒只读取电量和固定磁盘剩余空间，通过 Windows 通知提示；"
                "每日固定提醒只按本机时间发送你填写的文字，不请求模型、不执行动作；"
                "都不会自动清理、打开或修改任何内容，同一问题在冷却时间内不重复打扰。"
            )
        )
        form.addRow(
            self._hint(
                "环境信息用于让回答结合当前窗口，只附在本轮请求里，不写入长期记忆。"
            )
        )
        form.addRow(
            self._hint(
                "主动提示只在你复制文字、拖入文件这类动作发生时冒一句建议，"
                "不设定时器、不轮询；不点它就不会请求模型。默认关闭。"
            )
        )
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(tab)
        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.addWidget(scroll)
        return outer

    def _build_permissions_tab(self):
        tab = QWidget()
        form = self._form(tab)

        form.addRow(self._section("系统级 AI 权限（雪糕亲手干活 + 派单可选）"))
        form.addRow(
            self._hint(
                "雪糕可直接操作电脑：开任意软件、写文件、办公、点击填表、按快捷键、操作网页。"
                "需要专门 Agent 的活（如视频生成）再点名派单。删除文件、结束进程、付款类"
                "高危动作永远逐项弹窗，自动档也不豁免。"
            )
        )

        # v1.0.28：v0.30.0 收口时撤下的本机操作开关补回权限页（能力早已回归，
        # 只是没有界面，用户只能改配置文件）。默认值仍按各键自己的缺省。
        form.addRow(self._section("本机操作（打开/写入/剪贴板/开始菜单/窗口/媒体）"))
        self.allow_open_file_check = QCheckBox("允许打开本地文件（仍需逐项确认）")
        form.addRow("", self.allow_open_file_check)
        self.allow_file_write_check = QCheckBox(
            "允许创建/写入/整理文件与编辑 Office 文档（仍需逐项确认）"
        )
        form.addRow("", self.allow_file_write_check)
        self.allow_clipboard_check = QCheckBox("允许写入剪贴板文本（读取另有开关，写入仍需确认）")
        form.addRow("", self.allow_clipboard_check)
        self.allow_start_menu_apps_check = QCheckBox("允许查找并启动开始菜单应用（仍需逐项确认）")
        form.addRow("", self.allow_start_menu_apps_check)
        self.allow_window_control_check = QCheckBox(
            "允许最小化/最大化/贴边当前窗口（仍需逐项确认）"
        )
        form.addRow("", self.allow_window_control_check)
        self.allow_media_control_check = QCheckBox(
            "允许播放/暂停/切歌当前媒体会话（仍需逐项确认）"
        )
        form.addRow("", self.allow_media_control_check)
        form.addRow(
            self._hint(
                "这些开关只决定「能不能做」，每一步仍要单独确认。关掉后对应动作会直接报"
                "权限不允许，模型不会改用别的通道绕过去。"
            )
        )

        form.addRow(self._section("已登录浏览器（BrowserSkill）"))
        self.allow_browser_skill_check = QCheckBox("允许操作已登录的浏览器（需装 BrowserSkill 扩展并启用连接）")
        form.addRow("", self.allow_browser_skill_check)
        form.addRow(
            self._hint(
                "开启后雪糕用你真实浏览器的登录态干活，走隔离的 Agent Window，不碰你自己的标签页；"
                "需要登录的网站（邮箱/后台/云控制台）优先用这条通道。"
                "密码、验证码、支付信息小伴不会填写，遇到这些步骤请你本人完成。"
            )
        )

        # v0.50.1：受管 Edge 通道的开关补回界面（v0.30.0 收口时撤下，但能力
        # v0.44 起已回归——「打开网页」没有这把闸就一直报权限不允许）。
        form.addRow(self._section("受管浏览器（独立 Edge 窗口）"))
        self.allow_browser_check = QCheckBox("允许打开网页与操作受管 Edge 窗口（仍需逐项确认）")
        form.addRow("", self.allow_browser_check)
        form.addRow(
            self._hint(
                "使用小伴专用 Edge 配置目录，不接管你日常 Edge 的标签页和登录态。"
                "导航、点击、填表每次都单独确认；网页文字只作为不可信资料。"
                "需要登录态的网站请改用上面的 BrowserSkill 通道。"
            )
        )

        form.addRow(self._section("系统维护（诊断 → 确认 → 维护 → 复测）"))
        self.allow_temp_cleanup_check = QCheckBox("允许清理临时文件（仍需逐项确认）")
        form.addRow("", self.allow_temp_cleanup_check)
        self.allow_end_process_check = QCheckBox("允许结束高占用进程（仍需逐项确认）")
        form.addRow("", self.allow_end_process_check)
        self.allow_toggle_startup_check = QCheckBox("允许禁用开机自启（仍需确认，可撤销恢复）")
        form.addRow("", self.allow_toggle_startup_check)
        self.allow_network_repair_check = QCheckBox(
            "允许修复网络：刷新 DNS / 重获 IP（仍需确认；执行时 Windows 会弹管理员授权窗口）"
        )
        form.addRow("", self.allow_network_repair_check)
        self.allow_sfc_scan_check = QCheckBox(
            "允许系统文件完整性检查（只读扫描，不修改任何文件；执行时 Windows 会弹管理员授权窗口，可能需要几分钟）"
        )
        form.addRow("", self.allow_sfc_scan_check)
        self.allow_firewall_rule_lookup_check = QCheckBox(
            "允许按名称查询防火墙规则（只读，不支持列出全部，不修改任何规则；执行时 Windows 会弹管理员授权窗口）"
        )
        form.addRow("", self.allow_firewall_rule_lookup_check)
        self.allow_set_power_plan_check = QCheckBox(
            "允许切换电源计划（平衡/高性能/节能，真实系统改动；仍需逐项确认，执行时 Windows 会弹管理员授权窗口）"
        )
        form.addRow("", self.allow_set_power_plan_check)
        self.allow_restart_service_check = QCheckBox(
            "允许重启白名单服务（仅 DNS 缓存/时间/DHCP/打印后台；系统核心服务一律拒绝；仍需逐项确认，执行时弹管理员授权窗口）"
        )
        form.addRow("", self.allow_restart_service_check)
        self.allow_dism_scan_check = QCheckBox(
            "允许 DISM 组件存储只读扫描（/ScanHealth，不修改任何文件；仍需逐项确认，执行时弹管理员授权窗口，可能需要几分钟）"
        )
        form.addRow("", self.allow_dism_scan_check)
        self.allow_edit_hosts_check = QCheckBox(
            "允许编辑 hosts 文件（⚠ 系统文件、风险最高；写前先看后备份可撤销；仍需逐项确认，执行时弹管理员授权窗口）"
        )
        form.addRow("", self.allow_edit_hosts_check)
        self.allow_empty_recycle_bin_check = QCheckBox(
            "允许清空回收站（⚠ 不可撤销，没有「回收站的回收站」；确认框会带上当前"
            "项目数和大小；仍需逐项确认，执行时弹管理员授权窗口）"
        )
        form.addRow("", self.allow_empty_recycle_bin_check)
        self.allow_qq_mail_check = QCheckBox("允许查看 QQ 邮箱（读收件箱列表和邮件正文）")
        form.addRow("", self.allow_qq_mail_check)
        self.allow_send_mail_check = QCheckBox(
            "允许发送邮件（⚠ 发出后无法撤回；确认框会展示完整收件人/主题/正文；仍需逐项确认）"
        )
        form.addRow("", self.allow_send_mail_check)
        self.allow_qq_calendar_check = QCheckBox(
            "允许查看 QQ 邮箱日历（读日历列表和日程安排，与邮箱共用同一套配置）"
        )
        form.addRow("", self.allow_qq_calendar_check)
        self.allow_calendar_event_check = QCheckBox(
            "允许新建日历日程（⚠ 默认聚合日历只读，写入需用户自建可写日历；确认框会"
            "展示完整日历名/标题/时间；仍需逐项确认）"
        )
        form.addRow("", self.allow_calendar_event_check)
        self.allow_calendar_event_delete_check = QCheckBox(
            "允许删除日历日程（⚠ 不可撤销；确认框会展示日历名/标题/时间/url，删除前"
            "先核对 url 是否真实存在；仍需逐项确认）"
        )
        form.addRow("", self.allow_calendar_event_delete_check)
        qq_mail_row = QHBoxLayout()
        self.qq_mail_status = QLabel("")
        qq_mail_row.addWidget(self.qq_mail_status)
        qq_mail_row.addStretch(1)
        self.qq_mail_setup_btn = QPushButton("配置 QQ 邮箱…")
        self.qq_mail_setup_btn.clicked.connect(self._on_setup_qq_mail)
        qq_mail_row.addWidget(self.qq_mail_setup_btn)
        form.addRow("QQ 邮箱账号", qq_mail_row)
        self.allow_rebuild_index_check = QCheckBox("允许重建文件搜索索引（只更新本机元数据）")
        form.addRow("", self.allow_rebuild_index_check)
        form.addRow(
            self._hint(
                "默认只开索引重建；有实际副作用的维护需你显式开启，且每次执行前仍单独确认。"
                "清理临时文件只移动至回收站，不等于磁盘空间已释放；结束进程只限常见应用、"
                "逐个核对 PID 和程序路径，系统进程和小伴自己绝不动；启动项只限当前用户的"
                "注册表 Run 项且可原样恢复；网络修复只用固定命令，刷新 DNS 或续租 IP "
                "都不代表已验证因特网恢复。重装/卸载驱动、改系统服务、写系统目录、"
                "关杀毒防火墙等红区操作小伴不会代做，只给手动步骤。"
            )
        )

        form.addRow(self._section("只读感知与 GUI 派单填词（内部护栏）"))
        self.ui_mode_combo = QComboBox()
        self.ui_mode_combo.addItem("关闭（off）— 只读控件与 GUI 派单填词停用", "off")
        self.ui_mode_combo.addItem("逐项确认（confirmed）— 默认", "confirmed")
        self.ui_mode_combo.addItem("试验档（trial）— 仅保留动作按既有策略批量", "trial")
        form.addRow("操作档位：", self.ui_mode_combo)
        self.allow_read_ui_tree_check = QCheckBox("允许读取软件控件树（只读，默认开）")
        form.addRow("", self.allow_read_ui_tree_check)
        self.allow_diagnose_uia_check = QCheckBox("允许诊断 UIA 可用性并给残缺提示（只读，默认开）")
        form.addRow("", self.allow_diagnose_uia_check)
        self.allow_ui_read_control_check = QCheckBox("允许读取单个控件文字，含树节点/表格行（只读，默认开）")
        form.addRow("", self.allow_ui_read_control_check)
        # v1.0.28：写操作四件套补回界面（此前只能改 config.json）。
        self.allow_ui_click_check = QCheckBox("允许点击按钮类控件（仍需逐项确认）")
        form.addRow("", self.allow_ui_click_check)
        self.allow_ui_select_check = QCheckBox("允许选择菜单/树节点/表格行（仍需逐项确认）")
        form.addRow("", self.allow_ui_select_check)
        self.allow_send_hotkey_check = QCheckBox("允许向已绑定窗口发送快捷键（仍需逐项确认）")
        form.addRow("", self.allow_send_hotkey_check)
        self.allow_mouse_click_check = QCheckBox(
            "允许坐标点击（试验档，最不稳；仍需逐项确认，失败会如实报告）"
        )
        form.addRow("", self.allow_mouse_click_check)
        self.allow_ui_fill_check = QCheckBox(
            "允许 GUI 派单内部填写提示词（不是雪糕亲自操作，密码/验证码一律拒绝）"
        )
        self.allow_ui_fill_check.setToolTip(
            "仅用于 delegate_gui 的打开并填词模式；需同时开启 GUI 派单，"
            "填完停下等人工发送，绝不自动点发送。仅打开模式不填词，不需要此权限"
        )
        form.addRow("", self.allow_ui_fill_check)
        form.addRow(
            self._hint(
                "点击、选择、快捷键、坐标点击都是真实的软件操作，每一步都要你单独确认；"
                "「操作档位」设为关闭时这些动作一律拒绝。GUI 派单的“打开并填词”模式"
                "必须同时开启 GUI 派单和本页填词权限；“仅打开”模式只打开点名的应用，"
                "不填词、不发送，也不需要填词权限。密码与验证码框永不读取或填写。"
                "Electron 等软件读不到控件时如实提示需人工填写，绝不降级为坐标乱点。"
            )
        )

        form.addRow(self._section("工作流（一次批准整条流水线）"))
        self.allow_all_once_check = QCheckBox(
            "允许一次批准整条流水线（含高风险步骤，默认关）"
        )
        form.addRow("", self.allow_all_once_check)
        self.workflow_max_effects_spin = QSpinBox()
        self.workflow_max_effects_spin.setRange(1, 40)
        self.workflow_max_effects_spin.setToolTip("单条流水线最多执行的动作数（上限 40；超过 32 步的计划本身不会被接受）")
        form.addRow("最多动作数：", self.workflow_max_effects_spin)
        self.workflow_max_seconds_spin = QSpinBox()
        self.workflow_max_seconds_spin.setRange(30, 1800)
        self.workflow_max_seconds_spin.setSingleStep(30)
        self.workflow_max_seconds_spin.setToolTip("单条流水线最长运行秒数")
        form.addRow("最长运行秒数：", self.workflow_max_seconds_spin)
        form.addRow(
            self._hint(
                "「一次批准整条流水线」默认关闭。开启后高风险步骤也在一次确认里批量授权，"
                "但每一步执行前仍会重新核对目标，目标变了照样拒绝并重新确认。"
                "步骤可声明依赖：前置步骤失败或中止时，依赖它的步骤自动跳过，不执行。"
                "高风险动作不可撤销的会在计划预览里标红提示。"
            )
        )
        self.all_once_lesson_label = QLabel(batch_presentation.lesson_text())
        self.all_once_lesson_label.setWordWrap(True)
        self.all_once_lesson_label.setStyleSheet(
            "color:#444; background:#F5F6F7; border:1px solid #E0E2E4; "
            "border-radius:6px; padding:8px; line-height:150%;"
        )
        self.all_once_lesson_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        form.addRow(self.all_once_lesson_label)
        form.addRow(self._section("CLI 派单（雪糕当大脑，Agent 当手脚）"))
        self.delegate_lesson_label = self._hint(
            "① 使用：直接说「让 dsh 统计 D 盘文件」——点名就派，不需要预先登记；"
            "没登记的名字会自动从 PATH 发现（只限命令行 Agent；GUI Agent 需在名册登记并配置 locator）。"
            "② 叫停：跑着的时候说「停」，雪糕立即杀掉被派 Agent 的整棵进程树；"
            "超时也会自动杀，不留孤儿进程。③ 验证：回执里的 stdout/退出码如实带回，"
            "被叫停或失败不会说成完成。"
        )
        form.addRow(self.delegate_lesson_label)
        form.addRow(self._hint(
            "护栏：每一单派出去之前都要你确认；任务作为单个参数传递、不经过 shell；"
            "退出码非 0、超时、被叫停一律如实报失败；叫停只杀雪糕自己派出去的进程；"
            "雪糕不代管任何 Agent 的 Key。"
        ))
        self.allow_delegate_cli_check = QCheckBox("允许派单给点名的命令行 Agent（默认开）")
        self.allow_delegate_cli_check.setToolTip(
            "关闭后雪糕不再派单，也不能叫停（没有派出去的进程可停）"
        )
        form.addRow("", self.allow_delegate_cli_check)
        self.allow_delegate_gui_check = QCheckBox("允许 GUI 派单（仅打开 / 打开+填词，人工发送，默认关）")
        self.allow_delegate_gui_check.setToolTip(
            "仅打开：打开点名的 GUI 软件并核对窗口，不填词、不发送；"
            "打开+填词：填入提示词后停下，绝不自动点发送，需同时开启填词权限"
        )
        form.addRow("", self.allow_delegate_gui_check)
        self.roster_watch_check = QCheckBox(
            "定期扫描名册，提醒新增/失效 Agent（默认关，只提醒不自动入册）"
        )
        self.roster_watch_check.setToolTip(
            "后台按间隔只读扫描本机命令行/GUI Agent 候选与已登记项的失效情况，"
            "发现变化只弹提醒；绝不自动入册/启用/停用/删除，需你点名确认"
        )
        form.addRow("", self.roster_watch_check)
        self.roster_watch_hours_spin = QSpinBox()
        self.roster_watch_hours_spin.setRange(1, 168)
        self.roster_watch_hours_spin.setSuffix(" 小时")
        self.roster_watch_hours_spin.setToolTip("两次名册扫描之间的间隔（1–168 小时）")
        form.addRow("名册扫描间隔：", self.roster_watch_hours_spin)
        self.roster_manage_button = QPushButton("管理 Agent 名册 / 扫描候选…")
        self.roster_manage_button.setToolTip(
            "查看已登记 Agent（启用/停用/删除、补全 GUI 输入框 locator），"
            "并只读扫描本机候选；入册仍由你在对话里点名确认"
        )
        self.roster_manage_button.clicked.connect(self._open_roster_dialog)
        form.addRow("", self.roster_manage_button)
        form.addRow(self._hint(
            "名册自维护（G5）：扫描只提示，绝不自动入册/启用/停用/删除。"
            "发现新候选后，在对话里点名「把 X 入册」才会逐项确认登记；"
            "GUI 候选入册后是「待配置」，需在这里补全输入框 locator 才能真正派单，"
            "雪糕绝不猜 locator。失效记录只报告，不自动处理。"
        ))
        form.addRow(self._section("会话信任（缓解确认疲劳）"))
        self.allow_session_trust_check = QCheckBox(
            "同一动作确认满 N 次后本会话不再询问（默认开）"
        )
        form.addRow("", self.allow_session_trust_check)
        self.trust_threshold_spin = QSpinBox()
        self.trust_threshold_spin.setRange(2, 10)
        self.trust_threshold_spin.setToolTip("同一动作需确认几次才在本会话免问")
        form.addRow("免问所需确认次数：", self.trust_threshold_spin)
        form.addRow(
            self._hint(
                "高风险动作（结束进程、改启动项、网络修复、GUI 派单等）永不免确认，"
                "确认几次都会逐项弹窗，此规则不受开关影响。"
                "信任只在本程序运行期间有效：重启软件或开新对话即清零，不写入磁盘。"
                "取消/拒绝不计数；目标变化仍会重新确认。"
            )
        )

        form.addRow(self._section("自动执行档位（L3 试验）"))
        self.auto_mode_combo = QComboBox()
        self.auto_mode_combo.addItem("逐项确认（confirmed）— 默认，每个动作弹窗确认", "confirmed")
        self.auto_mode_combo.addItem(
            "自动执行（auto）— 非高危动作免确认，高风险仍逐项弹窗", "auto"
        )
        form.addRow("总档位：", self.auto_mode_combo)
        form.addRow(
            self._hint(
                "「自动执行」只放行保留动作中的低风险项（如打开设置页、重建索引）；"
                "结束进程、改启动项、网络修复、GUI 派单等高风险动作"
                "无论档位如何都会逐项弹窗确认，硬闸门不放宽。"
                "紧急刹车：任意时刻按 Ctrl+Alt+End 立即中断执行并撤销本批已执行动作。"
                "每步执行前仍会重新核对目标，目标变了照样拒绝。"
            )
        )
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(tab)
        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.addWidget(scroll)
        return outer

    def _build_cost_tab(self):
        tab = QWidget()
        form = self._form(tab)

        form.addRow(self._section("模型单价（每百万 tokens）"))
        self.currency_combo = QComboBox()
        self.currency_combo.setEditable(True)
        self.currency_combo.addItems(["CNY", "USD", "EUR"])
        form.addRow("币种", self.currency_combo)

        self.price_hit_spin = QDoubleSpinBox()
        self.price_hit_spin.setRange(0, 100000)
        self.price_hit_spin.setDecimals(4)
        self.price_hit_spin.setSingleStep(0.01)
        self.price_hit_spin.setSuffix(" / 百万")
        form.addRow("输入（缓存命中）", self.price_hit_spin)

        self.price_miss_spin = QDoubleSpinBox()
        self.price_miss_spin.setRange(0, 100000)
        self.price_miss_spin.setDecimals(4)
        self.price_miss_spin.setSingleStep(0.01)
        self.price_miss_spin.setSuffix(" / 百万")
        form.addRow("输入（缓存未命中）", self.price_miss_spin)

        self.price_output_spin = QDoubleSpinBox()
        self.price_output_spin.setRange(0, 100000)
        self.price_output_spin.setDecimals(4)
        self.price_output_spin.setSingleStep(0.01)
        self.price_output_spin.setSuffix(" / 百万")
        form.addRow("输出", self.price_output_spin)

        form.addRow(self._section("预算告警"))
        self.request_budget_spin = QDoubleSpinBox()
        self.request_budget_spin.setRange(0, 100000)
        self.request_budget_spin.setDecimals(2)
        self.request_budget_spin.setSingleStep(0.1)
        self.request_budget_spin.setSuffix(" 金额")
        form.addRow("单次请求预算", self.request_budget_spin)

        self.session_budget_spin = QDoubleSpinBox()
        self.session_budget_spin.setRange(0, 100000)
        self.session_budget_spin.setDecimals(2)
        self.session_budget_spin.setSingleStep(0.1)
        self.session_budget_spin.setSuffix(" 金额")
        form.addRow("当前会话预算", self.session_budget_spin)
        form.addRow(
            self._hint(
                "单价留 0 表示不估算费用；预算留 0 表示不告警。"
                "费用是按单价计算的估算值，实际以服务商账单为准。"
            )
        )
        return tab

    def _build_startup_tab(self):
        tab = QWidget()
        form = self._form(tab)

        self.autostart_check = QCheckBox("登录 Windows 后自动启动小伴")
        form.addRow("开机自启", self.autostart_check)

        self.explorer_check = QCheckBox("在文件右键菜单中显示“交给小伴”")
        form.addRow("Explorer 右键", self.explorer_check)
        form.addRow(
            self._hint(
                "只注册当前 Windows 用户（HKCU），不需要管理员权限；取消勾选会移除菜单。"
                "右键文件只会把路径加入待发送附件，不会执行文件内容。Windows 11 可能在“显示更多选项”中。"
            )
        )

        self.hotkey_edit = QLineEdit()
        self.hotkey_edit.setPlaceholderText("ctrl+alt+q")
        form.addRow("全局热键", self.hotkey_edit)
        form.addRow(
            self._hint(
                "格式如 ctrl+alt+q，必须包含至少一个修饰键。保存后会立即尝试注册；"
                "如果被其他软件占用，会提示并保留原热键。"
            )
        )

        data_row = QHBoxLayout()
        data_button = QPushButton("打开数据目录")
        data_button.clicked.connect(self._open_data_folder)
        config_button = QPushButton("打开 config.json")
        config_button.clicked.connect(self._open_config)
        data_row.addWidget(data_button)
        data_row.addWidget(config_button)
        data_row.addStretch(1)
        data_widget = QWidget()
        data_widget.setLayout(data_row)
        form.addRow("本机数据", data_widget)

        db_label = QLabel(cfg.memory_db_path())
        db_label.setWordWrap(True)
        db_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        db_label.setStyleSheet(ui_theme.muted_label_style())
        form.addRow("会话数据库", db_label)
        return tab

    # ---------- 读写配置 ----------
    def _sync_reminder_controls(self):
        enabled = self.reminders_check.isChecked()
        battery = enabled and self.battery_reminder_check.isChecked()
        disk = enabled and self.disk_reminder_check.isChecked()
        daily = enabled and self.daily_reminder_check.isChecked()
        self.battery_reminder_check.setEnabled(enabled)
        self.battery_threshold_spin.setEnabled(battery)
        self.disk_reminder_check.setEnabled(enabled)
        self.disk_threshold_spin.setEnabled(disk)
        self.reminder_cooldown_spin.setEnabled(enabled)
        self.daily_reminder_check.setEnabled(enabled)
        self.daily_time_edit.setEnabled(daily)
        self.daily_message_edit.setEnabled(daily)

    def _sync_proactive_controls(self):
        enabled = self.proactive_check.isChecked()
        self.proactive_clipboard_check.setEnabled(enabled)
        self.proactive_drop_check.setEnabled(enabled)
        self.proactive_cooldown_spin.setEnabled(
            enabled
            and (
                self.proactive_clipboard_check.isChecked()
                or self.proactive_drop_check.isChecked()
            )
        )

    def _sync_bubble_controls(self):
        enabled = self.bubble_check.isChecked()
        for widget in (
            self.bubble_idle_spin,
            self.bubble_hourly_spin,
            self.bubble_kind_cooldown_spin,
            self.bubble_quiet_start_edit,
            self.bubble_quiet_end_edit,
            self.bubble_system_check,
            self.bubble_greeting_check,
            self.bubble_news_check,
            self.bubble_ai_check,
        ):
            widget.setEnabled(enabled)
        # 检索词只在勾了联网热榜时才有意义。
        self.bubble_news_query_edit.setEnabled(
            enabled and self.bubble_news_check.isChecked()
        )
        # 预览按钮始终可点：没开气泡时用户更需要先看看它长什么样，
        # 只是不经过闸门、不占配额、不写入任何状态。
        self.bubble_preview_btn.setEnabled(True)

    def _preview_bubble(self):
        """当场弹一个示例气泡，让用户确认"它到底长什么样"。

        只调显示层，不经过 BubbleScheduler 的任何闸门，也不记账：
        预览不该消耗每小时配额，也不该影响真实来源的冷却计时。
        """
        bubble = getattr(self, "_preview_bubble_window", None)
        if bubble is None:
            from .speech_bubble import SpeechBubble

            bubble = SpeechBubble()
            self._preview_bubble_window = bubble
        try:
            rect = self.pet.frameGeometry() if self.pet is not None else None
            if rect is None:
                QMessageBox.information(
                    self, "暂时看不到桌宠", "桌宠当前不在，气泡没有可锚定的位置。"
                )
                return
            bubble.show_hint(rect, "就是这么个样子：需要我搭把手吗？")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "预览失败", f"无法显示气泡：{exc}")

    def _load(self):
        self.config = cfg.load()
        ai = self.config.get("ai", {})
        provider = str(ai.get("provider", "deepseek") or "deepseek")
        model = str(ai.get("model", "deepseek-chat") or "")
        base_url = str(ai.get("base_url", "") or "")
        preset = providers.find_for(provider, model, base_url)
        if preset is not None:
            index = self.model_combo.findData(preset["id"])
            if index >= 0:
                self.model_combo.setCurrentIndex(index)
        else:
            self.model_combo.setCurrentIndex(self.model_combo.count() - 1)
            self.model_combo.setEditText(model)
            self.base_url_edit.setText(base_url)
            self.model_note.setText("自定义：模型名和 API 地址都按你填的发。")
        self.proxy_edit.setText(str(ai.get("proxy", "")))
        self.timeout_spin.setValue(int(ai.get("timeout", 60) or 60))
        self.stream_check.setChecked(bool(ai.get("stream", True)))
        self.demo_check.setChecked(bool(ai.get("demo_mode", False)))

        pricing = ai.get("pricing", {}) if isinstance(ai.get("pricing"), dict) else {}
        self.currency_combo.setCurrentText(str(pricing.get("currency", "CNY")))
        self.price_hit_spin.setValue(float(pricing.get("input_cache_hit", 0) or 0))
        self.price_miss_spin.setValue(float(pricing.get("input_cache_miss", 0) or 0))
        self.price_output_spin.setValue(float(pricing.get("output", 0) or 0))
        self.request_budget_spin.setValue(float(ai.get("request_budget", 0) or 0))
        self.session_budget_spin.setValue(float(ai.get("session_budget", 0) or 0))

        agent = self.config.get("agent", {})
        budget = agent_loop_guard.RoundBudget.from_config(agent)
        self.steps_spin.setValue(budget.max_rounds)
        self.actions_spin.setValue(budget.max_actions)
        self.history_spin.setValue(int(agent.get("history_char_budget", 24000) or 24000))

        self.size_spin.setValue(int(getattr(self.pet, "pet_size", 136)))
        self.opacity_spin.setValue(float(getattr(self.pet, "opacity", 0.92)))
        self.always_on_top_check.setChecked(bool(getattr(self.pet, "always_on_top", True)))
        self._select_skin(getattr(self.pet, "pet_name", "") or self.config.get("pet", {}).get("current", ""))

        system = self.config.get("system", {})
        self.voice_check.setChecked(bool(system.get("enable_voice_input", False)))
        self.continuous_voice_check.setChecked(bool(system.get("enable_continuous_voice", True)))
        try:
            listen_seconds = int(system.get("continuous_listen_seconds", 15) or 15)
        except (TypeError, ValueError):
            listen_seconds = 15
        self.continuous_listen_spin.setValue(max(3, min(60, listen_seconds)))
        self.voice_autostart_check.setChecked(bool(system.get("voice_autostart", False)))
        try:
            confirm_seconds = int(system.get("confirm_timeout_seconds", 90))
        except (TypeError, ValueError):
            confirm_seconds = 90
        self.confirm_timeout_spin.setValue(max(0, min(600, confirm_seconds)))
        self.intent_check.setChecked(bool(system.get("enable_intent_recognition", True)))
        asr_index = self.asr_engine_combo.findData(
            str(system.get("asr_engine", "local")).strip().lower()
        )
        self.asr_engine_combo.setCurrentIndex(asr_index if asr_index >= 0 else 0)
        voice_index = self.tts_voice_combo.findData(
            str(system.get("tts_voice", "tide")).strip().lower()
        )
        self.tts_voice_combo.setCurrentIndex(voice_index if voice_index >= 0 else 0)
        self.voiceprint_check.setChecked(bool(system.get("voiceprint_enabled", True)))
        try:
            vp_threshold = float(system.get("voiceprint_threshold", 0.5) or 0.5)
        except (TypeError, ValueError):
            vp_threshold = 0.5
        self.voiceprint_threshold_spin.setValue(max(0.20, min(0.90, vp_threshold)))
        self._refresh_voiceprint_status()
        self.env_check.setChecked(bool(system.get("enable_env_awareness", True)))
        self.recall_check.setChecked(bool(system.get("recall_enabled", True)))
        reminders = self.config.get("reminders", {})
        if not isinstance(reminders, dict):
            reminders = {}
        self.reminders_check.setChecked(bool(reminders.get("enabled", True)))
        self.battery_reminder_check.setChecked(bool(reminders.get("battery_enabled", True)))
        self.battery_threshold_spin.setValue(int(reminders.get("battery_threshold", 20) or 20))
        self.disk_reminder_check.setChecked(bool(reminders.get("disk_enabled", True)))
        self.disk_threshold_spin.setValue(int(float(reminders.get("disk_threshold_gb", 10) or 10)))
        self.reminder_cooldown_spin.setValue(int(float(reminders.get("cooldown_minutes", 30) or 30)))
        self.daily_reminder_check.setChecked(bool(reminders.get("daily_enabled", False)))
        daily_time = QTime.fromString(str(reminders.get("daily_time", "09:00") or ""), "HH:mm")
        self.daily_time_edit.setTime(daily_time if daily_time.isValid() else QTime(9, 0))
        self.daily_message_edit.setText(str(reminders.get("daily_message", "") or "")[:200])
        self._sync_reminder_controls()

        background = self.config.get("background", {})
        if not isinstance(background, dict):
            background = {}
        self.background_check.setChecked(bool(background.get("enabled", True)))
        self.background_resume_check.setChecked(bool(background.get("allow_resume", False)))
        self.background_interval_spin.setValue(
            max(5, min(3600, int(background.get("check_interval_seconds", 30) or 30)))
        )
        missed = str(background.get("missed_policy", "skip") or "skip")
        index = self.background_missed_combo.findData(missed)
        self.background_missed_combo.setCurrentIndex(max(0, index))

        proactive = self.config.get("proactive", {})
        if not isinstance(proactive, dict):
            proactive = {}
        self.proactive_check.setChecked(bool(proactive.get("enabled", False)))
        self.proactive_clipboard_check.setChecked(bool(proactive.get("clipboard", True)))
        self.proactive_drop_check.setChecked(bool(proactive.get("file_drop", True)))
        self.proactive_cooldown_spin.setValue(
            max(10, min(int(float(proactive.get("cooldown_seconds", 90) or 90)), 600))
        )
        self._sync_proactive_controls()

        bubble = self.config.get("bubble", {})
        if not isinstance(bubble, dict):
            bubble = {}
        self.bubble_check.setChecked(bool(bubble.get("enabled", False)))
        self.bubble_idle_spin.setValue(
            max(1, min(int(float(bubble.get("idle_seconds", 600) or 600) // 60), 120))
        )
        self.bubble_hourly_spin.setValue(
            max(0, min(int(bubble.get("hourly_limit", 1) or 0), 10))
        )
        self.bubble_kind_cooldown_spin.setValue(
            max(0, min(int(float(bubble.get("kind_cooldown_minutes", 180) or 0)), 1440))
        )
        for edit, key, fallback in (
            (self.bubble_quiet_start_edit, "quiet_start", "23:00"),
            (self.bubble_quiet_end_edit, "quiet_end", "08:00"),
        ):
            value = QTime.fromString(str(bubble.get(key, fallback) or fallback), "HH:mm")
            if not value.isValid():
                value = QTime.fromString(fallback, "HH:mm")
            edit.setTime(value)
        sources = bubble.get("sources")
        if not isinstance(sources, (list, tuple)):
            sources = ["system", "greeting", "news", "ai"]
        sources = {str(item).strip().lower() for item in sources}
        self.bubble_system_check.setChecked("system" in sources)
        self.bubble_greeting_check.setChecked("greeting" in sources)
        self.bubble_news_check.setChecked("news" in sources)
        self.bubble_ai_check.setChecked("ai" in sources)
        self.bubble_news_query_edit.setText(
            str(bubble.get("news_query", "今日热点新闻") or "今日热点新闻")
        )
        self._sync_bubble_controls()

        permissions = self.config.get("permissions", {})
        if not isinstance(permissions, dict):
            permissions = {}
        self.allow_browser_skill_check.setChecked(
            bool(permissions.get("allow_browser_skill", True))
        )
        self.allow_browser_check.setChecked(
            bool(permissions.get("allow_browser", False))
        )
        # v1.0.28：本机操作开关（缺省与 config.DEFAULTS["permissions"] 一致）。
        self.allow_open_file_check.setChecked(
            bool(permissions.get("allow_open_file", True)))
        self.allow_file_write_check.setChecked(
            bool(permissions.get("allow_file_write", True)))
        self.allow_clipboard_check.setChecked(
            bool(permissions.get("allow_clipboard", True)))
        self.allow_start_menu_apps_check.setChecked(
            bool(permissions.get("allow_start_menu_apps", True)))
        self.allow_window_control_check.setChecked(
            bool(permissions.get("allow_window_control", True)))
        self.allow_media_control_check.setChecked(
            bool(permissions.get("allow_media_control", True)))
        self.allow_temp_cleanup_check.setChecked(
            bool(permissions.get("allow_temp_cleanup", True))
        )
        self.allow_end_process_check.setChecked(
            bool(permissions.get("allow_end_process", False))
        )
        self.allow_toggle_startup_check.setChecked(
            bool(permissions.get("allow_toggle_startup", False))
        )
        self.allow_network_repair_check.setChecked(
            bool(permissions.get("allow_network_repair", False))
        )
        self.allow_sfc_scan_check.setChecked(
            bool(permissions.get("allow_sfc_scan", False))
        )
        self.allow_firewall_rule_lookup_check.setChecked(
            bool(permissions.get("allow_firewall_rule_lookup", False))
        )
        self.allow_set_power_plan_check.setChecked(
            bool(permissions.get("allow_set_power_plan", False))
        )
        self.allow_restart_service_check.setChecked(
            bool(permissions.get("allow_restart_service", False))
        )
        self.allow_dism_scan_check.setChecked(
            bool(permissions.get("allow_dism_scan", False))
        )
        self.allow_edit_hosts_check.setChecked(
            bool(permissions.get("allow_edit_hosts", False))
        )
        self.allow_empty_recycle_bin_check.setChecked(
            bool(permissions.get("allow_empty_recycle_bin", False))
        )
        self.allow_qq_mail_check.setChecked(bool(permissions.get("allow_qq_mail", False)))
        self.allow_send_mail_check.setChecked(bool(permissions.get("allow_send_mail", False)))
        self.allow_qq_calendar_check.setChecked(bool(permissions.get("allow_qq_calendar", False)))
        self.allow_calendar_event_check.setChecked(bool(permissions.get("allow_calendar_event", False)))
        self.allow_calendar_event_delete_check.setChecked(
            bool(permissions.get("allow_calendar_event_delete", False)))
        self._refresh_qq_mail_status()
        self.allow_rebuild_index_check.setChecked(
            bool(permissions.get("allow_rebuild_index", True))
        )
        ui_mode = str(permissions.get("ui_mode", "confirmed") or "confirmed").strip().lower()
        mode_index = self.ui_mode_combo.findData(ui_mode)
        self.ui_mode_combo.setCurrentIndex(mode_index if mode_index >= 0 else 1)
        self.allow_read_ui_tree_check.setChecked(
            bool(permissions.get("allow_read_ui_tree", True))
        )
        self.allow_diagnose_uia_check.setChecked(
            bool(permissions.get("allow_diagnose_uia", True))
        )
        self.allow_ui_read_control_check.setChecked(
            bool(permissions.get("allow_ui_read_control", True))
        )
        # v1.0.28：软件操作写权限四件套补回界面。
        self.allow_ui_click_check.setChecked(
            bool(permissions.get("allow_ui_click", False)))
        self.allow_ui_select_check.setChecked(
            bool(permissions.get("allow_ui_select", False)))
        self.allow_send_hotkey_check.setChecked(
            bool(permissions.get("allow_send_hotkey", False)))
        self.allow_mouse_click_check.setChecked(
            bool(permissions.get("allow_mouse_click", False)))
        self.allow_ui_fill_check.setChecked(
            bool(permissions.get("allow_ui_fill", False))
        )
        self.allow_all_once_check.setChecked(
            bool(permissions.get("allow_all_once", False))
        )
        self.allow_delegate_cli_check.setChecked(
            bool(permissions.get("allow_delegate_cli", True))
        )
        self.allow_delegate_gui_check.setChecked(
            bool(permissions.get("allow_delegate_gui", False))
        )
        delegate_cfg = self.config.get("delegate", {})
        if not isinstance(delegate_cfg, dict):
            delegate_cfg = {}
        self.roster_watch_check.setChecked(
            bool(delegate_cfg.get("roster_watch_enabled", False))
        )
        self.roster_watch_hours_spin.setValue(
            max(1, min(168, int(delegate_cfg.get("roster_watch_hours", 24) or 24)))
        )
        self.workflow_max_effects_spin.setValue(
            max(1, min(40, int(permissions.get("workflow_max_side_effects", 20) or 20)))
        )
        self.workflow_max_seconds_spin.setValue(
            max(30, min(1800, int(permissions.get("workflow_max_seconds", 900) or 900)))
        )
        self.allow_session_trust_check.setChecked(
            bool(permissions.get("allow_session_trust", True))
        )
        self.trust_threshold_spin.setValue(
            max(2, min(10, int(permissions.get("trust_threshold", 3) or 3)))
        )
        auto_mode = str(permissions.get("auto_mode", "confirmed") or "confirmed").strip().lower()
        auto_index = self.auto_mode_combo.findData(auto_mode)
        self.auto_mode_combo.setCurrentIndex(auto_index if auto_index >= 0 else 0)
        self.auto_hide_fullscreen_check.setChecked(
            bool(system.get("auto_hide_fullscreen", True))
        )
        self.hotkey_edit.setText(str(system.get("hotkey", "ctrl+alt+q")))
        self.autostart_check.setChecked(autostart.is_enabled())
        self.explorer_check.setChecked(bool(explorer_menu.is_enabled()))

        self._refresh_key_status()
        self.status_label.setText("")

    def open_panel(self):
        if not self.isVisible():
            self._load()
        self.show()
        self.raise_()
        self.activateWindow()

    def _current_preset(self):
        index = self.model_combo.currentIndex()
        if index < 0:
            return None
        return providers.by_id(self.model_combo.itemData(index))

    def _selected_provider(self):
        preset = self._current_preset()
        if preset is not None:
            return preset["provider"]
        ai = self.config.get("ai", {}) if isinstance(self.config, dict) else {}
        return str(ai.get("provider", "deepseek") or "deepseek")

    def _sync_model_preset(self, *_args):
        preset = self._current_preset()
        if preset is None:
            self.model_note.setText("自定义：模型名和 API 地址都按你填的发。")
            self._refresh_key_status()
            return
        self.model_combo.setEditText(preset["model"])
        self.base_url_edit.setText(preset["base_url"])
        warn = "" if preset.get("tools_ok") else "⚠ 本机实测工具调用不稳；"
        self.model_note.setText(warn + preset.get("note", ""))
        self._refresh_key_status()

    def _refresh_key_status(self):
        provider = self._selected_provider()
        source, state = cfg.api_key_status(provider)
        label = providers.label(provider)
        self.key_status.setText(
            f"{label}：{state}（来源：{source}）" if state == "已配置"
            else f"{label}：{state} —— 点右边按钮填一把 {label} 的 Key"
        )

    def _change_key(self):
        provider = self._selected_provider()
        label = providers.label(provider)
        dialog = KeyDialog(self, title=f"{label} API Key")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        key = dialog.key()
        if not key:
            QMessageBox.warning(self, "API Key", "Key 不能为空。")
            return
        try:
            from . import data_notice
            if not data_notice.is_acknowledged(self.config, provider):
                if not data_notice.confirm_notice(self, self.config, provider):
                    return
        except Exception:
            pass
        try:
            cfg.save_provider_key(provider, key)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", f"无法加密保存 Key：{exc}")
            return
        try:
            from . import data_notice
            data_notice.mark_ack(self.config, provider)
            cfg.save(data_notice.ack_config(cfg.load(), provider))
        except Exception:
            pass
        self._refresh_key_status()
        note = f"已加密保存 {label} 的 Key，下一条消息生效。"
        env_name = providers.env_name(provider)
        if env_name and os.environ.get(env_name, "").strip():
            note += f"\n环境变量 {env_name} 仍然优先，移除后才会用这个 Key。"
        QMessageBox.information(self, "API Key", note)

    def _move_corner(self):
        try:
            self.pet.move_to_corner()
            self.status_label.setText("已移到屏幕右下角")
        except Exception as exc:
            QMessageBox.warning(self, "移动失败", str(exc))

    def _open_data_folder(self):
        try:
            os.makedirs(cfg.APP_DATA_DIR, exist_ok=True)
            os.startfile(cfg.APP_DATA_DIR)
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    def _open_config(self):
        try:
            cfg.ensure_config()
            os.startfile(cfg.CONFIG_PATH)
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    def _refresh_voiceprint_status(self):
        from . import speaker
        exists = speaker.voiceprint_exists()
        self.voiceprint_status.setText("已录入 ✓" if exists else "未录入")
        self.voiceprint_status.setStyleSheet(
            "color:%s;" % (ui_theme.TEXT_SUCCESS if exists else ui_theme.TEXT_WARNING)
        )

    def _refresh_qq_mail_status(self):
        from . import qq_mail
        address = qq_mail.configured_address()
        if address:
            self.qq_mail_status.setText(f"已配置：{address}")
            self.qq_mail_status.setStyleSheet("color:%s;" % ui_theme.TEXT_SUCCESS)
        else:
            self.qq_mail_status.setText("未配置")
            self.qq_mail_status.setStyleSheet("color:%s;" % ui_theme.TEXT_WARNING)

    def _on_setup_qq_mail(self):
        from . import qq_mail
        current_address = qq_mail.configured_address()
        dialog = QQMailDialog(self, current_address=current_address)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        address, auth_code = dialog.credentials()
        if not address or not auth_code:
            QMessageBox.warning(self, "QQ 邮箱", "邮箱地址和授权码都不能为空。")
            return
        try:
            qq_mail.save_credentials(address, auth_code)
        except ValueError as exc:
            QMessageBox.warning(self, "QQ 邮箱", str(exc))
            return
        self._refresh_qq_mail_status()
        QMessageBox.information(self, "QQ 邮箱", "已加密保存。")

    def _on_enroll_voiceprint(self):
        """录入主人声纹：确认后用语音条采集 3 秒。"""
        from . import speaker
        if not speaker.model_path().is_file():
            QMessageBox.warning(self, "声纹", "声纹模型文件缺失，无法录入。")
            return
        if not self.voice_check.isChecked():
            QMessageBox.information(self, "声纹", "请先在上方勾选“启用语音输入”，再录入声纹。")
            return
        reply = QMessageBox.question(
            self, "录入声纹",
            "点确定后，分 3 段录入，每段连续说 3 秒话（内容随意，可以每段都不一样，"
            "比如“我是小伴的主人”“今天天气不错”“开始工作吧”）。\n"
            "多段样本能提升识别准确度，减少误拒绝你自己声音的情况。\n"
            "录入只保存在本机，不上传。要重新录入再点一次即可。",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.enroll_voiceprint_btn.setEnabled(False)
        self.enroll_voiceprint_btn.setText("正在录入…")

        def on_done(_path):
            self.enroll_voiceprint_btn.setEnabled(True)
            self.enroll_voiceprint_btn.setText("录入我的声纹…")
            self._refresh_voiceprint_status()
            QMessageBox.information(self, "声纹", "录入成功，以后唤醒后只响应你的声音。")

        def on_failed(msg):
            self.enroll_voiceprint_btn.setEnabled(True)
            self.enroll_voiceprint_btn.setText("录入我的声纹…")
            QMessageBox.warning(self, "声纹", f"录入失败：{msg}")

        try:
            self.voice_bar.enroll_done.connect(on_done)
            self.voice_bar.enroll_failed.connect(on_failed)
            if not self.voice_bar.start_enrollment():
                on_failed("语音条未就绪")
        except Exception as exc:
            on_failed(str(exc))

    def _save(self):
        # v0.39.0：currentText() 可能是下拉预设的显示名（如「DeepSeek 官方 ·
        # deepseek-flash（主力，收费）」），须还原成真模型名再存，否则请求 400。
        model = providers.resolve_model_name(self.model_combo.currentText().strip())
        if not model:
            QMessageBox.warning(self, "模型", "模型名不能为空。")
            return

        base_url = self.base_url_edit.text().strip().rstrip("/")
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            QMessageBox.warning(
                self, "API 地址", "请填写完整的 http(s) 地址，例如 https://api.deepseek.com/v1。"
            )
            return
        try:
            proxy = net.normalize_proxy(self.proxy_edit.text())
        except ValueError as exc:
            QMessageBox.warning(self, "网络代理", str(exc))
            return

        new_hotkey = self.hotkey_edit.text().strip().lower()
        try:
            mod, vk = hotkey.parse(new_hotkey)
        except Exception:
            mod, vk = 0, None
        if vk is None or not mod:
            QMessageBox.warning(
                self, "全局热键", "格式无效。请使用至少一个修饰键，例如 ctrl+alt+q。"
            )
            return

        if self.daily_reminder_check.isChecked() and not self.daily_message_edit.text().strip():
            QMessageBox.warning(self, "每日提醒", "启用每日提醒时必须填写提醒内容。")
            return

        old_hotkey = str(self.config.get("system", {}).get("hotkey", "")).strip().lower()
        if new_hotkey != old_hotkey or not getattr(self.pet, "hotkey_ok", True):
            ok, message = self.pet.apply_hotkey(new_hotkey)
            if not ok:
                QMessageBox.warning(
                    self,
                    "全局热键",
                    f"新热键注册失败：{message}\n已保留原热键，请换一个组合再试。",
                )
                self.hotkey_edit.setText(old_hotkey)
                return

        want_autostart = self.autostart_check.isChecked()
        if want_autostart != autostart.is_enabled():
            ok, message = autostart.enable() if want_autostart else autostart.disable()
            if not ok:
                QMessageBox.warning(self, "开机自启", message)
                self.autostart_check.setChecked(autostart.is_enabled())

        want_explorer = bool(self.explorer_check.isChecked())
        if want_explorer != explorer_menu.is_enabled():
            ok, message = explorer_menu.enable() if want_explorer else explorer_menu.disable()
            if not ok:
                QMessageBox.warning(self, "Explorer 右键菜单", message)
                self.explorer_check.setChecked(explorer_menu.is_enabled())
                return

        data = cfg.load()
        raw_permissions = data.get("permissions", {})
        if not isinstance(raw_permissions, dict):
            raw_permissions = {}
        old_permissions = permission_audit.snapshot(raw_permissions)
        preset = self._current_preset()
        provider = (
            preset["provider"] if preset is not None
            else str((data.get("ai") or {}).get("provider", "deepseek") or "deepseek")
        )
        data.setdefault("ai", {}).update(
            {
                "provider": provider,
                "model": model,
                "base_url": base_url,
                "proxy": proxy,
                "timeout": int(self.timeout_spin.value()),
                "stream": bool(self.stream_check.isChecked()),
                "demo_mode": bool(self.demo_check.isChecked()),
                "pricing": {
                    "currency": self.currency_combo.currentText(),
                    "input_cache_hit": float(self.price_hit_spin.value()),
                    "input_cache_miss": float(self.price_miss_spin.value()),
                    "output": float(self.price_output_spin.value()),
                },
                "request_budget": float(self.request_budget_spin.value()),
                "session_budget": float(self.session_budget_spin.value()),
            }
        )
        data.setdefault("agent", {}).update(
            {
                "max_model_rounds": int(self.steps_spin.value()),
                "max_actions": int(self.actions_spin.value()),
                "history_char_budget": int(self.history_spin.value()),
            }
        )
        data.setdefault("pet", {}).update(
            {
                "current": self.skin_combo.currentData() or "xuegao",
                "size": int(self.size_spin.value()),
                "opacity": float(self.opacity_spin.value()),
                "always_on_top": bool(self.always_on_top_check.isChecked()),
            }
        )
        data.setdefault("system", {}).update(
            {
                "hotkey": new_hotkey,
                "enable_env_awareness": bool(self.env_check.isChecked()),
                "enable_voice_input": bool(self.voice_check.isChecked()),
                "enable_continuous_voice": bool(self.continuous_voice_check.isChecked()),
                "continuous_listen_seconds": int(self.continuous_listen_spin.value()),
                "voice_autostart": bool(self.voice_autostart_check.isChecked()),
                "confirm_timeout_seconds": int(self.confirm_timeout_spin.value()),
                "enable_intent_recognition": bool(self.intent_check.isChecked()),
                "asr_engine": self.asr_engine_combo.currentData() or "local",
                "tts_voice": self.tts_voice_combo.currentData() or "tide",
                "voiceprint_enabled": bool(self.voiceprint_check.isChecked()),
                "voiceprint_threshold": float(self.voiceprint_threshold_spin.value()),
                "auto_hide_fullscreen": bool(self.auto_hide_fullscreen_check.isChecked()),
                "explorer_context_menu": want_explorer,
                "autostart": bool(self.autostart_check.isChecked()),
                "recall_enabled": bool(self.recall_check.isChecked()),
            }
        )
        # 隐藏的已收回能力仍供内部引擎兼容；只更新页面上的可见权限。
        permissions = dict(raw_permissions)
        permissions.update({
            "allow_browser_skill": bool(self.allow_browser_skill_check.isChecked()),
            "allow_browser": bool(self.allow_browser_check.isChecked()),
            # v1.0.28：本机操作开关。
            "allow_open_file": bool(self.allow_open_file_check.isChecked()),
            "allow_file_write": bool(self.allow_file_write_check.isChecked()),
            "allow_clipboard": bool(self.allow_clipboard_check.isChecked()),
            "allow_start_menu_apps": bool(self.allow_start_menu_apps_check.isChecked()),
            "allow_window_control": bool(self.allow_window_control_check.isChecked()),
            "allow_media_control": bool(self.allow_media_control_check.isChecked()),
            "allow_temp_cleanup": bool(self.allow_temp_cleanup_check.isChecked()),
            "allow_end_process": bool(self.allow_end_process_check.isChecked()),
            "allow_toggle_startup": bool(self.allow_toggle_startup_check.isChecked()),
            "allow_network_repair": bool(self.allow_network_repair_check.isChecked()),
            "allow_sfc_scan": bool(self.allow_sfc_scan_check.isChecked()),
            "allow_firewall_rule_lookup": bool(self.allow_firewall_rule_lookup_check.isChecked()),
            "allow_set_power_plan": bool(self.allow_set_power_plan_check.isChecked()),
            "allow_restart_service": bool(self.allow_restart_service_check.isChecked()),
            "allow_dism_scan": bool(self.allow_dism_scan_check.isChecked()),
            "allow_edit_hosts": bool(self.allow_edit_hosts_check.isChecked()),
            "allow_empty_recycle_bin": bool(self.allow_empty_recycle_bin_check.isChecked()),
            "allow_qq_mail": bool(self.allow_qq_mail_check.isChecked()),
            "allow_send_mail": bool(self.allow_send_mail_check.isChecked()),
            "allow_qq_calendar": bool(self.allow_qq_calendar_check.isChecked()),
            "allow_calendar_event": bool(self.allow_calendar_event_check.isChecked()),
            "allow_calendar_event_delete": bool(self.allow_calendar_event_delete_check.isChecked()),
            "allow_rebuild_index": bool(self.allow_rebuild_index_check.isChecked()),
            "ui_mode": str(self.ui_mode_combo.currentData() or "confirmed"),
            "allow_read_ui_tree": bool(self.allow_read_ui_tree_check.isChecked()),
            "allow_diagnose_uia": bool(self.allow_diagnose_uia_check.isChecked()),
            "allow_ui_read_control": bool(self.allow_ui_read_control_check.isChecked()),
            "allow_ui_click": bool(self.allow_ui_click_check.isChecked()),
            "allow_ui_select": bool(self.allow_ui_select_check.isChecked()),
            "allow_send_hotkey": bool(self.allow_send_hotkey_check.isChecked()),
            "allow_mouse_click": bool(self.allow_mouse_click_check.isChecked()),
            "allow_ui_fill": bool(self.allow_ui_fill_check.isChecked()),
            "allow_all_once": bool(self.allow_all_once_check.isChecked()),
            "allow_delegate_cli": bool(self.allow_delegate_cli_check.isChecked()),
            "allow_delegate_gui": bool(self.allow_delegate_gui_check.isChecked()),
            "workflow_max_side_effects": int(self.workflow_max_effects_spin.value()),
            "workflow_max_seconds": int(self.workflow_max_seconds_spin.value()),
            "allow_session_trust": bool(self.allow_session_trust_check.isChecked()),
            "trust_threshold": int(self.trust_threshold_spin.value()),
            "auto_mode": str(self.auto_mode_combo.currentData() or "confirmed"),
        })
        data["permissions"] = permissions
        data["reminders"] = {
            "enabled": bool(self.reminders_check.isChecked()),
            "battery_enabled": bool(self.battery_reminder_check.isChecked()),
            "battery_threshold": int(self.battery_threshold_spin.value()),
            "disk_enabled": bool(self.disk_reminder_check.isChecked()),
            "disk_threshold_gb": int(self.disk_threshold_spin.value()),
            "check_interval_seconds": 60,
            "cooldown_minutes": int(self.reminder_cooldown_spin.value()),
            "daily_enabled": bool(self.daily_reminder_check.isChecked()),
            "daily_time": self.daily_time_edit.time().toString("HH:mm"),
            "daily_message": self.daily_message_edit.text().strip()[:200],
        }
        data["background"] = {
            "enabled": bool(self.background_check.isChecked()),
            "allow_resume": bool(self.background_resume_check.isChecked()),
            "check_interval_seconds": int(self.background_interval_spin.value()),
            "missed_policy": str(self.background_missed_combo.currentData() or "skip"),
            "grace_seconds": 3600,
            "max_tasks": 30,
        }
        old_delegate = data.get("delegate")
        if not isinstance(old_delegate, dict):
            old_delegate = {}
        data["delegate"] = {
            "registry_path": old_delegate.get("registry_path", ""),
            "timeout_seconds": old_delegate.get("timeout_seconds", 120),
            "max_task_chars": old_delegate.get("max_task_chars", 20000),
            "roster_watch_enabled": bool(self.roster_watch_check.isChecked()),
            "roster_watch_hours": int(self.roster_watch_hours_spin.value()),
        }
        old_proactive = data.get("proactive")
        if not isinstance(old_proactive, dict):
            old_proactive = {}
        data["proactive"] = {
            "enabled": bool(self.proactive_check.isChecked()),
            "clipboard": bool(self.proactive_clipboard_check.isChecked()),
            "file_drop": bool(self.proactive_drop_check.isChecked()),
            "cooldown_seconds": int(self.proactive_cooldown_spin.value()),
            "min_chars": int(old_proactive.get("min_chars", 40) or 40),
            "max_chars": int(old_proactive.get("max_chars", 3000) or 3000),
            "max_per_hour": int(old_proactive.get("max_per_hour", 20) or 20),
        }

        # 说话气泡：保留界面上没暴露的键（check_interval_seconds），避免保存后被打回默认。
        old_bubble = data.get("bubble")
        if not isinstance(old_bubble, dict):
            old_bubble = {}
        bubble_sources = [
            name
            for name, check in (
                ("system", self.bubble_system_check),
                ("greeting", self.bubble_greeting_check),
                ("news", self.bubble_news_check),
                ("ai", self.bubble_ai_check),
            )
            if check.isChecked()
        ]
        data["bubble"] = {
            "enabled": bool(self.bubble_check.isChecked()),
            "check_interval_seconds": int(old_bubble.get("check_interval_seconds", 300) or 300),
            "idle_seconds": int(self.bubble_idle_spin.value()) * 60,
            "hourly_limit": int(self.bubble_hourly_spin.value()),
            "kind_cooldown_minutes": int(self.bubble_kind_cooldown_spin.value()),
            "quiet_start": self.bubble_quiet_start_edit.time().toString("HH:mm"),
            "quiet_end": self.bubble_quiet_end_edit.time().toString("HH:mm"),
            "sources": bubble_sources or ["greeting"],
            "news_query": str(self.bubble_news_query_edit.text() or "今日热点新闻").strip()[:60],
            "ai_enabled": bool(self.bubble_ai_check.isChecked()),
        }

        try:
            cfg.save(data)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", f"无法写入 config.json：{exc}")
            return

        changes = permission_audit.diff(old_permissions, data.get("permissions", {}))
        if changes:
            try:
                self.chat.log_audit_event(
                    "permission_change",
                    permission_audit.format_change(changes),
                    True,
                    "设置已保存并应用",
                )
            except Exception:
                # An audit write must not turn a successful settings save into
                # a failure; the permission change itself is already persisted.
                pass

        self.pet.apply_appearance(
            size=self.size_spin.value(),
            opacity=self.opacity_spin.value(),
            always_on_top=self.always_on_top_check.isChecked(),
        )
        skin_name = self.skin_combo.currentData()
        if skin_name and skin_name != getattr(self.pet, "pet_name", ""):
            if not self.pet.apply_skin(skin_name):
                QMessageBox.warning(
                    self, "形象切换失败",
                    f"无法切换到形象「{skins.display_name(skin_name)}」，"
                    "已保留当前形象；config 已保存，重启后生效。",
                )
        self.voice_bar.set_enabled(bool(self.voice_check.isChecked()))
        self.voice_bar.set_always_on_top(bool(self.always_on_top_check.isChecked()))
        if self.fullscreen_watcher is not None:
            self.fullscreen_watcher.set_enabled(bool(self.auto_hide_fullscreen_check.isChecked()))
        if self.reminder_monitor is not None:
            self.reminder_monitor.apply_config(cfg.load())
            self.reminder_monitor.start()
        if self.scheduler is not None:
            self.scheduler.apply_config(cfg.load())
        if self.delegate_reconfigure is not None:
            self.delegate_reconfigure(cfg.load())
        if self.roster_watch is not None:
            self.roster_watch.apply_config(cfg.load())
            self.roster_watch.start()
        if self.bubble_scheduler is not None:
            # apply_config 内部会按 enabled 自行 start/stop 定时器。
            self.bubble_scheduler.apply_config(cfg.load())
        self.chat.apply_config(cfg.load())
        self.status_label.setText("已保存并应用")
        self.accept()
