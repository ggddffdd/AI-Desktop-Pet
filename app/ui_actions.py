"""操作任意软件内部的能力引擎（Phase 3 · 短板①）。

能力按稳定/风险分三层开放：
- send_hotkey       L1 向"已绑定并确认的目标窗口"发送一个快捷键组合
- read_ui_tree      L1 只读：列出目标窗口的控件（type/name/autoid/矩形）
- diagnose_uia      L1 只读：诊断控件树可用性，UIA 残缺时给出四条用户退路
- ui_read_control   L1 只读：读取一个已定位控件的文字（树/表格项也能读）
- ui_click          L2 点击一个已定位的控件（按钮类）
- ui_fill           L2 向一个输入框写值（密码/验证码/支付控件一律拒绝）
- ui_select         L2 选择菜单项/树节点/表格行等，按控件类型白名单放行
- mouse_click       L3 坐标点击兜底（默认关闭，仅试验档）

所有动作注册进 CapabilityRegistry，复用同一套 validate / revalidate /
execute / verify 链路；确认、复核、审计、截图留证都由主程序统一处理。

安全护栏（默认守规矩，能力越大护栏越前置）：
1. 窗口四元指纹绑定：hwnd + pid + 进程名 + 标题；revalidate 逐项核对，
   窗口切换/标题变化即拒绝并回主线程重新确认（复用 focus_app 的 hwnd 经验）。
2. 危险快捷键黑名单：Alt+F4 / Win+R / Ctrl+Alt+Del / 任务管理器 / 关机类组合
   根本不注册为可执行动作，validate 阶段就拒绝。
3. 危险按钮词：含删除/发送/转账/付款/卸载/格式化等词的控件，强制逐项确认
   （由主程序 is_high_risk 驱动，这里在 validate 结果里打标记）。
4. 敏感输入拒绝：UIA IsPassword / 密码框 / 验证码 / 支付控件一律不填，
   并对控件名做关键词二次拦截（对齐 browser_fill 的两段式拒绝）。
5. UIA 树不完整（Electron/Chromium）时只报错，不静默降级到坐标乱点；
   diagnose_uia 会给出可执行的四条用户退路（辅助功能/快捷键/手动/试验档坐标）。
6. 动作后截图留证：内存 data URL（不落盘、不进模型请求），出事可回看。
7. L2 逐类放量：每类动作有自己的控件类型白名单，定位漂移或类型变化即拒绝；
   选择类只碰菜单/树/表格/列表项，填写类只碰 Edit/Document/ComboBox。

红区（不注册能力）：系统外壳/对话框/权限提示窗口、任务管理器、
注册表编辑器、命令行控制台、小伴自身窗口 —— 一律拒绝操作。
"""
import logging as _logging

# 与 main.py 共用同一 logger，写入 app.log（未启动 main 时无 handler，静默）。
_swallow_log = _logging.getLogger("ai_desktop_pet.swallowed")
import functools
import os
import time
from contextlib import contextmanager


@contextmanager
def _uia_context():
    """UIA 操作期间持有 COM 初始化，退出必配对释放（防长跑引用计数泄漏）。"""
    import pythoncom
    pythoncom.CoInitialize()
    try:
        yield
    finally:
        pythoncom.CoUninitialize()

try:
    import win32gui
    import win32process
    import win32con
    _WIN = True
except ImportError:  # pragma: no cover - 非 Windows 测试环境
    win32gui = None
    win32process = None
    win32con = None
    _WIN = False

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

from . import environment, frame_stability, ocr, screen_text, uia_guidance, coord_guard

# 可注入几何探针：测试用它替换真实 ctypes 采集；真机保持 None 走 coord_guard.win32_probe。
_coord_probe = None


def _geometry_available():
    """是否具备真实几何采集能力。测试里 win32gui 被换成假对象时不算真机。"""
    if not _WIN:
        return False
    return str(getattr(win32gui, "__name__", "")).lower() == "win32gui"


def _collect_geometry(hwnd):
    """采集几何：真机 fail closed；无真实 win32 的测试环境返回 None。"""
    if not _geometry_available():
        return None
    return coord_guard.collect(hwnd, probe=_coord_probe)

# ---- 危险动作黑名单 ------------------------------------------------------

# 快捷键黑名单：解析后的规范化组合（小写、排序、+ 连接）。
# 这些组合涉及关窗/运行/锁屏/任务管理器/系统键，一律拒绝，不给逐项确认的机会。
_BLOCKED_HOTKEYS = frozenset({
    "alt+f4",            # 关闭窗口
    "win+r",             # 运行对话框
    "win+l",             # 锁屏
    "ctrl+alt+delete",   # 安全选项/任务管理器
    "ctrl+shift+esc",    # 直接开任务管理器
    "alt+ctrl+delete",
    "delete+alt+ctrl",
    "win+d",             # 显示桌面（会切走所有窗口）
    "alt+tab",           # 切换窗口（破坏窗口绑定语义）
    "win+tab",
    "ctrl+alt+q",        # 小伴自己的唤起键，避免自触发
    "ctrl+alt+b",
})

# 危险按钮词：命中即强制逐项确认（主程序据此不批量放行）。
_DANGEROUS_WORDS = (
    "删除", "移除", "清空", "格式化", "卸载", "撤销删除",
    "转账", "付款", "支付", "确认支付", "汇款", "充值",
    "发送", "提交订单", "下单", "购买", "冻结", "注销",
    "delete", "remove", "format", "uninstall", "wipe",
    "pay", "transfer", "purchase", "send now", "submit order",
)

# 敏感输入控件名/标签关键词：命中即拒绝写入。
_SENSITIVE_WORDS = (
    "密码", "口令", "验证码", "动态码", "支付密码", "交易密码",
    "password", "passwd", "pwd", "pin", "captcha", "verification code",
    "otp", "安全码", "cvv", "信用卡号", "银行卡号",
)

# 红区窗口类名：系统外壳、对话框、权限提示，一律不操作。
_RED_ZONE_CLASSES = frozenset({
    "#32770",        # 通用对话框（含 UAC 权限提示、文件选择器）
    "Progman",       # 桌面
    "WorkerW",       # 桌面辅助窗口
    "Shell_TrayWnd", # 任务栏
    "ConsoleWindowClass",  # 命令行控制台
    "CASCADIA_HOSTING_WINDOW_CLASS",  # Windows 终端
})

# 红区进程名：任务管理器/注册表编辑器/小伴自身，一律不操作。
_RED_ZONE_PROCESSES = frozenset({
    "taskmgr.exe", "regedit.exe", "regedt32.exe",
    "ai-desktop-pet.exe", "ai_desktop_pet.exe",
    "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe",
    "windowsterminal.exe", "mmc.exe",
})

# 控件树遍历上限，防止大应用（Excel/IDE）卡死。
# _MAX_DEPTH 已停用（pywinauto 的 depth 过滤会漏深层控件并在部分元素上抛错），
# 保留常量只为历史配置/测试引用，不再传给 descendants()。
_MAX_CONTROLS = 300
_MAX_DEPTH = 10

_HOTKEY_ACTIONS = {"send_hotkey"}
_READ_ACTIONS = {"read_ui_tree", "find_text_on_screen"}
_UI_MUTATING = {"ui_click", "ui_fill", "ui_select", "mouse_click"}


# ---- 快捷键规范化 --------------------------------------------------------

def _normalize_hotkey(keys):
    """把 'Ctrl+Alt+S' / 'ctrl+alt+s' 规范成小写排序的连接串。"""
    if not isinstance(keys, str):
        raise ValueError("快捷键必须是字符串")
    parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
    if not parts:
        raise ValueError("快捷键不能为空")
    # 同义归一化
    aliases = {"control": "ctrl", "delete": "del", "esc": "escape", "win": "win", "windows": "win"}
    parts = [aliases.get(p, p) for p in parts]
    if len(set(parts)) != len(parts):
        raise ValueError("快捷键包含重复的修饰键")
    # 必须恰好一个主键
    modifiers = {"ctrl", "alt", "shift", "win"}
    main_keys = [p for p in parts if p not in modifiers]
    if len(main_keys) != 1:
        raise ValueError("快捷键必须包含且仅包含一个主键")
    main = main_keys[0]
    if len(main) != 1 and main not in {"del", "escape", "space", "enter", "tab",
                                        "f1", "f2", "f3", "f4", "f5", "f6", "f7",
                                        "f8", "f9", "f10", "f11", "f12", "home",
                                        "end", "pageup", "pagedown", "up", "down",
                                        "left", "right", "backspace"}:
        raise ValueError("快捷键主键无效")
    return "+".join(sorted(parts))


def _blocked_shortcut(keys):
    """判断快捷键是否在黑名单里。纯函数，便于改坏必红测试。

    黑名单用 ``win+r`` 这类可读写法，规范化时会排序成 ``r+win``，
    所以这里把两边都过一遍规范化再比，避免写法差异绕过闸门。
    """
    try:
        normalized = _normalize_hotkey(keys)
    except ValueError:
        return True  # 解析不了的按危险处理，fail closed
    for blocked in _BLOCKED_HOTKEYS:
        try:
            if _normalize_hotkey(blocked) == normalized:
                return True
        except ValueError:
            continue
    return False


# v0.44.0：键名 → pywinauto 真实按键序列。send_keys 只认它自己的语法：功能键必须
# 写成 {F5}、{ESC} 这样的花括号形式，直接传 "f5"/"escape" 会被当成普通字母逐个
# 打进窗口（真库 0.6.9 实测："F5" 敲出的是 f 和 5，"escape" 敲出六个字母）。
# Win 键组合没有可靠写法，一律拒绝。
_HOTKEY_WIN_REFUSED = (
    "暂不支持带 Win 键的快捷键（发不准，只会变成向窗口打字）；"
    "要打开资源管理器等请改用 open_app"
)
_HOTKEY_MODIFIER_TOKENS = (("ctrl", "^"), ("alt", "%"), ("shift", "+"))
_HOTKEY_MAIN_TOKENS = {
    "escape": "{ESC}", "del": "{DEL}", "space": "{SPACE}", "enter": "{ENTER}",
    "tab": "{TAB}", "backspace": "{BACKSPACE}", "home": "{HOME}", "end": "{END}",
    "pageup": "{PGUP}", "pagedown": "{PGDN}", "up": "{UP}", "down": "{DOWN}",
    "left": "{LEFT}", "right": "{RIGHT}",
}
# pywinauto 语法里的控制字符：不能当主键单独发送（"^" 是 Ctrl，"~" 是回车）。
_HOTKEY_FORBIDDEN_MAIN = frozenset("+^%~(){}")


