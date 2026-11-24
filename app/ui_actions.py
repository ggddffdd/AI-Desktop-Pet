"""操作任意软件内部的能力引擎（Phase 3 · 短板①）。

五个能力，按稳定/风险分三层开放：
- send_hotkey   L1 向"已绑定并确认的目标窗口"发送一个快捷键组合
- read_ui_tree  L1 只读：列出目标窗口的控件（type/name/autoid/矩形）
- ui_click      L2 点击一个已定位的控件
- ui_fill       L2 向一个输入框写值（密码/验证码/支付控件一律拒绝）
- mouse_click   L3 坐标点击兜底（默认关闭，仅试验档）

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
5. UIA 树不完整（Electron/Chromium）时只报错，不静默降级到坐标乱点。
6. 动作后截图留证：内存 data URL（不落盘、不进模型请求），出事可回看。

红区（不注册能力）：系统外壳/对话框/权限提示窗口、任务管理器、
注册表编辑器、命令行控制台、小伴自身窗口 —— 一律拒绝操作。
"""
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

from . import environment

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
_MAX_CONTROLS = 300
_MAX_DEPTH = 10

_HOTKEY_ACTIONS = {"send_hotkey"}
_READ_ACTIONS = {"read_ui_tree"}
_UI_MUTATING = {"ui_click", "ui_fill", "mouse_click"}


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
    """按标题精确匹配找一个可见顶层窗口，返回 hwnd 或 None。"""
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
    return found[0] if found else None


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

