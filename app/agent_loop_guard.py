# -*- coding: utf-8 -*-
"""v0.47.0 大脑循环护栏（纯逻辑，无 Qt / 无副作用）。

阶段 2「大脑能把一件事干完」的第一包，对应全量自检
（docs/SELF-AUDIT-20261126.md）的 A5、B13、B15：

- RoundBudget：模型轮数与动作数分开计。旧实现用「轮数 × 每步动作数」得到动作上限
  （默认 6 × 2 = 12），且到顶直接报错、本轮结论全丢。
- RepeatBreaker：重复调用熔断。同一只读调用反复发、同一动作用相同参数反复失败，
  都不再执行，要求模型换方法或给出结论。
- compact_tool_history：轮内上下文压缩。只保留最近几张截图，较早的长结果折叠成
  「头 + 尾」，降低每轮固定开销（截图是按张计费的）。
- run_summary / wrap_up_request：预算到顶时的收尾素材。
"""
import json
from typing import Any, Dict, List, Optional

DEFAULT_MAX_ROUNDS = 24
MAX_ROUNDS_CAP = 64
DEFAULT_MAX_ACTIONS = 60
MAX_ACTIONS_CAP = 500
DEFAULT_REPEAT_READONLY_LIMIT = 4
DEFAULT_REPEAT_FAIL_LIMIT = 3
DEFAULT_KEEP_RECENT_IMAGES = 1
DEFAULT_KEEP_RECENT_TOOLS = 12
FOLD_OVER_CHARS = 1200
FOLD_HEAD_CHARS = 600
FOLD_TAIL_CHARS = 200

IMAGE_DROPPED_MARK = "〔较早的截图已省略；需要时请重新观察〕"
FOLD_MARK = "〔较早的结果已折叠"
FUSED_STATUS = "fused"


def _positive_int(raw, default, low, high):
    try:
        if isinstance(raw, bool):
            raise TypeError
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if value < low:
        return default
    return min(high, value)


class RoundBudget:
    """一次请求的预算：模型轮数与动作数各自独立。"""

    __slots__ = ("max_rounds", "max_actions")

    def __init__(self, max_rounds: int = DEFAULT_MAX_ROUNDS, max_actions: int = DEFAULT_MAX_ACTIONS):
        self.max_rounds = max(1, int(max_rounds))
        self.max_actions = max(1, int(max_actions))

    @classmethod
    def from_config(cls, agent_cfg: Optional[Dict[str, Any]]) -> "RoundBudget":
        """从 config["agent"] 读取；缺失 / 0 / 负数 / 非整数回落默认，超上限钳到上限。

        v0.47.0 起只认 ``max_model_rounds`` / ``max_actions``。旧键 ``max_steps`` /
        ``max_actions_per_step`` 不再读取：它们等于旧默认值（6 / 2），留在用户配置里
        会把长任务继续卡在第 6 轮。
        """
        cfg = agent_cfg if isinstance(agent_cfg, dict) else {}
        return cls(
            _positive_int(cfg.get("max_model_rounds"), DEFAULT_MAX_ROUNDS, 1, MAX_ROUNDS_CAP),
            _positive_int(cfg.get("max_actions"), DEFAULT_MAX_ACTIONS, 1, MAX_ACTIONS_CAP),
        )

    def action_exhausted(self, action_count: int) -> bool:
        """已经执行的动作数达到上限（在发起下一个动作之前判断）。"""
        return int(action_count) >= self.max_actions

    def __eq__(self, other):
        return (isinstance(other, RoundBudget)
                and self.max_rounds == other.max_rounds
                and self.max_actions == other.max_actions)

    def __repr__(self):
        return f"RoundBudget(max_rounds={self.max_rounds}, max_actions={self.max_actions})"


def call_key(name: str, arguments: Any) -> str:
    """工具 + 规范化参数 → 去重键（键顺序不同算同一个调用）。"""
    return str(name or "") + ":" + json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)