def _hotkey_sequence(keys):
    """把快捷键写成 pywinauto 能正确执行的按键序列；发不了的组合一律拒绝。

    返回 ``(规范化串, 按键序列)``。
    """
    normalized = _normalize_hotkey(keys)
    parts = normalized.split("+")
    if "win" in parts:
        raise ValueError(_HOTKEY_WIN_REFUSED)
    sequence = "".join(token for name, token in _HOTKEY_MODIFIER_TOKENS if name in parts)
    main = [p for p in parts if p not in {"ctrl", "alt", "shift"}]
    if len(main) != 1:
        raise ValueError("快捷键必须包含且仅包含一个主键")
    key = main[0]
    if len(key) == 1:
        if key in _HOTKEY_FORBIDDEN_MAIN or not ("!" <= key <= "~"):
            raise ValueError("快捷键主键无效（功能键请写名称，如 F5、Escape）")
        sequence += key
    elif key in _HOTKEY_MAIN_TOKENS:
        sequence += _HOTKEY_MAIN_TOKENS[key]
    elif key[0] == "f" and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        sequence += "{" + key.upper() + "}"
    else:
        raise ValueError("快捷键主键无效")
    return normalized, sequence


def _ensure_foreground(hwnd, wait_seconds=1.5):
    """按键只能发给前台窗口：确认过的窗口不在前台就不发，绝不打到别的窗口。"""
    if not _WIN:
        raise RuntimeError("仅支持 Windows 软件操作")
    if win32gui.GetForegroundWindow() == hwnd:
        return
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass  # 切前台失败不致命，下面如实复核
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if win32gui.GetForegroundWindow() == hwnd:
            return
        time.sleep(0.05)
    raise ValueError("目标窗口不在前台，快捷键没有发送（请先切换到该窗口再试）")


def _looks_dangerous(label):
    """控件名/按钮文案是否含破坏性词。纯函数。"""
    text = str(label or "").lower()
    return any(word in text for word in _DANGEROUS_WORDS)


def _looks_sensitive(label):
    """控件名/标签是否像密码/验证码/支付输入。纯函数。"""
    text = str(label or "").lower()
    return any(word in text for word in _SENSITIVE_WORDS)


# ---- 窗口定位与四元指纹 --------------------------------------------------

def _window_fingerprint(hwnd):
    """返回窗口四元指纹 dict；不合法/红区窗口抛 ValueError。"""
    if not _WIN:
        raise RuntimeError("仅支持 Windows 软件操作")
    hwnd = int(hwnd or 0)
    if not hwnd or not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        raise ValueError("目标窗口已关闭或不可见")
    class_name = win32gui.GetClassName(hwnd)
    if class_name in _RED_ZONE_CLASSES:
        raise ValueError("不操作系统外壳、对话框、命令行或权限提示窗口")
    title = (win32gui.GetWindowText(hwnd) or "").strip()
    if not title:
        raise ValueError("目标窗口没有标题，无法绑定")
    _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
    if not pid:
        raise ValueError("无法获取目标窗口的进程")
    process_name = ""
    if psutil is not None:
        try:
            process_name = psutil.Process(pid).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            raise ValueError("无法识别目标窗口的进程")
    if process_name.lower() in _RED_ZONE_PROCESSES:
        raise ValueError("不操作任务管理器、注册表编辑器、命令行或本程序窗口")
    return {
        "hwnd": hwnd,
        "pid": int(pid),
        "process": process_name,
        "title": title[:300],
    }


def _find_window_by_title(title):
    """按标题精确匹配找一个可见顶层窗口，返回 hwnd 或 None。

    v0.92.0 修复：原来只取 EnumWindows 枚举到的第一个同标题窗口，没有做
    唯一性校验——与 v0.82.0 CHANGELOG 承诺的「精确匹配 + 唯一命中」矛盾，
    也和同版本姊妹实现 system_actions._find_window_by_exact_title（真的做了
    len(found)==1 校验）不一致。桌面存在多个同标题窗口时（多个资源管理器
    窗口、多个"无标题 - 记事本"等现实中常见的情况），这里被
    mouse_click/mouse_scroll/mouse_drag/mouse_double_click/mouse_right_click
    等坐标类高风险动作共用，选错窗口就是真实的误操作风险。找不到或有多个
    同名窗口统一返回 None，绝不猜——和姊妹实现保持一致的语义，调用方原有
    的 `if not hwnd: raise ValueError(...)` 判断不用改。
    """
    if not _WIN:
        return None
    wanted = str(title or "").strip()
    found = []

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            text = (win32gui.GetWindowText(hwnd) or "").strip()
            if text == wanted:
                found.append(hwnd)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(collect, None)
    return found[0] if len(found) == 1 else None


def _check_fingerprint(value):
    """revalidate 核心：四元指纹逐项核对，任一变化即拒绝。"""
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    hwnd = value.get("hwnd")
    if not hwnd:
        raise ValueError("确认数据缺少窗口句柄")
    current = _window_fingerprint(hwnd)
    for key in ("pid", "process", "title"):
        expected = value.get(key)
        if expected is not None and str(current.get(key)) != str(expected):
            raise ValueError(f"目标窗口已变化（{key}），请重新确认")
    return current


# ---- UIA 控件树 ----------------------------------------------------------

def _uia_window(hwnd, stage="read", process=None):
    """拿目标窗口的 UIA wrapper；失败抛错，绝不降级到坐标。

    错误里附带结构化用户退路（uia_guidance），让"不支持"变成"下一步怎么办"。
    调用方须在 ``with _uia_context()`` 内使用本函数及其返回的控件对象。
    """
    from pywinauto import Desktop

    desktop = Desktop(backend="uia")
    last_error = None
    for _ in range(3):
        try:
            return desktop.window(handle=int(hwnd)).wrapper_object()
        except Exception as exc:
            last_error = exc
            time.sleep(0.1)
    raise RuntimeError(uia_guidance.unavailable_message(
        stage, process=process, detail=last_error,
    )) from last_error


def _serialize_control(control, index):
    """把 UIA 控件转成可 JSON 化的摘要。"""
    element = control.element_info
    rect = getattr(element, "rectangle", None)
    box = None
    if rect is not None:
        try:
            box = {"left": int(rect.left), "top": int(rect.top),
                   "right": int(rect.right), "bottom": int(rect.bottom)}
        except Exception:
            box = None
    return {
        "index": index,
        "type": str(getattr(element, "control_type", "") or ""),
        "name": str(getattr(element, "name", "") or "")[:300],
        "auto_id": str(getattr(element, "automation_id", "") or "")[:200],
        "enabled": bool(getattr(element, "enabled", True)),
        "visible": bool(getattr(element, "visible", True)),
        "rect": box,
    }


def _descendants(window, hwnd, stage="read", process=None):
    """读控件树；不可用时抛带退路提示的错，绝不降级到坐标。

    不用 pywinauto 的 ``depth=`` 参数：它在部分 UIA 元素上会抛
    ``'NoneType' object has no attribute 'has_depth'``，还会把深层控件过滤掉
    （真机资源管理器只剩 7 个顶层控件）。descendants() 本身就是全量遍历，
    深度参数不省时间；这里改为全量取回后由调用方按 _MAX_CONTROLS 截断。
    """
    try:
        return window.descendants()[:_MAX_CONTROLS * 4]
    except Exception as exc:
        raise RuntimeError(uia_guidance.unavailable_message(
            stage, process=process, detail=f"控件树无法读取：{exc}",
            empty_tree=True,
        )) from exc


def _find_control(hwnd, locator, expected_action=None, process=None):
    """按 auto_id / name / index 定位一个控件，返回 (wrapper, 摘要)。

    expected_action 给出时按类型白名单校验；locator.control_type 给出时，
    期望类型与实际类型都要对上，定位漂移即拒绝。
    Electron/UIA 树不可用抛错，不返回坐标兜底。
    """
    stage = expected_action or "read"
    window = _uia_window(hwnd, stage=stage, process=process)
    controls = _descendants(window, hwnd, stage=stage, process=process)
    if not controls:
        raise RuntimeError(uia_guidance.unavailable_message(
            stage, process=process, detail="窗口没有可读控件", empty_tree=True,
        ))

    requested_raw = (locator or {}).get("control_type")
    requested = uia_guidance.normalize_type(requested_raw)
    if requested_raw and not requested:
        raise ValueError("控件类型无效，请先用 diagnose_uia 或 read_ui_tree 读取真实类型")
    if requested and expected_action and not uia_guidance.type_allowed(expected_action, requested):
        raise ValueError(
            f"控件类型 {requested} 不允许用于 {expected_action}，拒绝执行"
        )

    def _checked(control, index):
        summary = _serialize_control(control, index)
        actual = uia_guidance.normalize_type(summary.get("type"))
        if requested and actual != requested:
            raise ValueError(
                f"目标控件类型已变化（期望 {requested}，实际 {actual or '未知'}），"
                "请重新读取控件树确认"
            )
        # ui_select 是新放量能力：即使模型没写 control_type，也要挡住按钮/输入框。
        if expected_action == "ui_select" and not uia_guidance.type_allowed(
            expected_action, summary.get("type")
        ):
            raise ValueError(
                f"目标控件类型 {summary.get('type') or '未知'} 不属于可选择项"
                "（菜单/树/表格/列表），拒绝执行"
            )
        return control, summary

    key = str(locator.get("auto_id") or "").strip()
    name = str(locator.get("name") or "").strip()
    index = locator.get("index")
    if key:
        for control in controls:
            try:
                if str(control.element_info.automation_id or "").strip() == key:
                    return _checked(control, -1)
            except ValueError:
                raise
            except Exception:
                continue
        raise ValueError(f"找不到 auto_id 为 {key!r} 的控件，未执行任何操作")
    if name:
        for control in controls:
            try:
                if str(control.element_info.name or "").strip() == name:
                    return _checked(control, -1)
            except ValueError:
                raise
            except Exception:
                continue
        raise ValueError(f"找不到名称为 {name!r} 的控件，未执行任何操作")
    if isinstance(index, int) and 0 <= index < len(controls):
        return _checked(controls[index], index)
    raise ValueError("控件定位需要 auto_id、name 或有效 index 之一")


def _value_pattern(control):
    """兼容 pywinauto 两代接口：iface_value 可能是属性，也可能是方法。"""
    raw = getattr(control, "iface_value", None)
    if raw is None:
        return None
    try:
        return raw() if callable(raw) else raw
    except Exception:
        return None


def _invoke_pattern(control):
    """兼容 pywinauto 两代接口：iface_invoke 可能是属性，也可能是方法。

    控件不支持 InvokePattern 时返回 None（调用方据此回退 click_input）。

    注意：不能只靠 ``getattr(control, "iface_invoke", None)``——getattr 的默认值
    只吸收 AttributeError，而 pywinauto 对不支持该 pattern 的控件抛的是
    ``NoPatternInterfaceError``（真机实测计算器 37 个可点控件里有 1 个如此）。
    不吸收这个异常会让不支持 Invoke 的控件直接报错崩溃，而不是回退 click_input。
    """
    try:
        raw = getattr(control, "iface_invoke", None)
    except Exception:
        return None
    if raw is None:
        return None
    try:
        pattern = raw() if callable(raw) else raw
    except Exception:
        return None
    if pattern is None:
        return None
    try:
        if not hasattr(pattern, "Invoke"):
            return None
    except Exception:
        return None
    return pattern


