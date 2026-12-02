"""Local task journal viewer.

The journal is read-only for history. "带回对话" only pre-fills the original
goal; "继续任务" explicitly resumes one interrupted task and never replays a
successful or in-flight action automatically.
"""
import re
import time

from PySide6.QtCore import QDateTime, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import batch_presentation
from . import ui_theme
from .memory import RESUMABLE_STATUSES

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


class ScheduleDialog(QDialog):
    """新增定时任务：只描述「何时、提醒什么」，不授予任何执行权限。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("小伴 · 新增定时任务")
        self.setMinimumWidth(430)
        form = QFormLayout(self)
        form.setContentsMargins(18, 16, 18, 14)
        form.setSpacing(9)

        form.addRow(QLabel("到点只提醒；真正执行仍需在对话里确认。"))
        self.goal_edit = QLineEdit()
        self.goal_edit.setPlaceholderText("例如：九点检查今日计划")
        self.goal_edit.setMaxLength(2000)
        form.addRow("目标文字", self.goal_edit)

        self.kind_combo = QComboBox()
        self.kind_combo.addItem("一次性（指定日期时间）", "once")
        self.kind_combo.addItem("每天（HH:mm）", "daily")
        self.kind_combo.addItem("每隔 N 分钟", "interval")
        form.addRow("重复方式", self.kind_combo)

        self.when_edit = QDateTimeEdit()
        self.when_edit.setCalendarPopup(True)
        self.when_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.when_edit.setDateTime(QDateTime.currentDateTime().addSecs(3600))
        form.addRow("执行时间", self.when_edit)

        self.daily_edit = QLineEdit("09:00")
        self.daily_edit.setPlaceholderText("09:00")
        form.addRow("每天时刻", self.daily_edit)

        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 43200)
        self.interval_spin.setValue(60)
        self.interval_spin.setSuffix(" 分钟")
        form.addRow("间隔", self.interval_spin)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("只提醒（默认，最安全）", "notify")
        self.mode_combo.addItem("定时续跑已中断任务（需设置里开启）", "resume")
        form.addRow("到点方式", self.mode_combo)

        self.ref_edit = QLineEdit()
        self.ref_edit.setPlaceholderText("任务记录里的编号，仅续跑模式需要")
        form.addRow("续跑任务编号", self.ref_edit)

        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("可选备注")
        form.addRow("备注", self.note_edit)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("加入队列")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(save)
        form.addRow(row)

    def payload(self):
        """返回给调度器的安全参数；任何坏输入返回 None，不半写入。"""
        goal = self.goal_edit.text().strip()
        kind = str(self.kind_combo.currentData() or "notify")
        mode = str(self.mode_combo.currentData() or "notify")
        if not goal or kind not in {"once", "daily", "interval"}:
            return None
        if kind == "once":
            value = int(self.when_edit.dateTime().toSecsSinceEpoch())
            if value <= int(time.time()) + 30:
                return None
        elif kind == "daily":
            value = self.daily_edit.text().strip()
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
                return None
        else:
            value = max(1, int(self.interval_spin.value())) * 60
            if not 60 <= value <= 30 * 86400:
                return None
        ref = 0
        if mode == "resume":
            try:
                ref = int(self.ref_edit.text().strip())
            except (TypeError, ValueError):
                return None
            if ref <= 0:
                return None
        return {
            "goal": goal,
            "schedule_kind": kind,
            "schedule_value": value,
            "mode": mode,
            "task_id": ref,
            "note": self.note_edit.text().strip()[:500],
        }


class TaskPanel(QDialog):
    resume_requested = Signal(str)  # prefill the original goal
    continue_requested = Signal(int)  # resume an interrupted task by id
    scheduled_start_requested = Signal(str, int)  # goal, referenced task id

    def __init__(self, chat, scheduler=None, parent=None):
        super().__init__(parent)
        self.chat = chat
        self.scheduler = scheduler
        self._rows = []
        self._sched_rows = []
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
        self.refresh_scheduled()

    def _store(self):
        return getattr(self.chat, "memory", None)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # ---- 第一页：历史任务（控件名保持不变，既有判据无需改） ----
        history = QWidget()
        hv = QVBoxLayout(history)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(10)
        title = QLabel("任务记录")
        title.setStyleSheet(ui_theme.font_css(ui_theme.FONT_TITLE, ui_theme.WEIGHT_SEMI))
        hv.addWidget(title)
        subtitle = QLabel(
            "记录每次请求的目标、计划、动作和结果。进程崩溃后未结束的任务会标为“已中断”；"
            "“继续任务”会带着原目标和已完成动作重新运行，但不会自动重放已成功动作；"
            "“带回对话”只预填原目标。"
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(ui_theme.muted_label_style())
        hv.addWidget(subtitle)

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
        hv.addWidget(self.table, 1)

        self.batch_detail = QTextBrowser()
        self.batch_detail.setReadOnly(True)
        self.batch_detail.setMaximumHeight(76)
        self.batch_detail.setPlainText("选中一条任务可查看每步的确认方式。")
        self.batch_detail.setStyleSheet(
            "QTextBrowser{background:#FAFAFA;border:1px solid #E0E0E0;"
            "border-radius:6px;padding:4px;color:#444;font-size:11px;}"
        )
        hv.addWidget(self.batch_detail)

        footer = QHBoxLayout()
        self.status = QLabel("")
        self.status.setStyleSheet(ui_theme.muted_label_style())
        footer.addWidget(self.status, 1)
        self.continue_btn = QPushButton("继续任务")
        self.continue_btn.setToolTip(
            "已中断、已停止、出错或计划未走完的任务可继续；已执行过的动作不会自动重放。"
        )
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
        ui_theme.apply_control_height(
            self.continue_btn, self.resume_btn, refresh, close
        )
        hv.addLayout(footer)
        self.tabs.addTab(history, "任务历史")

        # ---- 第二页：后台定时任务（到点只提醒，不自动放行副作用） ----
        scheduled = QWidget()
        sv = QVBoxLayout(scheduled)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(10)
        head = QLabel("后台任务队列")
        head.setStyleSheet(ui_theme.font_css(ui_theme.FONT_TITLE, ui_theme.WEIGHT_SEMI))
        sv.addWidget(head)
        tip = QLabel(
            "到点只把目标放进待启动队列并发通知；点“立即开始”才送进对话，之后每步仍要确认。"
            "“定时续跑”需先在设置里开启，且只适用于已中断的任务；高风险步骤依旧逐项确认。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet(ui_theme.muted_label_style())
        sv.addWidget(tip)

        self.sched_table = QTableWidget(0, 6)
        self.sched_table.setHorizontalHeaderLabels(
            ["编号", "目标", "重复规则", "到点方式", "下次运行", "状态 / 上次触发"]
        )
        self.sched_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sched_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.sched_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sched_table.itemSelectionChanged.connect(self._update_sched_buttons)
        self.sched_table.verticalHeader().setVisible(False)
        sched_header = self.sched_table.horizontalHeader()
        sched_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        sched_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        sched_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        sched_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        sched_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        sched_header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        sv.addWidget(self.sched_table, 1)

        sched_footer = QHBoxLayout()
        self.sched_status = QLabel("")
        self.sched_status.setStyleSheet(ui_theme.muted_label_style())
        sched_footer.addWidget(self.sched_status, 1)
        self.sched_add_btn = QPushButton("新增任务")
        self.sched_add_btn.clicked.connect(self._add_scheduled)
        sched_footer.addWidget(self.sched_add_btn)
        self.sched_toggle_btn = QPushButton("暂停")
        self.sched_toggle_btn.setEnabled(False)
        self.sched_toggle_btn.clicked.connect(self._toggle_scheduled)
        sched_footer.addWidget(self.sched_toggle_btn)
        self.sched_start_btn = QPushButton("立即开始")
        self.sched_start_btn.setEnabled(False)
        self.sched_start_btn.setToolTip("把目标送进对话；真正执行仍需正常确认。")
        self.sched_start_btn.clicked.connect(self._start_scheduled)
        sched_footer.addWidget(self.sched_start_btn)
        self.sched_delete_btn = QPushButton("删除")
        self.sched_delete_btn.setEnabled(False)
        self.sched_delete_btn.clicked.connect(self._delete_scheduled)
        sched_footer.addWidget(self.sched_delete_btn)
        sched_refresh = QPushButton("刷新")
        sched_refresh.clicked.connect(self.refresh_scheduled)
        sched_footer.addWidget(sched_refresh)
        ui_theme.apply_control_height(
            self.sched_add_btn, self.sched_toggle_btn, self.sched_start_btn,
            self.sched_delete_btn, sched_refresh,
        )
        sv.addLayout(sched_footer)
        self.tabs.addTab(scheduled, "定时任务")

    def set_scheduler(self, scheduler):
        self.scheduler = scheduler
        self.refresh_scheduled()

    # ---------- 后台定时任务页 ----------
    def refresh_scheduled(self):
        if self.scheduler is None:
            self._sched_rows = []
            self.sched_table.setRowCount(0)
            self.sched_status.setText("后台任务队列尚未就绪。")
            return
        try:
            rows = self.scheduler.tasks()
        except Exception as exc:
            rows = []
            self.sched_status.setText(f"读取定时任务失败：{exc}")
        self._sched_rows = rows
        self.sched_table.setRowCount(len(rows))
        for index, task in enumerate(rows):
            kind = str(task.get("schedule_kind", ""))
            value = task.get("schedule_value", "")
            if kind == "once":
                rule = "一次性 " + time.strftime(
                    "%m-%d %H:%M", time.localtime(float(value or 0))
                )
            elif kind == "daily":
                rule = f"每天 {value}"
            else:
                rule = f"每 {int(float(value or 0)) // 60} 分钟"
            if self.scheduler is not None:
                mode_label, downgrade_reason = self.scheduler.mode_text(task)
            else:
                mode_label, downgrade_reason = "只提醒", ""
            state = {
                "active": "启用", "paused": "已暂停",
                "done": "已结束", "cancelled": "已取消",
            }.get(task.get("status", ""), task.get("status", ""))
            last = str(task.get("last_fire_status", "") or "")
            if last == "missed":
                state += " · 上次错过未补跑"
            elif last == "fired":
                state += " · 上次已触发"
            values = [
                str(task.get("id", 0)),
                str(task.get("goal", "")),
                rule + (f" · {task['note']}" if task.get("note") else ""),
                mode_label,
                self.scheduler.next_run_text(task),
                state,
            ]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setToolTip(
                    downgrade_reason if column == 3 and downgrade_reason else text
                )
                self.sched_table.setItem(index, column, cell)
        self.sched_status.setText(
            f"共 {len(rows)} 条定时任务；到点只提醒，不自动放行副作用。"
            if rows else "还没有定时任务。"
        )
        self._update_sched_buttons()

    def _sched_selection(self):
        row = self.sched_table.currentRow()
        if 0 <= row < len(self._sched_rows):
            return self._sched_rows[row]
        return None

    def _update_sched_buttons(self):
        task = self._sched_selection()
        self.sched_add_btn.setEnabled(self.scheduler is not None)
        for button in (
            self.sched_toggle_btn, self.sched_start_btn, self.sched_delete_btn
        ):
            button.setEnabled(task is not None)
        if task is not None:
            self.sched_toggle_btn.setText(
                "恢复" if task.get("status") == "paused" else "暂停"
            )

    def _add_scheduled(self):
        if self.scheduler is None:
            self.sched_status.setText("后台任务队列尚未就绪。")
            return
        dialog = ScheduleDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        payload = dialog.payload()
        if payload is None:
            self.sched_status.setText("参数无效：目标为空、时间已过或续跑编号不正确。")
            return
        task = self.scheduler.add(**payload)
        self.sched_status.setText(
            f"已加入队列 #{task['id']}。" if task else "未能加入队列，请检查参数或上限。"
        )
        self.refresh_scheduled()

    def _toggle_scheduled(self):
        task = self._sched_selection()
        if task is None or self.scheduler is None:
            return
        task_id = int(task.get("id", 0) or 0)
        if task.get("status") == "paused":
            ok = self.scheduler.resume(task_id)
            self.sched_status.setText("任务已恢复。" if ok else "恢复失败。")
        else:
            ok = self.scheduler.pause(task_id)
            self.sched_status.setText("任务已暂停。" if ok else "暂停失败。")
        self.refresh_scheduled()

    def _start_scheduled(self):
        task = self._sched_selection()
        if task is None:
            return
        goal = str(task.get("goal", "") or "").strip()
        if not goal:
            self.sched_status.setText("这条任务没有可送进对话的目标。")
            return
        self.scheduled_start_requested.emit(goal, int(task.get("task_id", 0) or 0))
        self.hide()

    def _delete_scheduled(self):
        task = self._sched_selection()
        if task is None or self.scheduler is None:
            return
        if self.scheduler.remove(int(task.get("id", 0) or 0)):
            self.sched_status.setText("定时任务已删除。")
        else:
            self.sched_status.setText("删除失败。")
        self.refresh_scheduled()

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
        self.continue_btn.setEnabled(status in RESUMABLE_STATUSES)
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
        if str(item.get("status", "")) not in RESUMABLE_STATUSES:
            self.status.setText("这条任务不能继续：还在运行，或者已经完成。")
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
        if store is not None and task_id > 0 and str(self._rows[row].get("status", "")) in RESUMABLE_STATUSES:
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
        self.refresh_scheduled()
        self.show()
        self.raise_()
        self.activateWindow()

    def refresh_if_visible(self):
        if self.isVisible():
            self.refresh()
