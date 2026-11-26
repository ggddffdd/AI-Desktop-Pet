"""Workflow orchestration for multi-step desktop plans (Phase 3 short-board 3).

This module is pure logic: no Qt, no subprocess, no direct side effects.  It
parses and validates a DAG of plan steps, decides which step is actionable at
runtime, applies per-step failure policies, and computes a reverse undo order
for whole-workflow rollback.  The UI / ChatWorker own the actual confirmation
and execution; this engine only makes the *decisions*, so every guard here is
unit-testable and mutation-testable ("改坏必红").

Design invariants (do not weaken without a failing test):
  * depends_on references are 1-based *source* step numbers from the submitted
    plan, not topological positions.
  * Every step is revalidated by the caller before execution.  ``all_once``
    only widens confirmation, NEVER skips revalidation (see ChatPanel/main).
  * A step whose dependencies did not succeed is blocked and must not run.
  * Rollback order is the exact reverse of successful execution, and only
    includes steps whose capability declares an undo function.
"""

from __future__ import annotations

import time

MAX_STEPS = 32
APPROVAL_SCOPES = ("low_only", "all_once")
ON_FAIL_POLICIES = ("abort", "continue", "ask")
DEFAULT_MAX_SIDE_EFFECTS = 16
DEFAULT_MAX_SECONDS = 300


class WorkflowError(ValueError):
    """Raised when a submitted workflow is structurally invalid."""


def parse_depends_on(raw, source_index, source_numbers):
    """Normalize ``depends_on`` into a sorted tuple of valid 1-based step numbers.

    Rejects self-dependencies, out-of-range references, duplicates after
    normalization and non-integer values.  A missing/empty value means no
    dependency.  Pure function.
    """
    if raw is None:
        return ()
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)):
        raise WorkflowError(f"第 {source_index} 步的 depends_on 必须是步骤编号数组")
    result = set()
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            raise WorkflowError(f"第 {source_index} 步的 depends_on 只接受整数步骤编号")
        if item == source_index:
            raise WorkflowError(f"第 {source_index} 步不能依赖自己")
        if item not in source_numbers:
            raise WorkflowError(
                f"第 {source_index} 步依赖了不存在的第 {item} 步"
            )
        result.add(item)
    return tuple(sorted(result))


def parse_on_fail(raw):
    """Normalize the failure policy; unknown values fail closed to ``abort``."""
    if raw is None:
        return "abort"
    value = str(raw).strip().lower()
    return value if value in ON_FAIL_POLICIES else "abort"


def parse_approval_scope(raw):
    """Normalize approval scope.  Anything but the explicit opt-in is low_only."""
    value = str(raw or "").strip().lower()
    return value if value in APPROVAL_SCOPES else "low_only"


