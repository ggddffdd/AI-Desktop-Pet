# -*- coding: utf-8 -*-
"""从对话摘要里拆出「候选记忆」（v1.0.30，纯函数）。

背景：后台摘要本来就会跑一次模型调用。让它顺带输出 1–5 条值得长期记住的
稳定偏好/项目/决定，以 **candidate** 身份写进 facts 表（未经用户确认，只在
相关话题出现时注入并标注「未确认」）。不额外增加模型调用。

这里只负责两件事：给摘要提示加一段要求；把模型输出里的候选块切出来。
不写数据库、不碰 Qt，解析失败一律当作「没有候选」，绝不影响摘要本身。
"""
import re

HEADER = "【候选记忆】"
_HEADER_RE = re.compile(r"(?:\*\*|__)?\s*(?:【候选记忆】|候选记忆)\s*(?:\*\*|__)?")
MAX_ITEMS = 5
MAX_CHARS = 80

PROMPT_SUFFIX = (
    "另外，如果你从这段对话里发现 1–5 条值得长期记住的稳定偏好、项目或决定，"
    f"请在摘要最后另起一行写「{HEADER}」，然后每条一行「- 内容」（每条不超过 "
    f"{MAX_CHARS} 字）；没有就完全不写这一段。候选记忆不要包含密码、密钥、"
    "证件号、银行卡号等敏感信息，也不要写一次性的临时细节。"
)

# 「用户说他密码是…」「API Key 是…」这类一律不进候选池。
_SENSITIVE = re.compile(
    r"密码|口令|密钥|api[\s_-]?key|token|令牌|身份证|银行卡|信用卡|验证码|账号", re.I
)
_BULLET = re.compile(r"^\s*(?:[-*•·]|\d{1,2}[.、)）])\s*")
_MARKUP = re.compile(r"[*_`#>]+")


def _clean_line(line):
    text = _MARKUP.sub("", _BULLET.sub("", str(line or ""))).strip()
    text = re.sub(r"\s+", " ", text)
    if not text or len(text) < 2:
        return ""
    if _SENSITIVE.search(text):
        return ""
    return text[:MAX_CHARS]


def split_candidates(text):
    """把摘要拆成 ``(干净摘要, 候选列表)``；没有候选块时原样返回摘要。

    - 摘要 = 候选块之前的内容，去掉尾部空白；
    - 候选块从「【候选记忆】」开始（也认加粗的「**候选记忆**」），
      逐行认「- / * / • / 1.」开头的条目；
    - 敏感条目、空条目丢掉；去重；最多 ``MAX_ITEMS`` 条；
    - 纯函数，不抛异常。
    """
    value = str(text or "")
    match = _HEADER_RE.search(value)
    if match is None:
        return value.strip(), []
    summary = value[:match.start()].strip()
    block = value[match.end():]
    candidates, seen = [], set()
    for line in block.splitlines():
        item = _clean_line(line)
        if not item or item in seen:
            continue
        seen.add(item)
        candidates.append(item)
        if len(candidates) >= MAX_ITEMS:
            break
    return summary or value.strip(), candidates
