"""Permission snapshot/diff helpers for the local audit trail.

Only the permission scope is normalized here.  Values are local configuration
metadata (allowlisted app keys, domains and booleans), never API keys or file
contents.  Keeping this separate from the settings UI makes the change record
testable without constructing a dialog.
"""
from . import actions


TOGGLE_LABELS = {
    "allow_open_file": "允许打开本地文件",
    "allow_file_write": "允许创建文件",
    "allow_temp_cleanup": "允许清理临时文件",
    "allow_browser": "允许操作独立 Edge 浏览器",
    "allow_clipboard": "允许读写剪贴板",
    "allow_start_menu_apps": "允许列出并启动开始菜单应用",
    "allow_window_control": "允许控制窗口",
    "allow_media_control": "允许控制媒体播放",
    "allow_end_process": "允许结束占用进程",
    "allow_toggle_startup": "允许禁用开机自启",
    "allow_network_repair": "允许修复网络",
    "allow_sfc_scan": "允许系统文件完整性检查",
    "allow_firewall_rule_lookup": "允许查询防火墙规则",
    "allow_set_power_plan": "允许切换电源计划",
    "allow_restart_service": "允许重启白名单服务",
    "allow_dism_scan": "允许 DISM 组件存储扫描",
    "allow_edit_hosts": "允许编辑 hosts 文件",
    "allow_empty_recycle_bin": "允许清空回收站",
    "allow_qq_mail": "允许访问 QQ 邮箱（查看邮件）",
    "allow_send_mail": "允许发送邮件",
    "allow_qq_calendar": "允许访问 QQ 邮箱日历（查看日程）",
    "allow_calendar_event": "允许新建日历日程",
    "allow_calendar_event_delete": "允许删除日历日程",
    "allow_rebuild_index": "允许重建文件索引",
    "allow_send_hotkey": "允许发送快捷键",
    "allow_read_ui_tree": "允许读取软件控件树",
    "allow_diagnose_uia": "允许诊断 UIA 可用性",
    "allow_ui_read_control": "允许读取单个控件文字",
    "allow_ui_click": "允许点击按钮类控件",
    "allow_ui_select": "允许选择菜单/树/表格项",
    "allow_ui_fill": "允许填写软件输入框",
    "allow_mouse_click": "允许坐标点击（试验档）",
    "ui_mode": "软件操作档位",
    "allow_all_once": "允许一次批准整条流水线",
    "allow_delegate_gui": "允许 GUI 半自动派单（打开+填词，人工发送）",
    # v0.77.0：补两处漏记开关（设置页可改、capabilities 据此鉴权，但审计未覆盖）
    "allow_browser_skill": "允许操作已登录浏览器（BrowserSkill）",
    "allow_delegate_cli": "允许派单给命令行 Agent",
    "allow_session_trust": "允许会话信任（重复确认后免问）",
    "trust_threshold": "会话免问确认次数",
    "auto_mode": "自动执行档位",
}


def _unique_strings(values, lower=False):
    if not isinstance(values, (list, tuple, set)):
        return []
    result = []
    seen = set()
    for value in values:
        text = str(value or "").strip()
        if lower:
            text = text.lower()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return sorted(result)


