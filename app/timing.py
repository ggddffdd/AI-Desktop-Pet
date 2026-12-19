# -*- coding: utf-8 -*-
"""动作分段计时（v1.0.34）：把一条动作的耗时拆成确认/执行/验证/回灌各段。

只记数字时间戳（单调毫秒）与动作名/来源/结果，不记参数内容与用户文本。
写独立 JSONL：``%LOCALAPPDATA%\\AI-Desktop-Pet\\timings\\YYYY-MM-DD.jsonl``，
保留 7 天；不动 memory.db 的 schema。任何记录失败都静默返回，不影响主流程。

写点（全部旁路 try/except）：
- ``chat_panel._on_action_requested``：``begin``（request_at）
- 确认框显示/决定：``stamp(..., "confirm_shown_at" / "confirm_decided_at")``
- ``ActionWorker.run`` / ``execute_verified``：exec_start_at / exec_done_at / verify_done_at
- ``chat_panel.resolve_action``：reply_done_at + finish（写盘）
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

STAGES = (
    "request_at",
    "confirm_shown_at",
    "confirm_decided_at",
    "exec_start_at",
    "exec_done_at",
    "verify_done_at",
    "reply_done_at",
)
KEEP_DAYS = 7.0
DAY_FILE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.jsonl$")

_lock = threading.Lock()
_active = {}
_thread_local = threading.local()


def mark() -> int:
    """单调毫秒时间戳（只用来算差值）。"""
    return int(time.monotonic() * 1000)


def enabled(config) -> bool:
    try:
        system = (config or {}).get("system") or {}
        return bool(system.get("timing_record", True))
    except Exception:
        return True


def timings_dir(base=None) -> str:
    override = str(os.environ.get("PET_TIMINGS_DIR") or "").strip()
    if override:
        return override
    if base is None:
        from . import config as cfg
        base = cfg.APP_DATA_DIR
    return os.path.join(str(base), "timings")


def begin(request_id, action, source="", at=None):
    """登记一条动作记录；reference 已存在时只补 request_at（幂等）。"""
    rid = str(request_id or "").strip()
    if not rid:
        return None
    with _lock:
        record = _active.get(rid)
        if record is None:
            record = {"request_id": rid, "action": str(action or ""),
                      "source": str(source or ""), "outcome": "", "status": ""}
            for name in STAGES:
                record[name] = None
            _active[rid] = record
        if record.get("request_at") is None:
            record["request_at"] = int(mark() if at is None else at)
        return dict(record)


def stamp(request_id, field, at=None):
    """给已登记记录盖一个阶段时间戳（只写一次）；记录不存在返回 None。"""
    if field not in STAGES:
        return None
    rid = str(request_id or "").strip()
    if not rid:
        return None
    with _lock:
        record = _active.get(rid)
        if record is None:
            return None
        if record.get(field) is None:
            record[field] = int(mark() if at is None else at)
        return record[field]


def finish(request_id, outcome="", status="", at=None, directory=None, now=None):
    """收尾：补 reply_done_at（若缺）→ 取出记录 → 追加写 JSONL；不抛异常。"""
    rid = str(request_id or "").strip()
    if not rid:
        return None
    with _lock:
        record = _active.pop(rid, None)
    if record is None:
        return None
    if record.get("reply_done_at") is None:
        record["reply_done_at"] = int(mark() if at is None else at)
    record["outcome"] = str(outcome or "")
    record["status"] = str(status or "")
    append(record, directory=directory, now=now)
    return record


def append(record, directory=None, now=None) -> bool:
    """追加一行 JSONL；失败返回 False（不抛）。"""
    try:
        target = directory or timings_dir()
        os.makedirs(target, exist_ok=True)
        day = time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))
        path = os.path.join(target, day + ".jsonl")
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return True
    except Exception:
        return False


def read_records(path) -> list:
    """读一个 JSONL 文件（坏行跳过）；文件不存在或读失败返回空列表。"""
    records = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except Exception:
                    continue
                if isinstance(item, dict):
                    records.append(item)
    except Exception:
        return []
    return records


def prune_timings(directory=None, keep_days=KEEP_DAYS, now=None) -> int:
    """删除超过 keep_days 的 ``YYYY-MM-DD.jsonl``；返回删除个数（不抛）。

    只动严格匹配日期文件名的文件，不碰目录里其他东西。
    """
    try:
        target = directory or timings_dir()
        if not os.path.isdir(target):
            return 0
        current = time.time() if now is None else float(now)
        cutoff = current - max(0.0, float(keep_days)) * 86400.0
        removed = 0
        for name in os.listdir(target):
            match = DAY_FILE_RE.match(name)
            if not match:
                continue
            try:
                day_ts = time.mktime((
                    int(match.group(1)), int(match.group(2)), int(match.group(3)),
                    0, 0, 0, 0, 0, -1,
                ))
            except Exception:
                continue
            if day_ts < cutoff:
                try:
                    os.remove(os.path.join(target, name))
                    removed += 1
                except Exception:
                    pass
        return removed
    except Exception:
        return 0


def bind_current(request_id):
    """把 request_id 绑到当前线程（ActionWorker 线程里用），供执行阶段盖戳。"""
    _thread_local.request_id = str(request_id or "")


def unbind_current():
    _thread_local.request_id = ""


def current_request_id() -> str:
    return str(getattr(_thread_local, "request_id", "") or "")


def stamp_current(field, at=None):
    rid = current_request_id()
    if not rid:
        return None
    return stamp(rid, field, at=at)


def stage_durations(record) -> dict:
    """从一条记录算各阶段毫秒（缺失阶段为 None）。纯函数。"""
    rec = record if isinstance(record, dict) else {}

    def _delta(first, last):
        a, b = rec.get(first), rec.get(last)
        if a is None or b is None:
            return None
        try:
            return int(b) - int(a)
        except Exception:
            return None

    confirm_wait = _delta("confirm_shown_at", "confirm_decided_at")
    prep_end = "confirm_shown_at" if rec.get("confirm_shown_at") is not None else "exec_start_at"
    return {
        "prep": _delta("request_at", prep_end),
        "confirm": confirm_wait,
        "exec": _delta("exec_start_at", "exec_done_at"),
        "verify": _delta("exec_done_at", "verify_done_at"),
        "reply": _delta("verify_done_at", "reply_done_at")
        if rec.get("verify_done_at") is not None
        else _delta("exec_done_at", "reply_done_at"),
        "total": _delta("request_at", "reply_done_at"),
    }


STAGE_LABELS = {
    "total": "总计",
    "prep": "请求→确认框",
    "confirm": "确认等待",
    "exec": "执行",
    "verify": "验证（含稳定等待）",
    "reply": "结果回灌",
}
