"""自动化评测记录器（纯观测）。

每次任务记录：自动化档位、权限快照、确认框次数、安全边界触发次数、
人工补救次数、动作数、耗时、终态。只观测、不干预：
- 不改任何权限闸 / 确认逻辑 / UI 视觉；
- 计数只在既有确认框、拒绝日志的旁边加一行，任务结束时一次性落库；
- 档位由权限快照离线推导，不引入新的运行时概念。

数据落在 SQLite 的 eval_runs 表（一个任务一条，task_id 唯一）。
"""
import json
import threading
import time

from . import permission_audit


def infer_tier(snapshot):
    """从权限快照推导自动化档位（纯函数）。

    L3 = auto_mode 总开关为 "auto"（非高危免问，高危仍逐项确认）；
    L2 = 会话信任开启（同一动作 N 次后免问，覆盖面最广）；
    L1 = 仅 all_once 开启（整条计划一次批准）；
    L0 = 都没开（每步确认）。
    """
    snap = snapshot if isinstance(snapshot, dict) else {}
    if snap.get("auto_mode") == "auto":
        return "L3"
    if snap.get("allow_session_trust"):
        return "L2"
    if snap.get("allow_all_once"):
        return "L1"
    return "L0"


def build_snapshot(permissions):
    """把 cfg.load() 的配置变成可序列化的权限快照。"""
    raw = permissions if isinstance(permissions, dict) else {}
    scope = raw.get("permissions", raw)
    return permission_audit.snapshot(scope)


class EvalRecorder:
    """进程内按 task_id 累计计数，任务结束时落库。"""

    def __init__(self, memory):
        self.memory = memory
        self._lock = threading.RLock()
        self._live = {}

    def begin(self, task_id, permissions=None):
        """任务开始时登记权限快照与档位。重复 begin 以最后一次为准。"""
        task_id = int(task_id or 0)
        if task_id <= 0:
            return
        snap = build_snapshot(permissions)
        try:
            payload = json.dumps(snap, ensure_ascii=False, sort_keys=True)
        except Exception:
            payload = ""
        with self._lock:
            self._live[task_id] = {
                "tier": infer_tier(snap),
                "ui_mode": str(snap.get("ui_mode", "") or ""),
                "permissions_json": payload,
                "confirm": 0,
                "plan_confirm": 0,
                "safety": 0,
            }

    def _bump(self, task_id, key):
        task_id = int(task_id or 0)
        if task_id <= 0:
            return
        with self._lock:
            row = self._live.get(task_id)
            if row is not None:
                row[key] += 1

    def inc_confirm(self, task_id):
        """一次动作确认框弹出（无论同意或取消）。"""
        self._bump(task_id, "confirm")

    def inc_plan_confirm(self, task_id):
        """一次计划批准框弹出。"""
        self._bump(task_id, "plan_confirm")

    def inc_safety(self, task_id):
        """一次安全边界拒绝（validate / revalidate 阶段）。"""
        self._bump(task_id, "safety")

    def finish(self, task_id, status, error=""):
        """任务终态时落一条 eval_run；返回是否写入。"""
        task_id = int(task_id or 0)
        with self._lock:
            row = self._live.pop(task_id, None)
        if row is None or self.memory is None:
            return False
        task = self.memory.task_row(task_id)
        if task is None:
            return False
        created = float(task.get("created_at") or 0)
        duration = max(0.0, time.time() - created) if created else 0.0
        try:
            action_count = len(self.memory.task_actions(task_id, limit=500))
        except Exception:
            action_count = 0
        try:
            manual_remedy = int(task.get("resume_count") or 0)
        except Exception:
            manual_remedy = 0
        return self.memory.record_eval_run(
            task_id=task_id,
            tier=row["tier"],
            ui_mode=row["ui_mode"],
            permissions_json=row["permissions_json"],
            confirm_count=row["confirm"],
            plan_confirm_count=row["plan_confirm"],
            safety_count=row["safety"],
            manual_remedy_count=manual_remedy,
            action_count=action_count,
            duration=duration,
            status=status,
            error=error,
        )

    def pending(self, task_id):
        """只读快照，供调试与测试。"""
        with self._lock:
            row = self._live.get(int(task_id or 0))
            return dict(row) if row is not None else None
