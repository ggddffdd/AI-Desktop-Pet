"""同音找候选（v1.0.26）：把「转写里写错的名字」对回本机真实存在的名字。

背景：语音转写最容易把专名整词听错——「智谱清言」成「质朴青言」、「微信」成
「维信」、「腾讯会议」成「腾迅会议」。此前的纠错只在句子里替换开始菜单的
软件名（voice.correct_asr_app_names），找不到时的候选提示又只做子串匹配，
于是模型手里是一个本机不存在的名字，只能回「没找到，请再说一遍」。
本模块反过来做：拿模型听到的名字，按读音和字形在本机名册里找最像的几个，
交给模型去确认或继续。

定位：**只找候选，不改写用户原话，不启动任何东西。** 按候选继续之前照常
走确认框；候选是不是用户要的那个，由用户在确认框或对话里说了算。

匹配阶梯（分数越高越像，同分按 应用 → 窗口 → Agent → 网站 → 项目 排）：
- 完全一致（忽略大小写、空白、结尾 .exe）；
- 别名命中（「co」→「扣子」）；
- 拼音完全相同（「维信」→「微信」）；
- 逐字读音集合相交（多音字：「质朴青言」→「智谱清言」）；
- 一字之差且读音只差一个音节（「腾迅会议」→「腾讯会议」）；
- 包含（少听或多听一个字：「云音乐」→「网易云音乐」）；名字比听到的长时也认
  开头读音（「腾迅」→「腾讯会议」）。
两字的名字只认同音，不认近音——两字词的拼音信息量太小，近音误配明显变多。
纯英文名字不做拼音层：英文的读音和拼写不是一回事。

纯标准库 + pypinyin（延迟导入），无 Qt、无网络，可在无显示环境单独导入。
"""
import os
import re
import time
from functools import lru_cache

from . import text_utils

KIND_LABELS = {
    "app": "应用",
    "window": "窗口",
    "agent": "Agent",
    "site": "网站",
    "project": "项目",
    "file": "文件",
}

KIND_ORDER = {"app": 0, "window": 1, "agent": 2, "site": 3, "project": 4, "file": 5}

# resolve 的默认名册；文件（file）单独从最近改过的清单里找。
DEFAULT_KINDS = ("app", "window", "agent", "site", "project")
FILE_RECENT_LIMIT = 1500

SCORE_EXACT = 100
SCORE_ALIAS = 96
SCORE_HOMOPHONE = 90
SCORE_POLYPHONE = 86
SCORE_CONTAINS = 80
SCORE_CHAR_DIFF = 75
SCORE_NEAR = 70

# 强匹配：读音对上了。唯一强匹配可以直接进确认框；其余只算「像」，要用户点名。
STRONG_SCORE = SCORE_POLYPHONE

_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_PUNCT_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")
_MAX_NAME_CHARS = 60
_SHORT_ASCII = 3

_LEAD_RE = re.compile(
    r"^(?:帮我|帮忙|麻烦你|麻烦|请你|请|给我|我要|我想|能不能帮我|能不能|可以帮我|可以)*"
    r"(?:打开一下|打开|开一下|启动一下|启动|运行一下|运行|进入|切换到|切换|切到|找到|找一下|找找|找|"
    r"查一下|查看|看一下|看看|用一下|搜索一下|搜一下|搜索)+"
)
_TRAIL_RE = re.compile(
    r"(?:这个软件|这个应用|这个程序|软件|应用|程序|一下|那个|这个|吧|呢|啊|呀|啦|哦|哈|[。.!！?？，,、])+$"
)


@lru_cache(maxsize=16384)
def _pinyin(text):
    return text_utils._pinyin_of(text)


@lru_cache(maxsize=8192)
def _reading_sets(text):
    return text_utils._char_reading_sets(text)


def normalize(text):
    """去空白、转小写——去重键用的统一口径（和 app_catalog._normalize 一致）。"""
    return "".join(str(text or "").split()).lower()


