"""按需工具路由（v0.77.0）：按用户文本把工具集裁到相关领域，降固定 token 开销。

设计原则（安全第一）：
- 默认关闭（config.system.enable_tool_routing=False）：返回全量 TOOLS，行为与旧版一致。
- 保守判定：只有「明确命中恰好一个领域、且没有任何其他领域的弱信号」才裁剪；
  命中 0 个或 ≥2 个领域、文本过短、含多意图连接词 → 全量（宁可多带不可漏带）。
- 裁剪只影响模型「看得见的工具」，不影响 capabilities 的独立鉴权：模型即便凭记忆
  输出未列出的工具名，闸门照常校验，不会因裁剪放大权限。
- 核心工具（通用高频/计划/确认相关）永远保留，任何档都能干活。
"""
import re

from .prompts import TOOLS

# 按工具名前缀/明确清单划领域（单一来源：工具名字符串，不复制 description）
_CORE = frozenset({
    "get_system_status", "maintenance_checkup", "observe_screen",
    "get_active_window_text", "search_files", "search_content", "read_document",
    "clipboard_read", "list_start_menu_apps", "list_windows",
    "propose_plan", "open_app", "focus_app", "start_menu_open",
    "open_file", "open_website", "site_lookup", "web_search", "fetch_page",
    # v1.0.26：名字对不上时按读音找候选，任何领域都可能用到。
    "resolve_name",
    # v1.0.30：活动时间线是通用只读感知（「我今天都在干什么」）。
    "recent_activity",
    "delegate_cli", "delegate_gui", "delegate_stop", "list_agents",
    "agent_register", "agent_scan", "remember_fact", "recall_fact", "confirm_fact",
    # v0.95.0：项目记忆是通用能力（和事实记忆同类），不属于某个具体领域。
    "list_projects", "remember_project",
})

_DOMAINS = {
    "mail": frozenset({
        "list_mails", "read_mail", "send_mail",
    }),
    "calendar": frozenset({
        "list_calendars", "list_calendar_events", "create_calendar_event",
        "delete_calendar_event",
    }),
    "browser": frozenset({
        "browser_navigate", "browser_read", "browser_click", "browser_fill",
        "bsk_navigate", "bsk_read", "bsk_click", "bsk_fill",
        # v0.95.0：会话生命周期管理也属于浏览器领域，之前漏归类。
        "bsk_session_start", "bsk_session_stop",
    }),
    "uia": frozenset({
        "read_ui_tree", "ui_read_control", "diagnose_uia", "ui_click",
        "ui_select", "ui_fill", "mouse_click", "mouse_scroll", "mouse_drag",
        "mouse_double_click", "mouse_right_click", "send_hotkey",
        "click_text_in_window", "find_text_on_screen",
        "open_chat_conversation", "search_chat_conversation",
        "app_profile", "window_control", "clipboard_write",
        "clipboard_write_files", "type_text",
    }),
    "file": frozenset({
        "create_text_file", "append_text_file", "overwrite_text_file",
        "make_dir", "copy_file", "move_path", "delete_path",
        "xlsx_write_cells", "docx_write_text",
        "create_docx", "create_xlsx", "create_pptx", "create_pdf",  # v0.84.0
    }),
    "system": frozenset({
        "clean_temp_files", "end_process", "toggle_startup", "rebuild_index",
        "network_repair", "network_diagnose", "sfc_scan", "dism_scan",
        "firewall_rule_lookup", "set_power_plan", "restart_service",
        "edit_hosts", "empty_recycle_bin", "adjust_volume", "media_control",
        "open_settings",
        # v0.95.0：故障排查/系统诊断只读工具之前完全未归类，命中"系统/故障"
        # 类关键词时始终只能全量兜底，享受不到裁剪——补齐姊妹工具同类归类。
        "analyze_blue_screen", "get_boot_time_report", "get_device_driver_status",
        "get_power_plan_report", "get_recent_fault_events", "get_service_status",
        "get_startup_entries", "get_top_processes", "scan_temp_cleanup",
        "set_volume", "view_hosts",
    }),
}

# 领域关键词（本地规则，零延迟；中文优先，英文兜底）
_DOMAIN_KEYWORDS = {
    "mail": ("邮件", "邮箱", "收件", "发信", "qq邮箱", "mail", "inbox"),
    "calendar": ("日程", "日历", "会议", "安排", "calendar", "event"),
    "browser": ("网页", "浏览器", "edge", "网站", "网址", "browser", "web"),
    "uia": ("窗口", "按钮", "控件", "点击", "填写", "微信", "qq", "软件界面",
            "click", "ui", "screen"),
    "file": ("文件", "文档", "excel", "word", "表格", "文件夹", "写入", "新建文档",
             "ppt", "演示", "幻灯片", "pdf", "创建文件",
             "file", "docx", "xlsx", "pptx"),
    "system": ("系统", "网络", "磁盘", "进程", "启动项", "电源", "防火墙", "体检",
               "修复", "system", "disk", "network"),
}

# 多意图/模糊信号：出现这些连接词就不裁剪（一句话里可能先查邮件再改日程）
_MULTI_HINT = re.compile(r"然后|再|接着|同时|以及|并且|之后|另外|先后|还要|和.*一起|;|；")
# 过短文本（<4 字）信息量不足，一律全量
_MIN_ROUTE_CHARS = 4


def _tool_names():
    return [(t.get("function") or {}).get("name", "") for t in TOOLS]


def _match_domains(text):
    lowered = str(text or "").lower()
    hits = set()
    for domain, keywords in _DOMAIN_KEYWORDS.items():
        if any(k in lowered for k in keywords):
            hits.add(domain)
    return hits


def select_tools(config, user_text):
    """按配置与本轮文本返回工具集：默认/模糊 → 全量 TOOLS；单一领域 → 核心+该域。

    仅当 config.system.enable_tool_routing=True 且文本明确命中恰好一个领域、
    无多意图连接词、长度足够时才裁剪；其余一律全量（安全兜底）。
    """
    system_cfg = (config or {}).get("system", {}) or {}
    if not system_cfg.get("enable_tool_routing", False):
        return TOOLS
    text = str(user_text or "").strip()
    if len(text) < _MIN_ROUTE_CHARS or _MULTI_HINT.search(text):
        return TOOLS
    hits = _match_domains(text)
    if len(hits) != 1:
        return TOOLS
    domain = next(iter(hits))
    keep = _CORE | _DOMAINS[domain]
    selected = [t for t in TOOLS if (t.get("function") or {}).get("name", "") in keep]
    # 兜底：若裁剪后反而空（领域名对不上工具），返回全量
    return selected or TOOLS
