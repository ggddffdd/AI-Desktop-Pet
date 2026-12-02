"""项目面板：查看/维护「项目记忆」，按项目看任务记录。

数据全部来自本地 SQLite（projects 表 + tasks.project 列），不联网、不读写文件内容。
"""
import os
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from . import ui_theme


class ProjectPanel(QDialog):
    """项目清单与维护入口。"""

    def __init__(self, chat, parent=None):
        super().__init__(parent)
        self.chat = chat
        self._rows = []
        self.setWindowTitle("小伴 · 项目")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(780, 460)
        self.resize(920, 540)
        self._build()
        self.refresh()

    def _store(self):
        return getattr(self.chat, "memory", None)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)

        title = QLabel("项目")
        title.setStyleSheet(ui_theme.font_css(ui_theme.FONT_TITLE, ui_theme.WEIGHT_SEMI))
        root.addWidget(title)
        subtitle = QLabel(
            "项目只记名字、目录、一句进度和最近文件，不读文件内容。"
            "把文件夹拖到桌宠上也能直接记为一个项目；后续任务会自动归到「当前项目」名下。"
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(ui_theme.muted_label_style())
        root.addWidget(subtitle)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["项目", "目录", "进度", "最近文件", "任务", "更新"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.status = QLabel("")
        self.status.setStyleSheet(ui_theme.muted_label_style())
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)

        self.current_btn = QPushButton("设为当前项目")
        self.current_btn.setToolTip("之后的对话任务会挂到它名下。")
        self.current_btn.setEnabled(False)
        self.current_btn.clicked.connect(self._set_current)
        footer.addWidget(self.current_btn)

        self.note_btn = QPushButton("改进度")
        self.note_btn.setEnabled(False)
        self.note_btn.clicked.connect(self._edit_note)
        footer.addWidget(self.note_btn)

        self.tasks_btn = QPushButton("查看任务")
        self.tasks_btn.setToolTip("只看这个项目的任务记录。")
        self.tasks_btn.setEnabled(False)
        self.tasks_btn.clicked.connect(self._open_tasks)
        footer.addWidget(self.tasks_btn)

        self.delete_btn = QPushButton("删除")
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self._delete)
        footer.addWidget(self.delete_btn)

        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        footer.addWidget(refresh)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        # 同排六个按钮统一高度，避免和最左侧状态文字基线错位
        ui_theme.apply_control_height(
            self.current_btn, self.note_btn, self.tasks_btn,
            self.delete_btn, refresh, close,
        )
        root.addLayout(footer)

    # ---------- 数据 ----------
    def _selected_name(self):
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            return str(self._rows[row].get("name", "") or "")
        return ""

    def refresh(self):
        store = self._store()
        if store is None:
            self.table.setRowCount(0)
            self._rows = []
            self.status.setText("无法打开本地记忆库。")
            return
        keep = self._selected_name()
        try:
            self._rows = store.list_projects(limit=100)
            counts = store.project_task_counts()
            current = store.get_current_project()
        except Exception as exc:
            self.table.setRowCount(0)
            self._rows = []
            self.status.setText(f"读取项目失败：{exc}")
            return

        self.table.setRowCount(len(self._rows))
        for index, item in enumerate(self._rows):
            name = str(item.get("name", "") or "")
            stamp = float(item.get("updated_at", 0) or 0)
            values = [
                ("★ " if name == current else "") + name,
                str(item.get("root_path", "") or ""),
                str(item.get("note", "") or ""),
                os.path.basename(str(item.get("last_file", "") or "")) or "",
                str(counts.get(name, 0)),
                time.strftime("%m-%d %H:%M", time.localtime(stamp)) if stamp else "",
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if column == 0 and name == current:
                    cell.setForeground(Qt.GlobalColor.darkGreen)
                self.table.setItem(index, column, cell)
            self.table.setRowHeight(index, 26)

        if keep:
            for index, item in enumerate(self._rows):
                if str(item.get("name", "")) == keep:
                    self.table.selectRow(index)
                    break
        self.status.setText(
            f"共 {len(self._rows)} 个项目"
            + (f"；当前项目：{current}" if current else "；未设置当前项目")
        )
        self._update_buttons()

    def _update_buttons(self):
        has_selection = bool(self._selected_name())
        for button in (self.current_btn, self.note_btn, self.tasks_btn, self.delete_btn):
            button.setEnabled(has_selection)

    # ---------- 操作 ----------
    def _set_current(self):
        name = self._selected_name()
        store = self._store()
        if not name or store is None:
            return
        try:
            store.set_current_project(name)
        except Exception as exc:
            self.status.setText(f"设置失败：{exc}")
            return
        self.refresh()

    def _edit_note(self):
        name = self._selected_name()
        store = self._store()
        if not name or store is None:
            return
        current = next(
            (item for item in self._rows if str(item.get("name", "")) == name), {}
        )
        text, ok = QInputDialog.getText(
            self, f"改进度 · {name}", "一句话进度：",
            text=str(current.get("note", "") or ""),
        )
        if not ok:
            return
        try:
            store.update_project_progress(name, note=text.strip())
        except Exception as exc:
            self.status.setText(f"保存失败：{exc}")
            return
        self.refresh()

    def _open_tasks(self):
        name = self._selected_name()
        if not name:
            return
        panel = getattr(self, "task_panel", None)
        if panel is not None:
            panel.open_panel(project=name)

    def _delete(self):
        name = self._selected_name()
        store = self._store()
        if not name or store is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle("删除项目")
        box.setText(
            f"从项目表里删掉「{name}」？\n\n"
            "只删这条项目记录，不会动磁盘上的文件夹，也不删已有的任务记录。"
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        try:
            store.delete_project(name)
            if store.get_current_project() == name:
                store.set_current_project("")
        except Exception as exc:
            self.status.setText(f"删除失败：{exc}")
            return
        self.refresh()

    # ---------- 对外 ----------
    def open_panel(self, task_panel=None):
        if task_panel is not None:
            self.task_panel = task_panel
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def refresh_if_visible(self):
        if self.isVisible():
            self.refresh()
