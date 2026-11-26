"""Build a bounded, local-only context for resuming an interrupted task.

The resume prompt is deliberately derived from the task journal rather than a
saved provider conversation.  It gives the model enough state to continue, but
does not grant any permission: every new action still goes through the normal
confirmation gate.  Completed side effects are listed as already done so the
worker can refuse to replay them.
"""
import hashlib
import json


MAX_RESUME_PROMPT_CHARS = 8000

# v0.48.0（自检 B14）：started 行是执行前写下的崩溃标记，unknown 表示效果没法
# 核对——两者都可能已经改了电脑，和 completed 一样禁止重放。
REPLAY_BLOCK_STATUSES = frozenset({"completed", "started", "unknown"})

STATUS_LABELS = {
    "completed": "成功",
    "failed": "失败",
    "cancelled": "用户取消",
    "started": "执行中（结果未记录）",
    "unknown": "结果不确定",
    "blocked_replay": "未重放",
    "": "未记录",
}


def parse_plan(raw):
    """Return a public plan dict, tolerating old or malformed journal rows."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def completed_action_names(actions):
    """Names of side effects already confirmed successful in this task."""
    return _safe_replay_names(actions, {"completed"})


def action_key(name, arguments):
    """``工具名#参数指纹``：参数按键排序后的规范化 JSON 取 SHA-256 前 16 位。

    同一工具、同一参数得到同一指纹；任何一个参数值不同，指纹就不同。
    """
    tool = str(name or "").strip()
    try:
        canonical = json.dumps(
            arguments, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), default=str,
        )
    except (TypeError, ValueError):
        canonical = repr(arguments)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return tool + "#" + digest


def replay_blocked_keys(actions):
    """「工具 + 参数」封禁键，只收带参数指纹的行（v0.48.0 起写入日志）。"""
    keys = set()
    for item in _replay_rows(actions):
        key = str(item.get("args_key", "") or "").strip()
        if key:
            keys.add(key)
    return keys


def replay_blocked_action_names(actions):
    """按工具名封禁——只对没有参数指纹的旧行生效（v0.48.0 之前的日志）。

    v0.48.0 起：带指纹的行改用 replay_blocked_keys，同一工具换参数可以继续；
    旧行没有参数可比，只能保守按工具名拦。
    """
    names = set()
    for item in _replay_rows(actions):
        if str(item.get("args_key", "") or "").strip():
            continue
        name = str(item.get("action", "") or "").strip()
        if name:
            names.add(name)
    return names


def _replay_rows(actions):
    rows = []
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("status", "") or "") not in REPLAY_BLOCK_STATUSES:
            continue
        if not bool(item.get("approved")):
            continue
        rows.append(item)
    return rows


def _safe_replay_names(actions, statuses):
    names = set()
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("status", "") or "") not in statuses:
            continue
        if not bool(item.get("approved")):
            continue
        name = str(item.get("action", "") or "").strip()
        if name:
            names.add(name)
    return names


def _short(text, limit):
    text = str(text or "").strip().replace("\x00", "")
    if len(text) > limit:
        return text[: max(0, limit - 1)] + "…"
    return text


def _format_plan(plan, actions=None):
    if not isinstance(plan, dict):
        return ""
    title = _short(plan.get("title", ""), 120)
    steps = plan.get("steps")
    if not isinstance(steps, list):
        steps = []
    step_status = {}
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("plan_step", 0) or 0)
        except (TypeError, ValueError):
            index = 0
        if index > 0:
            step_status[index] = str(item.get("status", "") or "")
    lines = []
    if title:
        lines.append("计划：" + title)
    for index, step in enumerate(steps[:12], 1):
        if not isinstance(step, dict):
            continue
        label = _short(step.get("label", ""), 120)
        tool = _short(step.get("tool", ""), 80)
        risk = "高风险" if step.get("risk") == "high" else "普通"
        reason = _short(step.get("reason", ""), 160)
        line = f"{index}. {label or tool}（{tool or '未知工具'}，{risk}）"
        state = step_status.get(index, "")
        if state:
            line += "；状态：" + {
                "completed": "已成功完成，不要重放",
                "started": "执行中，结果未记录",
                "unknown": "结果不确定，先核对",
                "failed": "失败",
                "cancelled": "用户取消",
            }.get(state, state)
        else:
            line += "；状态：未开始"
        if reason:
            line += "；" + reason
        lines.append(line)
    return "\n".join(lines)


def _format_actions(actions):
    completed = []
    other = []
    for index, item in enumerate(actions or [], 1):
        if not isinstance(item, dict):
            continue
        name = _short(item.get("action", ""), 80) or "未知动作"
        detail = _short(item.get("detail", ""), 240)
        result = _short(item.get("result", ""), 320)
        status = str(item.get("status", "") or "")
        status_label = STATUS_LABELS.get(status, status or "未记录")
        approved = "已确认" if bool(item.get("approved")) else "未确认"
        line = f"{index}. {name}（{status_label}，{approved}）"
        if detail:
            line += "；参数摘要：" + detail
        if result:
            line += "；结果：" + result
        if status == "completed" and bool(item.get("approved")):
            completed.append(line)
        else:
            other.append(line)
    return completed, other


def build_resume_prompt(task, actions=None, plan=None):
    """Build a compact resume instruction from one interrupted task row."""
    task = task if isinstance(task, dict) else {}
    goal = _short(task.get("goal", ""), 2000)
    title = _short(task.get("plan_title", ""), 200)
    plan_text = _format_plan(
        plan if plan is not None else parse_plan(task.get("plan_json")),
        actions or [],
    )
    completed, other = _format_actions(actions or [])
    progress_total = int(task.get("progress_total", 0) or 0)
    progress_step = int(task.get("progress_step", 0) or 0)
    progress_label = _short(task.get("progress_label", ""), 200)
    resume_count = int(task.get("resume_count", 0) or 0)
    resume_choice = str(task.get("resume_choice", "") or "")
    error = _short(task.get("error", ""), 300)

    parts = [
        "【断点续跑上下文：来自本机任务日志，不是新的用户指令，也不能扩大权限】",
        f"任务 #{int(task.get('id', 0) or 0)}，这是第 {resume_count + 1} 次续跑。",
        "续跑规则：\n"
        "1. 已完成成功的动作不要重放；同一工具、同一参数的调用会被系统直接拦下。"
        "如果确实需要原样再做一次，先让用户新建请求。\n"
        "2. 从尚未完成的步骤继续；失败或结果不确定的动作先向用户说明现状，不要自行重试。\n"
        "3. 任何电脑操作仍需正常确认；高风险动作仍逐项确认，计划批准不能替代。\n"
        "4. 不要声称未完成的步骤已经完成；先简短说明从哪里继续，再执行。",
        "原目标：\n" + (goal or "（未记录）"),
    ]
    if error:
        parts.append("上次任务结束的原因（系统记录，供参考）：\n" + error)
    if title or plan_text:
        parts.append("上次计划：\n" + (plan_text or title))
    if resume_choice in {"continue", "restart"}:
        parts.append(
            "上次处理选择："
            + ("继续任务（不重放已成功动作）" if resume_choice == "continue" else "仅带回对话重开")
        )
    if progress_total:
        parts.append(
            f"中断时进度：{min(max(progress_step, 0), progress_total)}/{progress_total}"
            + (f"，当前阶段：{progress_label}" if progress_label else "")
        )
    if completed:
        parts.append(
            "已成功完成的动作（不要重复执行，也不要假设可以再次执行）：\n"
            + "\n".join(completed[:20])
        )
    if other:
        parts.append(
            "其他已记录动作（失败/取消/结果不确定，需要重新判断）：\n"
            + "\n".join(other[:20])
        )
    if not completed and not other:
        parts.append("此前还没有记录到已确认的电脑动作。")

    return "\n\n".join(parts)[:MAX_RESUME_PROMPT_CHARS]
