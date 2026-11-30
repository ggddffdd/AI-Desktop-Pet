"""AgentRuntime：独立于 Qt 的任务状态机（v0.13.0，架构审查阶段 1）。

为什么需要：此前连续执行是"模型发工具调用 → UI 确认 → 执行一步 → 回灌 →
模型再发下一步"，模型是唯一步骤指针；模型少发一步/发错参数/提前宣告完成，
任务就停住。workflow.WorkflowRuntime 已经有拓扑排序/依赖/失败策略/上限，
但只是纯决策状态，没人驱动它。

AgentRuntime 把"调度"从模型工具循环里抽出来：
- 持有 WorkflowRuntime（复用纯逻辑，不重写调度算法）与已批准计划；
- ``next_actionable()`` 返回当前可执行的下一步（带规范化参数、幂等键、风险）；
- ``claim(step)`` / ``complete(result)`` 用统一 ActionResult 契约记录；
- 追加式事件日志（TaskEvent）：plan / claim / executed / verified / aborted /
  replan / interrupted —— 可落 SQLite 或 JSONL，供精确续跑对账；
- 预算：动作数、模型轮数、墙钟时间三道闸；
- 恢复：``recover()`` 按幂等键对账，已执行且验证通过的步骤跳过，
  unknown 的步骤重新观察（绝不盲目重放有副作用的动作）。

v0.14.0 阶段 2（观察闭环）：
- 可选注入 ``ObservationService``：claim 前记动作前基线、收尾时对
  ``recover()`` 标为 reobserve 的步骤重新观察 + 语义后验断言；
- ``apply_observation(step, verdict)``：证据 met → 确认已达成（skip），
  unknown → 继续观察，not_met → 记 replan 建议——三条路都**绝不重放**
  有副作用的动作；
- Runtime 仍不碰 Qt / 不碰网络 / 不执行动作，观察由注入的 observer 完成，
  证据只进事件日志（base64 绝不落盘）。

边界：
- 不碰 Qt、不碰网络、不直接执行动作——动作仍由 UI 层 ActionWorker +
  capabilities 执行（安全闸门一点不放宽），Runtime 只做状态推进与观察记录。
- 高风险步骤不因 all_once 免确认（沿用既有 workflow 与 UI 层策略）。
- 不支持全双工语音 / 提权代理（远期阶段 3/4）。
"""
from __future__ import annotations

import glob
import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from . import workflow
from .action_result import ActionResult, idempotency_key

# v0.88.0：事件日志落盘目录。与 memory.db / key.dat 同在 LOCALAPPDATA 下，
# 只存本机；日志里绝不含截图 base64（见 test_journal_jsonl_no_base64）。
JOURNAL_DIR_NAME = "journal"
JOURNAL_FILE_SUFFIX = ".jsonl"


def journal_dir() -> str:
    """事件日志目录（不存在时由 attach 创建）。

    ``PET_JOURNAL_DIR`` 可覆盖——测试靠它把日志写进临时目录，绝不污染用户
    真实的 LOCALAPPDATA（v0.88.0 实测踩过：单元测试在用户目录留了一堆
    ``unknown__*.jsonl`` 垃圾）。
    """
    override = os.environ.get("PET_JOURNAL_DIR", "").strip()
    if override:
        return override
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "AI-Desktop-Pet", JOURNAL_DIR_NAME)


def journal_path_for(task_id: str, run_id: str, directory: Optional[str] = None) -> str:
    """``<任务号>__<本次运行短号>.jsonl``：同一任务多次续跑各留一份，互不覆盖。"""
    name = f"{str(task_id or 'unknown')}__{str(run_id or 'run')}{JOURNAL_FILE_SUFFIX}"
    return os.path.join(directory or journal_dir(), name)


