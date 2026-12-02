"""结构化用户意图：模型输出槽位，代码负责校验、降级与关键缺口追问。"""
import math
import re


INTENT_KINDS = ("chat", "clarify", "maintenance", "delegate", "control", "unknown")
DEFAULT_CONFIDENCE_THRESHOLD = 0.65

# v0.98.0：短承接词（查/好/嗯/对/继续等）本身不含目标，必须继承上一轮。
SHORT_ACKS = frozenset((
    "查", "好", "嗯", "对", "行", "是", "继续", "查一下", "看看", "来", "走", "对啊", "好的",
))


def is_short_ack(text):
    """是否是无目标的短承接/确认词（v0.98.0，防单字「查」串到名册查询）。"""
    cleaned = _clean_text(text, 40)
    if not cleaned:
        return False
    return cleaned in SHORT_ACKS or len(cleaned) <= 1


def previous_turn_anchor(recent):
    """从最近对话里提取上一轮的明确目标，供短承接词继承。

    只看最后一条 assistant 消息（分类器传进来的 history 末尾即上一轮）；
    提取失败返回空串，调用方据此决定是否反问。不解析工具调用、不脑补目标。
    """
    if not recent:
        return ""
    for item in reversed(list(recent)):
        if not isinstance(item, dict) or item.get("role") != "assistant":
            continue
        content = _clean_text(item.get("content"), 500)
        if not content:
            continue
        # 上一轮的目标在 AI 收尾的提问/提议里（通常在末尾），不在开头。
        # 取最后一个问句/提议句；没有问句就退回最后一句，绝不取首句（首句常是背景陈述）。
        sentences = [s for s in re.split(r"(?<=[。！？?！])", content) if s.strip()]
        question_marks = ("？", "?", "吗", "要不要", "要我", "要不要我", "要不要帮你")
        questions = [s for s in sentences if any(m in s for m in question_marks)]
        anchor = questions[-1] if questions else (sentences[-1] if sentences else content)
        return anchor.strip()[:300]
    return ""


def short_ack_anchor(text, recent):
    """为短承接词生成注入分类器的锚定提示；非短承接词返回空串。"""
    if not is_short_ack(text):
        return ""
    anchor = previous_turn_anchor(recent)
    head = (
        "【短承接词规则 v0.98.0】用户本轮是无目标的短确认/承接，必须继承上一轮目标；"
        "上一轮助理的最后一问/提议是："
    )
    if anchor:
        return (head + "「" + anchor + "」\n"
                "把本轮 target 理解为该问句/提议里的目标，kind 不得判为 delegate（除非该问句明确点名派单）。"
                "禁止从长期记忆、示例或工具描述里另取目标。")
    return (head + "（未找到明确上一轮目标）\n"
            "判 needs_clarification=true，question 用一句自然的话反问用户想查/想做什么；"
            "禁止自行脑补目标、禁止判为 delegate。")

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
    "语音输入或说话快容易只说一半：用户没说清目的、没说要发哪个文件、没说发给谁、只丢来一个指代"
    "（如「发给媳妇儿」却不给内容、「把这个发出去」却不说哪个文件），都属于关键缺口，"
    "判 needs_clarification=true，missing_slots 填最关键的缺项（file/content/recipient/target/scope/deliverable）。"
    "question 要写成一句自然的、针对该缺项的追问，像正常人接话那样——"
    "例如「给媳妇儿发什么内容？」「要发哪张图？」「你想让我做什么？」；"
    "绝不写「你想让我具体做什么」这类空泛套话，不要一次问多个，不要替用户作决定。"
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


def _confidence_of(value):
    try:
        confidence = float(value.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError, OverflowError):
        return None
    return confidence if math.isfinite(confidence) else None


def _threshold_of(value):
    threshold = value.get("threshold", DEFAULT_CONFIDENCE_THRESHOLD)
    try:
        return float(threshold)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_CONFIDENCE_THRESHOLD


def is_uncertain(value):
    """分类器自己拿不准：结果不是字典、类型未知、置信度读不出或低于阈值。

    v0.48.0（自检 B12）：以前这几种情况直接以追问收尾，主模型不出场；
    分类器抛异常反而放行。现在统一成「拿不准就交主模型判断」。
    ``degraded``（分类器异常）没有可信的分类结果，不算「不确定的分类」。
    """
    if not isinstance(value, dict):
        return True
    if value.get("degraded"):
        return False
    if value.get("kind") == "unknown":
        return True
    confidence = _confidence_of(value)
    if confidence is None:
        return True
    return confidence < _threshold_of(value)


def needs_clarification(value):
    """只在分类器有把握、且明确指出关键缺口时才直接追问。

    v0.48.0（自检 B12）：类型未知 / 低置信度 / 结果不是字典一律返回 False，
    交给主模型决定是追问还是动手（见 is_uncertain / intent_context）。
    """
    if not isinstance(value, dict):
        return False
    if value.get("degraded"):
        return False
    if is_uncertain(value):
        return False
    # 模型标了需澄清，只要给出缺项或自然语言追问之一就拦下来问清楚；
    # 说话快时模型常只写 question 漏填 slots，不能因此放行让它瞎猜着干。
    return bool(value.get("needs_clarification")) and bool(
        value.get("missing_slots") or value.get("question")
    )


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
        "file": "你想发送或处理哪个文件？请给我文件名或路径。",
        "content": "你想发什么内容？把要说的文字告诉我。",
        "recipient": "你想发给谁？给我联系人或会话名。",
        "purpose": "你想让我做什么？",
    }
    if slots:
        return labels.get(slots[0], "能再说清楚一点吗？你这次想让我做什么？")
    return "能再说清楚一点吗？你这次想让我做什么？"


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
    # v0.48.0（自检 B12）：分类器拿不准时如实告诉主模型，由它决定追问还是动手。
    if is_uncertain(value):
        confidence = _confidence_of(value)
        reason = (
            "类型未知" if value.get("kind") == "unknown"
            else "置信度读不出" if confidence is None
            else f"置信度 {round(confidence, 2)} 低于阈值 {round(_threshold_of(value), 2)}"
        )
        parts.append(
            f"分类不确定（{reason}）：请你自己判断用户这一轮想做什么；"
            "关键信息缺失就先自然追问一句，不要猜着执行。"
        )
    parts.append(
        "请按这些槽位理解本轮需求；目标、权限、人工发送与逐项确认规则均不因此放宽。"
    )
    return "\n".join(parts)
