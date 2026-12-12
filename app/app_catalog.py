"""本机应用库（v1.0.11）：把「用户口语名」解析为本机真实可启动应用。

背景（2026-12-06 真机实录）：本机明明装了扣子（开始菜单/桌面都有
``扣子.lnk``，注册表有 Coze 1.1.50），大哥说「打开 co / Coze.exe」，小伴
却报「没找到叫 Coze 的应用」。根因不是没装，是名字对不上：
- 快捷方式叫中文「扣子」，模型按英文 ``coze`` 查 → 查不到；
- ``co`` 这种短词走包含匹配，误命中 ``AgnesCode``；
- 查不到时没有候选列表，模型只能自己嘴炮补台。

定位：本模块只做**别名解析 + 候选提示**，不重复造扫描轮子。
- 扫描与启动目标仍复用 :mod:`app_discovery`（开始菜单/桌面/App Paths/PATH）；
- 危险 shell/脚本宿主护栏仍走 ``app_discovery.is_dangerous_app``，一条不放宽；
- 别名表是纯数据，只收「口语名/英文名与本机快捷方式名不一致」的软件，
  名字本来就一致的不列（直接走 find_app）。

纯标准库、无 Qt、无网络；扫描来源可由调用方注入，便于测试与多实例隔离。
不存任何路径到模型上下文——候选只返回可读名，真实 launcher 只在确认后用。
"""
import os
import re

from . import app_discovery

# 别名组：第一项是 canonical（优先尝试的本机名），其余是用户常见叫法。
# 只收「本机快捷方式名 ≠ 用户口语/英文名」的软件；名字一致的不必列。
# 新增软件照同样结构补一条，判据会锁住「canonical 必须是组里第一项」。
APP_ALIASES = {
    "扣子": ("扣子", "coze", "coze.exe", "co", "字节扣子", "coze ai"),
    "豆包": ("豆包", "doubao", "doubao.exe", "豆包ai"),
    "千问": ("千问", "qwen", "通义千问", "tongyiqianwen"),
    "元宝": ("元宝", "yuanbao", "腾讯元宝"),
    "Kimi": ("Kimi", "kimi", "kimi智能助手", "月之暗面"),
    "秘塔": ("秘塔", "metaso", "秘塔ai搜索"),
    "WPS": ("WPS", "wps", "wps office", "金山wps"),
    "网易云音乐": ("网易云音乐", "cloudmusic", "neteasecloudmusic"),
    "腾讯会议": ("腾讯会议", "tencent meeting", "腾讯会议app"),
    "剪映": ("剪映", "剪映专业版", "capcut", "jianying"),
}

# 短词包含匹配误命中保护：纯 ASCII 且不超过 3 字符的查询（co / ai / qq 之类）
# 不做「名字里包含它就算」的宽松匹配——co 曾误命中 AgnesCode。
_SHORT_ASCII_MAX = 3
_ASCII_RE = re.compile(r"^[a-z0-9]+$")


def _normalize(text):
    return "".join(str(text or "").split()).lower()


def _is_short_ascii(text):
    norm = _normalize(text)
    return len(norm) <= _SHORT_ASCII_MAX and bool(_ASCII_RE.fullmatch(norm))


def _strip_exe(text):
    value = str(text or "").strip()
    return value[:-4] if value.lower().endswith(".exe") else value


def _ordered_names(group):
    """canonical 优先，其余按表顺序；去 .exe、去重、保持规范序。"""
    out, seen = [], set()
    for item in group:
        name = _strip_exe(item)
        key = _normalize(name)
        if key and key not in seen:
            seen.add(key)
            out.append(name)
    return out


def resolve(name, finder=None):
    """把用户说的名字解析成 (title, launcher)；找不到返回 None。

    finder 可注入（签名同 ``app_discovery.find_app``），便于测试不打真机。
    别名组命中时按 canonical → 其余口语名顺序逐个试，取第一个真实命中；
    别名认识但本机确实没装时如实返回 None（不虚构、不猜路径）。
    """
    query = str(name or "").strip()
    if not query:
        return None
    norm = _normalize(query)
    # 去 .exe 后再比：用户说「Coze.exe」和「Coze」应解析到同一个应用。
    norm_stem = _normalize(_strip_exe(query))
    find = finder or app_discovery.find_app
    for group in APP_ALIASES.values():
        names = _ordered_names(group)
        if any(_normalize(item) in (norm, norm_stem) for item in names):
            for item in names:
                try:
                    hit = _safe_find(item, find)
                except Exception:
                    continue
                if hit is not None:
                    return hit
            return None
    return _safe_find(query, find)


