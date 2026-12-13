# -*- coding: utf-8 -*-
"""本地直通：把「打开某应用」这类单一命令直接送进确认框，不经过模型（v1.0.32）。

背景：真机记录里最常见的一类失败是模型零工具调用、只回「好的，现在打开…」。
这类命令意图单一、目标明确，本机完全能自己解析：查出真实应用名后走**现有的**
确认框 → 执行 → 验证 → 审计链路，模型不参与，也就不存在「嘴上说打开」。

边界：
- 只认单一打开命令（打开/启动/运行/开个/把X打开/open X），带「然后/顺便/改成」、
  疑问句、否定句、网页/文件、多个应用名的一律不接，交回模型；
- 只在本机**唯一**命中且能通过 open_app 的确认前检查时生效；有歧义或查不到也交回
  模型；
- 只换「谁来决定调工具」，不换权限：确认框、逐项确认、高风险规则原样。

`parse_open_app` / `resolve_open_app` 是纯函数（openable / roster 可注入），无 Qt。
"""
import re

MAX_NAME_CHARS = 40

_LEADING = re.compile(r"^(?:帮我|帮忙|请|麻烦|给我|替我)\s*")
_OPEN_RE = re.compile(r"^(?:打开|启动|运行|开一下|开下|开个)\s*(?:一下)?\s*(.+)$")
_PASSIVE_RE = re.compile(r"^把\s*(.+?)\s*(?:打开|启动|运行)(?:一下)?$")
_ENGLISH_RE = re.compile(r"^(?:open|launch|start)\s+(.+)$", re.I)

_QUESTION = re.compile(
    r"[?？]|怎么|如何|为什么|干嘛|是否|能不能|可不可以|会不会|要不要|吗|"
    r"多久|多长时间|什么时候|几点|多少|\bhow\b|\bcan\b|\bwhy\b",
    re.I,
)
_NEGATION = re.compile(r"别|不要|不用|不需要|先别|先不|关闭|关掉|退出|卸载")
_RENAME = re.compile(r"改成|改为|改名为|重命名|替换成")
# 网页/文件/路径不是「打开应用」，交给模型用 open_website/open_file 等工具。
_NOT_APP = re.compile(r"网页|网站|网址|浏览器|文件|文件夹|文档|图片|截图|目录|路径|http|www\.|[\\/]")
_EXTRA = re.compile(r"然后|接着|顺便|并且|之后|以后|再帮|一下再")
_MULTI = re.compile(r"[、和跟]|以及|还有")
_BAD_NAME = re.compile(r"^(?:它|这个|那个|刚才那个|刚才的|一下|那个软件)$")
_QUOTES = "「」『』“”\"'‘’《》"
_TRAIL_POLITE = re.compile(r"(?:吧|呢|啊|呀|哦|啦|嘛)$")


def _clean_name(name):
    value = str(name or "").strip()
    value = value.strip(_QUOTES).strip("。.!！~～ ")
    value = _TRAIL_POLITE.sub("", value).strip()
    return value


def parse_open_app(text):
    """从一句话里取出要打开的应用名；不是单一打开命令就返回 None（纯函数）。"""
    value = str(text or "").strip().strip("。.!！~～ ")
    if not value:
        return None
    if any(pattern.search(value) for pattern in
           (_QUESTION, _NEGATION, _RENAME, _NOT_APP, _EXTRA)):
        return None
    candidate = _LEADING.sub("", value)
    match = _PASSIVE_RE.match(candidate)
    if match is not None:
        name = match.group(1)
    else:
        match = _OPEN_RE.match(candidate)
        if match is not None:
            name = match.group(1)
        else:
            match = _ENGLISH_RE.match(candidate)
            if match is None:
                return None
            name = match.group(1)
    name = _clean_name(name)
    if not name or len(name) > MAX_NAME_CHARS:
        return None
    if _BAD_NAME.match(name) or _MULTI.search(name):
        return None
    if any(pattern.search(name) for pattern in
           (_QUESTION, _NEGATION, _RENAME, _NOT_APP, _EXTRA)):
        return None
    # 「打开微信打开」这类重复动词不是正常命令。
    if "打开" in name or "启动" in name or "运行" in name:
        return None
    return name


def _openable(name):
    from . import actions

    try:
        actions.validate("open_app", {"app": name})
        return True
    except Exception:
        return False


def resolve_open_app(text, roster=None, openable=None):
    """解析 + 解析真实应用名；返回 ``{"name","query","note"}`` 或 None（纯逻辑）。

    顺序：本机已能直接打开的名字 → 按读音找唯一应用候选。拿不准就返回 None，
    由模型接手（它有 resolve_name 和追问能力）。
    """
    query = parse_open_app(text)
    if not query:
        return None
    check = _openable if openable is None else openable
    try:
        if check(query):
            return {"name": query, "query": query, "note": ""}
    except Exception:
        return None
    from . import name_resolver

    try:
        entries = roster if roster is not None else name_resolver._cached_app_entries()
        found = name_resolver.resolve(query, kinds=["app"], entries=entries)
    except Exception:
        return None
    candidates = found.get("candidates") or []
    top = candidates[0] if candidates else None
    if not found.get("unique") or not top or top.get("kind") != "app":
        return None
    real = str(top.get("name") or "").strip()
    if not real or real == query:
        return None
    try:
        if not check(real):
            return None
    except Exception:
        return None
    return {
        "name": real,
        "query": query,
        "note": f"按读音把「{query}」理解为「{real}」",
    }