def _activate_control(control, action_label):
    """激活一个已定位的控件，返回实际使用的方式。

    v1.0.13 无感化：优先 InvokePattern.Invoke()——它直接触发控件默认动作，
    **不移动真实鼠标光标**，用户正在用的鼠标不会被拉走（真机实测：click_input
    会把光标从 (873,1173) 拉到 (406,601)，Invoke 光标不动）。

    控件不支持 Invoke、或 Invoke 调用失败时，回退 click_input()（真实点击），
    并把回退原因记进 _swallow_log，便于排查为何走了回退路径。

    注意：Invoke 不能消除焦点抢占——目标应用被触发时通常会自己激活到前台，
    这是 Windows 应用自身行为（真机实测绕过 pywinauto 直接调
    iface_invoke.Invoke() 仍会自激活），不是本项目能修的。
    """
    pattern = _invoke_pattern(control)
    if pattern is not None:
        try:
            pattern.Invoke()
            return "invoke"
        except Exception:
            _swallow_log.warning(
                "ui_actions._activate_control: InvokePattern.Invoke failed, "
                "falling back to click_input (action=%s)", action_label, exc_info=True,
            )
    try:
        control.click_input()
    except Exception as exc:
        raise RuntimeError(f"{action_label}控件失败：{exc}") from exc
    return "click_input"


def _read_control_text(control):
    """读控件当前文字：Edit/地址栏的 name 常是标签，真实值在 ValuePattern。"""
    text = ""
    pattern = _value_pattern(control)
    if pattern is not None:
        try:
            text = str(getattr(pattern, "CurrentValue", "") or "")
        except Exception:
            pass
    if not text:
        try:
            text = str(control.element_info.name or "")
        except Exception:
            pass
    return text


def _is_password_control(control):
    """判断控件是否为密码/敏感输入框。UIA IsPassword + 控件名二次拦截。"""
    try:
        element = control.element_info
        if getattr(element, "control_type", "") == "Edit" and getattr(element, "is_password", False):
            return True
    except Exception:
        pass
    try:
        if _looks_sensitive(getattr(control.element_info, "name", "")):
            return True
    except Exception:
        pass
    return False


# ---- 截图留证 ------------------------------------------------------------

def _capture_baseline(hwnd):
    """动作前基线（只读、不落盘）。失败返回 None，绝不阻断动作。

    连抓两帧：如果**动作前**两帧就已经不同，说明窗口本身在动（视频播放、
    加载动画、轮播图）。这类窗口动作后等"画面静下来"必然超时，实测抖音
    播放时 1.2 秒抓了 8 帧仍不稳定——所以记下 ``dynamic``，动作后不再白等。

    返回 ``{"frame": str, "dynamic": bool}``。
    """
    try:
        first = environment._capture_window_data_url(hwnd)
        second = environment._capture_window_data_url(hwnd)
    except Exception:
        return None
    return {
        "frame": first,
        "dynamic": not frame_stability.frames_identical(first, second),
    }


def _capture_evidence(hwnd, baseline=None):
    """动作后截目标窗口，返回内存 data URL；失败不阻断动作，只记录原因。

    v1.0.15：不再「点完立刻拍」——先等画面稳定（连续两帧像素一致）再取帧，
    避免拍到界面还没刷新的中间态。超时也照常返回最后一帧并如实标
    ``stable=False``，**绝不卡死动作**。

    ``baseline`` 是 ``_capture_baseline()`` 的返回值（dict）或 None：
    - 有基线 → 顺带报 ``screen_changed`` / ``changed_ratio``；
    - 基线标了 ``dynamic`` → 窗口本身在动，**不再白等稳定**，只抓一帧；
    - ``screen_changed_reliable`` 如实说明这个信号能不能用来判断动作生效：
      画面没静下来时前后差异没有信息量（动态画面恒为 True），绝不假装可靠。
    """
    baseline_frame = None
    dynamic = False
    if isinstance(baseline, dict):
        baseline_frame = baseline.get("frame")
        dynamic = bool(baseline.get("dynamic"))
    try:
        if dynamic:
            waited = {
                "ok": True,
                "frame": environment._capture_window_data_url(hwnd),
                "stable": False,
                "frames": 1,
                "waited_ms": 0,
                "error": None,
            }
        else:
            waited = frame_stability.wait_for_stable(
                lambda: environment._capture_window_data_url(hwnd))
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    if not waited.get("ok"):
        return {"ok": False, "reason": str(waited.get("error") or "截图失败")}
    evidence = {
        "ok": True,
        "image": waited["frame"],
        "stable": bool(waited.get("stable")),
        "frames": int(waited.get("frames") or 0),
        "waited_ms": int(waited.get("waited_ms") or 0),
    }
    if dynamic:
        evidence["dynamic_window"] = True
    if baseline_frame:
        diff = frame_stability.compare_frames(baseline_frame, waited["frame"])
        evidence["screen_changed"] = diff["screen_changed"]
        evidence["changed_ratio"] = diff["changed_ratio"]
        # 画面没静下来（或尺寸变了算不出占比）时，这个差异不能用来判动作生效。
        evidence["screen_changed_reliable"] = bool(
            evidence["stable"] and diff["changed_ratio"] is not None)
        if diff.get("reason"):
            evidence["diff_note"] = diff["reason"]
    return evidence


# ---- validate 各动作 -----------------------------------------------------

def _validate_send_hotkey(arguments):
    args = arguments or {}
    keys = args.get("keys")
    if _blocked_shortcut(keys):
        raise ValueError("该快捷键组合涉及关闭窗口/运行/锁屏/任务管理器等危险操作，已拒绝")
    # v0.44.0：确认阶段就验一遍发得出去（Win 组合、非法主键在这里拒绝）。
    normalized, _sequence = _hotkey_sequence(keys)
    window = str(args.get("window") or "").strip()
    title = str(args.get("title") or "").strip()
    if not window and not title:
        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")
    hwnd = _find_window_by_title(title or window)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")
    fp = _window_fingerprint(hwnd)
    # 快捷键默认给逐项确认；危险词标记由主程序 is_high_risk 处理，这里附带说明。
    return (
        f"向窗口【{fp['title']}】({fp['process']}) 发送快捷键 {keys}",
        {"keys": keys, "normalized": normalized, **fp},
    )


def _validate_read_ui_tree(arguments):
    args = arguments or {}
    title = str(args.get("title") or "").strip()
    hwnd = args.get("hwnd")
    if hwnd:
        fp = _window_fingerprint(hwnd)
    elif title:
        # 按标题精确匹配窗口（与 ui_click/ui_fill 同一约定）
        hwnd = _find_window_by_title(title)
        if not hwnd:
            raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")
        fp = _window_fingerprint(hwnd)
    else:
        if not _WIN:
            raise RuntimeError("仅支持 Windows 软件操作")
        hwnd = win32gui.GetForegroundWindow()
        fp = _window_fingerprint(hwnd)
        if psutil is not None:
            own = os.getpid()
            try:
                _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid == own:
                    raise ValueError("当前前台是小伴窗口，请先切换到目标应用")
            except Exception:
                pass
    if not title:
        title = fp["title"]
    return (
        f"读取窗口【{fp['title']}】({fp['process']}) 的 UI 控件树（只读）",
        {**fp},
    )


def _validate_diagnose_uia(arguments):
    """诊断只读，复用 read_ui_tree 的窗口定位与指纹逻辑。"""
    label, value = _validate_read_ui_tree(arguments)
    return (label.replace("读取", "诊断") + "的 UIA 可用性（只读）", value)


def _validate_find_text(arguments):
    """v0.50.0：在指定窗口画面里按文字识别找一段文字。只读，不点击、不输入。"""
    args = arguments if isinstance(arguments, dict) else {}
    title = str(args.get("title") or "").strip()
    if not title:
        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")
    fp = _window_fingerprint(hwnd)
    name = screen_text.validate_target_name(args.get("text"))
    region = str(args.get("region") or "full")
    screen_text.relative_region((0, 0, 1, 1), region)
    return (
        f"在窗口【{fp['title']}]({fp['process']}) 的画面里查找文字「{name}」（只读：截图识别，不点击、不输入）",
        {**fp, "text": name, "region": region},
    )


def _validate_open_chat_conversation(arguments):
    """v0.51.0：打开 IM 里的某个会话。会话名从左侧会话列找，唯一命中才点。

    坐标在 execute 阶段现场扫描得出（确认→执行间画面可能变），这里只绑窗口与名称。
    只打开会话，不输入、不发送——确认框把这一点写明。
    """
    args = arguments if isinstance(arguments, dict) else {}
    title = str(args.get("title") or "").strip()
    if not title:
        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")
    fp = _window_fingerprint(hwnd)
    name = screen_text.validate_target_name(args.get("name"))
    return (
        f"在窗口【{fp['title']}]({fp['process']}) 的左侧会话列表里找到并打开「{name}」"
        f"（只在会话列找、唯一命中才点开；只打开会话，不输入、不发送任何消息）",
        {**fp, "name": name},
    )


def _validate_search_chat_conversation(arguments):
    """v0.61.0：搜索并打开不在当前可见会话列表里的会话。

    与 open_chat_conversation 的区别：那个只在当前会话列（含自动滚动）里找；
    这个先点搜索框、粘贴关键词、再从搜索结果里找唯一命中——覆盖"没聊过几次、
    不在列表前列"的联系人/群/公众号。

    关键词通过剪贴板写入 + Ctrl+V 粘贴（复用发文字 recipe 的既有模式），不逐字
    模拟键盘输入；搜索框坐标在 execute 阶段现场定位（找"搜索"占位文字），
    这里只绑窗口与关键词。只搜索并打开唯一结果，不输入、不发送任何消息。
    """
    args = arguments if isinstance(arguments, dict) else {}
    title = str(args.get("title") or "").strip()
    if not title:
        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")
    fp = _window_fingerprint(hwnd)
    name = screen_text.validate_target_name(args.get("name"))
    return (
        f"在窗口【{fp['title']}]({fp['process']}) 里点搜索框、输入「{name}」并在搜索结果中"
        f"唯一命中才打开（只搜索并打开会话，不输入、不发送任何消息）",
        {**fp, "name": name},
    )


