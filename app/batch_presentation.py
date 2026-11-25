"""all_once 教学与「批量执行」可视化的数据层（纯逻辑，无 Qt、无副作用）。

这一层只把**已经发生的事实**呈现给用户，不做任何权限判断、不改变执行链：
- 计划来自 ``tasks.plan_json``（模型提交的原始计划，1-based 步骤号）；
- 动作来自 ``task_actions``（main.run_action_async 在真执行链路上写入的
  ``result`` 前缀「计划内批量执行：」是免弹窗放行的真实凭据）；
- all_once 只是本次计划的批准范围，绝不跳过每步执行前的 revalidate。

之所以单独成模块，是为了让教学文案和批量判定都能被单测/变异判据覆盖，
而不用在 GUI 里逐字比对。T3（一次新建三个文件）若被模型拆成三次单步
请求，这里会如实显示「单项 3」而不是伪造「批量 3」。
"""
from __future__ import annotations

import json

BATCH_RESULT_PREFIX = "计划内批量执行："
FAILED_RESULT_PREFIX = "计划内操作失败："
UNRECORDED_RESULT = "开始执行，结果尚未记录"
RECHECK_MARKERS = (
    "目标已变化", "目标变化", "目标变了", "重新确认", "重新弹确认", "revalidat",
)
# 任务日志里混有计划批准本身等事件，它们不是「执行方式」的一条步骤。
NON_ACTION_NAMES = {"plan"}
NON_ACTION_RESULTS = {"用户批准计划", "用户取消计划"}

MODE_LABELS = {
    "all_once_batch": "整条授权",
    "batch": "批量",
    "individual": "单项",
    "recheck": "重确认",
    "skipped": "跳过",
    "failed": "失败",
    "pending": "待执行",
}
MODE_ORDER = ("all_once_batch", "batch", "individual", "recheck", "failed", "skipped", "pending")
PROGRESS_ORDER = ("all_once_batch", "batch", "individual", "recheck")
CHUNK_ORDER = ("failed", "recheck", "all_once_batch", "batch", "individual", "skipped", "pending")

# 语义键 → 浅色界面配色；UI 层直接用它拼 QSS，避免在此 import Qt。
CHUNK_COLORS = {
    "failed": "#C0392B",
    "recheck": "#C77A16",
    "all_once_batch": "#7C5AA6",
    "batch": "#7BA7D7",
    "individual": "#9AA0A6",
    "skipped": "#BDC3C7",
    "pending": "#B7C6D6",
    "none": "#7BA7D7",
}

_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩"


def all_once_lesson():
    """设置页「一次批准整条流水线」教学文案（结构化，便于逐项断言）。"""
    return {
        "title": "教学：一次批准整条流水线（all_once）",
        "open": (
            "1｜开启：设置 → 权限 → 工作流 → 勾选「允许一次批准整条流水线」→ 保存并应用。"
            "默认关闭。"
        ),
        "use": (
            "2｜发起：在指令里说明「一次批准做完整个计划」。计划确认框出现"
            "「整条授权，执行前仍复核目标」才算生效；只说「批准」走的是 low_only。"
        ),
        "verify": (
            "3｜验证：任务记录 →「执行方式」列显示「整条授权 / 批量 N」说明批量已生效；"
            "只显示「单项 N」说明这次没有走计划批准（例如 T3 三文件被拆成三次单步请求）。"
        ),
        "compare_low": (
            "low_only（默认）：只批量低风险步骤，高风险动作仍逐项弹窗。"
        ),
        "compare_all": (
            "all_once（显式开启）：本次已批准计划里的高风险步骤也一起授权，"
            "但每步执行前仍重新核对目标；目标变化就降级为逐项确认。"
        ),
        "guards": (
            "不会放宽的护栏：危险组合键与红区动作直接拒绝；删除/发送/支付按钮强制确认；"
            "会话信任、auto 档与 all_once 都不跳过这些闸门；紧急刹车、副作用与时长上限照旧。"
        ),
        "other_modes": (
            "会话信任与 auto 档也会免弹窗，但只对非高危动作生效，与是否批准计划无关。"
        ),
        "warn": "建议先用无关紧要的任务试一次；涉及删除/发送/支付的步骤优先保持 low_only。",
    }


def lesson_text():
    """把教学数据拼成设置页可直接显示的纯文本（无 HTML，避免转义问题）。"""
    lesson = all_once_lesson()
    keys = ("title", "open", "use", "verify", "compare_low", "compare_all",
            "guards", "other_modes", "warn")
    return "\n".join(lesson[key] for key in keys)


