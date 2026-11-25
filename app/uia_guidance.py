"""UI Automation 控件类型与诊断提示（纯函数，无 Qt / 无 pywinauto）。

L2 逐类放量用到的两个独立关注点都放在这里：
1. 控件类型白名单：选择/填写/读取各只允许自己那一类控件，防止定位漂移后点错东西；
2. UIA 不可用时的用户提示路径：说清"没做动作"，并给出可执行的四条退路，
   绝不静默降级成坐标乱点，也不把截图冒充验证。
"""
from collections import Counter

# pywinauto / UIA 的 ControlType 名称（大小写不敏感比对）。
SELECT_TYPES = frozenset({
    "MenuItem", "TreeItem", "DataItem", "ListItem", "TabItem",
    "ComboBoxItem", "ListItem", "CheckBox", "RadioButton",
})
FILL_TYPES = frozenset({"Edit", "Document", "ComboBox"})
READ_TYPES = frozenset({
    "Text", "Edit", "Document", "ComboBox", "MenuItem", "TreeItem",
    "DataItem", "ListItem", "TabItem", "CheckBox", "RadioButton",
    "HeaderItem", "Hyperlink", "Button",
})
CLICK_TYPES = frozenset({
    "Button", "MenuItem", "TreeItem", "DataItem", "ListItem", "TabItem",
    "CheckBox", "RadioButton", "ComboBox", "Hyperlink", "ToolBar",
})

# 这些进程的自绘界面常见 UIA 树残缺（Electron/Chromium/部分新版客户端）。
_ELECTRON_PROCESSES = frozenset({
    "electron.exe", "msedge.exe", "chrome.exe", "chromium.exe",
    "code.exe", "workbuddy.exe", "jianyingpro.exe", "obsidian.exe",
    "discord.exe", "slack.exe", "notion.exe", "feishu.exe",
    "dingtalk.exe", "wechat.exe", "qq.exe",
})


def normalize_type(value):
    """把控件类型写成规范名；未知/空值返回空串。"""
    text = str(value or "").strip()
    for known in sorted(SELECT_TYPES | FILL_TYPES | READ_TYPES | CLICK_TYPES):
        if text.casefold() == known.casefold():
            return known
    return ""


def allowed_types(action):
    """返回该动作允许的控件类型集合；未知动作返回空集（fail closed）。"""
    return {
        "ui_select": SELECT_TYPES,
        "ui_fill": FILL_TYPES,
        "ui_read_control": READ_TYPES,
        "ui_click": CLICK_TYPES,
    }.get(str(action or ""), frozenset())


def type_allowed(action, control_type):
    """校验控件类型是否属于该动作的允许集合；空类型一律拒绝。"""
    allowed = allowed_types(action)
    normalized = normalize_type(control_type)
    return bool(allowed) and normalized in allowed


def is_electron_like(process):
    """进程名是否疑似 Electron/Chromium 自绘客户端。"""
    name = str(process or "").strip().casefold()
    if not name:
        return False
    if name in _ELECTRON_PROCESSES:
        return True
    return any(
        name.startswith(prefix) for prefix in ("electron", "chromium", "chrome")
    )


def suggestions(suspected_electron=False, empty_tree=False):
    """给用户看的退路清单（纯文本，UI 与对话共用）。"""
    items = []
    if suspected_electron:
        items.append(
            "这像是 Electron/Chromium 或自绘界面的客户端，控件树常常只有窗口外壳；"
            "这类应用不是小伴不支持，而是系统没把内部按钮暴露出来。"
        )
    if empty_tree:
        items.append(
            "这次连可读控件都没拿到，可能要先把目标窗口切到前台并重开一次。"
        )
    items.extend([
        "本次没有执行任何点击/填写，文件和设置都没被改动。",
        "可尝试：① 若应用自带“辅助功能/无障碍”开关，打开后重开窗口再试；"
        "② 用它自己的菜单或快捷键完成同一步（我可以发快捷键，仍要你确认）；"
        "③ 我截图给你看、你手动点这一步；"
        "④ 确需自动点击时，到“设置 → 权限”开试验档坐标点击"
        "（分辨率或主题一变就可能点错，风险自负）。",
        "截图只作留证，不算验证成功；只有应用里能读出的文字变化才算数。",
    ])
    return items


def guidance_text(suspected_electron=False, empty_tree=False):
    return "\n".join(f"- {item}" for item in suggestions(suspected_electron, empty_tree))


def unavailable_message(stage, process=None, detail=None, empty_tree=False):
    """UIA 读取失败时抛给用户的完整提示（含可操作退路）。"""
    suspected = is_electron_like(process)
    reason = str(detail or "").strip() or "目标应用没有提供可用的 UI Automation 接口"
    stage_text = {
        "read": "读取控件树",
        "click": "点击控件",
        "fill": "填写控件",
        "select": "选择菜单/树/表格项",
    }.get(str(stage or ""), "操作控件")
    return (
        f"{stage_text}失败：{reason}。"
        "没有静默改用坐标点击，也没有执行任何动作；请手动操作或按下面提示处理。\n"
        + guidance_text(suspected, empty_tree)
    )


def diagnose(process, control_count, control_types=None, truncated=False, error=None):
    """把一次真扫描整理成可回报给模型/用户的诊断结论。"""
    count = max(0, int(control_count or 0))
    types = Counter(
        normalize_type(item) or str(item or "Unknown")
        for item in (control_types or [])
    )
    suspected = is_electron_like(process)
    available = error is None and count > 0
    empty_tree = error is None and count == 0
    if error:
        reason = f"控件树读取失败：{error}"
    elif empty_tree:
        reason = "窗口存在，但没有读到任何 UIA 控件"
    elif count <= 3:
        reason = "只读到极少控件，控件树可能不完整"
    else:
        reason = f"读到 {count} 个控件，UIA 可用"
    if truncated:
        reason += "（超过 300 个，已截断）"
    return {
        "process": str(process or ""),
        "available": available,
        "control_count": count,
        "control_types": dict(types.most_common(20)),
        "truncated": bool(truncated),
        "suspected_electron": suspected,
        "reason": reason,
        "suggestions": suggestions(suspected, empty_tree or bool(error)),
    }