def _validate_click_text_in_window(arguments):
    """v0.62.0：看图点字一步式——绑定窗口与文字，危险词直接拒绝。

    坐标不进参数，也不在确认数据里：执行阶段现场截图 OCR 得出唯一命中中心点。
    这里只绑窗口/文字/区域/点后期望文字，确认框写明「唯一命中才点、点后复扫核对」。
    """
    args = arguments if isinstance(arguments, dict) else {}
    title = str(args.get("title") or "").strip()
    if not title:
        raise ValueError("必须指定目标窗口标题（先用 read_ui_tree 或读前台窗口确认）")
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口，请先确认目标应用已打开")
    fp = _window_fingerprint(hwnd)
    name = screen_text.validate_target_name(args.get("text"))
    if _looks_dangerous(name):
        raise ValueError(
            f"拒绝点击「{name}」：文字含删除/发送/支付等高风险词，"
            "这类按钮请用控件操作并逐项确认，本一步式点字动作一律不点"
        )
    region = str(args.get("region") or "full")
    screen_text.relative_region((0, 0, 1, 1), region)
    expect = ""
    if args.get("expect_text") is not None:
        expect = screen_text.validate_target_name(args.get("expect_text"))
    label = (
        f"在窗口【{fp['title']}]({fp['process']}) 的画面里找到文字「{name}」并点击"
        f"（现场截图识别、唯一命中才点、坐标不来自模型；危险词已拒绝）"
    )
    if expect:
        label += f"；点后复扫期望出现「{expect}」，认不出就如实说未确认"
    else:
        label += "；点后复扫画面变化，无变化就说未确认"
    value = {**fp, "text": name, "region": region}
    if expect:
        value["expect_text"] = expect
    return label, value


def _validate_ui_read_control(arguments):
    args = arguments or {}
    locator = args.get("locator")
    if not isinstance(locator, dict) or not any(
        str(locator.get(k) or "").strip() for k in ("auto_id", "name")
    ) and not isinstance(locator.get("index"), int):
        raise ValueError("ui_read_control 需要 locator（auto_id / name / index）")
    if _looks_sensitive(str(locator.get("name") or "")):
        raise ValueError("拒绝读取密码/验证码/支付类输入框")
    control_type = str(locator.get("control_type") or "").strip()
    if control_type and not uia_guidance.type_allowed("ui_read_control", control_type):
        raise ValueError(f"控件类型 {control_type} 不允许用于只读控件读取")
    title = str(args.get("title") or "").strip()
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口")
    fp = _window_fingerprint(hwnd)
    return (
        f"读取窗口【{fp['title']}】的控件文字（只读）",
        {"locator": locator, **fp},
    )


def _validate_ui_click(arguments):
    args = arguments or {}
    locator = args.get("locator")
    if not isinstance(locator, dict) or not any(
        str(locator.get(k) or "").strip() for k in ("auto_id", "name")
    ) and not isinstance(locator.get("index"), int):
        raise ValueError("ui_click 需要 locator（auto_id / name / index）")
    control_type = str(locator.get("control_type") or "").strip()
    if control_type and not uia_guidance.type_allowed("ui_click", control_type):
        raise ValueError(f"控件类型 {control_type} 不允许用于按钮点击")
    title = str(args.get("title") or "").strip()
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口")
    fp = _window_fingerprint(hwnd)
    danger = _looks_dangerous(str(locator.get("name") or ""))
    suffix = "（含删除/发送/支付等危险词，将强制单独确认）" if danger else ""
    return (
        f"点击窗口【{fp['title']}】的控件 {locator} {suffix}".strip(),
        {"locator": locator, "dangerous": danger, **fp},
    )


def _validate_ui_select(arguments):
    args = arguments or {}
    locator = args.get("locator")
    if not isinstance(locator, dict) or not any(
        str(locator.get(k) or "").strip() for k in ("auto_id", "name")
    ) and not isinstance(locator.get("index"), int):
        raise ValueError("ui_select 需要 locator（auto_id / name / index）")
    control_type = str(locator.get("control_type") or "").strip()
    if control_type and not uia_guidance.type_allowed("ui_select", control_type):
        raise ValueError(
            f"控件类型 {control_type} 不允许用于 ui_select"
            "（仅菜单项/树节点/表格行/列表项/选项卡等选择型控件）"
        )
    if _looks_sensitive(str(locator.get("name") or "")):
        raise ValueError("拒绝选择密码/验证码/支付类控件")
    title = str(args.get("title") or "").strip()
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口")
    fp = _window_fingerprint(hwnd)
    danger = _looks_dangerous(str(locator.get("name") or ""))
    suffix = "（含删除/发送/支付等危险词，将强制单独确认）" if danger else ""
    return (
        f"在窗口【{fp['title']}】选择 {locator} {suffix}".strip(),
        {"locator": locator, "dangerous": danger, **fp},
    )


def _validate_ui_fill(arguments):
    args = arguments or {}
    value = args.get("value")
    if not isinstance(value, str) or not value:
        raise ValueError("ui_fill 需要提供要填写的文本 value")
    if len(value) > 20000:
        raise ValueError("填写的文本过长（上限 20000 字符）")
    locator = args.get("locator")
    if not isinstance(locator, dict):
        raise ValueError("ui_fill 需要 locator（auto_id / name / index）")
    control_type = str(locator.get("control_type") or "").strip()
    if control_type and not uia_guidance.type_allowed("ui_fill", control_type):
        raise ValueError(f"控件类型 {control_type} 不允许用于填写（仅 Edit/Document/ComboBox）")
    name_hint = str(locator.get("name") or "")
    if _looks_sensitive(name_hint):
        raise ValueError("拒绝填写密码/验证码/支付类输入框")
    danger = _looks_dangerous(str(locator.get("name") or ""))
    title = str(args.get("title") or "").strip()
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口")
    fp = _window_fingerprint(hwnd)
    preview = value.replace("\r", " ").replace("\n", " ")
    return (
        f"在窗口【{fp['title']}】的控件 {name_hint or locator} 填写：{preview[:200]}"
        + ("（危险词，将强制单独确认）" if danger else ""),
        {"locator": locator, "value": value, "dangerous": danger, **fp},
    )


def _validate_mouse_click(arguments):
    """L3 坐标点击：权限层默认关闭，这里做参数、几何基线与坐标红区校验。"""
    args = arguments or {}
    x, y = args.get("x"), args.get("y")
    if isinstance(x, bool) or not isinstance(x, int) or isinstance(y, bool) or not isinstance(y, int):
        raise ValueError("mouse_click 需要整数坐标 x / y")
    title = str(args.get("title") or "").strip()
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口，坐标点击必须有明确目标")
    fp = _window_fingerprint(hwnd)
    geometry = _collect_geometry(hwnd)
    if geometry is not None:
        reason = coord_guard.guard_point(x, y, geometry)
        if reason:
            raise ValueError(f"坐标点击被拒绝：{reason}")
    value = {"x": x, "y": y, **fp}
    if geometry is not None:
        value["geometry"] = geometry
    caution = "" if geometry is not None else "（当前环境无法采集屏幕几何，禁止实际点击）"
    return (
        f"在窗口【{fp['title']}】的坐标 ({x}, {y}) 点击（坐标方式不稳定，需试验档）{caution}",
        value,
    )


# ---- v0.82.0 键鼠原语：滚轮 / 拖拽 / 双击 / 右键 ----------------------------
# 四个动作完全复用 mouse_click 的「窗口四元指纹 + 几何基线 + 坐标红区 +
# 确认/复核/执行三段」护栏，不做任何绕过。坐标仍必须来自真实画面、逐项确认、
# 复用坐标点击档开关（allow_mouse_click），不提供撤销（输入类动作无可靠回滚）。

def _coord_validate_common(args, points):
    """把若干 (x, y) 点做统一校验：整数、窗口绑定、几何基线、逐点红区。

    返回 (label_point_desc, value_base)。points 为 [(name, x, y), ...]。
    """
    args = args or {}
    for label, x, y in points:
        if isinstance(x, bool) or not isinstance(x, int) or isinstance(y, bool) or not isinstance(y, int):
            raise ValueError(f"{label} 需要整数坐标")
    title = str(args.get("title") or "").strip()
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口，坐标动作必须有明确目标")
    fp = _window_fingerprint(hwnd)
    geometry = _collect_geometry(hwnd)
    point_desc = []
    for label, x, y in points:
        if geometry is not None:
            reason = coord_guard.guard_point(x, y, geometry)
            if reason:
                raise ValueError(f"{label} 坐标被拒绝：{reason}")
        point_desc.append(f"{label} ({x}, {y})")
    value = {**fp}
    for (label, x, y) in points:
        value[label] = {"x": x, "y": y}
    if geometry is not None:
        value["geometry"] = geometry
    caution = "" if geometry is not None else "（当前环境无法采集屏幕几何，禁止实际操作）"
    return "、".join(point_desc) + caution, value


def _coord_revalidate_common(value):
    """坐标动作复核：窗口四元指纹 + 几何未漂移 + 每个坐标仍过红区。"""
    current = _check_fingerprint(value)
    baseline = value.get("geometry")
    if baseline is None:
        if _geometry_available():
            raise ValueError("坐标确认数据缺少屏幕几何基线，请重新确认")
        return current
    now = _collect_geometry(current["hwnd"])
    if now is None:
        raise ValueError("无法复核屏幕几何，坐标动作已拒绝")
    if not coord_guard.still_valid(baseline, now):
        changed = coord_guard.changed_fields(baseline, now)
        raise ValueError("屏幕几何已变化（" + "、".join(changed) + "），坐标可能点错，请重新确认")
    for key, pt in _coord_points_in_value(value):
        reason = coord_guard.guard_point(pt["x"], pt["y"], now)
        if reason:
            raise ValueError(f"{key} 坐标复核被拒绝：{reason}")
    return {**current, "geometry": now}


_COORD_POINT_KEYS = ("point", "from_point", "to_point")


def _coord_points_in_value(value):
    return [(k, value[k]) for k in _COORD_POINT_KEYS
            if isinstance(value.get(k), dict)
            and isinstance(value[k].get("x"), int) and isinstance(value[k].get("y"), int)]


def _coord_execute_common(value, action_label, do_action):
    """坐标动作执行：执行前三段复核（指纹/几何/红区）→ 动作 → 截图留证。"""
    fp = _check_fingerprint(value)
    baseline = value.get("geometry")
    if baseline is not None:
        now = _collect_geometry(fp["hwnd"])
        if now is None or not coord_guard.still_valid(baseline, now):
            raise ValueError("执行前几何复核失败，坐标动作已取消")
        for key, pt in _coord_points_in_value(value):
            reason = coord_guard.guard_point(pt["x"], pt["y"], now)
            if reason:
                raise ValueError(f"执行前 {key} 坐标复核失败：{reason}")
    elif _geometry_available():
        raise ValueError("缺少屏幕几何基线，拒绝裸坐标动作")
    frame_baseline = _capture_baseline(fp["hwnd"])
    do_action()
    return {
        "summary": action_label.format(points="、".join(
            f"{k} ({pt['x']}, {pt['y']})" for k, pt in _coord_points_in_value(value)
        ), title=fp["title"]),
        "window": fp,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
    }


# -- 各动作薄包装（validate / revalidate / execute / verify）--