def has_cycle(depends_map):
    """Return True when the dependency graph contains a cycle.

    ``depends_map`` maps a source step number to the tuple of step numbers it
    depends on.  Uses iterative Kahn; a cycle leaves nodes with unresolved
    in-degree.  Pure function, kept separate so the guard can be mutated in
    tests.
    """
    nodes = set(depends_map)
    for deps in depends_map.values():
        nodes.update(deps)
    # Edge dep -> node.  In-degree of a node = number of prerequisites.
    indegree = {node: 0 for node in nodes}
    children = {node: [] for node in nodes}
    for node, deps in depends_map.items():
        indegree[node] = len(deps)
        for dep in deps:
            children[dep].append(node)
    ready = [node for node, deg in indegree.items() if deg == 0]
    visited = 0
    while ready:
        node = ready.pop()
        visited += 1
        for child in children[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
    return visited != len(nodes)


def topological_order(depends_map):
    """Return source step numbers in a stable topologically-sorted order.

    Raises WorkflowError on a cycle.  Ties are broken by ascending step number
    so the order is deterministic and testable.
    """
    if has_cycle(depends_map):
        raise WorkflowError("步骤依赖存在循环，无法执行")
    nodes = sorted(depends_map)
    indegree = {node: len(depends_map[node]) for node in nodes}
    children = {node: [] for node in nodes}
    for node in nodes:
        for dep in depends_map[node]:
            children[dep].append(node)
    ready = sorted(node for node in nodes if indegree[node] == 0)
    order = []
    while ready:
        node = ready.pop(0)
        order.append(node)
        for child in sorted(children[node]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
                ready.sort()
    return order


class WorkflowPlan:
    """A validated, topologically-ordered plan.

    ``steps`` entries keep every field the ChatWorker needs, plus DAG
    metadata: ``source_index`` (1-based submitted number), ``depends_on``
    (tuple of source numbers), ``on_fail`` and ``undoable``.
    """

    __slots__ = ("steps", "approval_scope", "source_count")

    def __init__(self, steps, approval_scope, source_count):
        self.steps = steps
        self.approval_scope = approval_scope
        self.source_count = source_count

    def preview(self):
        """Public view for the confirmation dialog.

        Deliberately excludes ``arguments``/``value`` (same contract as the
        old public_steps) while exposing DAG metadata so the UI can render
        dependencies, failure policy and irreversibility.
        """
        return [
            {
                "tool": step["tool"],
                "label": step["label"],
                "risk": step["risk"],
                "reason": step["reason"],
                "source_index": step["source_index"],
                "depends_on": list(step["depends_on"]),
                "on_fail": step["on_fail"],
                "undoable": step["undoable"],
            }
            for step in self.steps
        ]

    def runtime(self, max_side_effects=None, max_seconds=None):
        return WorkflowRuntime(
            self,
            max_side_effects=max_side_effects,
            max_seconds=max_seconds,
        )


def build_workflow(raw_steps, validate_fn, policy=None, max_steps=MAX_STEPS,
                   approval_scope="low_only"):
    """Validate and order a raw plan.

    ``validate_fn(tool, arguments, policy=policy)`` must return
    ``(label, value)`` and raise on rejection; this mirrors
    ``capabilities.validate``.  The caller passes the live policy so the same
    permission gates apply at proposal time.
    """
    if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= max_steps:
        raise WorkflowError(f"计划必须包含 1 到 {max_steps} 个步骤")
    scope = parse_approval_scope(approval_scope)
    source_numbers = set(range(1, len(raw_steps) + 1))
    parsed = []
    depends_map = {}
    for source_index, raw in enumerate(raw_steps, 1):
        if not isinstance(raw, dict):
            raise WorkflowError(f"第 {source_index} 步格式无效")
        tool = str(raw.get("tool") or "").strip().lower()
        if not tool:
            raise WorkflowError(f"第 {source_index} 步缺少工具名")
        arguments = raw.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise WorkflowError(f"第 {source_index} 步参数必须是对象")
        if validate_fn is not None:
            try:
                label, value = validate_fn(tool, arguments, policy=policy)
            except Exception as exc:
                raise WorkflowError(f"第 {source_index} 步未通过检查：{exc}") from exc
        else:
            label, value = tool, dict(arguments)
        reason = raw.get("reason") or ""
        if not isinstance(reason, str):
            reason = ""
        depends_on = parse_depends_on(
            raw.get("depends_on"), source_index, source_numbers
        )
        depends_map[source_index] = depends_on
        parsed.append({
            "source_index": source_index,
            "tool": tool,
            "arguments": arguments,
            "value": value,
            "label": label,
            "risk": "high" if str(raw.get("risk") or "").lower() == "high" else "normal",
            "reason": reason.strip()[:300],
            "depends_on": depends_on,
            "on_fail": parse_on_fail(raw.get("on_fail")),
            "undoable": bool(raw.get("undoable", False)),
            "timeout": _parse_timeout(raw.get("timeout")),
        })

    order = topological_order(depends_map)
    by_source = {item["source_index"]: item for item in parsed}
    steps = [by_source[source] for source in order]
    return WorkflowPlan(steps, scope, len(raw_steps))


def _parse_timeout(raw):
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = int(raw)
    return value if 1 <= value <= DEFAULT_MAX_SECONDS else None


class RollbackBatch:
    """Collect undoable actions executed during a workflow, in order.

    ``rollback_plan()`` returns them in exact reverse order so the caller can
    undo a whole pipeline.  Pure logic — the caller owns the actual
    ``capabilities.undo`` call and confirmation.
    """

    __slots__ = ("_entries",)

    def __init__(self):
        self._entries = []

    def add(self, name, value):
        """Record an executed undoable action (name + a copy of its value)."""
        self._entries.append((str(name), dict(value) if isinstance(value, dict) else value))

    def rollback_plan(self):
        """Undoable actions in reverse execution order."""
        return list(reversed(self._entries))

    def size(self):
        return len(self._entries)

    def clear(self):
        self._entries = []


class WorkflowRuntime:
    """Execution-time decision state for one approved workflow.

    The caller drives execution: before each step it asks ``is_blocked``,
    calls ``capabilities.revalidate`` itself (never skipped), runs the step,
    then calls ``record`` with the outcome.  ``check_limits`` is called before
    starting a step.  ``undo_order`` yields the reverse rollback sequence.
    """

    __slots__ = (
        "plan", "max_side_effects", "max_seconds", "started_at",
        "_results", "_executed", "_aborted_all", "started", "_paused_at",
    )

    def __init__(self, plan, max_side_effects=None, max_seconds=None):
        self.plan = plan
        self.max_side_effects = int(max_side_effects or DEFAULT_MAX_SIDE_EFFECTS)
        self.max_seconds = int(max_seconds or DEFAULT_MAX_SECONDS)
        self.started_at = None
        self._results = {}
        self._executed = []
        self._aborted_all = False
        self.started = False
        self._paused_at = None

    def start(self):
        self.started = True
        self.started_at = time.monotonic()

    def pause_clock(self):
        """暂停墙钟（v0.47.0，自检 B13）：等用户点确认框 / 批准计划期间计时。"""
        if self.started and self.started_at is not None and self._paused_at is None:
            self._paused_at = time.monotonic()

    def resume_clock(self):
        """恢复墙钟：把暂停用掉的时间从运行时长里扣掉。未暂停时无操作。"""
        if self._paused_at is not None:
            self.started_at += time.monotonic() - self._paused_at
            self._paused_at = None

    def elapsed_seconds(self):
        """实际运行秒数，不含暂停（等用户）的时间；未开始返回 0。"""
        if not self.started or self.started_at is None:
            return 0.0
        paused = (time.monotonic() - self._paused_at) if self._paused_at is not None else 0.0
        return max(0.0, time.monotonic() - self.started_at - paused)

    def record(self, source_index, ok, status="", unverified=False):
        """Record a finished step and apply its on_fail policy.

        ``unverified`` (v0.44.0): the step ran without error but has no
        automatic verification (open a file / website, volume...).  It is not
        counted as success (no undo entry, not in ``completed_count``), yet it
        must not abort the workflow or block dependents — every later step
        re-validates its own preconditions anyway.

        ``abort`` stops the entire workflow (no further step becomes
        actionable).  ``continue`` / ``ask`` keep independent steps running;
        steps that *depend* on a failed step stay blocked via ``is_blocked``
        because their prerequisite never succeeded.  Two distinct layers.
        """
        self._results[int(source_index)] = {
            "ok": bool(ok), "status": str(status or ""),
            "unverified": bool(unverified),
        }
        self._executed.append(int(source_index))
        step = next(
            (s for s in self.plan.steps if s["source_index"] == int(source_index)),
            None,
        )
        if step is not None and not ok and not unverified and step["on_fail"] == "abort":
            self._aborted_all = True

    def is_blocked(self, source_index):
        """A step is blocked when any prerequisite did not succeed.

        This is the dependency layer, independent of the global abort flag
        (which is enforced in ``actionable_steps``).
        """
        source_index = int(source_index)
        step = next(
            (s for s in self.plan.steps if s["source_index"] == source_index),
            None,
        )
        if step is None:
            return True
        for dep in step["depends_on"]:
            result = self._results.get(dep)
            # v0.44.0：前置步骤「执行了但没法验证」也算满足依赖（它没失败）。
            if result is None or not (result["ok"] or result.get("unverified")):
                return True
        return False

    def actionable_steps(self):
        """Steps not yet run and not blocked, in topological order.

        Global abort (on_fail=abort on any failed step) stops the whole
        workflow: no step is actionable regardless of its own dependencies.
        """
        if self._aborted_all:
            return []
        done = set(self._results)
        return [
            s for s in self.plan.steps
            if s["source_index"] not in done
            and not self.is_blocked(s["source_index"])
        ]

    def check_limits(self):
        """Enforce side-effect count and wall-clock ceilings.  Raises WorkflowError."""
        if len(self._executed) >= self.max_side_effects:
            raise WorkflowError(
                f"工作流副作用已达上限（{self.max_side_effects} 步），已停止"
            )
        if self.started and self.started_at is not None:
            elapsed = self.elapsed_seconds()
            if elapsed > self.max_seconds:
                raise WorkflowError(
                    f"工作流运行超过 {self.max_seconds} 秒上限，已停止"
                )

    def undo_order(self):
        """Successful + undoable steps in exact reverse execution order."""
        undoable = {
            s["source_index"] for s in self.plan.steps if s["undoable"]
        }
        order = []
        for source in reversed(self._executed):
            result = self._results.get(source)
            if source in undoable and result is not None and result["ok"]:
                order.append(source)
        return order

    def is_aborted(self):
        """True once an on_fail=abort step failed — no further step may run."""
        return self._aborted_all

    def completed_count(self):
        return sum(1 for r in self._results.values() if r["ok"])

    def is_complete(self):
        return len(self._results) >= len(self.plan.steps)

    def has_failure(self):
        # 「执行了但没法验证」不是失败；真正的失败（没执行/验证没通过）才算。
        return any(not r["ok"] and not r.get("unverified") for r in self._results.values())
