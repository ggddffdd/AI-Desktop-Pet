"""流式 SSE 解析（v0.56 S1 自 ai_client 拆出，逻辑未改）。"""
import json

from .cancel import RequestCancelled
from .history import _content_text


def _is_complete_tool_call(slot):
    """P3-13：判断一个聚合后的 tool_call 是否完整（有名 + 参数可解析）。

    截断流里半成品 call（名字空 / arguments 拼到一半不是合法 JSON）必须丢弃，
    不能把残片当真实调用送进工具循环。空参数视为完整（无参工具）。
    """
    function = slot.get("function") or {}
    if not function.get("name"):
        return False
    args = str(function.get("arguments") or "").strip()
    if not args:
        return True
    try:
        json.loads(args)
        return True
    except (ValueError, TypeError):
        return False


def _consume_sse(lines, on_delta=None, cancel_token=None, usage_out=None):
    """Parse OpenAI-compatible SSE chunks into text + accumulated tool calls.

    ``usage_out`` is filled from the final usage-bearing chunk when present; the
    return shape stays ``(content, tool_calls)`` for existing callers.

    P3-13 鲁棒性：① 非标准网关续片缺 index 时归入最后一个槽位（而非每片新开
    槽位把 arguments 拆散、id 为空）；② 收尾校验 finish_reason，截断
    （finish_reason=length，或无 finish_reason 又没收到 [DONE]）时丢弃半成品 call。
    标准 OpenAI 流（每片带 index + finish_reason + [DONE]）行为完全不变。
    """
    content_parts = []
    tool_calls = {}
    finish_reason = None
    saw_done = False
    for raw in lines:
        if cancel_token is not None and cancel_token.is_cancelled():
            raise RequestCancelled()
        line = (raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else str(raw)).strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data:
            continue
        if data == "[DONE]":
            saw_done = True
            break
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            continue
        if usage_out is not None and isinstance(payload.get("usage"), dict):
            usage_out.clear()
            usage_out.update(payload["usage"])
        choices = payload.get("choices") or []
        if not choices:
            error = payload.get("error")
            if error:
                raise RuntimeError(str(error))
            continue
        choice = choices[0]
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]
        delta = choice.get("delta") or {}
        text = delta.get("content")
        if isinstance(text, list):
            text = _content_text(text)
        if text:
            content_parts.append(text)
            if on_delta is not None:
                on_delta(text)
        for item in delta.get("tool_calls") or []:
            # 缺 index 的续片归入最后槽位；首个无 index 片落到 0 号槽。
            if "index" in item:
                index = item["index"]
            elif tool_calls:
                index = max(tool_calls)
            else:
                index = 0
            slot = tool_calls.setdefault(index, {
                "id": "",
                "type": "function",
                "function": {"name": "", "arguments": ""},
            })
            if item.get("id"):
                slot["id"] = item["id"]
            function = item.get("function") or {}
            if function.get("name"):
                slot["function"]["name"] += function["name"]
            if function.get("arguments"):
                slot["function"]["arguments"] += function["arguments"]
    calls = [tool_calls[index] for index in sorted(tool_calls)]
    truncated = finish_reason == "length" or (finish_reason is None and not saw_done)
    if truncated:
        calls = [c for c in calls if _is_complete_tool_call(c)]
    return "".join(content_parts), calls