def _validate_mouse_scroll(arguments):
    args = arguments or {}
    amount = args.get("amount", 1)
    if isinstance(amount, bool) or not isinstance(amount, int) or not -10 <= amount <= 10 or amount == 0:
        raise ValueError("滚轮格数必须是 -10 到 10 的非零整数（正数向下、负数向上）")
    x, y = args.get("x"), args.get("y")
    desc, value = _coord_validate_common(args, [("位置", x, y)])
    value["point"] = value.pop("位置")
    value["amount"] = amount
    direction = "向下" if amount > 0 else "向上"
    return f"在【{value['title']}】的 {desc} 滚动 {direction} {abs(amount)} 格（需逐项确认）", value


def _validate_mouse_drag(arguments):
    args = arguments or {}
    desc, value = _coord_validate_common(args, [
        ("起点", args.get("from_x"), args.get("from_y")),
        ("终点", args.get("to_x"), args.get("to_y")),
    ])
    value["from_point"] = value.pop("起点")
    value["to_point"] = value.pop("终点")
    return f"在【{value['title']}】从 {desc} 拖拽（需逐项确认）", value


def _validate_mouse_double_click(arguments):
    args = arguments or {}
    desc, value = _coord_validate_common(args, [("位置", args.get("x"), args.get("y"))])
    value["point"] = value.pop("位置")
    return f"在【{value['title']}】的 {desc} 双击（需逐项确认）", value


def _validate_mouse_right_click(arguments):
    args = arguments or {}
    desc, value = _coord_validate_common(args, [("位置", args.get("x"), args.get("y"))])
    value["point"] = value.pop("位置")
    return f"在【{value['title']}】的 {desc} 右键点击（需逐项确认）", value


def _revalidate_coord(value):
    return None, _coord_revalidate_common(value)


def _execute_mouse_scroll(value):
    from pywinauto.mouse import scroll
    amount = value.get("amount")

    def act():
        pt = value["point"]
        scroll(coords=(int(pt["x"]), int(pt["y"])), wheel_dist=-int(amount))
    return _coord_execute_common(value, "已在【{title}】的 {points} 滚动", act)


def _execute_mouse_drag(value):
    from pywinauto.mouse import move, press, release
    fp = _check_fingerprint(value)

    def act():
        src, dst = value["from_point"], value["to_point"]
        move(coords=(int(src["x"]), int(src["y"])))
        press()
        try:
            move(coords=(int(dst["x"]), int(dst["y"])))
        finally:
            release()
    return _coord_execute_common(value, "已在【{title}】从 {points} 拖拽", act)


def _execute_mouse_double_click(value):
    from pywinauto.mouse import double_click

    def act():
        pt = value["point"]
        double_click(coords=(int(pt["x"]), int(pt["y"])))
    return _coord_execute_common(value, "已在【{title}】的 {points} 双击", act)


def _execute_mouse_right_click(value):
    from pywinauto.mouse import right_click

    def act():
        pt = value["point"]
        right_click(coords=(int(pt["x"]), int(pt["y"])))
    return _coord_execute_common(value, "已在【{title}】的 {points} 右键点击", act)


_VALIDATORS = {
    "send_hotkey": _validate_send_hotkey,
    "read_ui_tree": _validate_read_ui_tree,
    "diagnose_uia": _validate_diagnose_uia,
    "find_text_on_screen": _validate_find_text,
    "open_chat_conversation": _validate_open_chat_conversation,
    "search_chat_conversation": _validate_search_chat_conversation,
    "click_text_in_window": _validate_click_text_in_window,
    "ui_read_control": _validate_ui_read_control,
    "ui_click": _validate_ui_click,
    "ui_select": _validate_ui_select,
    "ui_fill": _validate_ui_fill,
    "mouse_click": _validate_mouse_click,
    "mouse_scroll": _validate_mouse_scroll,
    "mouse_drag": _validate_mouse_drag,
    "mouse_double_click": _validate_mouse_double_click,
    "mouse_right_click": _validate_mouse_right_click,
}


# ---- revalidate 各动作 ---------------------------------------------------

def _revalidate_window(value):
    fp = _check_fingerprint(value)
    return ("", {**value, **fp})


def _revalidate_control(value, action):
    """控件动作复核：窗口指纹 + 控件类型白名单都不能松。"""
    label, current = _revalidate_window(value)
    locator = current.get("locator") if isinstance(current, dict) else None
    control_type = str((locator or {}).get("control_type") or "").strip()
    if control_type and not uia_guidance.type_allowed(action, control_type):
        raise ValueError(f"确认数据中的控件类型 {control_type} 不允许用于 {action}")
    return label, current


def _revalidate_ui_click(value):
    return _revalidate_control(value, "ui_click")


def _revalidate_ui_select(value):
    return _revalidate_control(value, "ui_select")


def _revalidate_ui_fill(value):
    return _revalidate_control(value, "ui_fill")


def _revalidate_ui_read_control(value):
    return _revalidate_control(value, "ui_read_control")


def _revalidate_hotkey(value):
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    if _blocked_shortcut(value.get("keys")):
        raise ValueError("该快捷键组合已列入危险黑名单")
    normalized, _sequence = _hotkey_sequence(value.get("keys"))
    if value.get("normalized") not in (None, normalized):
        raise ValueError("快捷键与确认时不一致，已取消")
    fp = _check_fingerprint(value)
    return ("", {**value, **fp})


def _revalidate_mouse_click(value):
    """坐标点击复核：窗口四元指纹 + 屏幕几何 + 坐标红区，三者任一变化即拒绝。"""
    label, current = _revalidate_window(value)
    baseline = value.get("geometry")
    if baseline is None:
        # 旧确认数据（无几何基线）或测试环境：不允许带着裸坐标放行到真机。
        if _geometry_available():
            raise ValueError("坐标确认数据缺少屏幕几何基线，请重新确认")
        return label, current
    now = _collect_geometry(current["hwnd"])
    if now is None:
        raise ValueError("无法复核屏幕几何，坐标点击已拒绝")
    if not coord_guard.still_valid(baseline, now):
        changed = coord_guard.changed_fields(baseline, now)
        raise ValueError("屏幕几何已变化（" + "、".join(changed) + "），坐标可能点错，请重新确认")
    reason = coord_guard.guard_point(current.get("x"), current.get("y"), now)
    if reason:
        raise ValueError(f"坐标复核被拒绝：{reason}")
    return label, {**current, "geometry": now}


_REVALIDATORS = {
    "send_hotkey": _revalidate_hotkey,
    "read_ui_tree": _revalidate_window,
    "diagnose_uia": _revalidate_window,
    "find_text_on_screen": _revalidate_window,
    "open_chat_conversation": _revalidate_window,
    "search_chat_conversation": _revalidate_window,
    "click_text_in_window": _revalidate_window,
    "ui_read_control": _revalidate_ui_read_control,
    "ui_click": _revalidate_ui_click,
    "ui_select": _revalidate_ui_select,
    "ui_fill": _revalidate_ui_fill,
    "mouse_click": _revalidate_mouse_click,
    "mouse_scroll": _revalidate_coord,
    "mouse_drag": _revalidate_coord,
    "mouse_double_click": _revalidate_coord,
    "mouse_right_click": _revalidate_coord,
}


# ---- execute 各动作 ------------------------------------------------------

def _execute_send_hotkey(value):
    from pywinauto.keyboard import send_keys

    fp = _check_fingerprint(value)
    # v0.44.0：按键序列一律从 keys 重新生成，并核对与确认时一致。
    normalized, sequence = _hotkey_sequence(value.get("keys"))
    if value.get("normalized") not in (None, normalized):
        raise ValueError("快捷键与确认时不一致，已取消")
    # 按键只发给前台窗口：目标不在前台就不发，绝不打到用户正在用的别的窗口。
    _ensure_foreground(fp["hwnd"])
    frame_baseline = _capture_baseline(fp["hwnd"])
    send_keys(sequence)
    return {
        "summary": f"已发送快捷键 {value.get('keys')} 到【{fp['title']}】",
        "window": fp,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
    }


def _execute_read_ui_tree(value):
    fp = _check_fingerprint(value)
    with _uia_context():
        window = _uia_window(fp["hwnd"], process=fp.get("process"))
        controls = _descendants(window, fp["hwnd"], "read", fp.get("process"))
        items = []
        for index, control in enumerate(controls[:_MAX_CONTROLS]):
            try:
                items.append(_serialize_control(control, index))
            except Exception:
                continue
    return {
        "summary": (
            "UI 控件树：" + "\n".join(
                f"[{i['index']}] {i['type']} name={i['name']!r} auto_id={i['auto_id']!r}"
                for i in items[:80]
            )
        ),
        "window": fp,
        "controls": items,
        "truncated": len(controls) > _MAX_CONTROLS,
    }


def _execute_diagnose_uia(value):
    """只读诊断：控件树是否可用、读到哪些类型、残缺时给用户什么退路。"""
    fp = _check_fingerprint(value)
    controls = []
    error = None
    truncated = False
    with _uia_context():
        try:
            window = _uia_window(fp["hwnd"], process=fp.get("process"))
            controls = _descendants(window, fp["hwnd"], "read", fp.get("process"))
            truncated = len(controls) > _MAX_CONTROLS
        except Exception as exc:
            error = str(exc)[:300]
    report = uia_guidance.diagnose(
        fp.get("process"), len(controls),
        [_serialize_control(c, i).get("type") for i, c in enumerate(controls[:_MAX_CONTROLS])],
        truncated=truncated, error=error,
    )
    summary = f"UIA 诊断【{fp['title']}】：{report['reason']}"
    if not report["available"]:
        summary += "\n" + "\n".join(report["suggestions"])
    return {"summary": summary, "window": fp, "diagnosis": report}


def _execute_ui_read_control(value):
    """只读一个控件的文字；密码/敏感框拒绝，读不到就如实说没读到。"""
    fp = _check_fingerprint(value)
    with _uia_context():
        control, summary = _find_control(
            fp["hwnd"], value.get("locator") or {}, "ui_read_control", fp.get("process")
        )
        if _is_password_control(control):
            raise ValueError("拒绝读取密码/验证码/支付类输入框")
        text = _read_control_text(control)
    return {
        "summary": (
            f"读取到控件文本（{len(text)} 字）：{text[:300]}" if text
            else "控件存在，但未读到可读文本（截图只作留证，不算验证）"
        ),
        "window": fp,
        "control": summary,
        "text": text[:20000],
        "readable": bool(text),
    }


def _execute_ui_click(value):
    fp = _check_fingerprint(value)
    frame_baseline = _capture_baseline(fp["hwnd"])
    with _uia_context():
        control, summary = _find_control(
            fp["hwnd"], value.get("locator") or {}, "ui_click", fp.get("process")
        )
        try:
            method = _activate_control(control, "点击")
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(f"点击控件失败：{exc}") from exc
    return {
        "summary": f"已点击控件 {summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}",
        "window": fp,
        "control": summary,
        "activate_method": method,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
    }