class RepeatBreaker:
    """重复调用熔断器（一次请求一个实例）。

    - 只读工具：同一个「工具 + 参数」累计达到 ``readonly_limit`` 次，再调用直接返回
      熔断回执，不执行。只读调用结果不会因为重发而改变，反复发只是空转。
    - 动作：同一个「工具 + 参数」失败（含用户拒绝）累计达到 ``fail_limit`` 次，
      再调用直接返回熔断回执，不弹确认框。成功的重复动作不熔断（有些操作本来
      就要点多次，且每次都有确认闸门）。
    """

    def __init__(self, readonly_limit: int = DEFAULT_REPEAT_READONLY_LIMIT,
                 fail_limit: int = DEFAULT_REPEAT_FAIL_LIMIT):
        self.readonly_limit = max(2, int(readonly_limit))
        self.fail_limit = max(2, int(fail_limit))
        self._calls: Dict[str, int] = {}
        self._fails: Dict[str, int] = {}
        self.fused = 0

    @classmethod
    def from_config(cls, agent_cfg: Optional[Dict[str, Any]]) -> "RepeatBreaker":
        cfg = agent_cfg if isinstance(agent_cfg, dict) else {}
        return cls(
            _positive_int(cfg.get("repeat_readonly_limit"), DEFAULT_REPEAT_READONLY_LIMIT, 2, 50),
            _positive_int(cfg.get("repeat_fail_limit"), DEFAULT_REPEAT_FAIL_LIMIT, 2, 50),
        )

    def check(self, name: str, arguments: Any, is_action: bool) -> Optional[Dict[str, Any]]:
        """执行前调用。返回熔断回执（dict）或 None（放行）。不产生任何副作用。"""
        key = call_key(name, arguments)
        if is_action:
            fails = self._fails.get(key, 0)
            if fails >= self.fail_limit:
                self.fused += 1
                return {
                    "ok": False,
                    "error": (
                        f"同一操作（{name}）用相同参数已失败或被拒绝 {fails} 次，已熔断，"
                        "这次没有执行、也没有弹确认框。请换参数或换方法；"
                        "确实做不到就向用户说明原因，不要再用相同参数重试。"
                    ),
                    "tool": name,
                    "status": FUSED_STATUS,
                    "side_effect": False,
                    "retryable": False,
                    "note": "重复调用熔断：未执行任何电脑操作。",
                }
            return None
        seen = self._calls.get(key, 0)
        if seen >= self.readonly_limit:
            self.fused += 1
            return {
                "ok": False,
                "error": (
                    f"同一个只读调用（{name}）已重复 {seen} 次，参数相同、结果相同，已熔断。"
                    "请基于已经拿到的结果给出结论或决定下一步；需要新信息就换参数或换工具。"
                ),
                "tool": name,
                "status": FUSED_STATUS,
                "side_effect": False,
                "retryable": False,
                "note": "重复调用熔断：未执行任何电脑操作。",
            }
        return None

    def record(self, name: str, arguments: Any, ok: bool, is_action: bool):
        """执行后调用：只读调用计次；动作只累计失败。"""
        key = call_key(name, arguments)
        if not is_action:
            self._calls[key] = self._calls.get(key, 0) + 1
        elif not ok:
            self._fails[key] = self._fails.get(key, 0) + 1


def _fold_text(text: str) -> str:
    head = text[:FOLD_HEAD_CHARS]
    tail = text[-FOLD_TAIL_CHARS:] if len(text) > FOLD_HEAD_CHARS + FOLD_TAIL_CHARS else ""
    return f"{head}\n…{FOLD_MARK}，原长 {len(text)} 字〕\n{tail}"


def fold_tool_content(content: str) -> str:
    """把一条较早的长结果折叠成「头 + 尾」。已折叠过的原样返回（幂等）。"""
    text = str(content or "")
    if len(text) <= FOLD_OVER_CHARS or FOLD_MARK in text:
        return text
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return _fold_text(text)
    if isinstance(parsed, dict):
        return json.dumps(
            {
                "ok": parsed.get("ok", True),
                "folded": True,
                "original_chars": len(text),
                "head": text[:FOLD_HEAD_CHARS],
                "tail": text[-FOLD_TAIL_CHARS:],
            },
            ensure_ascii=False,
        )
    return _fold_text(text)


