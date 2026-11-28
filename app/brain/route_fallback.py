"""失败后换路线提示（v0.57.0 阶段 1，纯函数）。

动作失败时不原样重试，而是按「接口 → 控件 → 快捷键 → 看屏幕 → 停下说明」往下降一级。
这里只给模型一句定向提示，由模型决定怎么换；代码不自动重放任何副作用。
"""

_UI = frozenset({"ui_click", "ui_select", "ui_fill", "send_hotkey"})
_SCREEN = frozenset({"mouse_click", "open_chat_conversation", "search_chat_conversation", "click_text_in_window"})
_APP = frozenset({"open_app", "focus_app", "start_menu_open", "window_control"})
_FILE = frozenset({
    "create_text_file", "append_text_file", "overwrite_text_file", "make_dir",
    "copy_file", "move_path", "delete_path", "xlsx_write_cells", "docx_write_text", "open_file",
})
_WEB_PREFIXES = ("browser_", "bsk_")

HINTS = {
    "ui": ("控件路径没走通：先用 observe_screen 或 find_text_on_screen 看画面、重新定位，"
           "必要时再改用 mouse_click；不要用原参数重试。"),
    "screen": ("看屏幕这一级也没走通：不要原样重试；先 observe_screen 核对当前画面；仍不行就停下，"
               "告诉用户卡在哪一步、需要他做什么。"),
    "app": ("先用 list_start_menu_apps 或 agent_scan 核对软件真实名字，已打开的用 window_control "
            "按标题激活；不要重复启动。"),
    "file": "先用 search_files 拿到真实路径再换参数重试；不要自己拼盘符或用户名。",
    "web": "先用 browser_read 读当前页面状态，再决定下一步；不要原样重试。",
    "default": "不要原样重试：换一种方式，或先用只读工具核对当前状态；都不行就停下说明卡点。",
}


def route_kind(name):
    name = str(name or "")
    if name in _UI:
        return "ui"
    if name in _SCREEN:
        return "screen"
    if name in _APP:
        return "app"
    if name in _FILE:
        return "file"
    if name.startswith(_WEB_PREFIXES) or name == "open_website":
        return "web"
    return "default"


def fallback_hint(name):
    """动作已批准但没成功时给模型的换路线提示。"""
    return HINTS[route_kind(name)]
