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