def _fold(text):
    """比较口径：在 normalize 之上再去标点（``AI-Desktop-Pet`` 和 ``AI Desktop Pet`` 视为相同）。"""
    return _PUNCT_RE.sub("", normalize(text))


def _stem(text):
    """去目录、去结尾 .exe，只留名字本身（两种分隔符都切，不随平台变）。"""
    value = str(text or "").strip()
    value = re.split(r"[\\/]", value)[-1]
    return value[:-4] if value.lower().endswith(".exe") else value


def strip_phrase(text):
    """去掉名字前后的口头语（「帮我打开」「这个软件」），只留名字。"""
    value = re.sub(_LEAD_RE, "", str(text or "").strip())
    return _TRAIL_RE.sub("", value)


def _score_ascii(query, name):
    short, long_ = (query, name) if len(query) <= len(name) else (name, query)
    if len(short) >= _SHORT_ASCII and short in long_:
        return SCORE_CONTAINS, "包含"
    if min(len(query), len(name)) >= 6 and text_utils.edit_distance_le(query, name, limit=1):
        return SCORE_NEAR, "一位之差"
    return None


def _score_one(query, name):
    """两个已归一化的名字的相似度：返回 (分数, 原因)，不像返回 None。"""
    if len(query) > _MAX_NAME_CHARS or len(name) > _MAX_NAME_CHARS:
        return None
    if query == name:
        return SCORE_EXACT, "完全一致"
    query, name = _fold(query), _fold(name)
    if not query or not name:
        return None
    if query == name:
        return SCORE_EXACT - 1, "仅空格或标点不同"
    query_han, name_han = _HAN_RE.findall(query), _HAN_RE.findall(name)
    if not query_han and not name_han:
        return _score_ascii(query, name)
    if len(query_han) < 2:
        return None
    short, long_ = (query, name) if len(query) <= len(name) else (name, query)
    if short in long_:
        return SCORE_CONTAINS, "包含"
    # 读音层只比等长的名字：多听或少听一个字已经由上面的「包含」兜住。
    if len(query) != len(name):
        # 例外：名字比听到的长，听到的可能只是它的开头（「腾迅」→「腾讯会议」）。
        if len(name) > len(query) and len(query_han) >= 2:
            query_py, name_py = _pinyin(query), _pinyin(name)
            if query_py and name_py and name_py.startswith(query_py):
                return SCORE_CONTAINS, "开头读音相同"
        return None
    query_py, name_py = _pinyin(query), _pinyin(name)
    if query_py and name_py and query_py == name_py:
        return SCORE_HOMOPHONE, "同音"
    query_sets, name_sets = _reading_sets(query), _reading_sets(name)
    if query_sets and name_sets and text_utils.reading_sets_match(
            query_sets, name_sets, limit=0):
        return SCORE_POLYPHONE, "同音（多音字）"
    if len(query) == 2:
        return None
    diff = sum(1 for a, b in zip(query, name) if a != b)
    if diff != 1:
        return None
    if query_py and name_py and text_utils.edit_distance_le(query_py, name_py, limit=1):
        return SCORE_NEAR, "一字近音"
    return SCORE_CHAR_DIFF, "一字之差"


def score_name(query, name):
    """两个名字像不像：返回 (分数, 原因) 或 None。带上口头语的名字也能对上。"""
    q, n = normalize(_stem(query)), normalize(_stem(name))
    if not q or not n:
        return None
    best = _score_one(q, n)
    stripped = normalize(strip_phrase(q))
    if stripped and stripped != q:
        other = _score_one(stripped, n)
        if other is not None and (best is None or other[0] > best[0]):
            best = other
    return best


