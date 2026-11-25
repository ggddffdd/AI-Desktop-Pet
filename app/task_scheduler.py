"""后台任务队列：定时产生「到点事件」，绝不执行任何副作用。

设计红线（与 ReminderMonitor 一致，且更严格）：
- 调度器只回答「哪个任务到点了」，不调用工具、不请求模型、不直接打开软件。
- 默认模式 notify：到点只标记待启动并发通知；用户点「立即开始」才走正常确认链路。
- 可选模式 resume：定时续跑一个已中断任务，必须同时满足配置开关与目标任务状态，
  降级时如实给出原因；续跑后每一步仍走既有确认闸门，高风险步骤仍逐项确认。
- 同一槽位幂等：进程重启、多次 tick、错过补跑都不会重复触发同一个时间点。
- 纯逻辑、无 Qt；时钟与存储都可注入，方便真库与假时钟判据。
"""
import json
import time

SCHEDULE_KINDS = ("once", "daily", "interval")
MODES = ("notify", "resume")
MISSED_POLICIES = ("skip", "latest")
STATUSES = ("active", "paused", "done", "cancelled")

DEFAULTS = {
    "enabled": True,
    "check_interval_seconds": 30,
    "grace_seconds": 3600,
    "missed_policy": "skip",
    "allow_resume": False,
    "max_tasks": 30,
}

_MAX_GOAL = 2000
_MAX_NOTE = 500
_MIN_INTERVAL = 60
_MAX_INTERVAL = 30 * 86400


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_text(value, limit=200):
    return str(value or "").strip().replace("\x00", "")[:limit]


def normalize_config(config):
    """合并配置并夹紧到安全范围；坏值回退默认值，不放大权限。"""
    raw = config if isinstance(config, dict) else {}
    section = raw.get("background")
    if not isinstance(section, dict) and any(key in raw for key in DEFAULTS):
        # 已归一化的扁平配置再次传入时，不能把它当成空的 background 段，
        # 否则 allow_resume 之类的开关会被静默丢掉，自动续跑永远降级。
        section = raw
    section = section if isinstance(section, dict) else {}
    merged = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        if key not in section:
            continue
        value = section[key]
        if isinstance(default, bool):
            merged[key] = bool(value)
        elif isinstance(default, int):
            merged[key] = _as_int(value, default)
        else:
            merged[key] = _as_text(value, 40) or default
    merged["check_interval_seconds"] = max(5, min(merged["check_interval_seconds"], 3600))
    merged["grace_seconds"] = max(60, min(merged["grace_seconds"], 86400))
    merged["missed_policy"] = (
        merged["missed_policy"] if merged["missed_policy"] in MISSED_POLICIES else "skip"
    )
    merged["max_tasks"] = max(1, min(merged["max_tasks"], 100))
    return merged


def _valid_daily(value):
    parts = str(value or "").split(":")
    if len(parts) != 2:
        return False
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return False
    return 0 <= hour <= 23 and 0 <= minute <= 59


def normalize_task(raw):
    """把 SQLite 行或用户输入归一化为公共任务字典；坏任务返回 None。"""
    if not isinstance(raw, dict):
        return None
    task_id = _as_int(raw.get("id"), 0)
    kind = str(raw.get("schedule_kind", "") or "")
    value = raw.get("schedule_value")
    mode = str(raw.get("mode", "notify") or "notify")
    status = str(raw.get("status", "active") or "active")
    if kind not in SCHEDULE_KINDS or mode not in MODES or status not in STATUSES:
        return None
    if kind == "once":
        value = _as_int(value, 0)
        if value <= 0:
            return None
    elif kind == "daily":
        value = _as_text(value, 5)
        if not _valid_daily(value):
            return None
    else:
        value = _as_int(value, 0)
        if not _MIN_INTERVAL <= value <= _MAX_INTERVAL:
            return None
    goal = _as_text(raw.get("goal"), _MAX_GOAL)
    if not goal:
        return None
    return {
        "id": task_id,
        "goal": goal,
        "note": _as_text(raw.get("note"), _MAX_NOTE),
        "schedule_kind": kind,
        "schedule_value": value,
        "mode": mode,
        "task_id": _as_int(raw.get("task_id"), 0),
        "status": status,
        "enabled": bool(raw.get("enabled", True)),
        "created_at": _as_float(raw.get("created_at"), 0.0),
        "last_fired_slot": _as_text(raw.get("last_fired_slot"), 120),
        "last_fired_at": _as_float(raw.get("last_fired_at"), 0.0),
        "last_fire_status": _as_text(raw.get("last_fire_status"), 40),
    }