def _tool_message_indices(messages: List[Dict[str, Any]]) -> List[int]:
    return [i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "tool"]


def _drop_image_part(content, note: str):
    """把一条工具消息里的图片部分换成文字说明。返回 (新内容, 是否改动)。"""
    if not isinstance(content, list):
        return content, False
    changed = False
    parts = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "image_url":
            parts.append({"type": "text", "text": note})
            changed = True
        else:
            parts.append(part)
    if not changed:
        return content, False
    if all(isinstance(p, dict) and p.get("type") == "text" for p in parts):
        return "\n".join(str(p.get("text", "")) for p in parts), True
    return parts, True


def compact_tool_history(
    messages: List[Dict[str, Any]],
    *,
    keep_recent_images: int = DEFAULT_KEEP_RECENT_IMAGES,
    keep_recent_tools: int = DEFAULT_KEEP_RECENT_TOOLS,
) -> Dict[str, int]:
    """就地压缩工具历史：只留最近几张截图，较早的长结果折叠。

    不删任何消息、不动 assistant 消息里的 tool_calls——消息结构保持合法。
    幂等：重复调用不会再改已处理过的消息。返回 {"images_dropped", "results_folded"}。
    """
    stats = {"images_dropped": 0, "results_folded": 0}
    tool_indices = _tool_message_indices(messages)
    total = len(tool_indices)
    keep_images = max(0, int(keep_recent_images))
    keep_tools = max(1, int(keep_recent_tools))
    # 最近 keep_images 条「带截图的」工具消息保留截图，其余截图换成说明。
    with_images = [
        i for i in tool_indices
        if isinstance(messages[i].get("content"), list)
        and any(isinstance(p, dict) and p.get("type") == "image_url" for p in messages[i]["content"])
    ]
    keep_image_set = set(with_images[-keep_images:]) if keep_images else set()
    for ordinal, index in enumerate(tool_indices):
        message = messages[index]
        content = message.get("content")
        if index in with_images and index not in keep_image_set:
            new_content, changed = _drop_image_part(content, IMAGE_DROPPED_MARK)
            if changed:
                message["content"] = new_content
                stats["images_dropped"] += 1
                content = new_content
        if ordinal >= total - keep_tools:
            continue
        if isinstance(content, str) and len(content) > FOLD_OVER_CHARS and FOLD_MARK not in content:
            message["content"] = fold_tool_content(content)
            stats["results_folded"] += 1
    return stats


def run_summary(counts: Dict[str, int], remaining_plan_steps: int = 0) -> str:
    """把本次请求的执行统计写成一句话（收尾文字用，不编造未记录的事实）。"""
    executed = int(counts.get("executed", 0))
    refused = int(counts.get("refused", 0))
    failed = int(counts.get("failed", 0))
    unverified = int(counts.get("unverified", 0))
    parts = [f"已执行成功 {executed} 个动作"]
    if unverified:
        parts.append(f"已执行但未验证 {unverified} 个")
    if failed:
        parts.append(f"执行失败 {failed} 个")
    if refused:
        parts.append(f"被拒绝 {refused} 个")
    text = "、".join(parts) + "。"
    if remaining_plan_steps:
        text += f"已批准的计划还有 {remaining_plan_steps} 步没有执行。"
    return text


def wrap_up_request(reason: str, counts: Dict[str, int], remaining_plan_steps: int = 0) -> str:
    """预算到顶时注入给模型的那条系统消息：只许文字收尾，不许再调工具。"""
    return (
        f"[系统] 本次任务被迫中断，原因：{reason}。{run_summary(counts, remaining_plan_steps)}"
        "这一轮不能调用任何工具。请用中文向用户如实收尾：已经完成了什么、什么没有做、"
        "建议下一步怎么做。不要声称没有执行的操作已经完成，不要再承诺去执行操作。"
    )


def fallback_wrap_up_text(reason: str, counts: Dict[str, int], remaining_plan_steps: int = 0) -> str:
    """收尾那一轮也失败 / 被取消时，由代码直接生成的收尾文字。"""
    return f"任务已中断：{reason}。{run_summary(counts, remaining_plan_steps)}"
