"""配置读写：优先读 config.json，缺失时回退 config.example.json。

新增的默认项会自动合并进旧配置，避免升级后因为缺少字段而报错。
"""
import copy
import json
import os
import sys

from . import providers


def _resource_root():
    """Read-only resources: source tree, or PyInstaller's temporary bundle."""
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", ""):
        return sys._MEIPASS
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _writable_root():
    """Where config.json lives; next to the exe for an onedir build."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return _resource_root()


ROOT = _resource_root()
APP_ROOT = _writable_root()
CONFIG_PATH = os.path.join(APP_ROOT, "config.json")
EXAMPLE_PATH = os.path.join(ROOT, "config.example.json")
if not os.path.exists(EXAMPLE_PATH):
    EXAMPLE_PATH = os.path.join(APP_ROOT, "config.example.json")

CONFIG_SCHEMA_VERSION = 2

# API Key 不写在 config.json 里，避免明文落盘/被同步出去。
# 优先级：环境变量 > DPAPI 加密文件（只有本 Windows 账户能解）> 配置文件里的值。
API_KEY_ENV = "DEEPSEEK_API_KEY"
APP_DATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "AI-Desktop-Pet"
)
KEY_FILE = os.path.join(APP_DATA_DIR, "key.dat")
MEMORY_DB = os.path.join(APP_DATA_DIR, "memory.db")
FILE_INDEX_DB = os.path.join(APP_DATA_DIR, "files.db")

DEFAULTS = {
    "schema_version": CONFIG_SCHEMA_VERSION,
    "ai": {
        "provider": "deepseek",
        "api_key": "",
        "base_url": "https://api.deepseek.com/v1",
        "proxy": "",
        "model": "deepseek-chat",
        "timeout": 60,
        "stream": True,
        "pricing": {
            "currency": "CNY",
            "input_cache_hit": 0.0,
            "input_cache_miss": 0.0,
            "output": 0.0,
        },
        "request_budget": 0.0,
        "session_budget": 0.0,
        # v1.0.37：首次启用云模型时的数据去向确认（存已确认的 provider 名，空=未确认）。
        "data_notice_ack": "",
        # v1.0.37：离线演示模式（不配 Key、不联网，本地假模型 + 本地只读观察回一轮）。
        "demo_mode": False,
        # v1.0.34：有界「是/否/未知」判断用的结构化决策模型（试点，默认空=关闭）。
        # 非空才启用，模型名或 "provider:model"；失败/超时一律回退 unknown。
        # v1.0.40：默认超时 1500 → 4500ms（实测 agnes-3.0-flash 2.5–2.8s，1500ms 必超时）。
        "decider_model": "",
        "decider_timeout_ms": 4500,
    },
    "pet": {
        "current": "xuegao",
        "size": 136,
        "opacity": 0.92,
        "always_on_top": True,
        # v1.0.34：桌宠活动状态徽标 / 动作确认时的瞄准环（都是桌宠自身的提示层）。
        "show_point_overlay": True,
        "activity_states": True,
    },
    "system": {
        "autostart": False,
        "hotkey": "ctrl+alt+q",
        "selection_hotkey": "ctrl+alt+space",
        "enable_env_awareness": True,
        "enable_voice_input": False,
        # v0.78.0 语音转写引擎：local（本机 SenseVoice，离线零费用）/ cloud
        # （DeepSeek 云端，需 Key）。默认 local——唤醒词/声纹已本地，转写也本地
        # 后整条语音链路不再依赖任何 Key。云端保留可切回。
        "asr_engine": "local",
        # 连续会话：回复后保持聆听，可直接接话；超时后回唤醒词待机。
        "enable_continuous_voice": True,
        "continuous_listen_seconds": 15,
        # v0.45.0 语音控制面：启动后自动打开麦克风（需先启用语音输入）；
        # 确认框等待多少秒没有回应就按拒绝处理（0 = 一直等）。
        "voice_autostart": False,
        # v1.0.45（Opensky 借鉴）：高危动作的确认框默认不认语音批准（需鼠标点击或按键）；
        # 置 true 可恢复旧行为（语音「可以/不行」对高危也生效）。
        "voice_approve_high_risk": False,
        "confirm_timeout_seconds": 90,
        # 免费朗读通道（edge-tts）多少秒没出音频就回退 DeepSeek 朗读；0 = 一直等。
        "edge_tts_timeout_seconds": 8,
        # 结构化意图只帮助理解，不替代权限确认；低置信度只追问关键缺口。
        "enable_intent_recognition": True,
        "intent_confidence_threshold": 0.65,
        # v1.0.26：语音回合默认跳过意图预分类。预分类一旦判「需要澄清」就直接追问、
        # 主模型不出场，而转写里的同音错字最容易被判成目标不清。打字回合不受影响；
        # 主提示词本来就有同一套追问规则（分类失败时走的就是它）。
        "voice_skip_intent": True,
        # v1.0.27（实验开关，默认关）：边生成边说。模型流式吐字时凑齐一句就先朗读，
        # 不等整段回复。同一轮里一旦出现工具调用会立即停播，最终回复照常整段朗读。
        # 默认关是为了不和「先给结论、只说第一段」的短答策略打架。
        "voice_stream_tts": False,
        # v1.0.26：本地转写模型的推理线程数。实测每句约 3.3 秒时，1 线程 284 ms、
        # 4 线程 82 ms，再往上不再变快。改了要重启才生效（模型加载时读一次）。
        "asr_threads": 4,
        # v1.0.29：转写模型闲置多少秒释放（0 = 一直留着）。239MB 的模型常驻只在
        # 语音频繁时划算；释放后下次说话会重新加载（本机实测约 1 秒）。
        "asr_idle_unload_seconds": 600,
        # v1.0.29：用电池时是否自动暂停语音输入。默认关——省电不能反过来替用户
        # 关功能；想要更长续航再手动打开。
        "voice_pause_on_battery": False,
        # v1.0.32：「打开某应用」本地直通。单一命令（打开/启动/把X打开）本机解析出
        # 唯一应用时，直接走现有确认框，不经过模型；解析不确定的仍交给模型。
        # 只省一次模型往返，权限与逐项确认完全不变。默认开。
        "local_open_app": True,
        # v1.0.34：本地即时命令（不止「打开应用」）：下一页/上一页、放大/缩小、
        # 按回车/按 Esc/按 Ctrl+S、打开网址等整句白名单口令直接进确认框；
        # 权限预检不过、拿不准、带附件一律交回模型。默认开。
        "local_instant_commands": True,
        # v1.0.34：动作分段计时（独立 JSONL，不含参数与内容，保留 7 天）。
        "timing_record": True,
        # v1.0.42（Opensky point-to 借鉴）：只读「指出 / 标出 X」高亮控件位置（不点击）。
        "local_point_command": True,
        # v1.0.43（Opensky show numbers 借鉴）：显示编号 / 隐藏编号 / 点击编号 N（点击走 ui_click 确认）。
        "local_ui_numbers": True,
        # DeepSeek TTS: stella=female, tide=male. Default to the male voice.
        "tts_voice": "tide",
        # 声纹确认：唤醒后只响应已录入的主人声音，挡掉旁人/电视干扰。
        "voiceprint_enabled": True,
        "voiceprint_threshold": 0.5,
        # v1.0.30：活动时间线。只记前台窗口的进程名和标题（本机 SQLite，不联网），
        # 用户空闲时不采样；托盘可随时暂停，记忆面板可清空。
        "awareness": {
            "activity_log": True,
            "activity_retention_days": 7,
            "activity_idle_seconds": 120,
            "activity_sample_seconds": 30,
        },
        # 全双工：长任务执行中用语音播报进度，播报时开口即可打断。
        "enable_progress_voice": True,
        "auto_hide_fullscreen": True,
        "explorer_context_menu": False,
        # 画面文字定位用哪个识别引擎：rapid（默认，离线开源，中文界面召回好）/ windows
        "ocr_engine": "rapid",
        # v0.55.0（自检 B8）动作级超时护栏：单个动作超过多少秒就停止等待、
        # 解除 AI 等待并恢复界面（动作可能仍在后台跑，不谎报取消/回滚）。
        # 0 = 关闭护栏；个别长动作可在 action_timeout_overrides 里单独放宽。
        "action_timeout_seconds": 120,
        "action_timeout_overrides": {},
        # v0.68.0 历史对话召回（RAG 方案A）：跨会话召回用户消息注入上下文作参考。
        # 默认开、严格有界（2 条/600 字符）；关了不影响其它功能。
        # 注意：读取端（chat_panel/settings_panel）与 config.example.json 都在
        # system 段，默认值必须放这里（曾误放 agent 段导致 test 假绿）。
        "recall_enabled": True,
        # v0.77.0：按需工具路由（默认关，保持全量工具面；开后按单领域关键词裁剪）
        "enable_tool_routing": False,
        "recall_max_items": 2,
        "recall_max_chars": 600,
    },
    # v0.83.0：MCP 客户端（默认关闭、无 server，行为和 v0.82 完全一致）。
    # enabled=true 且配了 servers 才挂载外部工具；所有外部工具按高风险逐项确认。
    # transport: stdio（本地进程）/ streamable-http / sse。
    "mcp": {
        "enabled": False,
        "servers": {},
        # v0.86.0：会话复用（同一 server 的多次调用共用一个已初始化会话）。
        # 收益：stdio 不再每次起 npx（冷启动 ~2s 省掉）；HTTP 传输不再因每次新建会话而堆积。
        # 若某个外部 server 与常驻会话不兼容，改成 false 即回退到 v0.85 的每次新建行为。
        "reuse_sessions": True,
    },
    "permissions": {
        "apps": ["notepad", "calculator", "explorer", "paint"],
        "web_domains": [],
        "allow_open_file": True,
        "allow_file_write": True,
        "allow_temp_cleanup": True,
        # 受管 Edge 通道：默认关，v0.50.1 起开关已回设置页（逐项确认不豁免）。
        "allow_browser": False,
        # BrowserSkill：用你已登录的真实浏览器干活（隔离 Agent Window），默认开。
        "allow_browser_skill": True,
        "allow_clipboard": True,
        "allow_start_menu_apps": True,
        "allow_window_control": True,
        "allow_media_control": True,
        # 系统维护闭环：有实际副作用的修复默认关，需在设置里显式开启。
        "allow_end_process": False,
        "allow_toggle_startup": False,
        "allow_network_repair": False,
        "allow_sfc_scan": False,
        "allow_firewall_rule_lookup": False,
        # v0.63.0 切换电源计划：真实系统副作用 + 提权，高风险默认关。
        "allow_set_power_plan": False,
        # v0.64.0 重启白名单服务：真实系统副作用 + 提权，高风险默认关。
        "allow_restart_service": False,
        # v0.66.0 DISM 组件存储只读扫描：提权、耗时到分钟级，默认关。
        "allow_dism_scan": False,
        # v0.67.0 编辑 hosts 系统文件：风险最高、提权，默认关。
        "allow_edit_hosts": False,
        # v0.69.0 清空回收站：不可撤销、提权，默认关。
        "allow_empty_recycle_bin": False,
        # v0.73.0 QQ 邮箱：只读查看默认关，发信额外需要 allow_send_mail。
        "allow_qq_mail": False,
        "allow_send_mail": False,
        # v0.74.0 QQ 邮箱日历（CalDAV）：只读查看默认关，新建日程额外需要
        # allow_calendar_event。
        "allow_qq_calendar": False,
        "allow_calendar_event": False,
        # v0.75.0 删除日程（CalDAV DELETE，不可撤销），默认关。
        "allow_calendar_event_delete": False,
        # 重建索引只更新本机元数据，无外部副作用，默认开。
        "allow_rebuild_index": True,
        # 软件操作（短板①）：读控件树只读默认开；写操作默认关，需显式开启。
        # ui_mode: off=全关 / confirmed=逐项确认（默认）/ trial=试验档。
        "ui_mode": "confirmed",
        "allow_send_hotkey": False,
        "allow_read_ui_tree": True,
        "allow_diagnose_uia": True,
        "allow_ui_read_control": True,
        "allow_ui_click": False,
        "allow_ui_select": False,
        "allow_ui_fill": False,
        "allow_mouse_click": False,  # 坐标点击最不稳，默认关
        # 工作流编排（短板③）：一次批准整条流水线默认关（试验档）；执行前每步仍 revalidate。
        "allow_all_once": False,
        # v0.21.1 CLI 派单：把任务送给外部 CLI Agent（dsh 等）。默认开（点名就派）；
        # 全局 client 未注入时即使开关打开也拒绝（双闸门）；未登记/停用的 Agent 一律拒绝。
        "allow_delegate_cli": True,
        # v0.25.0 GUI 半自动派单（G4）：打开 GUI 应用 + 填提示词，停下等人工发送，
        # 绝不自动点发送。默认关；执行时还须同时持有 allow_ui_fill（不绕过填词权限）。
        "allow_delegate_gui": False,
        # v0.47.0：计划最多动作数默认 6 → 20（阶段 2 要让 10 步以上任务能跑完）；
        # 设置页上限 6 → 40。已有配置里的旧值不会被改动，需要用户在设置页自己调。
        "workflow_max_side_effects": 20,
        # 计划最长运行秒数；v0.47.0 起等用户点确认框 / 批准计划的时间不计入。
        "workflow_max_seconds": 900,
        # 会话信任（P2）：同一低风险动作确认满 N 次后本会话免问，缓解确认疲劳。
        # 高风险动作永不免问（硬闸门不依赖此开关）；默认开，阈值 3。
        "allow_session_trust": True,
        "trust_threshold": 3,
        # 自动执行总档位（L3 本体）：confirmed=逐项确认（默认）/ auto=非高危免问。
        # auto 下高风险动作仍逐项弹窗（is_high_risk 硬闸门不放宽）；紧急刹车 Ctrl+Alt+End。
        "auto_mode": "confirmed",
    },
    "reminders": {
        "enabled": True,
        "battery_enabled": True,
        "battery_threshold": 20,
        "disk_enabled": True,
        "disk_threshold_gb": 10,
        "check_interval_seconds": 60,
        "cooldown_minutes": 30,
        "daily_enabled": False,
        "daily_time": "09:00",
        "daily_message": "",
    },
    "background": {
        # 后台任务队列：到点只提醒，不自动执行；续跑已中断任务需显式开启。
        "enabled": True,
        "check_interval_seconds": 30,
        "grace_seconds": 3600,
        "missed_policy": "skip",
        "allow_resume": False,
        "max_tasks": 30,
    },
    "delegate": {
        # v0.21.1 按大哥指示简化：点名就派，不再要求工作目录白名单；
        # 未登记的 Agent 会从 PATH 自动发现；叫停走 delegate_stop 工具。
        "registry_path": "",
        "timeout_seconds": 120,
        "max_task_chars": 20000,
        # G5（v0.26.0）名册自维护定期提醒：默认关，只提示新增/失效，绝不自动入册。
        "roster_watch_enabled": False,
        "roster_watch_hours": 24,
    },
    "agent": {
        # v0.47.0：模型轮数（调用次数）与动作数分开计。旧键 max_steps /
        # max_actions_per_step 已停用——它们等于旧默认值 6 / 2，会把长任务卡在第 6 轮。
        # 轮数或动作数到顶：追加一轮只许文字的收尾，任务记「已中断」，不再整轮报错。
        "max_model_rounds": 24,
        "max_actions": 60,
        # 重复调用熔断：同一只读调用 / 同一动作相同参数反复失败，达到次数就不再执行。
        "repeat_readonly_limit": 4,
        "repeat_fail_limit": 3,
        # 轮内上下文压缩：只保留最近几张截图；最近多少条工具结果不折叠。
        "keep_recent_images": 1,
        "keep_recent_tools": 12,
        "readonly_retries": 2,
        "readonly_retry_delay": 0.4,
        "history_char_budget": 24000,
        # v0.76.0：按 provider 档位覆盖全局预算（key=provider 名，value=字符数）。
        # 未配置的 provider 落回 history_char_budget。示例：{"deepseek": 24000, "agnes": 18000}
        "history_char_budget_by_provider": {},
        "summary_after_messages": 20,
        "summary_after_chars": 6000,
        "summary_keep_recent": 12,
        "summary_max_messages": 60,
        "summary_max_chars": 2000,
    },
    "proactive": {
        # 主动提示默认关闭：只在剪贴板/拖文件这类事件上冒一句建议，不设定时器。
        "enabled": False,
        "clipboard": True,
        "file_drop": True,
        "cooldown_seconds": 90,
        "min_chars": 40,
        "max_chars": 3000,
        "max_per_hour": 20,
    },
    "bubble": {
        # v1.0.0 桌宠说话气泡：与 proactive 不同，这块是**定时轮询**的，
        # 但只在用户真的离开（空闲满 idle_seconds）时才允许开口，默认关闭。
        "enabled": False,
        "check_interval_seconds": 300,   # 5 分钟醒一次（只做判定，不说话）
        "idle_seconds": 600,             # 空闲满 10 分钟才算"人不在"
        "hourly_limit": 1,               # 一小时最多 1 条（严格模式）
        "kind_cooldown_minutes": 180,    # 同一来源 3 小时内不重复
        "quiet_start": "23:00",          # 夜间全静默
        "quiet_end": "08:00",
        # 来源顺序：便宜的在前，联网/模型调用在后。
        "sources": ["system", "greeting", "news", "ai"],
        "news_query": "今日热点新闻",
        "ai_enabled": False,             # AI 生成建议要花额度，单独开关
    },
}


def _deep_merge(base, override):
    """Recursively merge override into base, returning base."""
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def _read_key_map():
    """DPAPI 文件里存的是 {provider: key}；旧版单值自动视为 deepseek。"""
    if not os.path.exists(KEY_FILE):
        return {}
    try:
        import win32crypt

        with open(KEY_FILE, "rb") as f:
            blob = f.read()
        raw = win32crypt.CryptUnprotectData(blob, None, None, None, 0)[1].decode("utf-8").strip()
    except Exception:
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if str(v).strip()}
    except Exception:
        pass
    # 旧版本存的是单个 key 字符串，按 DeepSeek 处理
    return {"deepseek": raw}


def save_provider_key(provider, key):
    """按供应商保存 Key（同一个 DPAPI 文件里的映射，互不覆盖）。"""
    provider = str(provider or "deepseek").strip() or "deepseek"
    key = str(key or "").strip()
    mapping = _read_key_map()
    if key:
        mapping[provider] = key
    else:
        mapping.pop(provider, None)
    import win32crypt

    os.makedirs(APP_DATA_DIR, exist_ok=True)
    blob = win32crypt.CryptProtectData(
        json.dumps(mapping, ensure_ascii=False).encode("utf-8"),
        "AI-Desktop-Pet",
        None,
        None,
        None,
        0,
    )
    with open(KEY_FILE, "wb") as f:
        f.write(blob)
    return KEY_FILE


def provider_key(provider="deepseek"):
    """环境变量优先，其次 DPAPI 映射。"""
    env_name = providers.env_name(provider)
    if env_name:
        env = os.environ.get(env_name, "").strip()
        if env:
            return env
    return _read_key_map().get(str(provider or "deepseek"), "")


def _read_protected_key(provider="deepseek"):
    return provider_key(provider)


def save_protected_key(key, provider="deepseek"):
    """把 Key 用当前 Windows 账户加密后落盘（见 set_key.py）。"""
    return save_provider_key(provider, key)


def api_key_status(provider="deepseek"):
    """Return (source, state) without ever exposing the key itself."""
    provider = str(provider or "deepseek").strip() or "deepseek"
    env_name = providers.env_name(provider)
    if env_name:
        env = os.environ.get(env_name, "").strip()
        if env:
            return f"环境变量 {env_name}（优先）", "已配置"
    stored = provider_key(provider)
    if stored:
        return "Windows DPAPI 加密文件", f"已配置（{len(stored)} 字符）"
    return "未配置", "未配置"


def save(data):
    """Atomically persist config.json. API keys are never written here."""
    payload = copy.deepcopy(data if isinstance(data, dict) else {})
    ai = payload.setdefault("ai", {})
    if isinstance(ai, dict):
        ai["api_key"] = ""
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    temporary = CONFIG_PATH + ".tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(temporary, CONFIG_PATH)
    return CONFIG_PATH


def migrate_config(data):
    """Upgrade a loaded config in memory without dropping unknown keys.

    Missing fields are already supplied by ``DEFAULTS``; this records the
    schema version so a future migration can branch on it and so saving from
    Settings persists the upgraded shape.
    """
    payload = copy.deepcopy(data if isinstance(data, dict) else {})
    try:
        version = int(payload.get("schema_version", 0) or 0)
    except (TypeError, ValueError):
        version = 0
    if version < CONFIG_SCHEMA_VERSION:
        payload["schema_version"] = CONFIG_SCHEMA_VERSION
    return payload


def app_root():
    return APP_ROOT


def memory_db_path():
    return MEMORY_DB


def file_index_db_path():
    return FILE_INDEX_DB


def _apply_env_api_key(data):
    """按当前供应商取 Key：环境变量优先，其次 DPAPI 映射。"""
    ai = data.get("ai")
    if not isinstance(ai, dict):
        return data
    provider = str(ai.get("provider") or "deepseek").strip() or "deepseek"
    key = provider_key(provider)
    if key:
        ai["api_key"] = key
    return data


# v0.77.0：补 proactive（手改配置把它设成 null/字符串时也要归一化）。
# 提取成纯函数，便于测试直接验证归一化行为，不依赖 patch 全局路径造成测试污染。
_SECTION_KEYS = (
    "ai", "pet", "system", "permissions", "reminders",
    "background", "delegate", "agent", "proactive", "bubble", "mcp",
)


def _normalize_sections(merged):
    """A hand-edited config may set a section to null/string; keep callers simple."""
    for section in _SECTION_KEYS:
        if not isinstance(merged.get(section), dict):
            merged[section] = {}
    return merged


def load():
    path = CONFIG_PATH if os.path.exists(CONFIG_PATH) else EXAMPLE_PATH
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        data = {}
    merged = _deep_merge(copy.deepcopy(DEFAULTS), data)
    merged = _normalize_sections(merged)
    merged = migrate_config(merged)
    return _apply_env_api_key(merged)


def ensure_config():
    """首次运行时从示例生成真实配置文件（不覆盖已有）。"""
    if os.path.exists(CONFIG_PATH):
        return None
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    try:
        with open(EXAMPLE_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        json.loads(text)
    except (OSError, ValueError):
        text = json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n"
    temporary = CONFIG_PATH + ".tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(temporary, CONFIG_PATH)
    return CONFIG_PATH


def resource(rel_path):
    """把相对路径解析到只读资源根目录（源码目录或打包解压目录）。"""
    if os.path.isabs(rel_path):
        return rel_path
    return os.path.join(ROOT, rel_path)
