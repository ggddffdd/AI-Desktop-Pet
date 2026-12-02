"""操作审计查看器：按操作/时间筛选并导出 CSV。

审计只记录本机操作结果，不改变任何动作权限；查看和导出都不需要管理员权限。
"""
import csv
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from . import ui_theme

ACTION_LABELS = {
    "open_website": "打开网站",
    "open_app": "打开应用",
    "focus_app": "切换窗口",
    "adjust_volume": "调整音量",
    "set_volume": "精确设置音量",
    "open_settings": "打开设置",
    "browser_navigate": "浏览器导航",
    "browser_click": "点击网页",
    "browser_fill": "填写网页",
    "clipboard_write": "写入剪贴板",
    "clipboard_write_files": "把文件放进剪贴板",
    "start_menu_open": "启动开始菜单应用",
    "window_control": "控制窗口",
    "media_control": "控制媒体",
    "type_text": "输入文字",
    "create_text_file": "创建文件",
    "clean_temp_files": "清理临时文件",
    "scan_temp_cleanup": "扫描临时文件",
    "plan": "计划审批",
    "permission_change": "权限变更",
    "permission_denied": "权限拒绝",
    "action_rejected": "动作未通过",
}

def audit_status(action, approved):
    """Keep permission events understandable without overloading approval."""
    if action == "permission_change":
        return "已应用"
    if action in {"permission_denied", "action_rejected"}:
        return "拒绝"
    return "批准" if approved else "取消"

TIME_FILTERS = (
    ("全部时间", None),
    ("最近 24 小时", 24 * 60 * 60),
    ("最近 7 天", 7 * 24 * 60 * 60),
    ("最近 30 天", 30 * 24 * 60 * 60),
)


class AuditPanel(QDialog):
    def __init__(self, chat, parent=None):
        super().__init__(parent)
        self.chat = chat
        self._rows = []
        self.setWindowTitle("小伴 · 操作审计")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(760, 520)
        self.resize(900, 620)
        self._build()
        self.refresh()

    def _store(self):
        return getattr(self.chat, "memory", None)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)

        title = QLabel("操作审计")
        title.setStyleSheet(ui_theme.font_css(ui_theme.FONT_TITLE, ui_theme.WEIGHT_SEMI))
        root.addWidget(title)
        subtitle = QLabel(
            "记录计划审批、电脑操作结果，以及权限变更/权限拒绝；只存本机 memory.db，"
            "不改变动作权限。"
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(ui_theme.muted_label_style())
        root.addWidget(subtitle)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("操作"))
        self.action_combo = QComboBox()
        self.action_combo.setMinimumWidth(150)
        self.action_combo.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.action_combo)
        filters.addWidget(QLabel("时间"))
        self.time_combo = QComboBox()
        for label, _seconds in TIME_FILTERS:
            self.time_combo.addItem(label)
        self.time_combo.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.time_combo)
        filters.addStretch(1)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        filters.addWidget(refresh)
        export = QPushButton("导出 CSV")
        export.clicked.connect(self._export)
        filters.addWidget(export)
        # 实测这一行 y≈70 处 QComboBox 22px、QPushButton 20px，高度不齐看着就歪。
        ui_theme.apply_control_height(self.action_combo, self.time_combo, refresh, export)
        root.addLayout(filters)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["时间", "操作", "详情", "结果", "状态"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.status = QLabel("")
        self.status.setStyleSheet(ui_theme.muted_label_style())
        footer.addWidget(self.status, 1)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        root.addLayout(footer)

    def _selected_action(self):
        value = self.action_combo.currentData() if self.action_combo.count() else None
        return str(value) if value else ""

    def _selected_since(self):
        index = max(0, self.time_combo.currentIndex())
        seconds = TIME_FILTERS[index][1] if index < len(TIME_FILTERS) else None
        return time.time() - seconds if seconds else None

    def refresh(self):
        store = self._store()
        if store is None:
            self.table.setRowCount(0)
            self._rows = []
            self.status.setText("无法打开本地记忆库。")
            return
        selected = self._selected_action()
        try:
            actions = store.audit_actions()
        except Exception:
            actions = []
        self.action_combo.blockSignals(True)
        self.action_combo.clear()
        self.action_combo.addItem("全部操作", "")
        for item in actions:
            raw = str(item.get("action", ""))
            if not raw:
                continue
            label = ACTION_LABELS.get(raw, raw)
            self.action_combo.addItem(f"{label}（{int(item.get('count', 0) or 0)}）", raw)
        if selected:
            index = self.action_combo.findData(selected)
            if index >= 0:
                self.action_combo.setCurrentIndex(index)
        self.action_combo.blockSignals(False)

        try:
            rows = store.audit_rows(
                limit=500,
                action=self._selected_action() or None,
                since=self._selected_since(),
            )
        except Exception as exc:
            self.table.setRowCount(0)
            self._rows = []
            self.status.setText(f"读取审计失败：{exc}")
            return

        self._rows = rows
        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            stamp = float(row.get("created_at", 0) or 0)
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp)) if stamp else ""
            action = str(row.get("action", ""))
            detail = str(row.get("detail", ""))
            result = str(row.get("result", ""))
            approved = bool(row.get("approved"))
            values = [
                when,
                ACTION_LABELS.get(action, action),
                detail,
                result,
                audit_status(action, approved),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 4:
                    if action == "permission_change":
                        color = Qt.GlobalColor.darkBlue
                    elif action in {"permission_denied", "action_rejected"}:
                        color = Qt.GlobalColor.darkRed
                    else:
                        color = Qt.GlobalColor.darkGreen if approved else Qt.GlobalColor.darkYellow
                    item.setForeground(color)
                self.table.setItem(row_index, column, item)
        self.status.setText(
            f"显示 {len(rows)} 条记录；筛选条件只影响当前视图，导出使用当前筛选结果。"
            if rows else "当前筛选条件下没有审计记录。"
        )

    def _export(self):
        if not self._rows:
            self.status.setText("当前没有可导出的审计记录。")
            return
        default_name = time.strftime("小伴审计-%Y%m%d-%H%M.csv")
        path, _selected = QFileDialog.getSaveFileName(
            self, "导出审计记录", default_name, "CSV 文件 (*.csv)"
        )
        if not path:
            return
        try:
            self.export_rows(path, self._rows)
        except Exception as exc:
            self.status.setText(f"导出失败：{exc}")
            return
        self.status.setText(f"已导出 {len(self._rows)} 条记录：{path}")

    @staticmethod
    def export_rows(path, rows):
        """Write the current rows as UTF-8 CSV; guarded against Excel formulas."""
        def safe(value):
            text = str(value or "")
            if text.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@"):
                return "'" + text
            return text


        with open(path, "w", encoding="utf-8-sig", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(["时间", "操作", "详情", "结果", "状态"])
            for row in rows:
                stamp = float(row.get("created_at", 0) or 0)
                when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp)) if stamp else ""
                action = str(row.get("action", ""))
                writer.writerow([
                    when,
                    ACTION_LABELS.get(action, action),
                    safe(row.get("detail", "")),
                    safe(row.get("result", "")),
                    audit_status(action, bool(row.get("approved"))),
                ])
        return path

    def open_panel(self):
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()