def _safe_find(name, find):
    """短 ASCII 名只认精确命中，不走宽松包含匹配（避免 co -> AgnesCode）。

    别名组内的短别名（co/qq）同样过这一闸——否则「co」在组里逐个尝试时
    又会被 find_app 的包含匹配命中 AgnesCode。
    """
    if _is_short_ascii(name):
        return find(name) if _exact_only_exists(name, find) else None
    return find(name)


def _exact_only_exists(query, find):
    """短词是否有一个「名字本身就等于它」的本机应用（非包含匹配）。

    用 find_app 对 query 的结果复核：返回的 title 归一化后必须等于 query，
    否则视为包含匹配的误命中，宁可返回 None 让上层列候选。
    """
    hit = find(query)
    if hit is None:
        return False
    return _normalize(hit[0]) == _normalize(query) or _normalize(
        _strip_exe(hit[0])) == _normalize(query)


def _basename_any(value):
    """按两种分隔符取末段名——不随平台变。

    ``os.path.basename`` 只认当前平台的 ``os.sep``：Windows 上切 ``\\``，
    Linux 上只切 ``/``。候选名可能来自跨平台同步的应用清单（Windows 风格
    路径出现在 Linux、或反过来），「不泄露路径」这条护栏不能随系统变。
    两种分隔符都切，行为在任何平台一致。
    """
    text = str(value)
    return re.split(r"[\\/]", text)[-1]


def suggest_candidates(name, limit=5, entries=None):
    """查不到时给可读候选名（不含路径），供模型列给用户点名。

    命中来源三类：① 别名表里包含查询词的组（取 canonical）；② 本机清单里
    名字含查询词、或查询词含名字的项；③ 前两类一个都没对上时，按读音和字形
    相近补候选（v1.0.26，见 name_resolver，覆盖语音转写「维信」→「微信」）。
    查询太短（1 个 ASCII 字符）直接返回
    空，避免把半台电脑的应用都列出来。结果去重、按名字排序、绝不启动任何东西。
    """
    query = str(name or "").strip()
    norm = _normalize(query)
    if not norm or (_ASCII_RE.fullmatch(norm) and len(norm) < 2):
        return []
    found = []
    seen = set()

    def add(value):
        # 剥掉路径只留名字：候选是给人看的，绝不把本机路径泄进上下文。
        # 用双分隔符版本，Linux 上也能剥掉 Windows 风格路径。
        text = _basename_any(_strip_exe(value).strip())
        key = _normalize(text)
        if text and key and key not in seen:
            seen.add(key)
            found.append(text)

    for group in APP_ALIASES.values():
        names = _ordered_names(group)
        if any(norm in _normalize(item) for item in names):
            add(names[0])
    for item in entries if entries is not None else _installed_names():
        # 不在这里剥路径——统一交给 add() 唯一负责，变异才能钉住它。
        label = _strip_exe(item if isinstance(item, str) else item.get("name", ""))
        if norm in _normalize(label):
            add(label)
    # v1.0.26：子串一个都没对上时补同音/近音候选（语音转写「维信」→「微信」）。
    # 有子串命中说明名字本身对得上，不必猜。候选仍只来自本机清单和别名表，
    # 照样经 add() 剥路径——同音层绝不把路径泄进上下文。
    if not found:
        from . import name_resolver

        if entries is None:
            similar = name_resolver.rank(query, name_resolver._cached_app_entries(), limit=limit)
        else:
            similar = [{"name": label} for label in name_resolver.suggest(query, entries, limit=limit)]
        for item in similar:
            add(item["name"])
    return sorted(found, key=lambda value: value.lower())[:max(1, int(limit))]


def _installed_names():
    """只读枚举本机应用可读名（快捷方式 stem + App Paths 键），不返回路径。"""
    names = set()
    try:
        for path in app_discovery._iter_lnk_files(app_discovery._candidate_dirs()):
            stem = os.path.splitext(os.path.basename(path))[0]
            if stem and not any(m in stem.lower() for m in app_discovery._UNINSTALL_MARKS):
                names.add(stem)
    except Exception:
        pass
    try:
        for _key, (title, _launcher) in app_discovery._app_paths_entries().items():
            if title:
                names.add(title)
    except Exception:
        pass
    return sorted(names)