def latest_journal(task_id: str, directory: Optional[str] = None) -> str:
    """该任务最近一次运行的事件文件（崩溃那次就是最新的）；没有返回空串。

    只按文件名前缀匹配 ``<任务号>__``，避免任务 12 命中 123 的日志。
    """
    prefix = f"{str(task_id or 'unknown')}__"
    folder = directory or journal_dir()
    try:
        candidates = glob.glob(os.path.join(folder, prefix + "*" + JOURNAL_FILE_SUFFIX))
    except OSError:
        return ""
    candidates = [path for path in candidates if os.path.basename(path).startswith(prefix)]
    if not candidates:
        return ""
    try:
        return max(candidates, key=lambda path: os.path.getmtime(path))
    except OSError:
        return ""


def prune_journals(directory: Optional[str] = None, keep_days: float = 7.0) -> int:
    """删掉过期事件日志，返回删除个数。

    三条安全约束（v0.88.1 加固）：
    1. **只删本目录下的 .jsonl，绝不递归**；
    2. **只删符合 ``<任务号>__<短号>.jsonl`` 命名的**——``journal_dir()`` 能被
       ``PET_JOURNAL_DIR`` 指向任意目录，只按 ``*.jsonl`` 通配的话，一旦指到用户
       的文档目录就会把那里所有 jsonl 删掉；
    3. 单个文件删除失败只跳过，绝不让整次清理抛异常。
    """
    folder = directory or journal_dir()
    cutoff = time.time() - max(0.0, float(keep_days)) * 86400.0
    removed = 0
    suffix = JOURNAL_FILE_SUFFIX
    try:
        paths = glob.glob(os.path.join(folder, "*" + suffix))
    except OSError:
        return 0
    for path in paths:
        name = os.path.basename(path)
        if "__" not in name[: -len(suffix)]:
            continue                  # 不是本程序生成的日志，绝不碰
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            continue
    return removed


@dataclass
class TaskEvent:
    """追加式任务事件（一条 = 一个不可变事实）。"""

    seq: int
    task_id: str
    kind: str
    payload: Dict[str, Any] = field(default_factory=dict)
    at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq,
            "task_id": self.task_id,
            "kind": self.kind,
            "payload": dict(self.payload),
            "at": self.at,
        }