def _execute_ui_select(value):
    """选择菜单项/树节点/表格行：执行时再核一次类型白名单，防定位漂移。"""
    fp = _check_fingerprint(value)
    frame_baseline = _capture_baseline(fp["hwnd"])
    with _uia_context():
        control, summary = _find_control(
            fp["hwnd"], value.get("locator") or {}, "ui_select", fp.get("process")
        )
        if _is_password_control(control):
            raise ValueError("拒绝选择密码/验证码/支付类控件")
        try:
            method = _activate_control(control, "选择")
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(f"选择控件失败：{exc}") from exc
    return {
        "summary": (
            f"已选择 {summary['type']} 控件 "
            f"{summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}"
        ),
        "window": fp,
        "control": summary,
        "activate_method": method,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
    }


def _same_edit_text(readback, written):
    """读回与写入是否一致：忽略首尾空白，换行符 ``\\r\\n`` / ``\\r`` / ``\\n`` 视为相同。

    v0.44.0 真机实测：Win11 记事本的富文本编辑器把 ``\\n`` 存成段落分隔 ``\\r``，
    读回永远是 ``\\r``。旧代码按字面比较，所有多行填写都被判成「读回不一致」。
    """
    def normalize(value):
        return str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()

    return normalize(readback) == normalize(written)


def _execute_ui_fill(value):
    fp = _check_fingerprint(value)
    frame_baseline = _capture_baseline(fp["hwnd"])
    with _uia_context():
        control, summary = _find_control(
            fp["hwnd"], value.get("locator") or {}, "ui_fill", fp.get("process")
        )
        # 执行时再做一次敏感控件检查：确认后目标可能变成密码框。
        if _is_password_control(control):
            raise ValueError("执行前复核发现目标是密码/敏感输入框，已拒绝填写")
        text = str(value.get("value") or "")
        try:
            _uia_fill_text(control, text)
        except ValueError:
            raise  # 拒绝原因已经写清楚（如多行文本不能走键盘回退），原样带出
        except Exception as exc:
            raise RuntimeError(f"填写控件失败（该控件可能不支持写入）：{exc}") from exc
        # 写完立刻读回比对（控件还热着，位置不漂移）。Edit/Document 控件的
        # UIA name 往往就是当前文本，读回失败不阻断动作，标记 unknown。
        readback = None
        try:
            readback = _read_control_text(control)
        except Exception:
            readback = None
    if readback is not None:
        if _same_edit_text(readback, text):
            summary_text = f"已填写控件 {summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}，读回验证一致（{len(text)} 字）"
            fill_verified = True
        else:
            summary_text = f"已填写控件 {summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}，但读回内容与写入内容不一致（读回 {len(readback)} 字）"
            fill_verified = False
    else:
        summary_text = f"已填写控件 {summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}（读回失败，无法自动验证）"
        fill_verified = None
    # v0.94.0：诚实告知一个已知的 UIA 自动化局限（真机踩坑，v0.44.0 记录，
    # 未在那版修，这里补）——ValuePattern.SetValue 是直接赋值，不走真实键盘
    # 消息/EN_CHANGE 这条路径，不少应用（典型如 Win11 新版记事本）判断"文档
    # 已修改"完全挂在自己感知到的用户输入事件上，SetValue 写入后不会触发这个
    # 标记，关闭窗口不会提示保存。这不是本项目能从根源修的 bug（取决于目标
    # 应用自己怎么实现"脏标记"），只对 Document 类型控件（通常对应整篇文档/
    # 富文本编辑区，才涉及"保存这篇内容"的语境）提示；Edit 类型多是单行输入框
    # （搜索框/表单字段），不加这句提示，避免大多数填写场景被不相关的提醒打扰。
    unsaved_flag_caveat = None
    if uia_guidance.normalize_type(summary.get("type")) == "Document":
        unsaved_flag_caveat = (
            "该控件是整篇文档类型，直接写入通常不会触发目标应用的"
            "「未保存」标记（已知的 UIA 自动化局限，不是本次写入失败）——"
            "如果这篇内容需要保留，请明确执行保存操作（如按 Ctrl+S），"
            "不要假设关闭窗口会提示保存。"
        )
    return {
        "summary": summary_text,
        "window": fp,
        "control": summary,
        "value_written": text,
        "fill_verified": fill_verified,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
        "unsaved_flag_caveat": unsaved_flag_caveat,
    }


_KEYS_SPECIAL = frozenset("{}+^%~()")


def _escape_for_keys(text):
    """把要逐字输入的文本转成 pywinauto 的字面按键序列。

    ``+ ^ % ~ ( ) { }`` 在 send_keys/type_keys 语法里是修饰键和按键码：不转义时
    填 ``%{F4}`` 会真的按出 Alt+F4 关掉窗口（绕过快捷键黑名单），空格和花括号
    会直接丢失。这里逐个字符转义，保证只打出字符本身，不触发任何组合键。
    """
    out = []
    for ch in text:
        if ch in _KEYS_SPECIAL:
            out.append("{" + ch + "}")
        elif ch == " ":
            out.append("{ }")
        else:
            out.append(ch)
    return "".join(out)


def _uia_fill_text(control, text):
    """向 UIA 控件写入文本，按可用 pattern 逐级尝试。

    新版 pywinauto 移除了 ``set_edit_text``；Edit/Document 控件优先走
    ValuePattern.SetValue（不改变焦点、不留残余按键），失败再退回
    ``type_keys``（需要焦点；文本先经 ``_escape_for_keys`` 转义，只打字符不触发组合键）。
    回车/换行/制表符在键盘回退路径下会触发窗口的其他操作（提交、跳到下一个
    控件），无法保证只写入文字，所以直接拒绝并说明原因。
    """
    pattern = _value_pattern(control)
    if pattern is not None:
        try:
            pattern.SetValue(text)
            return
        except Exception:
            # ValuePattern 不支持时退回键盘输入；记下原因，便于排查为何走了回退路径。
            _swallow_log.warning("ui_actions._uia_fill_text: ValuePattern.SetValue failed, falling back to type_keys", exc_info=True)
    control_text = str(text)
    refused = [label for ch, label in (("\r", "回车"), ("\n", "换行"), ("\t", "Tab")) if ch in control_text]
    if refused:
        raise ValueError(
            "该控件不支持直接写入，只能逐字模拟键盘；文字里的"
            + "、".join(dict.fromkeys(refused))
            + "会触发窗口的其他操作（如提交或跳到下一项），已拒绝填写。"
            "请去掉这些符号后重试。"
        )
    control.set_focus()
    control.type_keys(_escape_for_keys(control_text))


def _execute_mouse_click(value):
    fp = _check_fingerprint(value)
    # 执行前最后一次几何复核：确认→执行之间窗口可能被移动/分辨率可能变化。
    # 有基线就必须核对；无基线时真机同样拒绝（不允许裸坐标点击）。
    baseline = value.get("geometry")
    if baseline is not None:
        now = _collect_geometry(fp["hwnd"])
        if now is None or not coord_guard.still_valid(baseline, now):
            raise ValueError("执行前几何复核失败，坐标点击已取消")
        reason = coord_guard.guard_point(value["x"], value["y"], now)
        if reason:
            raise ValueError(f"执行前坐标复核失败：{reason}")
    elif _geometry_available():
        raise ValueError("缺少屏幕几何基线，拒绝裸坐标点击")
    from pywinauto.mouse import click

    frame_baseline = _capture_baseline(fp["hwnd"])
    click(coords=(int(value["x"]), int(value["y"])))
    return {
        "summary": f"已在 ({value['x']}, {value['y']}) 点击【{fp['title']}】",
        "window": fp,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
    }


# ---- v0.50.0 画面文字定位 --------------------------------------------------

def _capture_window_image(hwnd):
    """截目标窗口客户区的原始分辨率位图（不缩放、不落盘）。

    返回 (PIL.Image, (x, y, w, h))，矩形为屏幕物理像素坐标。调用前须保证目标窗口
    在前台——被别的窗口挡住时，截到的会是挡在上面的内容。
    """
    from PIL import ImageGrab

    if not _WIN:
        raise RuntimeError("仅支持 Windows 软件操作")
    client = win32gui.GetClientRect(hwnd)
    left, top = win32gui.ClientToScreen(hwnd, (client[0], client[1]))
    right, bottom = win32gui.ClientToScreen(hwnd, (client[2], client[3]))
    if right <= left or bottom <= top:
        raise ValueError("目标窗口没有可见区域（可能已最小化），无法截图识别")
    image = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True).convert("RGB")
    return image, (left, top, right - left, bottom - top)


def _upscale(image, scale):
    from PIL import Image

    return image.resize((image.width * scale, image.height * scale), Image.LANCZOS)


def _ocr_engine_name():
    """画面文字定位用哪个识别引擎：读配置 system.ocr_engine，缺省用默认引擎。"""
    from app import config

    try:
        raw = ((config.load() or {}).get("system") or {}).get("ocr_engine")
    except Exception:
        raw = None
    return ocr.engine_of(raw)


def _scan_window(hwnd):
    """把目标窗口画面按引擎该有的倍数各识别一遍。返回 screen_text.scan 的结构。"""
    image, bounds = _capture_window_image(hwnd)
    name = _ocr_engine_name()
    return screen_text.scan(
        image, (bounds[0], bounds[1]),
        scales=ocr.engine_scales(name),
        recognizer=functools.partial(ocr.recognize_with_boxes, engine=name),
        upscaler=_upscale,
    )


def _find_text_summary(found, name):
    best = found["best"]
    if found["found"]:
        return (f"在画面里找到「{name}」：识别读作「{best['text']}」，"
                f"{found['votes']} 个放大倍数读数一致，中心点 ({best['cx']}, {best['cy']})")
    if found["ambiguous"]:
        return f"画面里有不止一处像「{name}」的文字，分不清是哪一处；没有点击任何东西"
    return f"画面里没有认出「{name}」；没有点击任何东西"


def _execute_find_text(value):
    fp = _check_fingerprint(value)
    if _WIN and win32gui.GetForegroundWindow() != fp["hwnd"]:
        # 截图截的是屏幕上实际显示的像素；目标不在前台时截到的是挡在上面的窗口。
        _ensure_foreground(fp["hwnd"])
    scan = _scan_window(fp["hwnd"])
    bounds = scan["bounds"]
    region = screen_text.relative_region(bounds, value.get("region") or "full")
    found = screen_text.locate(scan, value["text"], region=region)
    best = found["best"]
    result = {
        "found": bool(found["found"]),
        "ambiguous": bool(found["ambiguous"]),
        "score": found["score"],
        "votes": found["votes"],
        "center": {"x": best["cx"], "y": best["cy"]} if found["found"] else None,
        "box": [best["x"], best["y"], best["w"], best["h"]] if found["found"] else None,
        "seen_text": best["text"] if best else None,
        "candidates": [
            {"text": item["text"], "score": item["score"], "x": item["cx"], "y": item["cy"]}
            for item in found["candidates"]
        ],
        "window": fp,
        "client_area": list(bounds),
        "scales": list(screen_text.SCAN_SCALES),
        "evidence": _capture_evidence(fp["hwnd"]),
    }
    if found["found"]:
        result["note"] = ("center 是屏幕像素坐标，可直接用于 mouse_click 的 x / y；点击仍要单独确认。"
                          "识别可能认错个别字：只差一两个字的名称请结合 candidates 核对。")
    elif found["ambiguous"]:
        result["note"] = ("candidates 里有多处相近文字，已拒绝给出唯一位置。"
                          "请让目标名称更完整，或先把画面滚到只剩一处。")
    else:
        result["note"] = ("没有认出这段文字。常见原因：名称与画面上的写法不一致、该文字不在当前可见区域、"
                          "或字太小识别不出。candidates 为空表示画面里没有相近文字。")
    return {"summary": _find_text_summary(found, value["text"]), **result}


