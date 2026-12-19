# -*- coding: utf-8 -*-
"""有界「是 / 否 / 未知」结构化决策（v1.0.34，试点，默认关闭）。

用途：把极小的判断（计划是否过期 / 目标是否还在 / 上一步是否完成）从主模型
思考里拆出来，走一次低 token、温度 0、固定 JSON 的调用。任何失败（无 key、
超时、非法 JSON、非预期值、异常）一律回退 ``unknown``——宁可问、不猜。

配置（config["ai"]）：
- ``decider_model``：默认空 = 关闭；模型名或 "provider:model"；
- ``decider_timeout_ms``：默认 4500（v1.0.40 按真机评估从 1500 调到 4500：
  agnes-3.0-flash 实测 2.5–2.8s，1500ms 必超时；硬超时由本模块自己掐，含底层重试时间）。
"""
from __future__ import annotations

import json
import re
import threading

KINDS = ("plan_stale", "target_present", "step_done")
DEFAULT_TIMEOUT_MS = 4500
MAX_ANSWER_TOKENS = 80

_REASONS = {
    "plan_stale": "判断给定计划是否已经过期（目标/上下文已变化，或步骤不再适用）。",
    "target_present": "判断给定目标（窗口/控件/文本）当前是否仍然存在。",
    "step_done": "判断上一步操作是否已经完成（依据给定的观察摘要/执行记录）。",
}

_PROMPT = (
    "你是小伴侣的轻量判断器。只根据给定材料回答一个有界问题，"
    "输出且只输出一个 JSON 对象：{\"answer\": \"yes\"|\"no\"|\"unknown\", \"reason\": \"不超过40字\"}。"
    "材料不足以确定时回答 unknown；不要执行任何操作，不要调用工具。\n判断任务：{task}"
)


def _unknown(reason):
    return {"answer": "unknown", "reason": str(reason or "")[:200]}


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def _parse_answer(data):
    """从 provider 返回里取 content → JSON → 规范化 answer（纯函数）。"""
    content = ""
    if isinstance(data, str):
        content = data
    elif isinstance(data, dict):
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0] if isinstance(choices[0], dict) else {}
            message = first.get("message") if isinstance(first.get("message"), dict) else {}
            content = _content_text(message.get("content"))
        elif "content" in data:
            content = _content_text(data.get("content"))
        elif isinstance(data.get("answer"), str):
            # 允许假 provider 直接返回结构化结果（仅测试/本地注入用）
            return _normalize_parsed(data)
    raw = str(content or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I).strip()
    if not raw:
        return _unknown("决策返回为空")
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return _unknown("决策返回不是合法 JSON")
    if not isinstance(parsed, dict):
        return _unknown("决策返回不是 JSON 对象")
    return _normalize_parsed(parsed)


def _normalize_parsed(parsed):
    answer = str(parsed.get("answer") or "").strip().lower()
    if answer not in ("yes", "no"):
        return _unknown("决策未给出可用的 yes/no")
    reason = parsed.get("reason")
    return {"answer": answer, "reason": str(reason or "")[:200]}


def _split_model(value):
    text = str(value or "").strip()
    if ":" in text:
        provider, model = text.split(":", 1)
        return provider.strip(), model.strip()
    return "", text


def _call_transport(config, messages, model, timeout_s):
    """真实调用通道：brain/transport 的 _request_parts + _post_json。

    用 config 副本覆盖 timeout/max_tokens/temperature，不改全局配置；底层
    重试由外层线程的硬超时兜底（超时即 unknown，不阻塞主流程）。
    """
    from .brain import transport

    working = dict(config)
    ai = dict((config or {}).get("ai") or {})
    provider_name, override = _split_model(model)
    if provider_name:
        ai["provider"] = provider_name
    ai["timeout"] = max(0.2, float(timeout_s))
    working["ai"] = ai
    url, payload, api_key, http_timeout = transport._request_parts(
        working, messages, model_override=(override or model), stream=False,
        include_tools=False,
    )
    payload["temperature"] = 0.0
    payload["max_tokens"] = MAX_ANSWER_TOKENS
    payload["response_format"] = {"type": "json_object"}
    return transport._post_json(url, payload, api_key, http_timeout, config=working)


def decide(kind, payload, config=None, provider=None, timeout_ms=None):
    """做一个有界判断；返回 ``{"answer": "yes"|"no"|"unknown", "reason": str}``。

    - ``provider``：可选注入 callable ``(config, messages, model) -> data``（测试用）；
    - 未知 kind / 未配置模型 / 无 key / 超时 / 非法返回 / 异常 → 一律 unknown。
    """
    if kind not in KINDS:
        return _unknown("不支持的判断类型")
    cfg = config if isinstance(config, dict) else {}
    ai = cfg.get("ai") if isinstance(cfg.get("ai"), dict) else {}
    model = str(ai.get("decider_model") or "").strip()
    if provider is None and not model:
        return _unknown("未配置决策模型")
    if timeout_ms is None:
        try:
            timeout_ms = int(ai.get("decider_timeout_ms", DEFAULT_TIMEOUT_MS) or DEFAULT_TIMEOUT_MS)
        except Exception:
            timeout_ms = DEFAULT_TIMEOUT_MS
    timeout_ms = max(100, min(10000, int(timeout_ms)))
    timeout_s = timeout_ms / 1000.0
    if provider is None:
        api_key = str(ai.get("api_key") or "")
        if not api_key or "在这里填" in api_key:
            return _unknown("还没配置 API Key")
    try:
        material = json.dumps(payload, ensure_ascii=False, default=str)[:4000]
    except Exception:
        material = str(payload)[:4000]
    messages = [
        {"role": "system", "content": _PROMPT.replace("{task}", _REASONS.get(kind, ""))},
        {"role": "user", "content": "【材料】\n" + material + "\n请输出 JSON。"},
    ]
    box = {}

    def _work():
        try:
            if provider is not None:
                box["data"] = provider(cfg, messages, model)
            else:
                box["data"] = _call_transport(cfg, messages, model, timeout_s)
        except Exception as exc:  # noqa: BLE001 - 任何失败都回退 unknown
            box["error"] = f"{type(exc).__name__}: {exc}"

    thread = threading.Thread(target=_work, name="pet-decider", daemon=True)
    thread.start()
    thread.join(timeout_s)
    if thread.is_alive():
        return _unknown("决策超时")
    if "error" in box:
        return _unknown("决策调用失败：" + str(box["error"])[:160])
    return _parse_answer(box.get("data"))


def refine_step_advice(steps, config=None, provider=None):
    """试点调用点（观察闭环）：对「reobserve」的步骤问一次 step_done。

    只有决策模型明确回答 yes 才把建议改成 skip（上一步其实已完成）；no/unknown/
    任何异常都原样保留原来的 reobserve（宁可核对、不猜）。返回新列表，不改入参。
    """
    if not isinstance(steps, list):
        return steps
    result = []
    for step in steps:
        if not isinstance(step, dict) or step.get("action") != "reobserve":
            result.append(step)
            continue
        payload = {
            "source_index": step.get("source_index"),
            "tool": step.get("tool"),
            "observed_verdict": step.get("observed_verdict"),
        }
        outcome = decide("step_done", payload, config=config, provider=provider)
        if outcome.get("answer") == "yes":
            updated = dict(step)
            updated["action"] = "skip"
            updated["decider"] = "yes"
            result.append(updated)
        else:
            result.append(step)
    return result