def _uia_window(hwnd):
    """拿目标窗口的 UIA wrapper；失败抛错，绝不降级到坐标。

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
    raise RuntimeError(
        "目标应用未提供可用的 UI Automation 接口"
        "（常见于新版微信/VS Code 等 Electron 软件），未执行任何点击，"
        "请手动操作或改用其它方式"
    ) from last_error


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


def _find_control(hwnd, locator):
    """按 auto_id / name / index 定位一个控件，返回 (wrapper, 摘要)。

    Electron/UIA 树不可用时抛错，不返回坐标兜底。
    """
    window = _uia_window(hwnd)
    controls = []
    try:
        controls = window.descendants(depth=_MAX_DEPTH)
    except Exception as exc:
        raise RuntimeError(
            "目标窗口的 UI 控件树无法读取（可能是 Electron/Chromium 应用），"
            "未执行任何点击，请手动操作"
        ) from exc
    if not controls:
        raise RuntimeError("目标窗口没有可读的 UI 控件，未执行任何操作")

    key = str(locator.get("auto_id") or "").strip()
    name = str(locator.get("name") or "").strip()
    index = locator.get("index")
    if key:
        for control in controls:
            try:
                if str(control.element_info.automation_id or "").strip() == key:
                    return control, _serialize_control(control, -1)
            except Exception:
                continue
        raise ValueError(f"找不到 auto_id 为 {key!r} 的控件，未执行任何操作")
    if name:
        for control in controls:
            try:
                if str(control.element_info.name or "").strip() == name:
                    return control, _serialize_control(control, -1)
            except Exception:
                continue
        raise ValueError(f"找不到名称为 {name!r} 的控件，未执行任何操作")
    if isinstance(index, int) and 0 <= index < len(controls):
        control = controls[index]
        return control, _serialize_control(control, index)
    raise ValueError("控件定位需要 auto_id、name 或有效 index 之一")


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

def _capture_evidence(hwnd):
    """动作后截目标窗口，返回内存 data URL；失败不阻断动作，只记录原因。"""
    try:
        return {"ok": True, "image": environment._capture_window_data_url(hwnd)}
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}


# ---- validate 各动作 -----------------------------------------------------

def _validate_send_hotkey(arguments):
    args = arguments or {}
    keys = args.get("keys")
    if _blocked_shortcut(keys):
        raise ValueError("该快捷键组合涉及关闭窗口/运行/锁屏/任务管理器等危险操作，已拒绝")
    normalized = _normalize_hotkey(keys)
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


def _validate_ui_click(arguments):
    args = arguments or {}
    locator = args.get("locator")
    if not isinstance(locator, dict) or not any(
        str(locator.get(k) or "").strip() for k in ("auto_id", "name")
    ) and not isinstance(locator.get("index"), int):
        raise ValueError("ui_click 需要 locator（auto_id / name / index）")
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
    """L3 坐标点击：权限层默认关闭，这里做参数与红区校验。"""
    args = arguments or {}
    x, y = args.get("x"), args.get("y")
    if isinstance(x, bool) or not isinstance(x, int) or isinstance(y, bool) or not isinstance(y, int):
        raise ValueError("mouse_click 需要整数坐标 x / y")
    title = str(args.get("title") or "").strip()
    hwnd = _find_window_by_title(title)
    if not hwnd:
        raise ValueError("找不到标题匹配的窗口，坐标点击必须有明确目标")
    fp = _window_fingerprint(hwnd)
    return (
        f"在窗口【{fp['title']}】的坐标 ({x}, {y}) 点击（坐标方式不稳定，需试验档）",
        {"x": x, "y": y, **fp},
    )


_VALIDATORS = {
    "send_hotkey": _validate_send_hotkey,
    "read_ui_tree": _validate_read_ui_tree,
    "ui_click": _validate_ui_click,
    "ui_fill": _validate_ui_fill,
    "mouse_click": _validate_mouse_click,
}


# ---- revalidate 各动作 ---------------------------------------------------

def _revalidate_window(value):
    fp = _check_fingerprint(value)
    return ("", {**value, **fp})


def _revalidate_hotkey(value):
    if not isinstance(value, dict):
        raise ValueError("确认数据已损坏")
    if _blocked_shortcut(value.get("keys")):
        raise ValueError("该快捷键组合已列入危险黑名单")
    fp = _check_fingerprint(value)
    return ("", {**value, **fp})


_REVALIDATORS = {
    "send_hotkey": _revalidate_hotkey,
    "read_ui_tree": _revalidate_window,
    "ui_click": _revalidate_window,
    "ui_fill": _revalidate_window,
    "mouse_click": _revalidate_window,
}


# ---- execute 各动作 ------------------------------------------------------

def _execute_send_hotkey(value):
    from pywinauto.keyboard import send_keys

    fp = _check_fingerprint(value)
    normalized = value.get("normalized") or _normalize_hotkey(value.get("keys"))
    # pywinauto 语法：^=Ctrl %=Alt +=Shift，Win 用专门处理（这里 Win 组合已在黑名单）
    mapping = {"ctrl": "^", "alt": "%", "shift": "+"}
    parts = [mapping.get(p, p) for p in normalized.split("+")]
    send_keys("".join(parts))
    return {
        "summary": f"已发送快捷键 {value.get('keys')} 到【{fp['title']}】",
        "window": fp,
        "evidence": _capture_evidence(fp["hwnd"]),
    }


def _execute_read_ui_tree(value):
    fp = _check_fingerprint(value)
    with _uia_context():
        window = _uia_window(fp["hwnd"])
        try:
            controls = window.descendants(depth=_MAX_DEPTH)
        except Exception as exc:
            raise RuntimeError(
                "目标窗口的 UI 控件树无法读取（可能是 Electron/Chromium 应用），"
                "未做任何降级点击"
            ) from exc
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


def _execute_ui_click(value):
    fp = _check_fingerprint(value)
    with _uia_context():
        control, summary = _find_control(fp["hwnd"], value.get("locator") or {})
        try:
            control.click_input()
        except Exception as exc:
            raise RuntimeError(f"点击控件失败：{exc}") from exc
    return {
        "summary": f"已点击控件 {summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}",
        "window": fp,
        "control": summary,
        "evidence": _capture_evidence(fp["hwnd"]),
    }


def _execute_ui_fill(value):
    fp = _check_fingerprint(value)
    with _uia_context():
        control, summary = _find_control(fp["hwnd"], value.get("locator") or {})
        # 执行时再做一次敏感控件检查：确认后目标可能变成密码框。
        if _is_password_control(control):
            raise ValueError("执行前复核发现目标是密码/敏感输入框，已拒绝填写")
        text = str(value.get("value") or "")
        try:
            _uia_fill_text(control, text)
        except Exception as exc:
            raise RuntimeError(f"填写控件失败（该控件可能不支持写入）：{exc}") from exc
        # 写完立刻读回比对（控件还热着，位置不漂移）。Edit/Document 控件的
        # UIA name 往往就是当前文本，读回失败不阻断动作，标记 unknown。
        readback = None
        try:
            readback = str(control.element_info.name or "")
        except Exception:
            readback = None
    if readback is not None:
        if readback.strip() == text.strip():
            summary_text = f"已填写控件 {summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}，读回验证一致（{len(text)} 字）"
            fill_verified = True
        else:
            summary_text = f"已填写控件 {summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}，但读回内容与写入内容不一致（读回 {len(readback)} 字）"
            fill_verified = False
    else:
        summary_text = f"已填写控件 {summary['name'] or summary['auto_id'] or '#' + str(summary['index'])}（读回失败，无法自动验证）"
        fill_verified = None
    return {
        "summary": summary_text,
        "window": fp,
        "control": summary,
        "value_written": text,
        "fill_verified": fill_verified,
        "evidence": _capture_evidence(fp["hwnd"]),
    }


def _uia_fill_text(control, text):
    """向 UIA 控件写入文本，按可用 pattern 逐级尝试。

    新版 pywinauto 移除了 ``set_edit_text``；Edit/Document 控件优先走
    ValuePattern.SetValue（不改变焦点、不留残余按键），失败再退回
    ``type_keys``（需要焦点，末尾补 NULL 字符触发刷新）。
    """
    value_iface = getattr(control, "iface_value", None)
    if callable(value_iface):
        try:
            pattern = value_iface()
            if pattern is not None:
                pattern.SetValue(text)
                return
        except Exception:
            pass  # ValuePattern 不支持时退回键盘输入
    control.set_focus()
    control.type_keys(text + "{VK_NULL}")


def _execute_mouse_click(value):
    from pywinauto.mouse import click

    fp = _check_fingerprint(value)
    click(coords=(int(value["x"]), int(value["y"])))
    return {
        "summary": f"已在 ({value['x']}, {value['y']}) 点击【{fp['title']}】",
        "window": fp,
        "evidence": _capture_evidence(fp["hwnd"]),
    }


_EXECUTORS = {
    "send_hotkey": _execute_send_hotkey,
    "read_ui_tree": _execute_read_ui_tree,
    "ui_click": _execute_ui_click,
    "ui_fill": _execute_ui_fill,
    "mouse_click": _execute_mouse_click,
}


# ---- verify 各动作 -------------------------------------------------------
# 约定与其他能力模块一致：返回 (verified, note)。
# verified: True = 后验条件确认达成；False = 确认未达成；None = 无法自动断言。

def _verify_window_still_there(value):
    """复核目标窗口仍在；控件动作只做到"没把窗口弄丢"这一层。"""
    try:
        fp = _check_fingerprint(value)
        return True, f"目标窗口【{fp['title']}】仍在（控件内部状态变化无法自动断言）"
    except Exception as exc:
        return False, f"复核失败：{exc}"


def _verify_hotkey(value):
    try:
        fp = _check_fingerprint(value)
        return True, f"快捷键已发送，目标窗口【{fp['title']}】仍在"
    except Exception as exc:
        return False, f"复核失败：{exc}"


def _verify_ui_fill(value):
    """ui_fill 复核：窗口指纹核对。

    控件级读回比对已在 execute 阶段完成（fill_verified），这里不再按
    locator 重新定位——填写后 Edit 控件的 UIA name 会变成新文本，旧
    locator 大概率找不到控件，硬找只会制造假失败。
    """
    try:
        fp = _check_fingerprint(value)
        return True, f"目标窗口【{fp['title']}】仍在；写入结果以执行时读回验证为准"
    except Exception as exc:
        return False, f"复核失败：{exc}"


_VERIFIERS = {
    "send_hotkey": _verify_hotkey,
    "read_ui_tree": _verify_window_still_there,
    "ui_click": _verify_window_still_there,
    "ui_fill": _verify_ui_fill,
    "mouse_click": _verify_window_still_there,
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