def _classify_click_verify(before_scan, after_scan, text, region, expect_text):
    """点后核对的纯判定（可单测、无 Qt）：返回 (verified, note)。

    verified 三档：
      True      —— expect_text 在点后复扫里唯一命中（强核对）
      "partial" —— 无 expect_text，但点后画面文字集合有变化（弱核对：确实动了，效果未定）
      False     —— expect_text 没认出 / 画面无变化 / 复扫失败（如实未确认）
    """
    expect = str(expect_text or "").strip()
    if expect:
        try:
            hit = screen_text.locate(after_scan, expect, region=None)
        except Exception:
            return False, f"点后复扫失败，无法确认「{expect}」是否出现"
        if hit["ambiguous"]:
            return False, f"点后画面有多处像「{expect}」，无法确认效果"
        if not hit["found"]:
            return False, f"点后画面没有认出「{expect}」，未确认效果"
        return True, f"点后画面出现「{expect}」，核对通过"

    def _lines(scan):
        out = []
        for _scale, rows in (scan.get("by_scale") or {}).items():
            for row in rows or []:
                out.append((row.get("text"), row.get("cx"), row.get("cy")))
        return out

    before = set(_lines(before_scan))
    after = set(_lines(after_scan))
    if after != before:
        return "partial", "点后画面文字有变化，但没指定期望文字，效果未确认（可给 expect_text 做强核对）"
    return False, "点后画面没有变化，未确认效果（可能没点上，也可能点了但无可见反馈）"


def _execute_click_text_in_window(value):
    """v0.62.0：看图点字一步式。截图→找字→唯一命中→几何护栏→点击→复扫核对。"""
    fp = _check_fingerprint(value)
    if _WIN and win32gui.GetForegroundWindow() != fp["hwnd"]:
        _ensure_foreground(fp["hwnd"])

    # 1) 现场截图 + 多倍数 OCR + 唯一命中（坐标只在这里产生，绝不来自模型）
    before = _scan_window(fp["hwnd"])
    region = screen_text.relative_region(before["bounds"], value.get("region") or "full")
    found = screen_text.locate(before, value["text"], region=region)
    if found["ambiguous"]:
        cands = [
            {"text": c["text"], "x": c["cx"], "y": c["cy"]}
            for c in found["candidates"][:5]
        ]
        return {
            "summary": f"画面里有不止一处像「{value['text']}」，已停手，没有点击任何东西",
            "clicked": False,
            "ambiguous": True,
            "candidates": cands,
            "window": fp,
            "evidence": _capture_evidence(fp["hwnd"]),
        }
    if not found["found"]:
        return {
            "summary": f"画面里没有认出「{value['text']}」，已停手，没有点击任何东西",
            "clicked": False,
            "ambiguous": False,
            "window": fp,
            "evidence": _capture_evidence(fp["hwnd"]),
        }

    best = found["best"]
    x, y = int(best["cx"]), int(best["cy"])
    # 2) 点击瞬间重采几何 + 红区/窗口矩形护栏（确认→执行间窗口可能移动/缩放）
    geometry = _collect_geometry(fp["hwnd"])
    if geometry is None:
        raise ValueError("无法采集屏幕几何，拒绝坐标点击（不猜坐标）")
    reason = coord_guard.guard_point(x, y, geometry)
    if reason:
        raise ValueError(f"点击位置被几何护栏拒绝：{reason}；没有点击任何东西")

    # 3) 下发左键单击（只读观察类步骤一律不走到这里）
    from pywinauto.mouse import click

    frame_baseline = _capture_baseline(fp["hwnd"])
    click(coords=(x, y))

    # 4) 复扫核对（最多 3 次，间隔 0.5s；认不出就如实未确认，不无限重试、不谎报）
    verified, note = False, "点击已下发，但复扫未执行"
    after = None
    try:
        time.sleep(0.6)
        for attempt in range(3):
            after = _scan_window(fp["hwnd"])
            verified, note = _classify_click_verify(
                before, after, value["text"], value.get("region") or "full",
                value.get("expect_text"),
            )
            if verified is True:
                break
            if attempt < 2:
                time.sleep(0.5)
    except Exception as exc:
        verified, note = False, f"点后复扫失败：{exc}"

    summary = (
        f"已在【{fp['title']}】画面里点中文字「{value['text']}」"
        f"（识别读作「{best['text']}」，坐标 ({x}, {y})，{found['votes']} 个倍数一致）。{note}"
    )
    return {
        "summary": summary,
        "clicked": True,
        "verified": verified,
        "verify_note": note,
        "center": {"x": x, "y": y},
        "seen_text": best["text"],
        "votes": found["votes"],
        "expect_text": value.get("expect_text") or "",
        "window": fp,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
    }


# v0.52.0：会话列表自动滚动查找的上限（防止 OCR 偶发漏读时无限滚）。每格代表
# 一次「滚动 + 重扫」，不是一次点击；滚完仍找不到就如实报错，不猜、不硬点。
_CHAT_LIST_SCROLL_MAX = 12


def _scroll_chat_list(coords, wheel_dist):
    """滚动会话列表视图一格（只读视图操作，不点击、不输入、不改数据）。"""
    from pywinauto.mouse import scroll
    scroll(coords=coords, wheel_dist=wheel_dist)


def _locate_chat_with_scroll(hwnd, name, bounds, first_scan):
    """在会话列找会话名；当前可见区没有就回顶后逐格往下滚，直到找到或到上限。

    返回 (scan, found, steps)：steps 为实际滚动次数（0 表示第一屏就命中）。
    滚动只改变列表视图，不点击、不输入、不修改任何数据；滚动坐标取自会话列
    矩形中心，不用模型给的点、不猜坐标。出现多处相似（ambiguous）立即停手，
    滚动解决不了同名歧义。
    """
    region = screen_text.relative_region(bounds, "chat-list")
    sx = region[0] + region[2] // 2
    sy = region[1] + region[3] // 2
    scan = first_scan
    found = screen_text.locate(scan, name, region=region)
    steps = 0
    while not found["found"] and not found["ambiguous"] and steps < _CHAT_LIST_SCROLL_MAX:
        if not _WIN:
            break  # 非 Windows 测试环境没有真实窗口可滚，直接如实报找不到
        # 第一滚先回顶部统一起点（会话常被滚到下方），之后每次往下滚一格。
        _scroll_chat_list((sx, sy), 60 if steps == 0 else -2)
        time.sleep(0.35)
        scan = _scan_window(hwnd)
        found = screen_text.locate(scan, name, region=region)
        steps += 1
    return scan, found, steps


def _execute_open_chat_conversation(value):
    """v0.51.0：现场扫描会话列 → 唯一命中 → 几何护栏 → 点击 → 标题栏验收。

    与「找字 + 裸坐标点击」两步的区别（也是这个专用动作存在的理由）：
    1. 坐标来自本次现场扫描，不经过模型，模型只给会话名；
    2. 只在左侧会话列找，聊天正文里的同名文字不会造成歧义；
    3. 命中不唯一 / 找不到 / 几何复核失败 → 一律不点，直接报错。
    """
    fp = _check_fingerprint(value)
    if _WIN and win32gui.GetForegroundWindow() != fp["hwnd"]:
        _ensure_foreground(fp["hwnd"])
    initial = _scan_window(fp["hwnd"])
    scan, found, scrolled = _locate_chat_with_scroll(
        fp["hwnd"], value["name"], initial["bounds"], initial
    )
    if found["ambiguous"]:
        raise ValueError(
            f"会话列里有不止一处像「{value['name']}」的名字，分不清要打开哪个；没有点击任何东西"
        )
    if not found["found"]:
        # v0.52.0：已经自动回顶 + 逐格滚完整个列表，把画面里认到的相近名字给用户核对。
        seen = "、".join(c["text"] for c in found.get("candidates", [])[:5] if c.get("text"))
        detail = f"画面里认到的相近名字是：{seen}。" if seen else "画面里没读到相近文字。"
        raise ValueError(
            f"会话列从顶到底滚了 {scrolled} 格也没找到「{value['name']}」。{detail}"
            f"可能名称不一致（比如你记的是备注名、列表里显示的是昵称），"
            f"或字太小认不出；没有点击任何东西"
        )
    best = found["best"]
    x, y = int(best["cx"]), int(best["cy"])
    geometry = _collect_geometry(fp["hwnd"])
    if geometry is None:
        raise ValueError("无法采集屏幕几何，拒绝坐标点击（不猜坐标）")
    reason = coord_guard.guard_point(x, y, geometry)
    if reason:
        raise ValueError(f"会话位置被几何护栏拒绝：{reason}；没有点击任何东西")
    from pywinauto.mouse import click

    frame_baseline = _capture_baseline(fp["hwnd"])
    click(coords=(x, y))

    # 点开后复扫「画面顶部会话标题带」（客户区上 18% 全宽）：微信把当前会话名显示在
    # 聊天区顶部（x 约 45%，在会话列之外），所以左列同名不会干扰这里。实测 OCR 偶尔
    # 单次读不出，最多复扫 3 次（间隔 0.5s）再判未确认——不无限重试、不谎报成功。
    opened, title_note = False, ""
    try:
        time.sleep(0.8)
        for attempt in range(3):
            after = _scan_window(fp["hwnd"])
            top_region = screen_text.relative_region(after["bounds"], "top")
            title_hit = screen_text.locate(after, value["name"], region=top_region)
            if title_hit["found"]:
                opened = True
                break
            if attempt < 2:
                time.sleep(0.5)
        title_note = (
            f"标题栏已出现「{value['name']}」，会话确认打开" if opened
            else "已点击会话列，但标题带 3 次都没认出该名字，请核对画面"
        )
    except Exception as exc:
        title_note = f"已点击会话列，但标题栏复核失败：{exc}"

    scroll_note = f"自动滚了 {scrolled} 格才找到。" if scrolled else ""
    summary = (f"已在【{fp['title']}】的会话列点开「{value['name']}」"
               f"（识别读作「{best['text']}」，坐标 ({x}, {y})，{found['votes']} 个倍数一致）。"
               f"{scroll_note}{title_note}")
    return {
        "summary": summary,
        "opened": bool(opened),
        "scrolled": scrolled,
        "name": value["name"],
        "seen_text": best["text"],
        "center": {"x": x, "y": y},
        "window": fp,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
        "title_note": title_note,
    }



