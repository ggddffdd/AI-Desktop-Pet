"""Agent 扫描发现（G5，v0.26.0，名册自维护）。

移植 AgentHub scanner.ts 的收集逻辑（开始菜单快捷方式 / npm 全局 bin /
PATH+PATHEXT 探测 + 关键词/排除词），给雪糕自己的名册做「自维护」：
- **只读扫描、只提示**：发现新候选与失效记录，绝不自动入册/启用/删除——
  入册由大哥点名确认（agent_register 逐项确认 / 设置页操作）。
- CLI 候选：npm 全局 bin 与 PATH 目录里命中关键词的可执行命令；危险 shell/
  脚本宿主（delegate_cli.AUTO_DISCOVERY_BLOCKLIST）绝不进候选。
- GUI 候选：开始菜单/桌面快捷方式里命中关键词的应用名；**不猜 locator**，
  确认入册后为「待配置」，输入框/回执 locator 需人工补全才能派单。
- 失效核对：已登记 CLI 的命令找不到、GUI 的应用发现不了 → 只报告，不自动停用。
- 不读任何目标 Agent 的配置，不碰 Key；纯标准库，收集器可注入做测试。
"""
import os
import re
import shutil

from . import delegate_cli

# 关键词表与 AgentHub scanner.ts 对齐（2026-11-25 实地核查移植）。
SUBSTRING_KEYWORDS = (
    "gpt", "chat", "copilot", "claude", "kimi", "qwen", "trae", "qoder",
    "coze", "ollama", "comfy", "cursor", "windsurf", "gemini", "deepseek",
    "hermes", "grok", "minimax", "豆包", "智谱",
)
# 短关键词必须按词边界匹配，避免 imaging→ima、wxworklocal→work 这类误报。
WORD_KEYWORDS = ("ai", "agent", "bot", "ima", "dsh", "cua", "work")
_WORD_PATTERNS = tuple(
    re.compile(r"(^|[^a-z0-9])" + re.escape(k) + r"([^a-z0-9]|$)", re.I)
    for k in WORD_KEYWORDS
)
# 噪声排除词（卸载器/更新器/崩溃上报/服务托盘等），与 scanner.ts 一致。
EXCLUDED_PATTERN = re.compile(
    r"(uninstall|uninst|installer|setup|update|updater|upgrade|crash|crashpad|"
    r"reporter|helper|elevat|readme|license|changelog|sample|doctor|migrat|"
    r"watchdog|daemon|service|tray|widget|webview|dump|benchmark|screenshot|"
    r"telemetry|feedback|support)", re.I,
)
MAX_CANDIDATES = 60          # CLI 通道候选上限，保护上下文
# v1.0.24：GUI 通道独立上限。桌面/开始菜单快捷方式全纳入后实测本机 158 个
# 有效候选；沿用 60 会把排序靠后的中文名（飞书/千问/智谱清言等）整批截掉，
# 大哥点名的软件照样认不到。200 覆盖本机全量，仍保留硬上限防异常目录。
MAX_GUI_CANDIDATES = 200
_DIR_ENTRY_LIMIT = 4000      # 单目录条目上限，防超大目录拖垮扫描


def matches_keyword(name):
    lower = str(name or "").lower()
    if any(k in lower for k in SUBSTRING_KEYWORDS):
        return True
    return any(p.search(lower) for p in _WORD_PATTERNS)


def is_noise(name):
    return bool(EXCLUDED_PATTERN.search(str(name or "")))


def _npm_dir():
    appdata = os.environ.get("APPDATA", "")
    return os.path.join(appdata, "npm") if appdata else ""


def _path_dirs():
    raw = os.environ.get("PATH", "") or ""
    return [d for d in raw.split(os.pathsep) if d and os.path.isdir(d)]


def _command_exts():
    raw = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD") or ".COM;.EXE;.BAT;.CMD"
    return tuple(e.lower() for e in raw.split(";") if e.strip())


