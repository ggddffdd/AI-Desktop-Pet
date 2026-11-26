"""语音关键信息的确定性复核扫描（v0.41.0）。

语音识别（ASR）在三类信息上听错后果最大：金额数字、日期时间、否定词+动作。
本模块用纯函数 + 显式正则把它们标记出来，交给上层在「执行前自然确认一处」，
绝不自动改写原文——规则拿不准正确值，自动改词会把本来对的词改坏。

设计约束：
- 纯函数、无副作用、不依赖模型或网络，可单测、可变异验证。
- 只标记不改词：返回命中的原文片段，不做任何替换。
- 保守：只匹配格式明确的片段；孤立数字、普通文本不做臆测。
- 上下文无关：本模块不判断「用户是否已说清」，那是主模型的职责；
  这里只提供「这里可能有听错风险」的信号。
"""
import re

# 金额：两条独立规则，覆盖「15万」（关键听错场景）和「50块钱」。
# 不把「分」当货币单位——「30分钟」「20分」是时间，不是钱。
_CURRENCY = r"元|块钱|块|美元|美金|港币|欧元|人民币"
_BIG_UNIT = r"万|千|百|亿"
_AMOUNT_BIG = re.compile(                       # 数字 + 大数位：15万 / 3.5万 / 200亿元
    r"(?<![\d.])"
    r"\d{1,12}(?:\.\d{1,4})?"
    r"\s*(?:" + _BIG_UNIT + r")\s*(?:" + _CURRENCY + r")?"
)
_AMOUNT_UNIT = re.compile(                      # 数字 + 货币单位：50块钱 / 200元
    r"(?<![\d.])"
    r"\d{1,12}(?:\.\d{1,4})?"
    r"\s*(?:" + _CURRENCY + r")"
)
# 中文数字金额：十五万 / 五十块钱 / 三百元。至少两位数字，避免「一元」噪声。
_CN_DIGITS = r"[零〇一二两三四五六七八九十百千万亿]"
_AMOUNT_CN = re.compile(
    r"(?:" + _CN_DIGITS + r"){2,}"
    r"\s*(?:" + _BIG_UNIT + r")?"
    r"\s*(?:" + _CURRENCY + r")?"
)

# 日期时间：X月X日 / X-X-X / X:X / X点X分 / 周X。数字需明确量词或分隔符。
_DATE_MD = re.compile(r"(?<!\d)\d{1,2}\s*月\s*\d{1,2}\s*[日号]?(?!\d)")
_DATE_ISO = re.compile(r"(?<!\d)\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}\s*日?(?!\d)")
_TIME_HM = re.compile(
    r"(?<!\d)\d{1,2}\s*[:：]\s*\d{2}(?!\d)"
    r"|(?<!\d)\d{1,2}\s*点(?:半|\d{1,2}\s*分?)?(?!\d)"
)
_WEEKDAY = re.compile(r"周[一二三四五六日天]|星期[一二三四五六日天]")

# 否定词 + 高危动作：不/别/没 + 发/删/执行/确认/付款/转账/支付…
_NEGATION = r"不|别|没|勿|禁止"
_ACTION = (
    r"发(?:送|给|出)?|删(?:除|掉)?|执行|确认|付款|支付|转账|汇款|"
    r"下单|购买|提交|关闭|重启|通过"
)
_NEG_ACTION = re.compile(
    r"(?:" + _NEGATION + r")\s*(?:要)?\s*(?:" + _ACTION + r")"
)

# 三类扫描器，顺序即返回顺序（金额→日期时间→否定动作）。
_PATTERNS = (
    ("amount", _AMOUNT_BIG),
    ("amount", _AMOUNT_UNIT),
    ("amount", _AMOUNT_CN),
    ("datetime", _DATE_MD),
    ("datetime", _DATE_ISO),
    ("datetime", _TIME_HM),
    ("datetime", _WEEKDAY),
    ("negation_action", _NEG_ACTION),
)

_PER_KIND_LIMIT = 3
_TOTAL_LIMIT = 8


def _dedupe(segments):
    """按 (kind, text) 去重，保持出现顺序；每类限量、总量限量。"""
    seen = set()
    per_kind = {}
    result = []
    for seg in segments:
        key = (seg["kind"], seg["text"])
        if key in seen:
            continue
        seen.add(key)
        count = per_kind.get(seg["kind"], 0)
        if count >= _PER_KIND_LIMIT or len(result) >= _TOTAL_LIMIT:
            continue
        per_kind[seg["kind"]] = count + 1
        result.append({"kind": seg["kind"], "text": seg["text"]})
    return result


def flag_critical_segments(text):
    """扫描文本中的高风险片段，返回 [{"kind":str,"text":str}]；无命中返回 []。

    只标记不改词。kind 取值：amount / datetime / negation_action。
    非字符串、空白文本一律返回空列表（保守侧）。
    """
    if not isinstance(text, str) or not text.strip():
        return []
    segments = []
    for kind, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            frag = match.group(0).strip()
            if frag:
                segments.append({"kind": kind, "text": frag})
    return _dedupe(segments)


_LABELS = {
    "amount": "金额数字",
    "datetime": "日期时间",
    "negation_action": "否定词+动作",
}


def build_review_hint(text):
    """生成给主模型的复核提示；无命中返回空串。

    提示只要求「执行前自然确认一处」，不替模型决定正确值，
    也不改变既定权限闸门或人工发送规则。
    """
    hits = flag_critical_segments(text)
    if not hits:
        return ""
    grouped = {}
    for hit in hits:
        grouped.setdefault(hit["kind"], []).append(hit["text"])
    lines = [
        f"- {_LABELS.get(kind, kind)}：{'、'.join(frags[:_PER_KIND_LIMIT])}"
        for kind, frags in grouped.items()
    ]
    body = "\n".join(lines)
    return (
        "【语音识别复核提示·系统提供】\n"
        "这句话来自语音输入，以下片段是语音识别转写出来的，可能听错：\n"
        f"{body}\n"
        "铁律：在执行任何写入、发送、删除、付款等动作之前，先用一句自然的话"
        "确认其中最关键的一处（例如「是15万还是50万？」「是11月6日吗？」"
        "「是要发还是不要发？」），等用户回答后再动手。一次只问一处，"
        "像正常人接话那样，不要套机械前缀。若这些片段在本轮上下文里已经说得很清楚、"
        "用户已明确确认过，则不必重复问，直接按说清的办。"
    )