class EventJournal:
    """追加式事件日志：内存一份 + 可选同步落盘（v0.88.0）。

    落盘为什么必须**每条 flush**：崩溃（断电、强杀、蓝屏）不会给我们收尾机会，
    内存里最后几条正好是「哪一步认领了、哪一步执行完了」的关键事实。因此
    ``append`` 在持锁状态下 write + flush + os.fsync，宁可慢也不丢——一条事件
    只有几十字节，实测对动作节奏没有可感知影响。

    为什么保留 ``max_events`` 上限：内存只留最近 N 条防无限增长；**落盘文件
    不做截断**，续跑对账读的是完整文件，两者用途不同。
    """

    def __init__(self, task_id: str, max_events: int = 500, path: Optional[str] = None):
        self.task_id = str(task_id or "")
        self.max_events = max(10, int(max_events or 500))
        self._events: List[TaskEvent] = []
        self._seq = 0
        # 必须可重入：attach() 持锁后要调 close()，而 close() 自己也要加锁；
        # 用普通 Lock 会把自己锁死（v0.88.0 实测：测试挂死无输出）。
        self._lock = threading.RLock()
        self._path = ""
        self._fh = None
        self._write_errors = 0
        # 崩溃后继续写同一个文件时序号要接着上一条，否则续跑按 seq 排序会错。
        if path:
            self.attach(path)

    # ---- 落盘 ---------------------------------------------------------
    @property
    def path(self) -> str:
        return self._path

    def attach(self, path: str) -> str:
        """打开（或新建）事件文件并接着已有序号续写。返回实际路径。

        打不开就降级为纯内存（``path`` 保持空串、``write_errors`` 计数），
        绝不让日志写失败拖垮任务本身——日志是旁路，不是主链路。
        """
        path = str(path or "").strip()
        if not path:
            return ""
        with self._lock:
            self.close()
            self._path = path
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                existing = self._read_file(path)
                if existing:
                    self._seq = max(int(e.get("seq", 0) or 0) for e in existing)
                self._fh = open(path, "a", encoding="utf-8", newline="\n")
            except OSError:
                self._path = ""
                self._fh = None
                self._write_errors += 1
                return ""
            # 绑定之前产生的事件（典型是计划批准那一刻的 plan 事件）只存在内存里。
            # 不补写的话，续跑读文件看不到「原计划是什么」，对账就少了基准。
            self._backfill_locked(existing)
            return self._path

    def _backfill_locked(self, existing: List[Dict[str, Any]]):
        """把内存里还没落盘的事件补写到文件（按 seq 去重，不重写已有行）。"""
        handle = self._fh
        if handle is None:
            return
        written = {int(e.get("seq", 0) or 0) for e in existing}
        for event in self._events:
            if event.seq in written:
                continue
            self._persist_locked(event)

    def close(self):
        """关掉文件句柄（任务收尾/进程退出时调用；可重复调用）。"""
        with self._lock:
            handle = self._fh
            self._fh = None
            if handle is not None:
                try:
                    handle.flush()
                    handle.close()
                except OSError:
                    pass

    def append(self, kind: str, **payload) -> TaskEvent:
        with self._lock:
            self._seq += 1
            event = TaskEvent(
                seq=self._seq,
                task_id=self.task_id,
                kind=str(kind or ""),
                payload=dict(payload),
                at=time.time(),
            )
            self._events.append(event)
            if len(self._events) > self.max_events:
                self._events.pop(0)
            self._persist_locked(event)
            return event

    def _persist_locked(self, event: TaskEvent):
        handle = self._fh
        if handle is None:
            return
        try:
            handle.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
            handle.flush()
            # fsync 才能挡住「进程活着但机器断电」；Windows 上非管理员也允许。
            os.fsync(handle.fileno())
        except (OSError, ValueError):
            self._write_errors += 1
            # 写坏了就摘掉句柄，避免每条事件都刷异常拖慢主链路。
            self._fh = None
            try:
                handle.close()
            except OSError:
                pass

    @staticmethod
    def _read_file(path: str) -> List[Dict[str, Any]]:
        """读 JSONL；**跳过被截断的末行**（崩溃时最后一条可能只写了一半）。"""
        rows: List[Dict[str, Any]] = []
        try:
            with open(path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        value = json.loads(line)
                    except (ValueError, TypeError):
                        continue          # 半行 = 崩溃现场，丢掉但保留前面全部
                    if isinstance(value, dict):
                        rows.append(value)
        except OSError:
            return []
        return rows

    @classmethod
    def load(cls, path: str, task_id: str = "", max_events: int = 500) -> "EventJournal":
        """从文件重建一个**不再写入**的日志对象（供续跑对账读历史）。"""
        journal = cls(task_id or EventJournal._task_id_of(path), max_events=max_events)
        rows = sorted(cls._read_file(path), key=lambda e: int(e.get("seq", 0) or 0))
        with journal._lock:
            for row in rows[-journal.max_events:]:
                journal._events.append(TaskEvent(
                    seq=int(row.get("seq", 0) or 0),
                    task_id=str(row.get("task_id", "") or journal.task_id),
                    kind=str(row.get("kind", "") or ""),
                    payload=dict(row.get("payload") or {}),
                    at=float(row.get("at", 0.0) or 0.0),
                ))
            journal._seq = max((e.seq for e in journal._events), default=0)
        journal._path = str(path or "")
        return journal

    @staticmethod
    def _task_id_of(path: str) -> str:
        """``<任务号>__<短号>.jsonl`` → 任务号（文件名不合法时返回空串）。"""
        name = os.path.basename(str(path or ""))
        if not name.endswith(JOURNAL_FILE_SUFFIX):
            return ""
        stem = name[: -len(JOURNAL_FILE_SUFFIX)]
        return stem.split("__", 1)[0] if "__" in stem else stem

    @property
    def write_errors(self) -> int:
        return int(self._write_errors)

    def events(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [e.to_dict() for e in self._events]

    def of_kind(self, kind: str) -> List[Dict[str, Any]]:
        return [e for e in self.events() if e.get("kind") == kind]

    def to_jsonl(self) -> str:
        return "\n".join(json.dumps(e, ensure_ascii=False) for e in self.events())


def recover_advice(steps: Iterable[Dict[str, Any]],
                   events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """**只凭事件序列**算出每一步的恢复建议（v0.88.0，纯函数、无内存依赖）。

    这是「进程崩溃后精确续跑」的关键：旧 ``AgentRuntime.recover()`` 读的是
    ``self._results`` / ``self._observed`` 两个内存字典，进程一死就全空，于是
    所有步骤都退化成 pending/reobserve。这里改成完全从事件日志重建——

    ===========  ================================================
    skip          已验证成功；或再观察判定 met（副作用已达成）
    replan        再观察判定 not_met（副作用没达成，交模型重规划）
    pending       执行前就失败（用户拒绝/边界拒绝，无副作用）或压根没动过
    reobserve     认领过/执行过但结论不确定 → 先核对，**绝不盲目重放**
    ===========  ================================================

    优先级按上表自上而下；与 ``recover()`` 的历史判定逐条一致。

    ``steps`` 为空（计划体读不到）时，改为**按事件里出现过的步骤号**重建，
    工具名尽力从 claim 事件里取——宁可少一条线索，也不能因为缺计划就把
    「已经做了什么」整段丢掉。
    """
    claimed: Dict[int, str] = {}
    results: Dict[int, Dict[str, Any]] = {}
    observed: Dict[int, str] = {}
    tools: Dict[int, str] = {}
    for event in events or []:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("kind", "") or "")
        payload = event.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        try:
            source = int(payload.get("source_index", 0) or 0)
        except (TypeError, ValueError):
            continue
        if source <= 0:
            continue
        if str(payload.get("tool", "") or ""):
            tools.setdefault(source, str(payload["tool"]))
        if kind == "claim":
            claimed[source] = str(payload.get("idempotency_key", "") or "")
        elif kind in {"verified", "result"}:
            results[source] = {
                "execution_status": str(payload.get("execution_status", "") or ""),
                "verification": str(payload.get("verification", "") or ""),
            }
        elif kind == "reobserved":
            observed[source] = str(payload.get("verdict", "") or "")
    steps = [s for s in (steps or []) if isinstance(s, dict)]
    if not steps:
        steps = [
            {"source_index": source, "tool": tools.get(source, "")}
            for source in sorted(set(claimed) | set(results) | set(observed))
        ]
    return _advice_from_state(steps, claimed, results, observed)


def _advice_from_state(steps, claimed, results, observed):
    advice = []
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        source = int(step.get("source_index", 0) or 0)
        result = results.get(source)
        verdict = observed.get(source, "")
        if result is not None and result.get("verification") == "verified":
            action = "skip"
        elif verdict == "met":
            action = "skip"
        elif verdict == "not_met":
            action = "replan"
        elif result is not None and result.get("execution_status") == "failed":
            action = "pending"
        elif result is not None or source in claimed:
            action = "reobserve"
        else:
            action = "pending"
        advice.append({
            "source_index": source,
            "tool": str(step.get("tool", "") or ""),
            "idempotency_key": claimed.get(source)
            or idempotency_key(step.get("tool", ""), step.get("value")),
            "action": action,
            "observed_verdict": verdict,
        })
    return advice


class AgentRuntime:
    """一次任务的运行时状态机（无 Qt / 无副作用执行）。"""

    def __init__(
        self,
        task_id: str,
        plan: workflow.WorkflowPlan,
        *,
        max_actions: Optional[int] = None,
        max_model_calls: Optional[int] = None,
        max_seconds: Optional[float] = None,
        journal: Optional[EventJournal] = None,
        observer=None,
        task_label: str = "",
    ):
        # v0.88.0：task_id 仍是本运行的内存标识（uuid），``task_label`` 是对外的
        # 任务号（memory.db 的 tasks.id）。两者必须能对上，否则日志落在
        # <uuid>.jsonl 里，重启后想按任务号找日志就找不到——续跑直接断链。
        self.task_id = str(task_id or "")
        if not isinstance(plan, workflow.WorkflowPlan):
            raise TypeError("plan 必须是 WorkflowPlan")
        self.plan = plan
        self.workflow = plan.runtime(
            max_side_effects=max(1, int(max_actions or workflow.DEFAULT_MAX_SIDE_EFFECTS)),
            max_seconds=max(30.0, float(max_seconds or workflow.DEFAULT_MAX_SECONDS)),
        )
        self.workflow.start()
        self.max_model_calls = max(1, int(max_model_calls or 32))
        self.model_calls = 0
        self.journal = journal or EventJournal(self.task_id)
        self.observer = observer                 # 阶段 2：可注入观察服务（无 Qt 依赖）
        self._claimed: Dict[int, str] = {}       # source_index -> idempotency_key
        self._results: Dict[int, ActionResult] = {}
        self._baselines: Dict[int, Any] = {}     # source_index -> 动作前 Snapshot
        self._observed: Dict[int, str] = {}      # source_index -> 断言 verdict
        self._lock = threading.RLock()
        self.task_label = str(task_label or "")
        self.journal.append(
            "plan", title=str(getattr(plan, "title", "") or ""),
            steps=len(plan.steps), approval_scope=plan.approval_scope,
            task_label=self.task_label, run_id=self.task_id,
        )

    # ---- 落盘绑定 -----------------------------------------------------
    def bind_task(self, task_id) -> str:
        """把本次运行的日志落到 ``<任务号>__<短号>.jsonl``（v0.88.0）。

        由 UI 层在建好 memory.db 任务行之后调用——计划批准时才知道任务号，
        而 AgentRuntime 是批准那一刻创建的，所以只能事后绑定。返回实际路径。

        **没有任务号就不落盘**：落成 ``unknown__xxx.jsonl`` 谁也对不上，
        续跑永远用不到，只会在用户目录里堆垃圾。此时留纯内存，如实返回空串。
        """
        with self._lock:
            self.task_label = str(task_id or "").strip() or self.task_label
            if not self.task_label:
                return ""
            path = journal_path_for(self.task_label, self.task_id[:8])
            self.journal.attach(path)
            # 补一条带任务号的绑定记录：plan 事件在构造时就写了，那时还不知道
            # 任务号，所以「这条日志属于哪个任务」以本事件为准（续跑用它兜底）。
            self.journal.append(
                "run_attach", task_label=self.task_label, run_id=self.task_id,
                path=self.journal.path, write_errors=self.journal.write_errors,
            )
            return self.journal.path

    def close_journal(self):
        """任务收尾时落一条 ``journal_closed`` 再关句柄（供续跑区分「正常结束」）。"""
        with self._lock:
            if self.journal.path:
                self.journal.append("journal_closed", write_errors=self.journal.write_errors)
            self.journal.close()

    # ---- 查询 ---------------------------------------------------------
    def actionable(self) -> List[Dict[str, Any]]:
        """当前可执行步骤（带规范化参数与幂等键），拓扑顺序。"""
        with self._lock:
            return [
                self._spec(step) for step in self.workflow.actionable_steps()
            ]

    def next_actionable(self) -> Optional[Dict[str, Any]]:
        steps = self.actionable()
        return steps[0] if steps else None

    def _spec(self, step: Dict[str, Any]) -> Dict[str, Any]:
        value = step.get("value")
        source = int(step.get("source_index", 0))
        return {
            "source_index": source,
            "tool": step.get("tool", ""),
            "arguments": value if isinstance(value, dict) else {"value": value},
            "label": step.get("label", ""),
            "risk": step.get("risk", "normal"),
            "reason": step.get("reason", ""),
            "depends_on": list(step.get("depends_on", ())),
            "on_fail": step.get("on_fail", "abort"),
            "value_key": step.get("value_key", ""),
            "idempotency_key": self._claimed.get(source)
            or idempotency_key(step.get("tool", ""), value),
        }

    # ---- 状态推进 -----------------------------------------------------
    def claim(self, source_index: int) -> Dict[str, Any]:
        """认领一步（执行前调用）：记 started 事件、锁定幂等键。"""
        with self._lock:
            step = next(
                (s for s in self.plan.steps
                 if int(s.get("source_index", 0)) == int(source_index)),
                None,
            )
            if step is None:
                raise ValueError(f"计划中没有步骤 {source_index}")
            if self.workflow.is_blocked(int(source_index)) or self.workflow.is_aborted():
                raise workflow.WorkflowError("该步骤依赖未满足或工作流已中止")
            spec = self._spec(step)
            self._claimed[int(source_index)] = spec["idempotency_key"]
            self.journal.append(
                "claim", source_index=int(source_index), tool=spec["tool"],
                label=spec["label"], idempotency_key=spec["idempotency_key"],
            )
            # 阶段 2：动作前基线——有了它才知道动作到底改了什么。
            # 观察失败只记，不影响认领（观察服务是 best-effort）。
            if self.observer is not None and self._is_observable(spec):
                try:
                    baseline = self.observer.snapshot(
                        self._target_of(spec), with_ocr=True
                    )
                    self._baselines[int(source_index)] = baseline
                    self.journal.append(
                        "baseline", source_index=int(source_index),
                        signature=baseline.signature()[:16],
                        source=baseline.source, degraded=baseline.degraded,
                    )
                except Exception as exc:
                    self.journal.append(
                        "baseline_failed", source_index=int(source_index),
                        reason=f"{type(exc).__name__}: {exc}",
                    )
            return spec

    @staticmethod
    def _is_observable(spec: Dict[str, Any]) -> bool:
        """只有带窗口目标（hwnd/title）的步骤才做屏幕观察基线。"""
        args = spec.get("arguments")
        return isinstance(args, dict) and bool(args.get("hwnd") or args.get("title"))

    @staticmethod
    def _target_of(spec: Dict[str, Any]) -> Dict[str, Any]:
        args = spec.get("arguments") if isinstance(spec.get("arguments"), dict) else {}
        return {"hwnd": args.get("hwnd"), "title": args.get("title")}

    def complete(self, source_index: int, result: ActionResult, *, unverified: bool = False):
        """一步完成（执行后调用）：用统一契约记账，推进底层 WorkflowRuntime。

        ``unverified``（v0.44.0）：已执行但无自动验证手段，不算失败、不中止计划。
        """
        with self._lock:
            self.workflow.record(
                int(source_index), result.ok, to_legacy_status(result), unverified=unverified
            )
            self._results[int(source_index)] = result
            self.journal.append(
                "verified" if result.verification == "verified" else "result",
                source_index=int(source_index),
                tool=result.name,
                idempotency_key=self._claimed.get(int(source_index), ""),
                execution_status=result.execution_status,
                verification=result.verification,
                verification_note=result.verification_note,
                has_image=bool(result.image_url),
                duration_ms=round(result.duration_ms, 1),
            )
            if self.workflow.is_aborted():
                self.journal.append("aborted", reason="on_fail=abort 步骤失败")

    def note_model_call(self):
        with self._lock:
            self.model_calls += 1

    def check_budget(self):
        """三道预算闸：动作数（底层 workflow）、模型轮数、墙钟秒数。"""
        with self._lock:
            self.workflow.check_limits()
            if self.model_calls >= self.max_model_calls:
                raise workflow.WorkflowError(
                    f"任务模型调用达到上限（{self.max_model_calls} 轮），已停止"
                )

    def note_interrupt(self, reason: str = "用户打断"):
        self.journal.append("interrupted", reason=str(reason or ""))

    def note_replan(self, reason: str = ""):
        self.journal.append("replan", reason=str(reason or ""))

    def finish(self, status: str = "completed", reason: str = ""):
        self.journal.append(
            "task_end", status=str(status or ""), reason=str(reason or ""),
            completed=self.workflow.completed_count(),
            failed=self.workflow.has_failure(),
        )

    # ---- 观察闭环（阶段 2） -------------------------------------------
    def observe_and_resolve(
        self,
        source_index: int,
        *,
        expected_texts=(),
        expect_uia_change: bool = False,
    ) -> Dict[str, Any]:
        """对一步做"再观察 → 后验断言 → 决策"，绝不自动重放副作用。

        供 recover() 标为 ``reobserve`` 的步骤使用：
        - 有 observer + 基线 → 抓当前快照、稳定等待、与基线对比、语义断言；
        - verdict=met      → 记 confirmed 事件，建议 skip（副作用已达成，
          绝不重放）；
        - verdict=unknown  → 记 need_observation 事件，建议 reobserve；
        - verdict=not_met  → 记 replan_advised 事件，建议 replan（由模型重规划）。
        无 observer / 无基线时如实返回 unavailable，绝不编造观察结论。
        """
        with self._lock:
            source = int(source_index)
            if self.observer is None:
                return {"verdict": "unavailable", "reason": "未注入观察服务",
                        "action": "reobserve"}
            baseline = self._baselines.get(source)
            if baseline is None:
                return {"verdict": "unavailable", "reason": "没有动作前基线",
                        "action": "reobserve"}
            step = next(
                (s for s in self.plan.steps
                 if int(s.get("source_index", 0)) == source),
                None,
            )
            if step is None:
                return {"verdict": "unavailable", "reason": "计划中没有该步骤",
                        "action": "reobserve"}
            try:
                target = self._target_of(self._spec(step))
                after, stable = self.observer.wait_stable(target)
                assertion = self.observer.assert_postcondition(
                    baseline, after,
                    expected_texts=tuple(expected_texts),
                    expect_uia_change=expect_uia_change,
                    stable=stable,
                )
            except Exception as exc:
                reason = f"观察异常：{type(exc).__name__}: {exc}"
                self.journal.append("observation_failed", source_index=source,
                                    reason=reason)
                return {"verdict": "unavailable", "reason": reason,
                        "action": "reobserve"}
            verdict = str(assertion.get("verdict") or "unknown")
            if verdict == "met":
                advice = "skip"
            elif verdict == "not_met":
                advice = "replan"
            else:
                advice = "reobserve"
            self._observed[source] = verdict
            self.journal.append(
                "reobserved", source_index=source, verdict=verdict,
                advice=advice, reason=str(assertion.get("reason") or "")[:300],
                diff={k: v for k, v in (assertion.get("diff") or {}).items()
                      if k != "ocr_added" and k != "ocr_removed"},
                ocr_added_count=len((assertion.get("diff") or {}).get("ocr_added", ())),
            )
            return {"verdict": verdict, "advice": advice,
                    "reason": str(assertion.get("reason") or ""),
                    "diff": assertion.get("diff") or {}}

    # ---- 恢复对账 -----------------------------------------------------
    def recover(self) -> Dict[str, Any]:
        """按事件日志对账，返回每一步的恢复建议（不自动执行）。

        verified 且已记录 → skip；unknown/unverifiable → reobserve
        （重新观察真实状态，绝不盲目重放有副作用的动作）；未认领 → pending。

        v0.88.0 起判定与 ``recover_advice()`` 完全同源——两边各写一份曾经
        走过样（内存判定对了、日志重建判错了），续跑就会重放副作用。
        """
        with self._lock:
            claimed = dict(self._claimed)
            for event in self.journal.of_kind("claim"):
                payload = event.get("payload") or {}
                try:
                    source = int(payload.get("source_index", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if source > 0 and str(payload.get("idempotency_key", "") or ""):
                    claimed.setdefault(source, str(payload["idempotency_key"]))
            results = {
                source: {"execution_status": r.execution_status,
                         "verification": r.verification}
                for source, r in self._results.items()
            }
            advice = _advice_from_state(
                self.plan.steps, claimed, results, dict(self._observed)
            )
            return {"task_id": self.task_id, "steps": advice}

    @property
    def is_complete(self) -> bool:
        return self.workflow.is_complete()

    @property
    def has_failure(self) -> bool:
        return self.workflow.has_failure() or self.workflow.is_aborted()

    @property
    def remaining(self) -> int:
        return len(self.workflow.actionable_steps())


def to_legacy_status(result: ActionResult) -> str:
    """ActionResult → WorkflowRuntime.record 使用的 ok 判定（内部辅助）。"""
    return "completed" if result.ok else "unknown"