def _execute_search_chat_conversation(value):
    """v0.61.0：点搜索框 → 粘贴关键词 → 搜索结果区唯一命中才点开。

    与 _execute_open_chat_conversation 的分工：那个只扫当前会话列（含自动滚动）；
    这个用于目标不在当前列表里、必须先搜索的场景。搜索框坐标和结果坐标都来自
    现场扫描（不经过模型），关键词走剪贴板写入 + Ctrl+V（与发文字 recipe 同一
    模式），不逐字模拟键盘，避免中文输入法相关的不确定性。
    """
    fp = _check_fingerprint(value)
    if _WIN and win32gui.GetForegroundWindow() != fp["hwnd"]:
        _ensure_foreground(fp["hwnd"])

    # 第一步：在搜索框角落区域找「搜索」占位文字，唯一命中才点开搜索态。
    initial = _scan_window(fp["hwnd"])
    search_box_region = screen_text.relative_region(initial["bounds"], "left-top")
    box_found = screen_text.locate(initial, "搜索", region=search_box_region)
    if box_found["ambiguous"]:
        raise ValueError("搜索框角落区域里有不止一处像「搜索」的文字，分不清，没有点击任何东西")
    if not box_found["found"]:
        raise ValueError(
            "左上角区域没找到「搜索」占位文字，可能窗口当前不是预期布局；没有点击任何东西"
        )
    box_best = box_found["best"]
    bx, by = int(box_best["cx"]), int(box_best["cy"])
    geometry = _collect_geometry(fp["hwnd"])
    if geometry is None:
        raise ValueError("无法采集屏幕几何，拒绝坐标点击（不猜坐标）")
    reason = coord_guard.guard_point(bx, by, geometry)
    if reason:
        raise ValueError(f"搜索框位置被几何护栏拒绝：{reason}；没有点击任何东西")

    from pywinauto.mouse import click
    from pywinauto.keyboard import send_keys
    from . import system_actions

    frame_baseline = _capture_baseline(fp["hwnd"])
    click(coords=(bx, by))
    time.sleep(0.3)

    # 第二步：关键词走剪贴板 + Ctrl+V，不逐字敲键盘（复用发文字 recipe 的既有模式）。
    try:
        system_actions.write_clipboard(value["name"])
    except Exception as exc:
        raise ValueError(f"写入剪贴板失败，没有粘贴、没有点击任何会话：{exc}") from exc
    _ensure_foreground(fp["hwnd"])
    send_keys("^v")
    time.sleep(0.6)

    # 第三步：搜索结果区域找目标名称，唯一命中才点。
    scan = _scan_window(fp["hwnd"])
    result_region = screen_text.relative_region(scan["bounds"], "search-result")
    found = screen_text.locate(scan, value["name"], region=result_region)
    if found["ambiguous"]:
        raise ValueError(
            f"搜索结果里有不止一处像「{value['name']}」的名字，分不清要打开哪个；"
            f"已粘贴关键词但没有点击任何结果"
        )
    if not found["found"]:
        seen = "、".join(c["text"] for c in found.get("candidates", [])[:5] if c.get("text"))
        detail = f"搜索结果里认到的相近名字是：{seen}。" if seen else "搜索结果区域没读到相近文字。"
        raise ValueError(
            f"已粘贴「{value['name']}」搜索，但结果区域没找到唯一匹配。{detail}"
            f"没有点击任何结果"
        )
    best = found["best"]
    x, y = int(best["cx"]), int(best["cy"])
    geometry2 = _collect_geometry(fp["hwnd"])
    if geometry2 is None:
        raise ValueError("无法采集屏幕几何，拒绝坐标点击（不猜坐标）；已粘贴关键词但没有点击任何结果")
    reason2 = coord_guard.guard_point(x, y, geometry2)
    if reason2:
        raise ValueError(f"搜索结果位置被几何护栏拒绝：{reason2}；没有点击任何结果")

    click(coords=(x, y))

    # 点开后同样复扫顶部标题带确认（与 open_chat_conversation 一致的二次验证）。
    opened, title_note = False, ""
    try:
        time.sleep(0.8)
        for attempt in range(3):
            after = _scan_window(fp["hwnd"])
            top_region = screen_text.relative_region(after["bounds"], "top")
            title_hit = screen_text.locate(after, value["name"], region=top_region)
            if title_hit["found"]:
                opened = True
                break
            if attempt < 2:
                time.sleep(0.5)
        title_note = (
            f"标题栏已出现「{value['name']}」，会话确认打开" if opened
            else "已点击搜索结果，但标题带 3 次都没认出该名字，请核对画面"
        )
    except Exception as exc:
        title_note = f"已点击搜索结果，但标题栏复核失败：{exc}"

    summary = (f"已在【{fp['title']}】搜索并打开「{value['name']}」"
               f"（识别读作「{best['text']}」，坐标 ({x}, {y})，{found['votes']} 个倍数一致）。"
               f"{title_note}")
    return {
        "summary": summary,
        "opened": bool(opened),
        "name": value["name"],
        "seen_text": best["text"],
        "center": {"x": x, "y": y},
        "window": fp,
        "evidence": _capture_evidence(fp["hwnd"], baseline=frame_baseline),
        "title_note": title_note,
    }


_EXECUTORS = {
    "send_hotkey": _execute_send_hotkey,
    "read_ui_tree": _execute_read_ui_tree,
    "diagnose_uia": _execute_diagnose_uia,
    "find_text_on_screen": _execute_find_text,
    "open_chat_conversation": _execute_open_chat_conversation,
    "search_chat_conversation": _execute_search_chat_conversation,
    "click_text_in_window": _execute_click_text_in_window,
    "ui_read_control": _execute_ui_read_control,
    "ui_click": _execute_ui_click,
    "ui_select": _execute_ui_select,
    "ui_fill": _execute_ui_fill,
    "mouse_click": _execute_mouse_click,
    "mouse_scroll": _execute_mouse_scroll,
    "mouse_drag": _execute_mouse_drag,
    "mouse_double_click": _execute_mouse_double_click,
    "mouse_right_click": _execute_mouse_right_click,
}


# ---- verify 各动作 -------------------------------------------------------
# 约定与其他能力模块一致：返回 (verified, note)。
# verified: True = 后验条件确认达成；False = 确认未达成；None = 无法自动断言。
#
# v1.0.8（审核报告 P1）：verify 只拿得到**输入参数 value**，看不到执行结果。
# 所以「目标窗口还在」只能证明只读动作确实读到了东西，不能证明有副作用的动作
# （点击 / 快捷键 / 填写 / 鼠标）真的生效——窗口没关 ≠ 操作成功。这类动作一律
# 返回 None（unverifiable）；真正的后置证据在执行结果里，由
# app.action_result.normalize_action_result 按 fill_verified / opened /
# 点后复扫结论落地。标志位必须对机器诚实，不能只靠 note 对人诚实。

def _verify_window_still_there(value):
    """只读动作的后验：目标窗口仍在 = 确实读到了。有副作用的动作不用这个。"""
    try:
        fp = _check_fingerprint(value)
        return True, f"目标窗口【{fp['title']}】仍在（只读动作，读取成功）"
    except Exception as exc:
        return False, f"复核失败：{exc}"


def _verify_no_postcondition(value):
    """有副作用但拿不到后置证据：如实返回无法自动断言，不把窗口还在当成功。

    窗口指纹核对失败是明确失败（目标已变化，动作不可能作用在预期对象上）；
    窗口仍在则只说明没弄丢目标，动作是否生效无从断言 → None。
    """
    try:
        fp = _check_fingerprint(value)
    except Exception as exc:
        return False, f"复核失败（目标窗口已变化）：{exc}"
    return None, (
        f"目标窗口【{fp['title']}】仍在，但这不代表动作生效；"
        "没有后置条件证据，不自动判定为完成"
    )


def _verify_hotkey(value):
    """快捷键是否生效无法自动断言——窗口还在不代表应用接受了它。"""
    return _verify_no_postcondition(value)


def _verify_ui_fill(value):
    """填写是否生效由执行时的读回比对（fill_verified）判定，不看窗口。

    控件级读回比对已在 execute 阶段完成；填写后 Edit 控件的 UIA name 会变成
    新文本，旧 locator 大概率找不到控件，硬找只会制造假失败。这里返回 None，
    归一化层按执行结果里的 fill_verified 落地 True/False/None 三态。
    """
    return _verify_no_postcondition(value)


def _verify_open_chat_conversation(value):
    """会话是否真打开由执行时标题栏读回（opened/title_note）判定，不看窗口。

    执行阶段已把点击后的标题带识别结果写进返回值。verify 拿不到那份执行结果，
    所以这里返回 None，由归一化层按 opened 落地——不能因窗口没关就记成功。
    """
    return _verify_no_postcondition(value)


def _verify_click_text_in_window(value):
    """点击效果由执行时点后复扫（verified/verify_note）判定，不看窗口。"""
    return _verify_no_postcondition(value)


_VERIFIERS = {
    "send_hotkey": _verify_hotkey,
    # 只读动作：没有副作用，窗口还在 = 确实读到了，保留 verified
    "read_ui_tree": _verify_window_still_there,
    "diagnose_uia": _verify_window_still_there,
    "find_text_on_screen": _verify_window_still_there,
    "ui_read_control": _verify_window_still_there,
    # 有副作用：窗口还在 ≠ 操作生效。verify 看不到执行结果，一律先落 None，
    # 由归一化层读执行证据（fill_verified / opened / 点后 verified）定三态。
    "open_chat_conversation": _verify_open_chat_conversation,
    "search_chat_conversation": _verify_open_chat_conversation,
    "click_text_in_window": _verify_click_text_in_window,
    "ui_click": _verify_no_postcondition,
    "ui_select": _verify_no_postcondition,
    "ui_fill": _verify_ui_fill,
    "mouse_click": _verify_no_postcondition,
    "mouse_scroll": _verify_no_postcondition,
    "mouse_drag": _verify_no_postcondition,
    "mouse_double_click": _verify_no_postcondition,
    "mouse_right_click": _verify_no_postcondition,
}


# ---- Capability 引擎入口 -------------------------------------------------

def validate(name, arguments):
    try:
        return _VALIDATORS[name](arguments)
    except KeyError as exc:
        raise ValueError("不支持此软件操作") from exc


def revalidate(name, value):
    try:
        return _REVALIDATORS[name](value)
    except KeyError as exc:
        raise ValueError("不支持此软件操作") from exc


def execute(name, value):
    try:
        return _EXECUTORS[name](value)
    except KeyError as exc:
        raise ValueError("不支持此软件操作") from exc


def verify(name, value):
    try:
        return _VERIFIERS[name](value)
    except KeyError as exc:
        raise ValueError("不支持此软件操作") from exc