def _listdir_limited(directory):
    try:
        with os.scandir(directory) as it:
            out = []
            for i, entry in enumerate(it):
                if i >= _DIR_ENTRY_LIMIT:
                    break
                out.append(entry.name)
            return out
    except OSError:
        return []


def collect_cli_candidates(known=frozenset()):
    """npm 全局 bin + PATH 目录里命中关键词的命令（只读，不执行任何命令）。"""
    exts = _command_exts()
    found = {}
    dirs = []
    npm = _npm_dir()
    if npm and os.path.isdir(npm):
        dirs.append(("npm 全局 bin", npm))
    dirs.extend(("PATH", d) for d in _path_dirs())
    for source, directory in dirs:
        for fn in _listdir_limited(directory):
            stem, ext = os.path.splitext(fn)
            if ext.lower() not in exts:
                continue
            key = stem.lower()
            if not key or key in known or key in found:
                continue
            if not matches_keyword(stem) or is_noise(stem):
                continue
            # 危险 shell/脚本宿主绝不进候选（与 P2-11 自动发现护栏同源）。
            if key in delegate_cli.AUTO_DISCOVERY_BLOCKLIST:
                continue
            full = os.path.join(directory, fn)
            if not os.path.isfile(full):
                continue
            found[key] = {
                "name": stem,
                "channel": "cli",
                "command": full,
                "source": source,
            }
            if len(found) >= MAX_CANDIDATES:
                return sorted(found.values(), key=lambda c: c["name"].lower())
    return sorted(found.values(), key=lambda c: c["name"].lower())


def collect_gui_candidates(known=frozenset(), include_launcher=False):
    """开始菜单/桌面的全部应用快捷方式（v1.0.24 起不设关键词白名单）。

    v1.0.24：ASR 同音纠错与「仅打开」都拿这份候选。此前只收命中 AI
    关键词的名字，Chrome / 飞书 / 智谱清言等本机真实软件被漏掉——语音
    转写对了也认不到。现改为全量纳入，但两层护栏照旧且更严：
    - is_noise 排卸载器/更新器等噪声；
    - app_discovery.is_dangerous_app 显式排除 cmd/PowerShell/Python/WSL
      等命令/脚本宿主（此前只靠关键词白名单间接挡住，放开后必须显式挡）。
    include_launcher 仅供内部「仅打开」执行前绑定精确快捷方式；普通扫描
    结果不向模型或设置页暴露本机路径。
    """
    from . import app_discovery
    found = {}
    try:
        paths = app_discovery._iter_lnk_files(app_discovery._candidate_dirs())
    except Exception:
        return []
    for path in paths:
        stem = os.path.splitext(os.path.basename(path))[0]
        key = app_discovery._normalize(stem)
        if not key or key in known or key in found:
            continue
        if is_noise(stem) or app_discovery.is_dangerous_app(stem):
            continue
        found[key] = {
            "name": stem,
            "channel": "gui",
            "app_name": stem,
            "source": "开始菜单/桌面快捷方式",
        }
        if include_launcher:
            found[key]["launcher"] = path
        if len(found) >= MAX_GUI_CANDIDATES:
            break
    return sorted(found.values(), key=lambda c: c["name"].lower())


def _cli_command_exists(command):
    cmd = str(command or "").strip()
    if not cmd:
        return False
    if os.path.isfile(cmd):
        return True
    stem = os.path.splitext(os.path.basename(cmd))[0]
    return bool(shutil.which(stem) or shutil.which(stem + ".cmd"))


def _gui_app_exists(app_name):
    from . import app_discovery
    try:
        return app_discovery.find_app(str(app_name or "")) is not None
    except Exception:
        return False


