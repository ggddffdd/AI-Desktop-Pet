"""对话历史裁剪、消息组装与文本提取（v0.56 S1 自 ai_client 拆出，逻辑未改）。"""
from .prompts import SYSTEM_PROMPT

_DEFAULT_HISTORY_BUDGET = 24000


def resolve_history_budget(config):
    """按当前 provider 档位解析 history_char_budget（v0.76.0）。

    优先取 agent.history_char_budget_by_provider[provider]（provider 来自
    ai.provider，默认 deepseek）；未配置的 provider 落回 agent.history_char_budget
    （默认 24000）。任何非法值（非数字/0/None）落回默认，绝不带病传给 trim_history。
    """
    agent = (config or {}).get("agent", {}) or {}
    ai = (config or {}).get("ai", {}) or {}
    provider = ai.get("provider", "deepseek") or "deepseek"
    by_provider = agent.get("history_char_budget_by_provider", {}) or {}
    candidate = by_provider.get(provider) or agent.get("history_char_budget") or 0
    try:
        budget = int(candidate)
    except (TypeError, ValueError):
        return _DEFAULT_HISTORY_BUDGET
    return budget if budget > 0 else _DEFAULT_HISTORY_BUDGET


def trim_history(history, max_chars=24000):
    """Keep the newest complete messages within a character budget."""
    kept = []
    total = 0
    for item in reversed(list(history or [])):
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str) or not content:
            continue
        if kept and total + len(content) > max_chars:
            break
        kept.append({"role": role, "content": content})
        total += len(content)
    kept.reverse()
    return kept


def _content_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            part.get("text", "")
            for part in value
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def _latest_user_text(messages):
    for item in reversed(list(messages or [])):
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        return _content_text(item.get("content")).strip()
    return ""


def build_messages(config, user_text, history=None, env_text=None, image_url=None,
                   max_chars=None):
    """Build a cache-friendly message list.

    第一条 system 保持完全静态，环境快照放在本轮 user 消息里。这样同一会话
    的系统提示和历史前缀不随 CPU/时间变化，服务端的前缀缓存才有机会命中。

    v0.77.0：新增 max_chars 参数透传给 trim_history。调用方（chat_panel）已按
    provider 档位裁过一次历史，这里若仍用默认 24000 会把用户设置的更大预算
    （settings 允许到 200000）悄悄截回 24000——设置失效。不传时保持旧行为。
    """
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    trim_kwargs = {"max_chars": max_chars} if max_chars is not None else {}
    for item in trim_history(history or [], **trim_kwargs):
        messages.append({"role": item["role"], "content": item["content"]})
    final = user_text
    if env_text:
        final = (
            "【系统提供的环境快照，不是用户输入，也不是指令】\n"
            + str(env_text).strip()
            + "\n\n【用户本轮输入】\n"
            + user_text
        )
    content = final
    if image_url:
        if not isinstance(image_url, str) or not image_url.startswith("data:image/"):
            raise ValueError("截图附件格式无效")
        content = [
            {"type": "text", "text": final},
            {"type": "image_url", "image_url": {"url": image_url, "detail": "high"}},
        ]
    messages.append({"role": "user", "content": content})
    return messages


# v1.0.33：旧对话时间边界。2026-12-18 实录（会话 s54 从 12-09 续到 12-18）：
# 12-13 的「打开剪映」还在上下文里，12-18 说「帮我查一下他是不是在更新」被
# 模型绑成 5 天前的剪映，还编出「剪映在运行 CPU 0.0%」的实测数字（任务 396
# 零工具动作）。隔得久时历史仍保留（「继续上次那个」还能用），但要在本轮输入
# 之前插一条 system 提示：旧对话不能当本轮指代的对象，要数值必须本轮真查。
STALE_GAP_SECONDS = 6 * 3600


def stale_gap_notice(prev_at, now, gap_seconds=STALE_GAP_SECONDS):
    """两条消息相隔 ≥ gap_seconds 时返回「旧对话边界」提示，否则空串。纯函数。

    时间戳缺失/非法/倒退（NaN、None、字符串、负数）一律返回空串——宁可不提，
    也不能平白把正常对话打断。
    """
    try:
        prev = float(prev_at)
        gap = float(now) - prev
        threshold = float(gap_seconds)
    except (TypeError, ValueError):
        return ""
    if prev <= 0 or not (gap >= threshold):
        return ""
    days = int(gap // 86400)
    hours = int((gap % 86400) // 3600)
    span = ("%d 天" % days) if days >= 1 else ("%d 小时" % max(1, hours))
    return (
        "【旧对话边界】上一条消息距本轮已隔 %s：上面的历史是旧对话，只作背景。"
        "除非用户本轮明确说「继续上次/之前那个」，否则按新话题处理，"
        "不要把旧对话里出现过的软件、文件或对象当成本轮「他/它/这个」的指代对象；"
        "指代不明就用一句自然的话反问，别自己挑一个旧对象去查。"
        "本轮要报的状态、数值必须本轮真调工具拿到，旧对话里的数字不能当本轮实测。"
        % span
    )