def parse_plan(plan_json):
    """解析 tasks.plan_json；畸形/空值一律回落为空计划，不抛异常。"""
    if not isinstance(plan_json, str) or not plan_json.strip():
        return {}
    try:
        value = json.loads(plan_json)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _plan_steps(plan):
    raw = plan.get("steps")
    if not isinstance(raw, list):
        return []
    steps = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            item = {}
        label = str(item.get("label") or item.get("tool") or f"步骤 {index}")
        steps.append({
            "index": index,
            "label": label[:80],
            "risk": "high" if str(item.get("risk") or "").lower() == "high" else "normal",
        })
    return steps


def _group_actions(actions):
    """按 plan_step 分组；plan_step=0 的动作保留为「计划外单步」。"""
    grouped = {}
    extras = []
    for raw in actions or []:
        if not isinstance(raw, dict):
            continue
        try:
            step = int(raw.get("plan_step") or 0)
        except (TypeError, ValueError):
            step = 0
        name = str(raw.get("action") or "")
        result = str(raw.get("result") or "")
        if name in NON_ACTION_NAMES or result in NON_ACTION_RESULTS:
            continue
        if result.startswith("操作请求未通过安全检查"):
            continue
        if step > 0:
            grouped.setdefault(step, []).append(raw)
        else:
            extras.append(raw)
    return grouped, extras


def _classify(action, scope, running):
    """按真执行记录判定这一步的确认方式；只认执行链写下的凭据。"""
    result = str(action.get("result") or "")
    detail = str(action.get("detail") or "")
    status = str(action.get("status") or "")
    if (
        status == "failed"
        or result.startswith(FAILED_RESULT_PREFIX)
        or result.startswith("操作失败：")
    ):
        return "failed"
    text = result + "\n" + detail
    if any(marker in text for marker in RECHECK_MARKERS):
        return "recheck"
    if result.startswith(BATCH_RESULT_PREFIX):
        return "all_once_batch" if scope == "all_once" else "batch"
    if status == "started" or result == UNRECORDED_RESULT:
        return "pending"
    return "individual"


def _mark(index):
    return _CIRCLED[index - 1] if 1 <= index <= len(_CIRCLED) else f"{index}."


def delegate_ledger_receipt(raw):
    """G3（v0.24.0）：把派单原始回执压成账本结构化摘要（纯函数、无副作用）。

    输入是 delegate_cli 写回 value 的 ``_delegate_receipt``；只取大脑/用户关心的
    事实：派给谁、退出码、stdout 摘要、谁派的、是否叫停/超时。非 dict 返回 None
    （非派单动作不落结构化字段）。``dispatcher`` 恒「用户点名」——点名就派，
    绝不自动挑人，这条语义写进账本而非靠 session 隐式推断。
    """
    if not isinstance(raw, dict) or not raw:
        return None
    # G4（v0.25.0）：GUI 半自动派单回执——无退出码，事实是「打开/填词/需人工发送」。
    if str(raw.get("channel", "")) == "gui":
        note = str(raw.get("fill_note", "") or raw.get("message", "") or "").strip().replace("\n", " ")
        if len(note) > 200:
            note = note[:200] + "…"
        return {
            "agent_id": str(raw.get("agent_id", "") or "")[:100],
            "agent_name": str(raw.get("agent_name", "") or "")[:100],
            "channel": "gui",
            "mode": str(raw.get("mode", "prompt") or "prompt"),
            "registered": bool(raw.get("registered", True)),
            "exit_code": None,
            "stdout_summary": note,
            "dispatcher": "用户点名",
            "ok": bool(raw.get("ok")),
            "opened": bool(raw.get("opened")),
            "window_found": bool(raw.get("window_found", raw.get("opened", False))),
            "filled": bool(raw.get("filled")),
            "needs_manual_send": bool(raw.get("needs_manual_send", True)),
            "needs_manual_fill": bool(raw.get("needs_manual_fill", not raw.get("filled", False))),
            "timed_out": False,
            "cancelled": False,
        }
    summary = str(raw.get("stdout", "") or "").strip().replace("\n", " ")
    if len(summary) > 200:
        summary = summary[:200] + "…"
    code = raw.get("exit_code")
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        code = None
    return {
        "agent_id": str(raw.get("agent_id", "") or "")[:100],
        "agent_name": str(raw.get("agent_name", "") or "")[:100],
        "exit_code": code,
        "stdout_summary": summary,
        "dispatcher": "用户点名",
        "ok": bool(raw.get("ok")),
        "timed_out": bool(raw.get("timed_out")),
        "cancelled": bool(raw.get("cancelled")),
    }


def parse_receipt(action):
    """G3：从账本动作行解析结构化派单回执（receipt JSON 列）；无则 None。"""
    if not isinstance(action, dict):
        return None
    raw = action.get("receipt")
    if isinstance(raw, dict):
        return raw or None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) and data else None