def score_entry(query, entry):
    """给一个候选条目打分：名字本身和别名都试，取最高分。"""
    best = score_name(query, entry.get("name", ""))
    for alias in entry.get("aliases") or ():
        scored = score_name(query, alias)
        if scored is None:
            continue
        score, reason = scored
        if score == SCORE_EXACT:
            scored = (SCORE_ALIAS, "别名")
        elif score > SCORE_CONTAINS:
            # 同音级别的别名才算数；「包含」级别的别名噪声太多。
            scored = (score - 4, reason + "（别名）")
        else:
            continue
        if best is None or scored[0] > best[0]:
            best = scored
    return best


def _candidate(entry, name, kind, score, reason):
    item = {key: value for key, value in entry.items()
            if key not in ("name", "kind", "aliases")}
    item.update({
        "name": name,
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "score": score,
        "reason": reason,
    })
    return item


def rank(query, entries, limit=5):
    """在候选条目里找出和 query 最像的几个，按相似度从高到低排。

    entries 每项是 {"name": 必填, "kind": 必填, "aliases": 可选}，其余字段原样
    带进候选（如站点的 url、文件的 path）。同一个（类别, 名字）只保留最高分。
    """
    q = normalize(str(query or ""))
    best = {}
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "")
        name = _stem(entry.get("name", ""))
        if not name or kind not in KIND_LABELS:
            continue
        scored = score_entry(q, {**entry, "name": name})
        if scored is None:
            continue
        score, reason = scored
        key = (kind, normalize(name))
        if key not in best or score > best[key][0]["score"]:
            best[key] = (_candidate(entry, name, kind, score, reason),
                         abs(len(q) - len(normalize(name))))
    ordered = sorted(best.values(), key=lambda pair: (
        -pair[0]["score"], KIND_ORDER[pair[0]["kind"]], pair[1], pair[0]["name"].lower()))
    return [item for item, _gap in ordered[:max(1, int(limit))]]


def suggest(query, names, limit=5):
    """只要名字的简化入口：返回和 query 最像的几个名字（都按「应用」类算）。"""
    entries = ({"name": str(name or ""), "kind": "app"} for name in names or ())
    return [item["name"] for item in rank(query, entries, limit=limit)]


def app_entries(installed=None):
    """本机应用名册：别名表（仅限本机装了的组）+ 开始菜单/桌面快捷方式。"""
    from . import agent_scanner, app_catalog, app_discovery

    entries, seen = [], set()

    def add(name, aliases=()):
        name = _stem(name)
        key = normalize(name)
        if not name or not key or key in seen:
            return
        # 卸载器不是「软件」，命令/脚本宿主不能按名字打开（open_app 也会拒绝）——
        # 两者都不该出现在候选里，不管名字来自哪份清单。
        if any(mark in name.lower() for mark in app_discovery._UNINSTALL_MARKS):
            return
        if app_discovery.is_dangerous_app(name):
            return
        seen.add(key)
        entries.append({"name": name, "kind": "app", "aliases": tuple(aliases)})

    installed = [str(item) for item in app_catalog._installed_names()] if installed is None else list(installed)
    installed_keys = {normalize(_stem(item)) for item in installed}
    for group in app_catalog.APP_ALIASES.values():
        names = app_catalog._ordered_names(group)
        if any(normalize(item) in installed_keys for item in names):
            add(names[0], names[1:])
    for item in agent_scanner.collect_gui_candidates():
        add(str(item.get("name") or ""))
    for name in installed:
        add(name)
    return entries


_APP_CACHE_TTL = 30.0
_app_cache = {"at": 0.0, "entries": []}


def _cached_app_entries():
    """app_entries 的短缓存：扫开始菜单不便宜，同一轮里可能连查好几次。"""
    now = time.monotonic()
    if now - _app_cache["at"] < _APP_CACHE_TTL:
        return _app_cache["entries"]
    try:
        entries = app_entries()
    except Exception:
        entries = []
    _app_cache.update(at=now, entries=entries)
    return entries


def _clear_app_cache():
    _app_cache.update(at=0.0, entries=[])


_cached_app_entries.cache_clear = _clear_app_cache


