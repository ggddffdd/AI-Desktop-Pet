"""模型请求层：组包、非流式/流式调用、意图分类、历史摘要（v0.56 S1 自 ai_client 拆出，逻辑逐字未改）。

测试打补丁注意：本模块内部互相按名调用（call_api → _post_json 等），
要拦截底层请求请 patch("app.brain.transport._post_json")；
ChatWorker 仍在 ai_client 中按名调用 call_api / call_api_stream / classify_user_intent，
拦截这一层继续 patch("app.ai_client.call_api") 等。
"""
import json
import re
import time
import urllib.error
import urllib.request

from .. import intent, net, providers
from .cancel import RequestCancelled
from .history import _content_text
from . import memory_candidates
from .prompts import SUMMARY_SYSTEM_PROMPT, TOOLS
from .sse import _consume_sse


def _post_json(url, payload, api_key, timeout, config=None):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        method="POST",
    )
    with net.urlopen(request, config=config, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _request_parts(config, messages, model_override=None, stream=False, include_tools=True, tools=None):
    ai = config.get("ai", {})
    api_key = ai.get("api_key", "")
    if not api_key or "在这里填" in str(api_key):
        raise ValueError("还没配置 API Key：请运行 set_key.py，或设置环境变量 DEEPSEEK_API_KEY")
    base_url = str(ai.get("base_url", "https://api.deepseek.com/v1")).rstrip("/")
    # v0.39.0：配置里的 model 可能被旧版设置页写成下拉显示名（中文 label），
    # 直接发出去会 400。发送前统一还原成真模型名；自定义名原样保留。
    model = providers.resolve_model_name(model_override or ai.get("model", "deepseek-chat"))
    timeout = float(ai.get("timeout", 60) or 60)
    payload = {
        "model": model,
        "messages": messages,
        "stream": bool(stream),
    }
    if stream:
        # Ask OpenAI-compatible gateways to put usage in the final SSE chunk.
        # If a gateway ignores it, the UI simply reports that no usage arrived.
        payload["stream_options"] = {"include_usage": True}
    if include_tools:
        # v0.77.0：可按需传裁剪后的工具集（select_tools）；不传仍是全量 TOOLS。
        payload["tools"] = tools if tools is not None else TOOLS
        payload["tool_choice"] = "auto"
    # Thinking is enabled by default on current DeepSeek models. This app does
    # not persist reasoning_content, so disable it to keep multi-turn/tool-call
    # requests valid. Other OpenAI-compatible providers may reject the field.
    if ai.get("provider", "deepseek") == "deepseek":
        payload["thinking"] = {"type": "disabled"}
    if ai.get("max_tokens"):
        payload["max_tokens"] = int(ai["max_tokens"])
    if ai.get("temperature") is not None:
        payload["temperature"] = float(ai["temperature"])
    return base_url + "/chat/completions", payload, api_key, timeout


def call_api(config, messages, model_override=None, cancel_token=None, include_tools=True, tools=None):
    """include_tools=False（v0.47.0）：不带工具定义发起请求，用于预算到顶后的文字收尾——
    模型在协议层面就没有工具可调，不会绕过任何确认闸门。"""
    if cancel_token is not None and cancel_token.is_cancelled():
        raise RequestCancelled()
    url, payload, api_key, timeout = _request_parts(
        config, messages, model_override, stream=False, include_tools=include_tools,
        tools=tools,
    )
    retry_codes = {429, 500, 502, 503, 504}
    last_error = None
    for attempt in range(2):
        try:
            data = _post_json(url, payload, api_key, timeout, config=config)
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:300]
            last_error = f"HTTP {exc.code}: {detail}"
            if exc.code in retry_codes and attempt == 0:
                time.sleep(1.0)
                continue
            raise RuntimeError(last_error) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = f"网络请求失败：{getattr(exc, 'reason', exc)}"
            if attempt == 0:
                time.sleep(0.8)
                continue
            raise RuntimeError(last_error) from exc
    else:
        raise RuntimeError(last_error or "请求失败")

    if cancel_token is not None and cancel_token.is_cancelled():
        raise RequestCancelled()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("模型服务没有返回 choices")
    message = choices[0].get("message") or {}
    if not isinstance(message, dict):
        raise RuntimeError("模型返回的消息格式无效")
    if isinstance(data.get("usage"), dict):
        message["usage"] = data["usage"]
    return message


def classify_user_intent(config, user_text, history=None, cancel_token=None):
    """独立轻量模型调用输出 JSON 意图；失败由 ChatWorker 降级，不阻断主流程。"""
    if cancel_token is not None and cancel_token.is_cancelled():
        raise RequestCancelled()
    text = str(user_text or "").strip()[:6000]
    if not text:
        return intent.normalize_intent({"kind": "chat", "confidence": 1.0})
    recent = []
    for item in list(history or [])[-6:]:
        if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
            continue
        content = _content_text(item.get("content")).strip()
        if content:
            recent.append({"role": item["role"], "content": content[:1200]})
    system = config.get("system", {}) if isinstance(config, dict) else {}
    threshold = system.get("intent_confidence_threshold", intent.DEFAULT_CONFIDENCE_THRESHOLD)
    # v0.98.0：短承接词（查/好/嗯/对）必须继承上一轮目标，不让分类器把「查」误判为查名册。
    anchor = intent.short_ack_anchor(text, recent)
    user_prompt = "【待判定的本轮用户输入】\n" + text
    if anchor:
        user_prompt += "\n" + anchor
    user_prompt += (
        "\n请按系统要求输出 JSON，字段包括 kind,target,constraints,confidence,"
        "missing_slots,needs_clarification,question。"
    )
    messages = [
        {"role": "system", "content": intent.INTENT_SYSTEM_PROMPT},
        *recent,
        {"role": "user", "content": user_prompt},
    ]
    url, payload, api_key, timeout = _request_parts(
        config, messages, stream=False, include_tools=False
    )
    payload["response_format"] = {"type": "json_object"}
    payload["temperature"] = 0.0
    payload["max_tokens"] = 350
    if cancel_token is not None and cancel_token.is_cancelled():
        raise RequestCancelled()
    data = _post_json(url, payload, api_key, timeout, config=config)
    if cancel_token is not None and cancel_token.is_cancelled():
        raise RequestCancelled()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("意图服务没有返回 choices")
    message = choices[0].get("message") or {}
    raw = _content_text(message.get("content")).strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I).strip()
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("意图服务返回的不是合法 JSON") from exc
    result = intent.normalize_intent(parsed, threshold=threshold)
    result["_usage"] = data.get("usage") if isinstance(data.get("usage"), dict) else None
    result["_model"] = str(payload.get("model") or "")
    return result