def _daily_stamp(value, local):
    hour, minute = (int(part) for part in str(value).split(":", 1))
    return time.mktime((
        local.tm_year, local.tm_mon, local.tm_mday, hour, minute, 0, 0, 0, -1
    ))


def slot_for(task, now):
    """返回 (slot, due_at, next_at)。slot 是幂等键，due_at 是当前应触发时刻。"""
    task = normalize_task(task) or {}
    kind = task.get("schedule_kind", "")
    now = _as_float(now)
    if kind == "once":
        due = _as_float(task.get("schedule_value"), 0.0)
        return f"once:{int(due)}", due, due
    if kind == "daily":
        local = time.localtime(now)
        due = _daily_stamp(task.get("schedule_value"), local)
        if now < due:
            return f"daily:{time.strftime('%Y-%m-%d', local)}:{task['schedule_value']}", due, due
        tomorrow = time.localtime(now + 86400)
        return (
            f"daily:{time.strftime('%Y-%m-%d', local)}:{task['schedule_value']}",
            due,
            _daily_stamp(task["schedule_value"], tomorrow),
        )
    if kind == "interval":
        step = _as_int(task.get("schedule_value"), _MIN_INTERVAL)
        anchor = _as_float(task.get("created_at"), now)
        index = max(0, int((now - anchor) // step))
        return (
            f"interval:{int(anchor)}:{step}:{index}",
            anchor + index * step,
            anchor + (index + 1) * step,
        )
    return "", 0.0, 0.0


def effective_mode(task, config=None, target=None):
    """模式门禁：默认只提醒；定时续跑必须显式开启且目标任务确实处于可续跑状态。"""
    mode = str((task or {}).get("mode", "notify") or "notify")
    if mode != "resume":
        return mode, ""
    cfg = normalize_config(config)
    if not cfg["allow_resume"]:
        return "notify", "定时续跑未开启，已降级为只提醒（设置 → 后台任务队列）"
    if not isinstance(target, dict) or not target:
        return "notify", "续跑目标不存在，已降级为只提醒"
    if str(target.get("status", "") or "") != "interrupted":
        return "notify", "续跑目标不是已中断任务，已降级为只提醒"
    return "resume", ""


class TaskScheduler:
    """到点判定 + 幂等标记；store 需实现 scheduled_* 五个方法。"""

    def __init__(self, store, config=None, clock=time.time):
        self.store = store
        self.clock = clock
        self.config = normalize_config(config)
        self.last_events = []

    def apply_config(self, config):
        self.config = normalize_config(config)
        return dict(self.config)

    def _all(self):
        try:
            rows = self.store.scheduled_tasks()
        except Exception:
            return []
        tasks = []
        for row in rows or []:
            task = normalize_task(row)
            if task is not None:
                tasks.append(task)
        return tasks

    def add(self, goal, schedule_kind, schedule_value, mode="notify",
            task_id=0, note="", now=None):
        """新增定时任务；坏参数或超上限返回 None，绝不半写入。"""
        if not self.config["enabled"]:
            return None
        now = _as_float(now if now is not None else self.clock())
        raw = {
            "goal": goal,
            "schedule_kind": schedule_kind,
            "schedule_value": schedule_value,
            "mode": mode,
            "task_id": task_id,
            "note": note,
            "status": "active",
            "enabled": True,
            "created_at": now,
            "last_fired_slot": "",
            "last_fired_at": 0.0,
            "last_fire_status": "",
        }
        task = normalize_task(raw)
        if task is None:
            return None
        if schedule_kind == "once" and task["schedule_value"] <= now:
            return None
        if len(self._all()) >= self.config["max_tasks"]:
            return None
        try:
            task_id = self.store.insert_scheduled(task)
        except Exception:
            return None
        task["id"] = _as_int(task_id, 0)
        return task if task["id"] > 0 else None

    def tasks(self):
        """界面读到的始终是归一化后的安全字段，不把原始行暴露给 UI。"""
        return self._all()

    def mode_text(self, task):
        """界面用：返回 (显示文案, 降级原因)，让降级可见而不是悄悄变成提醒。"""
        task = normalize_task(task) or {}
        mode, reason = self._mode_for(task, {})
        if mode == "resume":
            return "定时续跑", ""
        if task.get("mode") == "resume":
            return "只提醒（已降级）", reason
        return "只提醒", ""

    def get(self, task_id):
        try:
            return normalize_task(self.store.scheduled_task(task_id))
        except Exception:
            return None

    def update(self, task_id, changes):
        """只允许改安全的展示/调度字段；模式变更不接受静默放宽。"""
        task = self.get(task_id)
        if task is None or not isinstance(changes, dict):
            return None
        allowed = {"goal", "note", "schedule_kind", "schedule_value", "enabled", "mode", "task_id"}
        merged = dict(task)
        for key in allowed:
            if key in changes:
                merged[key] = changes[key]
        normalized = normalize_task(merged)
        if normalized is None:
            return None
        if merged["mode"] != task["mode"] and merged["mode"] == "resume":
            return None  # 升级到自动续跑必须重新走显式配置 + 新建流程
        try:
            self.store.update_scheduled(task_id, normalized)
        except Exception:
            return None
        return normalized

    def pause(self, task_id):
        return self._set_status(task_id, "paused")

    def resume(self, task_id):
        return self._set_status(task_id, "active")

    def cancel(self, task_id):
        return self._set_status(task_id, "cancelled")

    def _set_status(self, task_id, status):
        task = self.get(task_id)
        if task is None or status not in STATUSES:
            return False
        task["status"] = status
        try:
            self.store.update_scheduled(task_id, task)
        except Exception:
            return False
        return True

    def remove(self, task_id):
        try:
            return bool(self.store.delete_scheduled(task_id))
        except Exception:
            return False

    def mark_fired(self, task_id, slot, now=None, status="fired"):
        """同槽位重复调用返回 False；成功才推进游标。"""
        task = self.get(task_id)
        if task is None or not slot:
            return False
        if task["last_fired_slot"] == slot:
            return False
        now = _as_float(now if now is not None else self.clock())
        task["last_fired_slot"] = slot
        task["last_fired_at"] = now
        task["last_fire_status"] = status
        if task["schedule_kind"] == "once" or status == "cancelled":
            task["status"] = "done"
        try:
            self.store.update_scheduled(task_id, task)
        except Exception:
            return False
        return True

    def due(self, now=None):
        """返回到点事件列表。事件本身不含任何可执行动作，只有文本与目标 id。"""
        self.last_events = []
        if not self.config["enabled"]:
            return []
        now = _as_float(now if now is not None else self.clock())
        target_cache = {}
        for task in self._all():
            if task["status"] != "active" or not task["enabled"]:
                continue
            slot, due_at, _next_at = slot_for(task, now)
            if not slot or now < due_at:
                continue
            if task["last_fired_slot"] == slot:
                continue
            mode, reason = self._mode_for(task, target_cache)
            event = {
                "id": task["id"],
                "goal": task["goal"],
                "note": task["note"],
                "slot": slot,
                "due_at": due_at,
                "mode": mode,
                "reason": reason,
                "task_id": task["task_id"],
                "schedule_kind": task["schedule_kind"],
            }
            overdue = now - due_at
            if overdue > self.config["grace_seconds"]:
                if self.config["missed_policy"] == "skip":
                    self.mark_fired(task["id"], slot, now, status="missed")
                    event["mode"] = "missed"
                    event["reason"] = f"错过超过 {int(overdue)} 秒，按策略不补跑"
                    self.last_events.append(event)
                    continue
                event["reason"] = (event["reason"] + "；错过时间点，按最近一次补跑").strip("；")
            self.last_events.append(event)
        return list(self.last_events)

    def _mode_for(self, task, cache):
        if task["mode"] != "resume":
            return "notify", ""
        ref = task["task_id"]
        if ref not in cache:
            try:
                cache[ref] = self.store.task_row(ref) if ref > 0 else None
            except Exception:
                cache[ref] = None
        return effective_mode(task, self.config, cache[ref])

    def next_run_text(self, task, now=None):
        """给界面用的可读下次运行描述；纯文本，不产生任何事件。"""
        task = normalize_task(task) or {}
        now = _as_float(now if now is not None else self.clock())
        if task.get("status") != "active":
            return "已暂停" if task.get("status") == "paused" else "已结束"
        _slot, due_at, next_at = slot_for(task, now)
        target = due_at if now < due_at else max(next_at, now)
        return time.strftime("%m-%d %H:%M", time.localtime(target))