def window_entries():
    """当前可见窗口的进程名（去重）；枚举失败按空处理。"""
    from . import system_actions

    try:
        windows = system_actions.list_windows("", 40).get("windows") or []
    except Exception:
        return []
    entries, seen = [], set()
    for item in windows:
        process = _stem(str(item.get("process") or ""))
        key = normalize(process)
        if not process or not key or key in seen:
            continue
        seen.add(key)
        entries.append({"name": process, "kind": "window",
                        "title": str(item.get("title") or "")[:80]})
    return entries


def site_entries():
    """站点表里的已核实入口（展示名 + 别名）。"""
    from . import site_registry

    return [
        {"name": display, "kind": "site", "aliases": tuple(aliases), "url": url}
        for display, aliases, url, _note in site_registry._SITES
    ]


def file_entries(limit=FILE_RECENT_LIMIT):
    """文件索引里最近改过的文件主名（去扩展名）；索引取不到就当空。

    走只读连接，不构造 FileIndex（它的初始化在冷缓存下要几秒）。候选里带上
    path 和完整文件名——模型要打开时得用完整路径，口径同 search_files。
    """
    from . import file_index

    rows = file_index.recent_entries_readonly(limit)
    entries, seen = [], set()
    for row in rows:
        full = str(row.get("name") or "")
        stem = os.path.splitext(full)[0] or full
        key = normalize(stem)
        if not key or key in seen or len(stem) > 40 or stem.startswith(("~$", ".")):
            continue
        seen.add(key)
        entries.append({
            "name": stem, "kind": "file", "file": full,
            "path": str(row.get("path") or ""),
            "extension": str(row.get("ext") or ""),
        })
    return entries


def site_candidates(query, limit=5):
    """和 query 读音/字形相近的已核实站点，形状同 site_registry.lookup 的 sites。"""
    items = rank(query, site_entries(), limit=limit)
    return [{"name": item["name"], "url": item["url"],
             "note": "按读音对上的相近名称（" + item["reason"] + "）"}
            for item in items]


def default_entries(kinds=None, agents=(), projects=()):
    """本机名册：应用、窗口进程、Agent、已核实站点、项目。某一类取不到就当空。

    文件不在这里——最近文件清单要走索引，由调用方按需用 file_entries() 取。
    """
    wanted = tuple(DEFAULT_KINDS if kinds is None else kinds)
    entries = []
    if "app" in wanted:
        entries.extend(_cached_app_entries())
    if "window" in wanted:
        entries.extend(window_entries())
    if "agent" in wanted:
        for item in agents or ():
            if not isinstance(item, dict) or not str(item.get("name") or "").strip():
                continue
            agent_id = str(item.get("id") or "").strip()
            entries.append({
                "name": str(item["name"]).strip(), "kind": "agent",
                "aliases": (agent_id,) if agent_id else (),
            })
    if "site" in wanted:
        entries.extend(site_entries())
    if "project" in wanted:
        entries.extend(
            {"name": str(item.get("name") or ""), "kind": "project",
             "note": str(item.get("note") or "")[:80]}
            for item in projects or () if isinstance(item, dict) and item.get("name"))
    return entries


def _next_step(candidate):
    """唯一候选时该怎么接着做：把工具名和参数直接说出来，模型照着调就行。"""
    kind = candidate.get("kind")
    name = str(candidate.get("name") or "")
    if kind == "app":
        return f"要打开就调用 open_app，app 填「{name}」，照常进确认框"
    if kind == "site" and candidate.get("url"):
        return f"要打开网页就调用 open_website，url 用 {candidate['url']}"
    if kind == "file" and candidate.get("path"):
        return ("要找它在哪就先用 search_files 按用户说的名字搜一遍；要打开就调用 open_file，"
                "path 用候选里的 path，照常进确认框")
    return "可以按它的名字继续，打开或切换前的确认框会显示这个真实名字"