def summarize_history(config, previous_summary, messages, max_chars=2000, cancel_token=None):
    """Compress older messages into a rolling summary without tool calls."""
    if cancel_token is not None and cancel_token.is_cancelled():
        raise RequestCancelled()
    max_chars = max(200, min(4000, int(max_chars or 2000)))
    lines = []
    used = 0
    for item in messages or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
            continue
        line = ("用户: " if role == "user" else "小伴: ") + content.strip()[:1600]
        if used + len(line) > 12000:
            break
        lines.append(line)
        used += len(line) + 1
    if not lines:
        return ""
    prompt = (
        "已有摘要：\n"
        + (str(previous_summary or "").strip() or "（无）")
        + "\n\n待合并的更早对话：\n"
        + "\n".join(lines)
        + f"\n\n请输出更新后的摘要，不超过 {max_chars} 个中文字符。"
        + "\n\n" + memory_candidates.PROMPT_SUFFIX
    )
    summary_messages = [
        {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    url, payload, api_key, timeout = _request_parts(
        config, summary_messages, stream=False, include_tools=False
    )
    payload["max_tokens"] = max(256, min(4096, max_chars * 2))
    payload["temperature"] = 0.2
    if cancel_token is not None and cancel_token.is_cancelled():
        raise RequestCancelled()
    data = _post_json(url, payload, api_key, timeout, config=config)
    if cancel_token is not None and cancel_token.is_cancelled():
        raise RequestCancelled()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("摘要服务没有返回 choices")
    message = choices[0].get("message") or {}
    if not isinstance(message, dict):
        raise RuntimeError("摘要服务返回的消息格式无效")
    text = _content_text(message.get("content")).strip()
    # v1.0.30：候选记忆块在摘要末尾，不能跟着摘要一起被 max_chars 截掉。
    clean, candidates = memory_candidates.split_candidates(text)
    if candidates:
        block = memory_candidates.HEADER + "\n" + "\n".join(
            "- " + item for item in candidates)
        return (clean[:max_chars] + "\n\n" + block)[:max_chars + 800]
    return text[:max_chars]


def call_api_stream(config, messages, model_override=None, on_delta=None, cancel_token=None, tools=None):
    """Call the API with SSE streaming and return a normal assistant message.

    Content chunks are forwarded to ``on_delta`` as they arrive; tool-call
    fragments are accumulated by index and returned in the final message.
    """
    url, payload, api_key, timeout = _request_parts(
        config, messages, model_override, stream=True, tools=tools
    )
    retry_codes = {429, 500, 502, 503, 504}
    last_error = None
    response = None
    for attempt in range(2):
        if cancel_token is not None and cancel_token.is_cancelled():
            raise RequestCancelled()
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
            method="POST",
        )
        try:
            response = net.urlopen(request, config=config, timeout=timeout)
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:300]
            last_error = f"HTTP {exc.code}: {detail}"
            if exc.code in retry_codes and attempt == 0:
                time.sleep(1.0)
                continue
            if exc.code == 400 and "stream_options" in payload and attempt == 0:
                # Older OpenAI-compatible gateways may reject the usage option;
                # retry once without it, showing “usage unavailable” in the UI.
                payload.pop("stream_options", None)
                continue
            raise RuntimeError(last_error) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = f"网络请求失败：{getattr(exc, 'reason', exc)}"
            if attempt == 0:
                time.sleep(0.8)
                continue
            raise RuntimeError(last_error) from exc
    if response is None:
        raise RuntimeError(last_error or "请求失败")

    with response:
        content_type = (response.headers.get("Content-Type", "") or "").lower()
        if "text/event-stream" not in content_type:
            # Some OpenAI-compatible gateways ignore stream=True and return a
            # normal JSON body. Treat it as a non-streamed answer.
            try:
                data = json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                raise RuntimeError(f"模型返回格式无效：{exc}") from exc
            choices = data.get("choices") or []
            if not choices:
                raise RuntimeError("模型服务没有返回 choices")
            message = choices[0].get("message") or {}
            if not isinstance(message, dict):
                raise RuntimeError("模型返回的消息格式无效")
            text = _content_text(message.get("content"))
            if text and on_delta is not None:
                on_delta(text)
            if isinstance(data.get("usage"), dict):
                message["usage"] = data["usage"]
            return message
        stream_usage = {}
        try:
            content, tool_calls = _consume_sse(
                response, on_delta=on_delta, cancel_token=cancel_token,
                usage_out=stream_usage,
            )
        except RequestCancelled:
            raise
        except Exception as exc:
            if cancel_token is not None and cancel_token.is_cancelled():
                raise RequestCancelled() from exc
            raise RuntimeError(f"流式读取失败：{exc}") from exc

    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    if stream_usage:
        message["usage"] = stream_usage
    return message