def _threshold(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return 3
    return max(1, min(99, value))


def snapshot(permissions):
    """Return a stable, serializable permission snapshot."""
    if not isinstance(permissions, dict):
        permissions = {}
    raw_apps = permissions.get("apps", list(actions.APPS))
    if not isinstance(raw_apps, (list, tuple, set)):
        raw_apps = list(actions.APPS)
    raw_domains = permissions.get("web_domains", [])
    if not isinstance(raw_domains, (list, tuple, set)):
        raw_domains = []
    return {
        "apps": _unique_strings(raw_apps, lower=True),
        "web_domains": _unique_strings(raw_domains, lower=True),
        "allow_open_file": bool(permissions.get("allow_open_file", True)),
        "allow_file_write": bool(permissions.get("allow_file_write", True)),
        "allow_temp_cleanup": bool(permissions.get("allow_temp_cleanup", True)),
        "allow_browser": bool(permissions.get("allow_browser", False)),
        "allow_clipboard": bool(permissions.get("allow_clipboard", True)),
        "allow_start_menu_apps": bool(permissions.get("allow_start_menu_apps", True)),
        "allow_window_control": bool(permissions.get("allow_window_control", True)),
        "allow_media_control": bool(permissions.get("allow_media_control", True)),
        "allow_end_process": bool(permissions.get("allow_end_process", False)),
        "allow_toggle_startup": bool(permissions.get("allow_toggle_startup", False)),
        "allow_network_repair": bool(permissions.get("allow_network_repair", False)),
        "allow_sfc_scan": bool(permissions.get("allow_sfc_scan", False)),
        "allow_firewall_rule_lookup": bool(permissions.get("allow_firewall_rule_lookup", False)),
        "allow_set_power_plan": bool(permissions.get("allow_set_power_plan", False)),
        "allow_restart_service": bool(permissions.get("allow_restart_service", False)),
        "allow_dism_scan": bool(permissions.get("allow_dism_scan", False)),
        "allow_edit_hosts": bool(permissions.get("allow_edit_hosts", False)),
        "allow_empty_recycle_bin": bool(permissions.get("allow_empty_recycle_bin", False)),
        "allow_qq_mail": bool(permissions.get("allow_qq_mail", False)),
        "allow_send_mail": bool(permissions.get("allow_send_mail", False)),
        "allow_qq_calendar": bool(permissions.get("allow_qq_calendar", False)),
        "allow_calendar_event": bool(permissions.get("allow_calendar_event", False)),
        "allow_calendar_event_delete": bool(permissions.get("allow_calendar_event_delete", False)),
        "allow_rebuild_index": bool(permissions.get("allow_rebuild_index", True)),
        "allow_send_hotkey": bool(permissions.get("allow_send_hotkey", False)),
        "allow_read_ui_tree": bool(permissions.get("allow_read_ui_tree", True)),
        "allow_diagnose_uia": bool(permissions.get("allow_diagnose_uia", True)),
        "allow_ui_read_control": bool(permissions.get("allow_ui_read_control", True)),
        "allow_ui_click": bool(permissions.get("allow_ui_click", False)),
        "allow_ui_select": bool(permissions.get("allow_ui_select", False)),
        "allow_ui_fill": bool(permissions.get("allow_ui_fill", False)),
        "allow_mouse_click": bool(permissions.get("allow_mouse_click", False)),
        "ui_mode": str(permissions.get("ui_mode", "confirmed") or "confirmed").strip().lower(),
        "allow_all_once": bool(permissions.get("allow_all_once", False)),
        "allow_delegate_gui": bool(permissions.get("allow_delegate_gui", False)),
        "allow_browser_skill": bool(permissions.get("allow_browser_skill", True)),
        "allow_delegate_cli": bool(permissions.get("allow_delegate_cli", True)),
        "allow_session_trust": bool(permissions.get("allow_session_trust", True)),
        "trust_threshold": _threshold(permissions.get("trust_threshold", 3)),
        "auto_mode": str(permissions.get("auto_mode", "confirmed") or "confirmed").strip().lower(),
    }


def _diff_list(label, old_values, new_values):
    added = sorted(set(new_values) - set(old_values))
    removed = sorted(set(old_values) - set(new_values))
    changes = []
    if added:
        changes.append(f"{label}新增：{', '.join(added)}")
    if removed:
        changes.append(f"{label}移除：{', '.join(removed)}")
    return changes


def diff(old_permissions, new_permissions):
    """Return human-readable permission changes, or an empty list."""
    old = snapshot(old_permissions)
    new = snapshot(new_permissions)
    changes = []
    changes.extend(_diff_list("应用", old["apps"], new["apps"]))
    changes.extend(_diff_list("网站", old["web_domains"], new["web_domains"]))
    for key, label in TOGGLE_LABELS.items():
        if key in ("ui_mode", "trust_threshold", "auto_mode"):
            if str(old[key]) != str(new[key]):
                changes.append(f"{label}：{new[key]}")
        elif bool(old[key]) != bool(new[key]):
            changes.append(f"{label}：{'开' if new[key] else '关'}")
    return changes


def format_change(changes, limit=2000):
    """Join a change list for storage in one audit detail field."""
    text = "；".join(str(item).strip() for item in changes if str(item).strip())
    return text[:limit]