def _hint(candidates, unique=False):
    if not candidates:
        return "本机没有读音或字形相近的名字。请向用户确认名字怎么写，不要自己编一个。"
    if unique:
        return "读音对上的只有这一个：" + _next_step(candidates[0]) + "，不必停下来再问一遍。"
    if any(item.get("kind") == "file" for item in candidates):
        # 2026-12-13 评测实录：模型拿到不太确定的文件名候选，就只回「你说的是不是
        # 季度总结？」。找文件本来就该先搜，不该让用户先确认名字。
        return ("候选都不太确定：先用 search_files 按用户说的名字搜一遍（结果里会列出相近的"
                "文件），再据实回答；仍有歧义再用一句话列出来让用户选，不要只回「没听清」。")
    if len(candidates) == 1:
        return "只有这一个不太确定的候选：先向用户确认是不是它。"
    return "有多个候选：用一句话把它们列给用户选，不要只回「没听清」。"


def resolve(query, kinds=None, limit=5, entries=None):
    """对外入口：返回给模型看的结果——候选、是否唯一、下一步怎么说。

    kinds 限定名册类别（见 KIND_LABELS）；entries 可整份注入，便于测试与隔离。
    只读：这里不做任何打开、启动或修改。
    """
    text = str(query or "").strip()
    if not text:
        return {"query": "", "found": False, "unique": False, "count": 0,
                "candidates": [], "hint": "名称不能为空；请把听到的名字原样传进来。"}
    if entries is None:
        entries = default_entries(kinds)
    candidates = rank(text, entries, limit=limit)
    strong = [item for item in candidates if item["score"] >= STRONG_SCORE]
    # 「豆包」应用和「豆包」网页是同一个目标的两张脸：按名字数，不按条目数，
    # 否则一句「打开豆包」会被判成有歧义。
    unique = len({normalize(item["name"]) for item in strong}) == 1
    return {
        "query": text,
        "found": bool(candidates),
        "unique": unique,
        "count": len(candidates),
        "candidates": candidates,
        "hint": _hint(candidates, unique),
        "note": "候选是按读音和字形在本机名册里找的；没有打开、启动或修改任何东西。",
    }


def _openable_as_is(app_name):
    """这个名字原样能不能过 open_app 的本机检查（内置应用、开始菜单、桌面快捷方式）。"""
    from . import actions

    try:
        actions.validate("open_app", {"app": app_name})
        return True
    except Exception:
        return False


def voice_app_arguments(name, arguments, openable=None, entries=None):
    """语音回合里，把 open_app 的转写错字换成唯一读音相符的应用名。

    模型有时不听提示，照转写原字调用 open_app（「剪影」）。这时 open_app 的本机
    检查会查不到，再把「没找到 + 相似应用」退回模型绕一圈，模型很可能改成追问。
    这里在检查之前先按读音对一次：本机恰好只有一个读音相符的应用（「剪映」）
    就直接按它走。确认框里显示的是真实名字，开不开仍由用户在确认框里决定。
    拿不准一律原样返回：名字本身就能打开、候选不唯一、候选自己也打不开，都不换。

    返回 (参数, 说明)；说明非空表示换了名字。只读：不打开、不启动，不改入参。
    openable / entries 供测试注入，默认用本机名册。
    """
    if name != "open_app" or not isinstance(arguments, dict):
        return arguments, ""
    raw = arguments.get("app")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 64:
        return arguments, ""
    text = raw.strip()
    check = _openable_as_is if openable is None else openable
    try:
        if check(text):
            return arguments, ""
    except Exception:
        return arguments, ""
    found = resolve(text, kinds=["app"], entries=entries)
    top = found["candidates"][0] if found["candidates"] else None
    if not found["unique"] or top is None or top.get("kind") != "app":
        return arguments, ""
    real = str(top.get("name") or "").strip()
    if not real or real == text:
        return arguments, ""
    try:
        if not check(real):
            return arguments, ""
    except Exception:
        return arguments, ""
    return (dict(arguments, app=real),
            f"按读音把「{text}」理解为「{real}」（语音转写常把专名听成同音错字）。")
