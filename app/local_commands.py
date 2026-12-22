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


# ---- v1.0.34：本地即时命令（不止「打开某应用」） --------------------------
# 只认整句白名单；疑问句、否定句、改名、复合句、多目标一律返回 None 交回模型。
_INSTANT_PREFIX = re.compile(r"^(?:(?:帮我|帮忙|请|麻烦|给我|替我)\s*)+")
_INSTANT_PAGES = {
    "下一页": ("ctrl+tab", "翻到下一页（Ctrl+Tab）"),
    "上一页": ("ctrl+shift+tab", "翻到上一页（Ctrl+Shift+Tab）"),
    "放大": ("ctrl+=", "放大（Ctrl+=）"),
    "放大一点": ("ctrl+=", "放大（Ctrl+=）"),
    "缩小": ("ctrl+-", "缩小（Ctrl+-）"),
    "缩小一点": ("ctrl+-", "缩小（Ctrl+-）"),
}
_PRESS_RE = re.compile(r"^(?:按一下|按下|敲一下|按|敲)\s*(.+?)\s*(?:一下|键)?$")
_INSTANT_KEYS = {
    "enter": "enter", "回车": "enter",
    "escape": "escape", "esc": "escape",
    "tab": "tab", "space": "space", "空格": "space",
    "backspace": "backspace", "退格": "backspace",
    "del": "del", "delete": "del",
    "pageup": "pageup", "pagedown": "pagedown", "pgup": "pageup", "pgdn": "pagedown",
    "home": "home", "end": "end",
    "up": "up", "down": "down", "left": "left", "right": "right",
}
# 组合键整表（只认这些；不在表里的一律交回模型）。
_INSTANT_COMBOS = frozenset({
    "ctrl+a", "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+z", "ctrl+y", "ctrl+s",
    "ctrl+f", "ctrl+p", "ctrl+n", "ctrl+o", "ctrl+w", "ctrl+t", "ctrl+r",
    "ctrl+d", "ctrl+=", "ctrl+-", "ctrl+0", "ctrl+tab", "ctrl+shift+tab",
    "ctrl+shift+z", "ctrl+home", "ctrl+end", "alt+left", "alt+right",
    "ctrl+b", "ctrl+l",
})
# v1.0.44（Opensky 内置命令对照）：常用浏览器/文本快捷键的中文整句别名。
_INSTANT_ALIASES = {
    "新建标签页": ("ctrl+t", "新建标签页（Ctrl+T）"),
    "关闭标签页": ("ctrl+w", "关闭标签页（Ctrl+W）"),
    "后退": ("alt+left", "后退（Alt+←）"),
    "返回上一页": ("alt+left", "后退（Alt+←）"),
    "前进": ("alt+right", "前进（Alt+→）"),
    "重置缩放": ("ctrl+0", "重置缩放（Ctrl+0）"),
    "地址栏": ("ctrl+l", "聚焦地址栏（Ctrl+L）"),
    "全选": ("ctrl+a", "全选（Ctrl+A）"),
    "复制": ("ctrl+c", "复制（Ctrl+C）"),
    "粘贴": ("ctrl+v", "粘贴（Ctrl+V）"),
    "撤销": ("ctrl+z", "撤销（Ctrl+Z）"),
    "重做": ("ctrl+shift+z", "重做（Ctrl+Shift+Z）"),
    "保存": ("ctrl+s", "保存（Ctrl+S）"),
    "查找": ("ctrl+f", "查找（Ctrl+F）"),
    "页内查找": ("ctrl+f", "页内查找（Ctrl+F）"),
    "加粗": ("ctrl+b", "加粗（Ctrl+B）"),
}
_FUNCTION_KEY_RE = re.compile(r"^f(?:[1-9]|1[0-2])$")
_SITE_RE = re.compile(r"^(?:打开|访问|进入|open)\s*(?:网站|网页|网址)?\s*(.+)$", re.I)
_DOMAIN_RE = re.compile(
    r"^(?:https?://)?(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,24}(?::\d{1,5})?(?:[/?#][^\s]*)?$"
)


def _instant_key(spec):
    value = str(spec or "").strip().strip(_QUOTES)
    value = value.replace("＋", "+").replace("\u3000", " ").replace(" ", "").lower()
    if value in _INSTANT_KEYS:
        return _INSTANT_KEYS[value]
    if value in _INSTANT_COMBOS:
        return value
    if _FUNCTION_KEY_RE.match(value):
        return value
    return None


def parse_instant(text):
    """解析整句零歧义本地口令；返回 ``{"tool","args","label","note"}`` 或 None（纯函数）。

    白名单整句：下一页/上一页、放大/缩小、按回车/按 Esc/按 Ctrl+S 等固定键名、
    打开 example.com 这类网址。拿不准一律 None，交回模型。
    """
    raw = str(text or "").strip().strip("。.!！~～ ")
    value = _INSTANT_PREFIX.sub("", raw)
    value = _clean_name(value)
    if not value or len(value) > 80:
        return None
    if value.endswith(("?", "？")):
        return None
    # 网址口令先匹配：URL 的 ?query 不能被疑问句规则误杀；其余拒绝规则照样查。
    site = _SITE_RE.match(value)
    if site is not None:
        target = site.group(1).strip()
        if _DOMAIN_RE.match(target) and not any(
                pattern.search(value) for pattern in (_NEGATION, _RENAME, _EXTRA, _MULTI)):
            url = target if re.match(r"^https?://", target, re.I) else "https://" + target
            return {"tool": "open_website", "args": {"url": url},
                    "label": "打开网站：" + url, "note": ""}
    if (any(pattern.search(value) for pattern in (_QUESTION, _NEGATION, _RENAME, _EXTRA, _MULTI))
            and value not in _INSTANT_ALIASES):
        return None
    if value in _INSTANT_PAGES:
        keys, label = _INSTANT_PAGES[value]
        return {"tool": "send_hotkey", "args": {"keys": keys}, "label": label, "note": ""}
    if value in _INSTANT_ALIASES:
        keys, label = _INSTANT_ALIASES[value]
        return {"tool": "send_hotkey", "args": {"keys": keys}, "label": label, "note": ""}
    match = _PRESS_RE.match(value)
    if match is not None:
        key = _instant_key(match.group(1))
        if key:
            return {"tool": "send_hotkey", "args": {"keys": key},
                    "label": "按键 " + key, "note": ""}
    return None


