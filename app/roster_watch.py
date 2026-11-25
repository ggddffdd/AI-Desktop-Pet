"""名册自维护定期提醒（G5，v0.26.0）。

与 ReminderMonitor 同约定：**只发提醒，绝不执行任何动作**。定期只读扫描
（agent_scanner），发现新候选/失效记录时提醒大哥；入册/停用一律由大哥点名确认。
- 默认关（delegate.roster_watch_enabled=False），设置页显式开启；
- 指纹去重：同一批发现只提醒一次（QSettings 落 last_fp），不重复打扰；
- 全屏静默（set_quiet）与 ReminderMonitor 一致；
- 通信录未就绪（派单家族关闭）时静默跳过，不报错、不扫描。
"""
import time

from PySide6.QtCore import QObject, QSettings, QTimer, Signal

from . import agent_scanner


def _default_registry():
    from . import delegate_cli
    return getattr(delegate_cli.client(), "registry", None)


class RosterWatch(QObject):
    """QTimer-driven roster checker; emits only notifications, never actions."""

    reminder = Signal(str, str)  # title, message

    def __init__(self, config, registry_getter=None, parent=None,
                 clock=time.time, settings=None, scanner=None):
        super().__init__(parent)
        self.registry_getter = registry_getter or _default_registry
        self.clock = clock
        self.settings = settings or QSettings("AI Desktop Pet", "Xiaoban")
        self.scanner = scanner or agent_scanner
        self.enabled = False
        self.quiet = False
        self._started = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_once)
        self.apply_config(config)

    def apply_config(self, config):
        delegate = (config or {}).get("delegate", {}) or {}
        if not isinstance(delegate, dict):
            delegate = {}
        self.enabled = bool(delegate.get("roster_watch_enabled", False))
        hours = max(1, min(168, int(delegate.get("roster_watch_hours", 24) or 24)))
        self.timer.setInterval(hours * 3600 * 1000)
        if self.enabled:
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()

    def start(self):
        if not self.enabled:
            return
        if not self.timer.isActive():
            self.timer.start()
        if not self._started:
            self._started = True
            QTimer.singleShot(8000, self.check_once)

    def set_quiet(self, quiet):
        self.quiet = bool(quiet)

    def stop(self):
        self.timer.stop()

    def _build_message(self, report):
        counts = report.get("counts", {})
        parts = []
        cli = report.get("new_cli", []) or []
        gui = report.get("new_gui", []) or []
        stale = report.get("stale", []) or []
        if cli:
            names = "、".join(str(c.get("name", "")) for c in cli[:5])
            more = f" 等{len(cli)}个" if len(cli) > 5 else ""
            parts.append(f"新 CLI 候选：{names}{more}")
        if gui:
            names = "、".join(str(c.get("name", "")) for c in gui[:5])
            more = f" 等{len(gui)}个" if len(gui) > 5 else ""
            parts.append(f"新 GUI 候选：{names}{more}")
        if stale:
            names = "、".join(str(s.get("agent_name", "")) for s in stale[:5])
            more = f" 等{len(stale)}个" if len(stale) > 5 else ""
            parts.append(f"失效记录：{names}{more}")
        if not parts:
            return ""
        body = "；".join(parts)
        return (
            f"{body}。点名「把 X 入册」我才会登记（逐项确认），或到设置页处理；"
            "我不会自动入册/停用。"
        )

    def check_once(self):
        if not self.enabled or self.quiet:
            return
        try:
            registry = self.registry_getter()
        except Exception:
            registry = None
        if registry is None:
            return
        try:
            report = self.scanner.scan(registry)
        except Exception:
            return
        fp = self.scanner.fingerprint(report)
        if not fp:
            return
        try:
            last = str(self.settings.value("roster_watch/last_fp", "") or "")
        except Exception:
            last = ""
        if fp == last:
            return  # 同一批发现已提醒过，不重复打扰
        message = self._build_message(report)
        if not message:
            return
        self.reminder.emit("Agent 名册自维护", message)
        try:
            self.settings.setValue("roster_watch/last_fp", fp)
            self.settings.setValue("roster_watch/last_at", float(self.clock()))
        except Exception:
            pass