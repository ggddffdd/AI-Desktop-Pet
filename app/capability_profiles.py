# -*- coding: utf-8 -*-
"""三档能力档案（v1.0.28）：新用户首次启动时选一次，决定「小伴能直接做多少事」。

背景：出厂默认把「点击/选择/填写/快捷键」这些写操作全关着，新用户第一句话让它
「打开记事本」还算顺，但让它「在软件里点一下」就一路报权限不允许，看着像不会干
活。这里给三个档位，向导里选一次就能用起来；**现有安装不受影响**——档案只在
首次向导里应用，平时一切仍以设置页为准。

- 仅问答：不开语音输入，不开任何软件操作写权限。
- 助手（推荐）：开语音输入；点击/选择/填写/快捷键逐项确认；坐标点击和 GUI 派单仍关。
- 全能：在助手基础上再开坐标点击和 GUI 派单，仍逐项确认。

三档都**不碰**受管浏览器、已登录浏览器、一次批准整条流水线、邮箱与日历——这些
只能去设置页手动开。高风险动作逐项确认、密码/验证码不读不填等规则也不因档案放宽。

纯函数、无 Qt：向导和测试都直接调用；返回新配置，不改入参。
"""
import copy

VOICE_INPUT = "enable_voice_input"
PERMISSION_KEYS = (
    "allow_send_hotkey",
    "allow_ui_click",
    "allow_ui_select",
    "allow_ui_fill",
    "allow_mouse_click",
    "allow_delegate_gui",
)

# 档案永远不碰的权限：浏览器、整条流水线授权、邮箱日历。它们是「手动开」的高风险项。
NEVER_TOUCHED = (
    "allow_browser",
    "allow_browser_skill",
    "allow_all_once",
    "allow_qq_mail",
    "allow_send_mail",
    "allow_qq_calendar",
    "allow_calendar_event",
    "allow_calendar_event_delete",
)


class Profile:
    """一个档位：给用户看的说明 + 它实际改哪几个键。"""

    def __init__(self, key, label, summary, voice_input, ui_click, ui_select,
                 ui_fill, send_hotkey, mouse_click, delegate_gui):
        self.key = str(key)
        self.label = str(label)
        self.summary = str(summary)
        self.voice_input = bool(voice_input)
        self.ui_click = bool(ui_click)
        self.ui_select = bool(ui_select)
        self.ui_fill = bool(ui_fill)
        self.send_hotkey = bool(send_hotkey)
        self.mouse_click = bool(mouse_click)
        self.delegate_gui = bool(delegate_gui)

    def overrides(self):
        """这个档位要写进配置的值（permissions + system）。"""
        return {
            "system": {VOICE_INPUT: self.voice_input},
            "permissions": {
                "allow_send_hotkey": self.send_hotkey,
                "allow_ui_click": self.ui_click,
                "allow_ui_select": self.ui_select,
                "allow_ui_fill": self.ui_fill,
                "allow_mouse_click": self.mouse_click,
                "allow_delegate_gui": self.delegate_gui,
            },
        }

    def __repr__(self):  # pragma: no cover - 调试用
        return f"Profile({self.key!r}, {self.label!r})"


PROFILES = (
    Profile(
        "ask", "仅问答",
        "只聊天、查资料、读系统信息；不开口、不碰软件界面。最保守，之后可在设置里逐项打开。",
        voice_input=False, ui_click=False, ui_select=False, ui_fill=False,
        send_hotkey=False, mouse_click=False, delegate_gui=False,
    ),
    Profile(
        "assistant", "助手（推荐）",
        "可以用语音说话，能点按钮、选菜单、填输入框、发快捷键；每一步仍逐项确认。"
        "坐标点击和 GUI 派单先不开。",
        voice_input=True, ui_click=True, ui_select=True, ui_fill=True,
        send_hotkey=True, mouse_click=False, delegate_gui=False,
    ),
    Profile(
        "full", "全能",
        "在助手基础上再开坐标点击和 GUI 派单（打开软件并填词，停下等你人工发送）。"
        "仍逐项确认，密码与验证码永不读取或填写。",
        voice_input=True, ui_click=True, ui_select=True, ui_fill=True,
        send_hotkey=True, mouse_click=True, delegate_gui=True,
    ),
)

DEFAULT_PROFILE = "assistant"
_BY_KEY = {profile.key: profile for profile in PROFILES}


def get(key):
    """按 key 取档位；不认识的 key 返回 None（不猜、不回退到某个档）。"""
    return _BY_KEY.get(str(key or "").strip().lower())


def choices():
    """给向导下拉框用：[(key, label, summary)]，按 PROFILES 顺序。"""
    return [(profile.key, profile.label, profile.summary) for profile in PROFILES]


def overrides(key):
    """这个档位要写的键值；不认识的 key 抛 ValueError，避免向导写错档。"""
    profile = get(key)
    if profile is None:
        raise ValueError(f"没有这个能力档案：{key}")
    return profile.overrides()


def apply_to_config(config, key):
    """把档位套到一份配置上，返回新配置（不改入参）。

    只改 ``system.enable_voice_input`` 和 6 个软件操作权限；其余键原样保留，
    包括受管浏览器、一次批准整条流水线、邮箱日历和所有维护类权限。
    """
    profile = get(key)
    if profile is None:
        raise ValueError(f"没有这个能力档案：{key}")
    updated = copy.deepcopy(config if isinstance(config, dict) else {})
    system = updated.get("system")
    if not isinstance(system, dict):
        system = {}
        updated["system"] = system
    system[VOICE_INPUT] = profile.voice_input
    permissions = updated.get("permissions")
    if not isinstance(permissions, dict):
        permissions = {}
        updated["permissions"] = permissions
    permissions.update(profile.overrides()["permissions"])
    return updated


def guided_task(key):
    """向导结束后的引导任务：会动手的档位给一句可以立刻试的话；仅问答不给。

    不认识的档位直接报错——向导写错档不能被静默当成「仅问答」。
    """
    profile = get(key)
    if profile is None:
        raise ValueError(f"没有这个能力档案：{key}")
    if not (profile.ui_click or profile.voice_input):
        return ""
    return "打开记事本"
