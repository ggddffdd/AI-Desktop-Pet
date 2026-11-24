"""全局热键：注册 Ctrl+Alt+Q，无论在哪个软件里按下都能唤起桌宠对话。

用 Windows 原生 RegisterHotKey，配合 Qt 的 nativeEvent 接收 WM_HOTKEY。
"""
try:
    import win32gui
    import win32con
    _WIN = True
except ImportError:
    _WIN = False

HOTKEY_ID = 1
SELECTION_HOTKEY_ID = 2
INTERRUPT_HOTKEY_ID = 3  # 紧急刹车：Ctrl+Alt+End 中断执行并撤销本批动作
MOD = None
VK = None
NAMED_KEYS = {
    "space": 0x20,
    "enter": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "end": 0x23,
}


def parse(hotkey_str):
    """把 'ctrl+alt+q' 解析成 (win32 修饰键, 虚拟键码)。"""
    parts = [p.strip().lower() for p in hotkey_str.split("+")]
    mod = 0
    vk = None
    for p in parts:
        if p in ("ctrl", "control"):
            mod |= win32con.MOD_CONTROL
        elif p == "alt":
            mod |= win32con.MOD_ALT
        elif p == "shift":
            mod |= win32con.MOD_SHIFT
        elif p == "win":
            mod |= win32con.MOD_WIN
        elif p in NAMED_KEYS:
            vk = NAMED_KEYS[p]
        elif len(p) == 1:
            vk = ord(p.upper())
    return mod, vk


def register(hwnd, hotkey_str, hotkey_id=HOTKEY_ID):
    """注册热键，返回 (是否成功, 消息)。

    先尝试注销残留（旧进程被强杀时热键可能没及时释放），再注册。
    1409 = 热键已注册，通常是上一次运行的残留，清理后即可恢复。
    """
    if not _WIN:
        return False, "仅支持 Windows"
    global MOD, VK
    try:
        MOD, VK = parse(hotkey_str)
        if VK is None:
            return False, "热键格式无效"
        h = int(hwnd)
        # 先清残留：注销本程序可能遗留的同名热键
        try:
            win32gui.UnregisterHotKey(h, hotkey_id)
        except Exception:
            pass
        try:
            win32gui.RegisterHotKey(h, hotkey_id, MOD, VK)
            return True, "已注册"
        except Exception as e:
            # 1409：再清一次后重试（应对时序残留）
            if "1409" in str(e) or "已注册" in str(e):
                try:
                    win32gui.UnregisterHotKey(h, hotkey_id)
                except Exception:
                    pass
                try:
                    win32gui.RegisterHotKey(h, hotkey_id, MOD, VK)
                    return True, "已注册（清理残留后）"
                except Exception as e2:
                    return False, str(e2)
            return False, str(e)
    except Exception as e:
        return False, str(e)


def register_with_fallback(hwnd, hotkey_str, fallback, hotkey_id=HOTKEY_ID):
    """Register the preferred hotkey, falling back when the system rejects it.

    Returns ``(used_hotkey, ok, info)``.  A failed preferred hotkey is not
    unregistered because RegisterHotKey is atomic, but callers must use the
    returned used_hotkey when displaying the shortcut.
    """
    ok, msg = register(hwnd, hotkey_str, hotkey_id)
    if ok:
        return hotkey_str, True, msg
    if fallback and fallback.lower() != hotkey_str.lower():
        fallback_ok, fallback_msg = register(hwnd, fallback, hotkey_id)
        if fallback_ok:
            return fallback, True, f"首选 {hotkey_str} 不可用（{msg}）；已改用 {fallback}"
        return hotkey_str, False, f"{hotkey_str}: {msg}；{fallback}: {fallback_msg}"
    return hotkey_str, False, msg


def unregister(hwnd, hotkey_id=HOTKEY_ID):
    if not _WIN:
        return
    try:
        win32gui.UnregisterHotKey(int(hwnd), hotkey_id)
    except Exception:
        pass


def is_windows_native_event(event_type):
    """Qt 在 Windows 上可能给 nativeEvent 传 QByteArray 形式的 windows_generic_MSG。"""
    name = ""
    if isinstance(event_type, (bytes, bytearray)):
        name = bytes(event_type).decode("ascii", "ignore")
    else:
        try:
            raw = event_type.data()
            if isinstance(raw, (bytes, bytearray)):
                name = bytes(raw).decode("ascii", "ignore")
        except Exception:
            pass
    if not name:
        name = str(event_type)
    return name in (
        "windows",
        "windows_generic_MSG",
        "windows_dispatcher_MSG",
    ) or "windows_generic_MSG" in name or "windows_dispatcher_MSG" in name


def is_hotkey_message(msg, hotkey_id=HOTKEY_ID):
    """判断一条 nativeEvent 消息是否是我们注册的某个热键。"""
    return _WIN and msg.message == win32con.WM_HOTKEY and msg.wParam == hotkey_id