_POINT_RE = re.compile(r"^(?:指出|标出|指给我看)\s*(.+)$")
# 控件名常叫「关闭/退出/卸载」，所以「指出 关闭」不应被当成否定句；
# 这里只拦真正的否定词（别/不要/不用…）。
_POINT_NEGATION = re.compile(r"别|不要|不用|不需要|先别|先不")


def parse_point(text):
    """v1.0.42：解析只读「指出 / 标出 X」口令，返回控件名或 None（纯函数）。

    整句锚定；疑问句、否定句、改名、复合句、多目标一律 None（交回模型）。
    """
    raw = str(text or "").strip().strip("。.!！~～ ")
    value = _INSTANT_PREFIX.sub("", raw)
    value = _clean_name(value)
    if not value or len(value) > 80:
        return None
    match = _POINT_RE.match(value)
    if match is None:
        return None
    name = _clean_name(match.group(1))
    if not name or len(name) > 40:
        return None
    if any(pattern.search(name) for pattern in (_QUESTION, _RENAME, _EXTRA, _MULTI)):
        return None
    if _POINT_NEGATION.search(name):
        return None
    return name


def _policy_hotkey_allowed(config):
    """快捷键类即时命令的权限预检：开关没开或 ui_mode=off 就不接管（交回模型）。"""
    try:
        from . import capabilities
        policy = capabilities.policy_from_config(config or {})
    except Exception:
        return False
    if not bool(getattr(policy, "allow_send_hotkey", False)):
        return False
    return str(getattr(policy, "ui_mode", "confirmed") or "confirmed") != "off"


def _instant_valid(tool, args, config):
    """用既有确认前校验兜一遍（键名/标题唯一/网址合法性）；失败就交回模型。"""
    try:
        from . import capabilities
        capabilities.validate(tool, args, policy=capabilities.policy_from_config(config or {}))
        return True
    except Exception:
        return False


def _foreground_title():
    """快捷键类即时命令的目标窗口标题。

    v1.0.35：在对话输入框打字发送时，前台就是小伴自己的窗口（会被既有护栏
    「不操作本程序窗口」拒绝）。此时改用最近一个非小伴进程的前台窗口标题；
    没有记录就返回空，照旧交回模型。
    """
    try:
        from . import environment
        title, _proc, pid = environment.foreground_app()
    except Exception:
        title, pid = "", 0
    try:
        import os
        if pid and int(pid) == os.getpid():
            return remembered_foreground()
    except Exception:
        pass
    return str(title or "").strip()


_MAX_FOREGROUND_TITLE = 200
_remembered_foreground = {"title": ""}


def remember_foreground(title, pid=0):
    """记住最近一个非自身进程的前台窗口标题（只在内存，不落盘）。"""
    try:
        import os
        text = str(title or "").strip()[:_MAX_FOREGROUND_TITLE]
        if not text:
            return False
        try:
            pid_value = int(pid or 0)
        except Exception:
            pid_value = 0
        if pid_value and pid_value == os.getpid():
            return False
        _remembered_foreground["title"] = text
        return True
    except Exception:
        return False


def remembered_foreground():
    return str(_remembered_foreground.get("title") or "")


def reset_foreground_memory():
    _remembered_foreground["title"] = ""


def resolve_local_action(text, config=None, allow_open=True, allow_instant=True,
                         roster=None, openable=None):
    """本地直通统一入口（v1.0.34）：先「打开应用」，再「即时命令」（纯逻辑）。

    返回 ``{"tool","args","label","note"}`` 或 None（交回模型）。拿不准、权限
    没开、读不到前台窗口、标题不唯一、键名不合法都返回 None——不在本地直通里
    制造一条权限拒绝，也不放宽任何确认/权限规则。
    """
    if allow_open:
        opened = resolve_open_app(text, roster=roster, openable=openable)
        if opened is not None:
            name = str(opened.get("name") or "").strip()
            if name:
                return {
                    "tool": "open_app",
                    "args": {"app": name},
                    "label": "打开应用：" + name,
                    "note": str(opened.get("note") or ""),
                    "name": name,
                    "query": str(opened.get("query") or ""),
                }
    if not allow_instant:
        return None
    action = parse_instant(text)
    if action is None:
        return None
    tool = action.get("tool")
    args = dict(action.get("args") or {})
    if tool == "send_hotkey":
        if not _policy_hotkey_allowed(config):
            return None
        title = _foreground_title()
        if not title:
            return None
        args["title"] = title
        if not _instant_valid(tool, args, config):
            return None
        action = dict(action)
        action["args"] = args
        action["label"] = "向窗口【" + title + "】发送快捷键 " + str(args.get("keys") or "")
        return action
    if tool == "open_website":
        if not _instant_valid(tool, args, config):
            return None
        return action
    return None