def find_stale(records, command_checker=None, app_checker=None):
    """核对已登记记录是否失效：只报告，绝不自动停用/删除。"""
    command_checker = command_checker or _cli_command_exists
    app_checker = app_checker or _gui_app_exists
    stale = []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        channel = str(record.get("channel", "cli"))
        if channel == "gui":
            ok = app_checker(record.get("app_name", ""))
            reason = "应用找不到了（可能已卸载或改名）"
        else:
            ok = command_checker(record.get("command", ""))
            reason = "命令找不到了（可能已卸载或移出 PATH）"
        if not ok:
            stale.append({
                "agent_id": str(record.get("id", "") or ""),
                "agent_name": str(record.get("name", "") or ""),
                "channel": channel,
                "reason": reason,
            })
    return stale


def find_name_matches(query, candidates, homophone_only=True):
    """按点名在扫描候选里找精确/一字同音近似（只读，绝不自动替换目标）。

    v0.32.0：用户打字输入「小臭文AI」（ASR 同音误写）时，精确匹配失败会
    卡在反复追问。这里给出近似候选供模型列给用户确认——只提示，不自动
    认定目标、不自动入册，与 ASR 纠错的保守边界一致（仅文/玩一字替换）。
    """
    from . import app_discovery
    from . import voice
    wanted = app_discovery._normalize(query)
    if not wanted:
        return {"exact": [], "near": []}
    exact, near = [], []
    for item in candidates or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "") or "")
        key = app_discovery._normalize(name)
        if key == wanted:
            exact.append(name)
        elif homophone_only and wanted in {
            app_discovery._normalize(v) for v in voice._asr_name_variants(name)
        }:
            near.append(name)
    return {"exact": exact, "near": near}


def scan(registry=None, cli_collector=None, gui_collector=None,
         command_checker=None, app_checker=None, query=None):
    """只读扫描：新候选（未登记的）+ 失效记录。绝不写名册。

    v0.32.0：传 query（用户点名的名字）时额外返回 name_matches
    {exact, near}——near 仅一字同音近似，只提示给用户确认，不自动替换目标。
    返回 {new_cli, new_gui, stale, counts, note}。收集器/核对器可注入做测试。
    """
    cli_collector = cli_collector or collect_cli_candidates
    gui_collector = gui_collector or collect_gui_candidates
    records = registry.list() if registry is not None else []
    known = set()
    for r in records:
        known.add(str(r.get("id", "") or "").lower())
        known.add(str(r.get("name", "") or "").lower())
        if r.get("app_name"):
            from . import app_discovery
            known.add(app_discovery._normalize(r.get("app_name")))
    new_cli = cli_collector(known)
    new_gui = gui_collector(known)
    stale = find_stale(records, command_checker, app_checker)
    result = {
        "new_cli": new_cli,
        "new_gui": new_gui,
        "stale": stale,
        "counts": {
            "new_cli": len(new_cli),
            "new_gui": len(new_gui),
            "stale": len(stale),
            "registered": len(records),
        },
        "note": "只读扫描结果：候选未入册，失效未停用；入册/停用由用户点名确认。",
    }
    if query is not None and str(query).strip():
        all_candidates = [*new_cli, *new_gui, *records]
        matches = find_name_matches(query, all_candidates)
        result["name_matches"] = matches
        if matches["near"] and not matches["exact"]:
            result["note"] += (
                f" 点名「{query}」精确匹配不到，但有同音近似候选："
                f"{'、'.join(matches['near'])}——只作提示，须用户确认后才可替换目标。"
            )
    return result


def fingerprint(report):
    """扫描结果指纹：供定期提醒去重（同一批发现不重复打扰）。"""
    if not isinstance(report, dict):
        return ""
    parts = []
    for key in ("new_cli", "new_gui"):
        for c in report.get(key, []) or []:
            parts.append(f"{key}:{str(c.get('name', '')).lower()}")
    for s in report.get("stale", []) or []:
        parts.append(f"stale:{str(s.get('agent_id', '')).lower()}")
    return "|".join(sorted(parts))