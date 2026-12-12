"""记忆窗口：查看/删除较早对话摘要和长期用户画像。

记忆只存在本机 memory.db；这里不提供“信任提升”，删除也不会影响工具授权。
"""
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from . import activity as activity_view
from . import ui_theme


class MemoryPanel(QDialog):
    def __init__(self, chat, parent=None):
        super().__init__(parent)
        self.chat = chat
        self.setWindowTitle("小伴 · 记忆")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(600, 520)
        self.resize(680, 600)
        self._build()
        self.refresh()

    def _store(self):
        return getattr(self.chat, "memory", None)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)

        title = QLabel("记忆与用户画像")
        title.setStyleSheet(ui_theme.font_css(ui_theme.FONT_TITLE, ui_theme.WEIGHT_SEMI))
        root.addWidget(title)
        subtitle = QLabel("内容存储在本机 memory.db；使用时会作为上下文发送给模型。")
        subtitle.setStyleSheet(ui_theme.muted_label_style())
        root.addWidget(subtitle)

        summary_row = QHBoxLayout()
        summary_label = QLabel("较早对话摘要")
        summary_label.setStyleSheet(ui_theme.font_css(weight=ui_theme.WEIGHT_SEMI))
        summary_row.addWidget(summary_label)
        summary_row.addStretch(1)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        summary_row.addWidget(refresh)
        clear_summary = QPushButton("清空摘要")
        clear_summary.clicked.connect(self._clear_summary)
        summary_row.addWidget(clear_summary)
        root.addLayout(summary_row)

        self.summary_edit = QTextEdit()
        self.summary_edit.setReadOnly(True)
        self.summary_edit.setFixedHeight(105)
        self.summary_edit.setPlaceholderText("暂无摘要；对话变长后会自动整理较早内容。")
        root.addWidget(self.summary_edit)

        facts_label = QLabel("长期记忆 / 用户画像")
        facts_label.setStyleSheet("font-weight: 600; margin-top: 4px;")
        root.addWidget(facts_label)

        # v1.0.7：加一列「状态」——模型主动记的偏好存成候选，用户得能看见
        # 并在面板上直接确认，否则候选永远停在「未确认」，等于没放宽。
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["标签", "内容", "状态", "更新时间"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.table, 1)

        form = QHBoxLayout()
        self.key_edit = QLineEdit()
        self.key_edit.setPlaceholderText("标签，如：称呼")
        self.key_edit.setMaximumWidth(180)
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("要长期记住的内容")
        form.addWidget(self.key_edit)
        form.addWidget(self.value_edit, 1)
        add = QPushButton("保存记忆")
        add.clicked.connect(self._add_fact)
        form.addWidget(add)
        # 同一行里输入框 22px、按钮 20px，基线不齐看着就歪——锁到同一高度。
        ui_theme.apply_control_height(self.key_edit, self.value_edit, add)
        root.addLayout(form)

        # v1.0.30：活动时间线。只在本机记录前台窗口的进程名和标题；可暂停、可清空。
        activity_row = QHBoxLayout()
        activity_label = QLabel("今天的活动（只在本机记录）")
        activity_label.setStyleSheet("font-weight: 600; margin-top: 4px;")
        activity_row.addWidget(activity_label)
        activity_row.addStretch(1)
        clear_activity = QPushButton("清空活动记录")
        clear_activity.clicked.connect(self._clear_activity)
        activity_row.addWidget(clear_activity)
        root.addLayout(activity_row)
        self.activity_edit = QTextEdit()
        self.activity_edit.setReadOnly(True)
        self.activity_edit.setFixedHeight(92)
        self.activity_edit.setPlaceholderText("今天还没有记录；托盘里可暂停活动记录。")
        root.addWidget(self.activity_edit)

        actions = QHBoxLayout()
        self.status = QLabel("")
        self.status.setStyleSheet(ui_theme.muted_label_style())
        actions.addWidget(self.status, 1)
        # v1.0.7：候选记忆必须有个「确认」出口，否则放宽写入只是把猜测
        # 永久停在候选态——用户看见却没法采纳，等于没做。
        self.confirm_button = QPushButton("确认选中")
        self.confirm_button.setToolTip("把选中的候选记忆转为正式记忆")
        self.confirm_button.clicked.connect(self._confirm_selected)
        actions.addWidget(self.confirm_button)
        delete = QPushButton("删除选中")
        delete.clicked.connect(self._delete_selected)
        actions.addWidget(delete)
        clear_all = QPushButton("清空全部记忆")
        clear_all.clicked.connect(self._clear_all)
        actions.addWidget(clear_all)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        root.addLayout(actions)

        self._controls = [
            self.summary_edit, self.table, self.key_edit, self.value_edit,
            add, delete, clear_all, clear_summary, refresh,
            self.activity_edit, clear_activity,
        ]

    def _set_available(self, available):
        for widget in self._controls:
            widget.setEnabled(bool(available))

    def refresh(self):
        store = self._store()
        if store is None:
            self._set_available(False)
            self.summary_edit.setPlainText("记忆库当前不可用。")
            self.table.setRowCount(0)
            self.status.setText("无法打开本地记忆库。")
            return
        self._set_available(True)
        try:
            summary = store.get_summary().get("summary", "")
            self.summary_edit.setPlainText(
                summary or "暂无摘要；对话变长后会自动整理较早内容。"
            )
            rows = store.fact_rows()
        except Exception as exc:
            self.summary_edit.setPlainText(f"读取失败：{exc}")
            self.table.setRowCount(0)
            return

        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            key = str(row.get("key", ""))
            key_item = QTableWidgetItem(key)
            key_item.setData(Qt.ItemDataRole.UserRole, key)
            self.table.setItem(row_index, 0, key_item)
            self.table.setItem(row_index, 1, QTableWidgetItem(str(row.get("value", ""))))
            # v1.0.7：候选记忆标出来——用户得知道哪条是自己让记的，
            # 哪条是小伴自己猜着记的。不标就等于把猜测混进了事实。
            candidate = str(row.get("confidence", "confirmed")) == "candidate"
            mark_item = QTableWidgetItem("候选·待确认" if candidate else "已确认")
            if candidate:
                mark_item.setToolTip(
                    "小伴从对话里自己总结的偏好，还没经你确认。"
                    "选中后点「确认选中」转成正式记忆，或直接删除。"
                )
                mark_item.setForeground(QBrush(QColor(ui_theme.TEXT_MUTED)))
            self.table.setItem(row_index, 2, mark_item)
            updated = float(row.get("updated_at", 0) or 0)
            stamp = time.strftime("%m-%d %H:%M", time.localtime(updated)) if updated else ""
            self.table.setItem(row_index, 3, QTableWidgetItem(stamp))

        self._refresh_activity(store)

    def _refresh_activity(self, store):
        """今天的活动时间线；读不到就写「没有记录」，不影响其它区域。"""
        try:
            now = time.localtime()
            start = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1))
            rows = store.list_activity(since=start, limit=300)
            lines = activity_view.format_timeline(rows, limit=40)
        except Exception as exc:
            self.activity_edit.setPlainText(f"读取活动记录失败：{exc}")
            return
        self.activity_edit.setPlainText(
            "\n".join(lines) or "今天还没有记录；托盘里可以暂停活动记录。")

    def _clear_activity(self):
        store = self._store()
        if store is None:
            return
        answer = QMessageBox.question(
            self,
            "清空活动记录",
            "清空全部活动时间线？长期记忆和摘要不会受影响。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        store.clear_activity()
        self.refresh()
        self.status.setText("已清空活动记录。")
        if not rows:
            self.status.setText("暂无长期记忆。随口说的稳定偏好小伴也会自己记下（存为候选），你在这里确认即可。")
        else:
            pending = sum(
                1 for row in rows
                if str(row.get("confidence", "confirmed")) == "candidate"
            )
            if pending:
                self.status.setText(
                    f"共 {len(rows)} 条长期记忆，其中 {pending} 条是小伴自己记的候选，等你确认。"
                )
            else:
                self.status.setText(f"共 {len(rows)} 条长期记忆。")

    def open_panel(self):
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def _selected_key(self):
        row = self.table.currentRow()
        if row < 0:
            return ""
        item = self.table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def _add_fact(self):
        store = self._store()
        if store is None:
            return
        key = self.key_edit.text().strip()
        value = self.value_edit.text().strip()
        if not key or not value:
            QMessageBox.warning(self, "保存记忆", "标签和内容都不能为空。")
            return
        try:
            store.set_fact(key, value)
        except Exception as exc:
            QMessageBox.warning(self, "保存记忆", f"保存失败：{exc}")
            return
        self.key_edit.clear()
        self.value_edit.clear()
        self.refresh()
        self.status.setText("已保存这条长期记忆。")

    def _confirm_selected(self):
        """v1.0.7：把选中的候选记忆升级为正式记忆。"""
        store = self._store()
        key = self._selected_key()
        if store is None or not key:
            self.status.setText("请先选中一条记忆。")
            return
        try:
            changed = store.confirm_fact(key)
        except Exception as exc:
            QMessageBox.warning(self, "确认记忆", f"确认失败：{exc}")
            return
        self.refresh()
        if changed:
            self.status.setText(f"已确认「{key}」，以后按正式记忆参考。")
        else:
            self.status.setText(f"「{key}」已经是正式记忆，无需再确认。")

    def _delete_selected(self):
        store = self._store()
        key = self._selected_key()
        if store is None or not key:
            self.status.setText("请先选中一条记忆。")
            return
        answer = QMessageBox.question(
            self,
            "删除记忆",
            f"删除长期记忆“{key}”？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        store.delete_fact(key)
        self.refresh()
        self.status.setText("已删除。")

    def _clear_summary(self):
        store = self._store()
        if store is None:
            return
        answer = QMessageBox.question(
            self,
            "清空摘要",
            "清空当前会话的较早对话摘要？长期记忆不会被删除。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        store.clear_summary()
        self.refresh()
        self.status.setText("已清空当前会话摘要。")

    def _clear_all(self):
        store = self._store()
        if store is None:
            return
        answer = QMessageBox.question(
            self,
            "清空全部记忆",
            "清空全部长期记忆和当前会话摘要？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        store.clear_facts()
        store.clear_summary()
        self.refresh()
        self.status.setText("已清空全部记忆。")
