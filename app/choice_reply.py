# -*- coding: utf-8 -*-
"""编号选项承接：用户用「2 / 第二个 / 选2」回答上一轮选择题。

纯函数，不依赖 Qt/模型。只在上一轮确实给出至少两个编号选项时生效；
把短回答还原成完整选项文本，避免模型反复追问「你说的是哪个」。
"""
import re

_OPTION = re.compile(
    r"^\s*(?:[-*•]\s+)?(?:\*\*)?([1-9]\d?)\s*[.、)）:：]\s*(?:\*\*)?\s*(.+?)\s*$"
)
_CHOICE = re.compile(
    r"^(?:我)?(?:选|选择|就|要|按|用)?\s*第?\s*([一二三四五六七八九十\d]{1,2})"
    r"\s*(?:个|项|条|种|号)?$"
)
_CN_NUMBERS = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _clean_line(line):
    text = re.sub(r"^\s*(?:[-*•]\s+)?", "", str(line or ""))
    text = text.replace("**", "").strip()
    return text.rstrip("；;，, ")


def parse_numbered_options(text):
    """提取连续编号的顶层选项；不足两项或编号不连续返回空列表。"""
    options = []
    expected = 1
    in_fence = False
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _OPTION.match(line)
        if not match:
            continue
        number = int(match.group(1))
        if number != expected:
            continue
        value = _clean_line(match.group(2))
        if not value:
            continue
        options.append(value[:300])
        expected += 1
    return options if len(options) >= 2 else []


def last_question(text):
    """取上一轮最后的问句；没有问号时退回编号提示或最后一行。"""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    for line in reversed(lines):
        if "？" in line or "?" in line:
            return line[:300]
    for line in reversed(lines):
        if "编号" in line or "选" in line:
            return line[:300]
    return lines[-1][:300] if lines else ""


def choice_index(text, option_count):
    """把「2 / 第二个 / 选2」解析成从 1 开始的序号；无法判定返回 0。"""
    cleaned = re.sub(r"[\s,，、:：。.!！?？~～]+", "", str(text or ""))
    if not cleaned or len(cleaned) > 16:
        return 0
    match = _CHOICE.fullmatch(cleaned)
    if not match:
        return 0
    raw = match.group(1)
    if raw.isdigit():
        number = int(raw)
    else:
        number = _CN_NUMBERS.get(raw, 0)
    if 1 <= number <= int(option_count or 0):
        return number
    return 0


def resolve_choice_reply(text, options, question=""):
    """把编号回答还原成可执行的选项文本；不是编号回答返回空串。"""
    options = list(options or [])
    index = choice_index(text, len(options))
    if not index:
        return ""
    resolved = f"我选第{index}项：{options[index - 1]}"
    if question:
        resolved += f"\n（这是对上一轮问题「{str(question)[:240]}」的选项回答。）"
    return resolved