def receipt_display(receipt):
    """G3：把结构化回执拼成任务面板可读的一行（派给谁/退出码/回执摘要）。"""
    if not isinstance(receipt, dict) or not receipt:
        return ""
    who = str(receipt.get("agent_name") or receipt.get("agent_id") or "?")
    # G4：GUI 派单——区分「仅打开」与「打开+填词」，不显示退出码。
    if str(receipt.get("channel", "")) == "gui":
        open_only = receipt.get("mode", "prompt") == "open"
        if open_only:
            if receipt.get("ok") and receipt.get("opened"):
                return f"↳ 已打开 {who}（仅打开，未填词、未发送）"
            if receipt.get("opened"):
                return f"↳ 已启动 {who}（仅打开，窗口待确认，未填词、未发送）"
            line = f"↳ {who} 未打开（仅打开，未填词、未发送）·需人工"
        else:
            if receipt.get("filled"):
                state = "已填入提示词"
            elif receipt.get("opened"):
                state = "已打开·填不了需人工"
            else:
                state = "未打开·需人工"
        send = "·待人工发送" if not open_only and receipt.get("needs_manual_send", True) else ""
        line = f"↳ 派给 {who}（GUI）· {state}{send}"
        note = str(receipt.get("stdout_summary", "") or "").strip()
        if note and ((open_only and not receipt.get("ok")) or
                     (not open_only and not receipt.get("filled"))):
            if len(note) > 80:
                note = note[:80] + "…"
            line += f" · {note}"
        return line
    code = receipt.get("exit_code")
    code_text = "—" if code is None else str(code)
    flags = []
    if receipt.get("cancelled"):
        flags.append("已叫停")
    if receipt.get("timed_out"):
        flags.append("超时")
    flag_text = ("·" + "/".join(flags)) if flags else ""
    summary = str(receipt.get("stdout_summary", "") or "").strip()
    if len(summary) > 80:
        summary = summary[:80] + "…"
    line = f"↳ 派给 {who} · 退出码 {code_text}{flag_text}"
    if summary:
        line += f" · 回执：{summary}"
    return line


def batch_summary(plan_json, actions, status=""):
    """汇总一条任务的批量/单项执行情况。

    返回 dict：steps（逐步明细）、counts、label（执行方式列）、
    progress_format（进度条文案）、chunk（进度条配色语义键）、
    detail_lines（选中行时展示的步骤明细）。
    """
    plan = parse_plan(plan_json)
    scope = str(plan.get("approval_scope") or "").strip().lower()
    if scope not in ("low_only", "all_once"):
        scope = ""
    running = str(status or "") == "running"
    steps = _plan_steps(plan)
    grouped, extras = _group_actions(actions)

    rows = []
    for step in steps:
        records = grouped.get(step["index"]) or []
        if records:
            mode = _classify(records[-1], scope, running)
            note = ""
            if mode == "all_once_batch":
                note = "（整条授权，执行前仍复核目标）"
            elif mode == "recheck":
                note = "（目标变化后重新确认）"
            rows.append({
                **step, "confirm_mode": mode, "note": note,
                "receipt": parse_receipt(records[-1]),
            })
        else:
            rows.append({
                **step,
                "confirm_mode": "pending" if running else "skipped",
                "note": "" if running else "（任务结束时无执行记录）",
                "receipt": None,
            })

    for action in extras:
        mode = _classify(action, scope, running)
        label = str(action.get("detail") or action.get("action") or "单步动作")
        rows.append({
            "index": 0,
            "label": label[:80],
            "risk": "normal",
            "confirm_mode": mode,
            "note": "（计划外单步请求）",
            "receipt": parse_receipt(action),
        })

    counts = {key: 0 for key in MODE_LABELS}
    for row in rows:
        counts[row["confirm_mode"]] += 1

    parts = [
        f"{MODE_LABELS[key]} {counts[key]}"
        for key in MODE_ORDER if counts[key]
    ]
    label = " · ".join(parts) if parts else "—"
    done = sum(counts[key] for key in ("all_once_batch", "batch", "individual", "recheck", "failed"))
    total = len(rows)
    primary = next((MODE_LABELS[key] for key in PROGRESS_ORDER if counts[key]), "步骤")
    progress_format = f"{primary} {done}/{total}" if total else "—"
    chunk = next((key for key in CHUNK_ORDER if counts[key]), "none")
    detail_lines = []
    for row in rows:
        detail_lines.append(
            f"{'·' if row['index'] == 0 else _mark(row['index'])} "
            f"{row['label']} — {MODE_LABELS[row['confirm_mode']]}{row['note']}"
        )
        # G3：派单动作独立展示「派给谁/退出码/回执摘要」，不混进确认方式文案。
        receipt_line = receipt_display(row.get("receipt"))
        if receipt_line:
            detail_lines.append("    " + receipt_line)
    return {
        "scope": scope,
        "steps": rows,
        "counts": counts,
        "label": label,
        "progress_format": progress_format,
        "chunk": chunk,
        "detail_lines": detail_lines,
    }
