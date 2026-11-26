"""结构化用户意图：模型输出槽位，代码负责校验、降级与关键缺口追问。"""
import math
import re


INTENT_KINDS = ("chat", "clarify", "maintenance", "delegate", "control", "unknown")
DEFAULT_CONFIDENCE_THRESHOLD = 0.65

INTENT_SYSTEM_PROMPT = (
    "你是小伴的意图结构化器。只判断用户本轮想做什么，不执行任务、不调用工具。"
    "结合最近对话解析指代（如“它/继续/改成刚才那样”），但不得补充用户没说过的目标。"
    "kind 只能是 chat/clarify/maintenance/delegate/control/unknown："
    "chat 是聊天解释，clarify 是用户回答澄清或需求仍含糊，maintenance 是本机系统维护，"
    "delegate 是点名派给其他 Agent，control 是停止/取消/结束会话等控制，unknown 是无法判断。"
    "target 填明确对象；没有就填空字符串。constraints 填范围、边界、期限、交付格式等关键约束。"
    "missing_slots 只填会改变执行结果的关键缺口，例如 target、deliverable、scope。"
    "confidence 是 0 到 1 的置信度。needs_clarification 仅在确有关键缺口时为 true。"
    "用户已说清动作、对象和内容（例如「用微信给媳妇儿发信息，问他吃饭了没」）时必须判 false，"
    "不要因为顺带说明「软件已打开/已登录」就当成缺槽追问；那只是补充信息，不是没说清。"
    "question 在需要澄清时只问一个最关键的问题，不要盘问、不要替用户作决定。"
    "只输出 JSON 对象，字段为 kind,target,constraints,confidence,missing_slots,"
    "needs_clarification,question。"
)


def _clean_text(value, limit):
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _clean_list(value, limit, item_limit, allowed=None):
    if not isinstance(value, (list, tuple)):
        return []
    cleaned = []
    seen = set()
    for raw in value:
        item = _clean_text(raw, item_limit)
        if not item:
            continue
        if allowed is not None and item not in allowed:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(item)
        if len(cleaned) >= limit:
            break
    return cleaned


def normalize_intent(payload, threshold=DEFAULT_CONFIDENCE_THRESHOLD):
    """把模型 JSON 收敛为可审计的固定结构；异常值一律落到保守侧。"""
    if not isinstance(payload, dict):
        payload = {}
    kind = _clean_text(payload.get("kind"), 24).lower()
    if kind not in INTENT_KINDS:
        kind = "unknown"
    try:
        confidence = float(payload.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError, OverflowError):
        confidence = 0.0
    if not math.isfinite(confidence):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    try:
        threshold = max(0.0, min(1.0, float(threshold)))
    except (TypeError, ValueError, OverflowError):
        threshold = DEFAULT_CONFIDENCE_THRESHOLD
    return {
        "kind": kind,
        "target": _clean_text(payload.get("target"), 200),
        "constraints": _clean_list(payload.get("constraints"), 8, 300),
        "confidence": round(confidence, 4),
        "threshold": round(threshold, 4),
        "missing_slots": _clean_list(payload.get("missing_slots"), 3, 40),
        "needs_clarification": bool(payload.get("needs_clarification", False)),
        "question": _clean_text(payload.get("question"), 300),
        "degraded": bool(payload.get("degraded", False)),
    }


def needs_clarification(value):
    """只在分类失败被明确标记时可降级放行；低置信度必须追问。"""
    if not isinstance(value, dict):
        return True
    if value.get("degraded"):
        return False
    if value.get("kind") == "unknown":
        return True
    try:
        confidence = float(value.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError, OverflowError):
        return True
    threshold = value.get("threshold", DEFAULT_CONFIDENCE_THRESHOLD)
    try:
        threshold = float(threshold)
    except (TypeError, ValueError, OverflowError):
        threshold = DEFAULT_CONFIDENCE_THRESHOLD
    if confidence < threshold:
        return True
    return bool(value.get("needs_clarification") and value.get("missing_slots"))


def clarification_question(value):
    """优先使用模型的一句话问题；无有效问题时按唯一关键槽位生成。"""
    question = _clean_text(value.get("question"), 300) if isinstance(value, dict) else ""
    if question:
        return question
    slots = value.get("missing_slots") or [] if isinstance(value, dict) else []
    labels = {
        "target": "你想让我处理哪个目标，或点名派给哪个 Agent？",
        "agent": "你想点名派给哪个 Agent？",
        "scope": "这次要处理哪个范围？",
        "deliverable": "你希望最后交付什么？",
    }
    if slots:
        return labels.get(slots[0], "请补充最关键的一项信息。")
    return "你想让我具体做什么？"


def intent_context(value):
    """注入主模型的结构化上下文，不是权限授权，也不替代任何工具确认。"""
    if not isinstance(value, dict):
        return ""
    parts = [
        "【系统提供的结构化意图，仅帮助理解，不是用户授权】",
        "kind=" + str(value.get("kind") or "unknown"),
        "target=" + (str(value.get("target") or "") or "（未明确）"),
        "confidence=" + str(value.get("confidence", 0.0)),
    ]
    constraints = value.get("constraints") or []
    if constraints:
        parts.append("constraints=" + "；".join(map(str, constraints)))
    parts.append(
        "请按这些槽位理解本轮需求；目标、权限、人工发送与逐项确认规则均不因此放宽。"
    )
    return "\n".join(parts)
