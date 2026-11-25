"""Local task journal viewer.

The journal is read-only for history. "带回对话" only pre-fills the original
goal; "继续任务" explicitly resumes one interrupted task and never replays a
successful or in-flight action automatically.
"""
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
)

from . import batch_presentation

STATUS_LABELS = {
    "running": "进行中",
    "completed": "已完成",
    "incomplete": "计划未走完",
    "failed": "失败",
    "cancelled": "已取消",
    "interrupted": "已中断",
}

STATUS_COLORS = {
    "running": Qt.GlobalColor.darkBlue,
    "completed": Qt.GlobalColor.darkGreen,
    "incomplete": Qt.GlobalColor.darkYellow,
    "failed": Qt.GlobalColor.red,
    "cancelled": Qt.GlobalColor.gray,
    "interrupted": Qt.GlobalColor.darkYellow,
}


class TaskPanel(QDialog):
    resume_requested = Signal(str)  # prefill the original goal
    continue_requested = Signal(int)  # resume an interrupted task by id

    def __init__(self, chat, parent=None):
        super().__init__(parent)
        self.chat = chat
        self._rows = []
        self._batch_views = {}
        self._project_filter = None
        self.setWindowTitle("小伴 · 任务记录")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(760, 500)
        self.resize(900, 590)
        self._build()
        self.refresh()

    def _store(self):
        return getattr(self.chat, "memory", None)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)

        title = QLabel("任务记录")
        title.setStyleSheet("font-size: 20px; font-weight: 600;")
        root.addWidget(title)
        subtitle = QLabel(
            "记录每次请求的目标、计划、动作和结果。进程崩溃后未结束的任务会标为“已中断”；"
            "“继续任务”会带着原目标和已完成动作重新运行，但不会自动重放已成功动作；"
            "“带回对话”只预填原目标。"
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #777;")
        root.addWidget(subtitle)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["时间", "状态", "目标", "计划 / 动作", "执行方式", "进度", "错误 / 说明"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        self.batch_detail = QTextBrowser()
        self.batch_detail.setReadOnly(True)
        self.batch_detail.setMaximumHeight(76)
        self.batch_detail.setPlainText("选中一条任务可查看每步的确认方式。")
        self.batch_detail.setStyleSheet(
            "QTextBrowser{background:#FAFAFA;border:1px solid #E0E0E0;"
            "border-radius:6px;padding:4px;color:#444;font-size:11px;}"
        )
        root.addWidget(self.batch_detail)

        footer = QHBoxLayout()
        self.status = QLabel("")
        self.status.setStyleSheet("color: #777;")
        footer.addWidget(self.status, 1)
        self.continue_btn = QPushButton("继续任务")
        self.continue_btn.setToolTip("仅对已中断任务可用；已完成动作不会自动重放。")
        self.continue_btn.setEnabled(False)
        self.continue_btn.clicked.connect(self._continue)
        footer.addWidget(self.continue_btn)
        self.resume_btn = QPushButton("带回对话")
        self.resume_btn.clicked.connect(self._resume)
        footer.addWidget(self.resume_btn)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        footer.addWidget(refresh)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        root.addLayout(footer)

    def refresh(self):
        store = self._store()
        if store is None:
            self.table.setRowCount(0)
            self._rows = []
            self.status.setText("无法打开本地任务库。")
            return
        selected_id = 0
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            selected_id = int(self._rows[row].get("id", 0) or 0)
        try:
            rows = store.task_rows(limit=200, project=self._project_filter)
        except Exception as exc:
            self.table.setRowCount(0)
            self._rows = []
            self.status.setText(f"读取任务失败：{exc}")
            return

        self._rows = rows
        self._batch_views = {}
        self.table.setRowCount(len(rows))
        for row_index, item in enumerate(rows):
            stamp = float(item.get("created_at", 0) or 0)
            when = time.strftime("%m-%d %H:%M:%S", time.localtime(stamp)) if stamp else ""
            status = str(item.get("status", ""))
            goal = str(item.get("goal", ""))
            plan_title = str(item.get("plan_title", ""))
            planned = int(item.get("planned_steps", 0) or 0)
            action_count = int(item.get("action_count", 0) or 0)
            resume_count = int(item.get("resume_count", 0) or 0)
            resume_choice = str(item.get("resume_choice", "") or "")
            detail = plan_title
            if planned or action_count or resume_count:
                plan_part = f"计划 {planned} 步" if planned else ""
                action_part = f"动作 {action_count} 次" if action_count else ""
                resume_part = f"续跑 {resume_count} 次" if resume_count else ""
                choice_part = (
                    "上次选择：继续" if resume_choice == "continue"
                    else "上次选择：重开" if resume_choice == "restart" else ""
                )
                detail = " · ".join(
                    part for part in (plan_title, plan_part, action_part, resume_part, choice_part)
                    if part
                )
            progress_total = int(item.get("progress_total", 0) or 0)
            progress_step = int(item.get("progress_step", 0) or 0)
            progress_label = str(item.get("progress_label", "") or "")
            if progress_total:
                progress_step = max(0, min(progress_step, progress_total))
                if status == "completed":
                    progress_step = progress_total
                detail = f"{detail} · 进度 {progress_step}/{progress_total}".strip(" ·")
                if status == "running" and progress_label:
                    detail = f"{detail} · 当前：{progress_label}"
            error = str(item.get("error", ""))
            task_id = int(item.get("id", 0) or 0)
            try:
                actions = store.task_actions(task_id) if task_id > 0 else []
            except Exception:
                actions = []
            view = batch_presentation.batch_summary(
                item.get("plan_json", ""), actions, status=status
            )
            self._batch_views[task_id] = view
            color = batch_presentation.CHUNK_COLORS.get(
                view["chunk"], batch_presentation.CHUNK_COLORS["none"]
            )
            values = [
                when,
                STATUS_LABELS.get(status, status),
                goal,
                detail,
                view["label"],
                "",
                error,
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if column == 1:
                    cell.setForeground(STATUS_COLORS.get(status, Qt.GlobalColor.black))
                elif column == 4:
                    cell.setForeground(QColor(color))
                self.table.setItem(row_index, column, cell)
            progress = QProgressBar()
            progress.setRange(0, max(1, progress_total))
            progress.setValue(progress_step if progress_total else 0)
            progress.setTextVisible(True)
            progress.setFormat(
                view["progress_format"] if view["steps"]
                else (f"{progress_step}/{progress_total}" if progress_total else "—")
            )
            progress.setToolTip(
                "\n".join(view["detail_lines"]) if view["detail_lines"]
                else "没有可展示的计划步骤"
            )
            progress.setMaximumHeight(16)
            progress.setStyleSheet(
                "QProgressBar{border:1px solid #D5D5D5;border-radius:4px;background:#F4F4F4;"
                "color:#444;font-size:10px;text-align:center;}"
                f"QProgressBar::chunk{{background:{color};border-radius:3px;}}"
            )
            self.table.setCellWidget(row_index, 5, progress)
            if int(item.get("id", 0) or 0) == selected_id:
                self.table.selectRow(row_index)

        self.status.setText(
            f"显示 {len(rows)} 条任务记录。" if rows else "还没有任务记录。"
        )
        self._update_buttons()

    def _update_buttons(self):
        row = self.table.currentRow()
        status = ""
        if 0 <= row < len(self._rows):
            status = str(self._rows[row].get("status", "") or "")
        self.continue_btn.setEnabled(status == "interrupted")
        self._update_batch_detail()

    def _update_batch_detail(self):
        """选中行时列出每步的确认方式，让批量是否生效一眼可见。"""
        row = self.table.currentRow()
        view = None
        if 0 <= row < len(self._rows):
            task_id = int(self._rows[row].get("id", 0) or 0)
            view = self._batch_views.get(task_id)
        lines = list((view or {}).get("detail_lines") or [])
        self.batch_detail.setPlainText(
            "\n".join(lines) if lines else "选中一条任务可查看每步的确认方式。"
        )

    def _continue(self):
        row = self.table.currentRow()
        if not (0 <= row < len(self._rows)):
            self.status.setText("请先选择一条任务记录。")
            return
        item = self._rows[row]
        task_id = int(item.get("id", 0) or 0)
        if task_id <= 0:
            self.status.setText("这条任务没有可用的任务编号。")
            return
        if str(item.get("status", "")) != "interrupted":
            self.status.setText("只有“已中断”的任务可以继续。")
            return
        self.continue_requested.emit(task_id)
        self.hide()

    def _resume(self):
        row = self.table.currentRow()
        if not (0 <= row < len(self._rows)):
            self.status.setText("请先选择一条任务记录。")
            return
        goal = str(self._rows[row].get("goal", "")).strip()
        if not goal:
            self.status.setText("这条任务没有可带回的目标。")
            return
        task_id = int(self._rows[row].get("id", 0) or 0)
        store = self._store()
        if store is not None and task_id > 0 and str(self._rows[row].get("status", "")) == "interrupted":
            try:
                store.record_resume_choice(task_id, "restart")
            except Exception:
                pass
        self.resume_requested.emit(goal)
        self.hide()

    def open_panel(self, project=None):
        """不带参数= 全部任务；带项目名= 只看这个项目的任务。"""
        self._project_filter = project or None
        self.setWindowTitle(
            f"小伴 · 任务记录（{self._project_filter}）"
            if self._project_filter else "小伴 · 任务记录"
        )
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def refresh_if_visible(self):
        if self.isVisible():
            self.refresh()
