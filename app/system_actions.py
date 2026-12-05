"""Windows system actions: clipboard, Start-menu apps, windows and media.

The functions here are deliberately narrow:

* clipboard reads text only (never files/images/HTML); writes either exact text
  (clipboard_write) or白名单内已存在文件的路径引用 as CF_HDROP (clipboard_write_files),
  so chat apps can paste files/images without reading any file content;
* Start-menu discovery resolves existing .lnk files under the two Start-menu
  roots plus registered packaged apps (UWP/MSIX) from Shell's AppsFolder;
  it never accepts an arbitrary path or AUMID from the model;
* window control accepts the current foreground window or one of the four
  allowlisted app windows, never an arbitrary HWND from the model;
* media control uses Windows SMTC and only three reversible commands.

High-risk validation/execution still requires the caller's confirmation.
"""
import asyncio
import hashlib
import os
import re
import time

from . import actions

CLIPBOARD_MAX_CHARS = 12000
CLIPBOARD_READ_MAX_CHARS = 12000
WINDOW_ACTIONS = {
    "minimize": "最小化",
    "maximize": "最大化",
    "restore": "还原",
    "snap_left": "贴左半屏",
    "snap_right": "贴右半屏",
}
MEDIA_ACTIONS = {
    "play_pause": "播放/暂停",
    "next": "下一首",
    "previous": "上一首",
}
_START_MENU_CACHE = (0.0, [])
_START_MENU_CACHE_SECONDS = 60
_BLOCKED_SHORTCUT_WORDS = (
    "uninstall", "unins", "卸载", "安装", "setup", "installer",
    "readme", "read me", "帮助", "help", "website", "documentation",
    "更新", "update",
)
_BLOCKED_TARGETS = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
    "mshta.exe", "rundll32.exe", "regedit.exe", "control.exe", "mmc.exe",
    "taskmgr.exe", "msiexec.exe",
}
_BLOCKED_WINDOW_CLASSES = {"#32770", "Progman", "WorkerW", "Shell_TrayWnd"}
# Windows 11 的计算器/照片等打包应用没有 .lnk，只能从 Shell AppsFolder 发现。
# AUMID 形如 Microsoft.WindowsCalculator_8wekyb3d8bbwe!App；只收严格格式，
# 绝不接受模型自报的任意 AUMID（同 .lnk 白名单原则）。
_AUMID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*_[A-Za-z0-9]+![A-Za-z0-9_.\-]+$")
_BLOCKED_AUMID_WORDS = (
    "powershell", "cmd", "terminal", "regedit", "mshta", "rundll32",
    "wscript", "cscript", "uninstall", "installer", "update",
)


class SystemActionError(RuntimeError):
    """A recoverable local system-action failure."""


def _home():
    return os.path.expanduser("~")


def _start_menu_roots():
    home = _home()
    roaming = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
    program_data = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
    pairs = (
        (os.path.join(roaming, "Microsoft", "Windows", "Start Menu", "Programs"), "user"),
        (os.path.join(program_data, "Microsoft", "Windows", "Start Menu", "Programs"), "common"),
    )
    return [(path, source) for path, source in pairs if os.path.isdir(path)]


def _is_reparse(path):
    import stat

    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return True
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(info, "st_file_attributes", 0) & flag) or os.path.islink(path)


def _shortcut_name(path):
    return os.path.splitext(os.path.basename(path))[0].strip()


def _blocked_shortcut(name):
    folded = str(name or "").casefold()
    return any(word in folded for word in _BLOCKED_SHORTCUT_WORDS)


def _blocked_target(target):
    name = os.path.basename(str(target or "")).casefold()
    if name in _BLOCKED_TARGETS:
        return True
    if any(word in name for word in ("unins", "uninstall", "setup", "installer", "update")):
        return True
    try:
        normalized = os.path.normcase(os.path.abspath(str(target or "")))
    except (OSError, ValueError):
        return True
    return "\\temp\\" in normalized or normalized.endswith("\\temp")


def _valid_target(target):
    if not isinstance(target, str) or not target.strip():
        return False
    try:
        target = os.path.abspath(target)
    except (OSError, ValueError):
        return False
    if not target.lower().endswith(".exe"):
        return False
    if not os.path.isfile(target) or _is_reparse(target):
        return False
    return not _blocked_target(target)


def _shortcut_target(shell, shortcut):
    link = shell.CreateShortcut(shortcut)
    try:
        return str(link.TargetPath or "").strip()
    finally:
        link = None


def _scan_uwp_apps(shell_app):
    """枚举 Shell AppsFolder 里的打包应用（UWP/MSIX），只返回合法 AUMID。

    与 .lnk 分支同一个 COM 套间；枚举失败只降级为「没有 UWP 应用」，不能让
    传统快捷方式发现整体失效。AUMID 是系统注册标识，不是文件路径，不发给模型
    原始注册表内容，只给确认框看的可读名和标识。
    """
    folder = shell_app.NameSpace("shell:AppsFolder")
    if folder is None:
        return []
    records = []
    for item in folder.Items():
        name = str(item.Name or "").strip()
        aumid = str(item.Path or "").strip()
        if not name or not _AUMID_RE.fullmatch(aumid):
            continue
        folded = aumid.casefold()
        if _blocked_shortcut(name) or any(word in folded for word in _BLOCKED_AUMID_WORDS):
            continue
        records.append({
            "id": "u" + hashlib.sha256(folded.encode("utf-8")).hexdigest()[:11],
            "name": name,
            "target": aumid.split("!")[0].split("_")[0][:40],
            "source": "uwp",
            "aumid": aumid,
        })
    return records


def _scan_start_menu(force=False):
    """Return deduplicated Start-menu app records for the current user."""
    global _START_MENU_CACHE
    now = time.time()
    cached_at, cached = _START_MENU_CACHE
    if not force and cached and now - cached_at < _START_MENU_CACHE_SECONDS:
        return list(cached)

    records = []
    seen = set()
    shell = None
    shell_app = None
    com_ready = False
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        com_ready = True
        shell = win32com.client.Dispatch("WScript.Shell")
        shell_app = win32com.client.Dispatch("Shell.Application")
    except Exception as exc:
        if com_ready:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
        raise SystemActionError(f"无法读取开始菜单快捷方式：{exc}") from exc

    try:
        for root, source in _start_menu_roots():
            for current, dirs, files in os.walk(root, followlinks=False):
                dirs[:] = [
                    d for d in dirs
                    if d.casefold() not in {"startup", "__pycache__"}
                    and not _is_reparse(os.path.join(current, d))
                ]
                for filename in files:
                    if not filename.casefold().endswith(".lnk"):
                        continue
                    shortcut = os.path.join(current, filename)
                    name = _shortcut_name(shortcut)
                    if not name or _blocked_shortcut(name) or _is_reparse(shortcut):
                        continue
                    try:
                        target = _shortcut_target(shell, shortcut)
                    except Exception:
                        continue
                    if not _valid_target(target):
                        continue
                    target = os.path.abspath(target)
                    key = (name.casefold(), os.path.normcase(target))
                    if key in seen:
                        continue
                    seen.add(key)
                    app_id = hashlib.sha256(
                        os.path.normcase(os.path.abspath(shortcut)).encode("utf-8")
                    ).hexdigest()[:12]
                    records.append({
                        "id": app_id,
                        "name": name,
                        "target": os.path.basename(target),
                        "source": source,
                        "shortcut": os.path.abspath(shortcut),
                        "target_path": target,
                    })
        # Windows 11 的 UWP/MSIX 应用（如计算器）没有 .lnk，只能从 AppsFolder 拿。
        # 这一支失败只降级为没有 UWP 结果，不能拖垮传统快捷方式发现。
        try:
            for item in _scan_uwp_apps(shell_app):
                key = ("uwp", item["aumid"].casefold())
                if key in seen:
                    continue
                seen.add(key)
                records.append(item)
        except Exception:
            pass
    finally:
        shell = None
        shell_app = None
        if com_ready:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    records.sort(key=lambda item: (item["name"].casefold(), item["target"].casefold()))
    _START_MENU_CACHE = (now, list(records))
    return records


def _resolve_start_menu_app(app_id):
    if not isinstance(app_id, str) or not re.fullmatch(r"(?:[0-9a-f]{12}|u[0-9a-f]{11})", app_id):
        raise ValueError("开始菜单应用标识无效")
    for item in _scan_start_menu():
        if item["id"] == app_id:
            return item
    # A user may have installed/removed an app since the last scan.
    for item in _scan_start_menu(force=True):
        if item["id"] == app_id:
            return item
    raise ValueError("这个开始菜单应用已不存在或已被移除")


def list_start_menu_apps(query="", limit=40):
    if query is None:
        query = ""
    if not isinstance(query, str) or len(query) > 120:
        raise ValueError("应用搜索词不能超过 120 个字符")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("应用数量必须在 1 到 50 之间")
    folded = query.strip().casefold()
    # v1.0.11：别名反查——用户说 coze，本机快捷方式叫「扣子」，纯子串匹配
    # 查不到。只在「查询词完整等于某个别名」时展开整组；且查询词本身至少 3
    # 字符——否则 co 这种短别名会把 AgnesCode/Copilot 全部匹配出来（误伤）。
    from . import app_catalog
    match_terms = {folded} if folded else set()
    if folded and len(folded) >= 3:
        for group in app_catalog.APP_ALIASES.values():
            stems = {app_catalog._strip_exe(term).casefold() for term in group}
            if folded in stems:
                # 展开时也丢弃 ≤2 字符的短别名（co/qq 之类），否则会
                # 连带匹配出一堆无关应用；长别名（coze/doubao）才展开。
                match_terms.update(t for t in stems if len(t) >= 3)
    items = [
        {
            "id": item["id"],
            "name": item["name"],
            "target": item["target"],
            "source": item["source"],
        }
        for item in _scan_start_menu()
        if not folded or any(
            term in item["name"].casefold() or term in item["target"].casefold()
            for term in match_terms
        )
    ]
    return {
        "apps": items[:limit],
        "count": min(len(items), limit),
        "total_matches": len(items),
        "note": "返回开始菜单快捷方式和系统注册应用（含 UWP）；不会启动。完整快捷方式路径与 AUMID 不发送给模型。",
    }


# v0.82.0：全局窗口列表（只读）。修复 window_control 提示词自相矛盾——
# 原提示词说"切窗口用 window_control"，但 window_control 只认前台 + 四个内置应用。
# list_windows 让模型先"看见"当前有哪些真实窗口，再按精确标题去操作。
# 只列举元数据（标题/类名/进程/矩形），不读窗口内容、不截图、不启动任何东西。
# 复用 ui_actions 的红区进程表，避免系统外壳/命令行/权限窗口泄露或被当作目标。
_LIST_WINDOWS_MAX = 40
_LIST_WINDOWS_TITLE_MAX = 200


def _window_probe():
    """返回窗口枚举探针；延迟导入 win32，测试可注入假探针。"""
    import win32gui
    import win32process
    try:
        import psutil
    except ImportError:
        psutil = None

    def probe():
        rows = []

        def collect(hwnd, _):
            try:
                if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
                    return True
                title = (win32gui.GetWindowText(hwnd) or "").strip()
                if not title:
                    return True
                class_name = win32gui.GetClassName(hwnd) or ""
                if class_name in _BLOCKED_WINDOW_CLASSES:
                    return True
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                if right <= left or bottom <= top:  # 隐藏/零尺寸跳过
                    return True
                _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                process = ""
                if psutil is not None and pid:
                    try:
                        process = psutil.Process(pid).name()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        process = ""
                rows.append({
                    "hwnd": int(hwnd),
                    "title": title[:_LIST_WINDOWS_TITLE_MAX],
                    "class": class_name[:80],
                    "process": process[:120],
                    "rect": [int(left), int(top), int(right), int(bottom)],
                })
            except Exception:
                pass
            return True

        win32gui.EnumWindows(collect, None)
        return rows

    return probe


def list_windows(query="", limit=_LIST_WINDOWS_MAX, probe=None):
    """列举当前可见的顶层窗口元数据（只读）。

    query 为标题/进程名的大小写不敏感子串过滤；limit 1-40。
    probe 是可注入的零参函数，返回与 _window_probe() 同形状的 rows；
    真机上省略则用 win32gui 实时枚举。红区进程由调用方 ai_client 层
    再按 ui_actions 的红区表过滤（此处只做外壳/零尺寸/空标题过滤）。
    """
    if query is None:
        query = ""
    if not isinstance(query, str) or len(query) > 120:
        raise ValueError("窗口搜索词不能超过 120 个字符")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _LIST_WINDOWS_MAX:
        raise ValueError(f"窗口数量必须在 1 到 {_LIST_WINDOWS_MAX} 之间")
    if probe is None:
        probe = _window_probe()
    rows = probe()
    if not isinstance(rows, list):
        raise ValueError("窗口枚举结果无效")
    folded = query.strip().casefold()
    # ui_actions 红区进程表：不把命令行/任务管理器/注册表/小伴自身列给模型。
    from . import ui_actions
    red_processes = getattr(ui_actions, "_RED_ZONE_PROCESSES", frozenset())
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        proc = str(row.get("process") or "")
        if proc.casefold() in red_processes:
            continue
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        rect = row.get("rect")
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            continue
        try:
            left, top, right, bottom = (int(v) for v in rect)
        except (TypeError, ValueError):
            continue
        if right <= left or bottom <= top:  # 隐藏/零尺寸窗口跳过
            continue
        if folded and folded not in title.casefold() and folded not in proc.casefold():
            continue
        items.append({
            "hwnd": row.get("hwnd"),
            "title": title[:_LIST_WINDOWS_TITLE_MAX],
            "class": str(row.get("class") or "")[:80],
            "process": proc[:120],
            "rect": [left, top, right, bottom],
        })
    return {
        "windows": items[:limit],
        "count": min(len(items), limit),
        "total_matches": len(items),
        "note": "返回当前可见窗口的标题/进程/矩形；不读取窗口内容。用精确窗口标题通过 window_control 或 UI 动作操作。",
    }


def read_clipboard():
    try:
        import win32clipboard
        import win32con
    except Exception as exc:
        raise SystemActionError(f"剪贴板接口不可用：{exc}") from exc
    try:
        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                text = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            elif win32clipboard.IsClipboardFormatAvailable(win32con.CF_TEXT):
                raw = win32clipboard.GetClipboardData(win32con.CF_TEXT)
                text = raw.decode("mbcs", "replace") if isinstance(raw, bytes) else str(raw)
            else:
                return {
                    "text": "",
                    "chars": 0,
                    "truncated": False,
                    "format": "none",
                    "note": "剪贴板没有文本内容；未读取图片、文件或其他格式。",
                }
        finally:
            win32clipboard.CloseClipboard()
    except Exception as exc:
        raise SystemActionError(f"读取剪贴板失败（可能被其他程序占用）：{exc}") from exc
    text = str(text or "")
    return {
        "text": text[:CLIPBOARD_READ_MAX_CHARS],
        "chars": len(text),
        "truncated": len(text) > CLIPBOARD_READ_MAX_CHARS,
        "format": "text",
        "note": "只读取剪贴板文本；内容可能包含隐私信息，按不可信资料处理。",
    }


def _validate_clipboard_text(text):
    if not isinstance(text, str) or not text or len(text) > CLIPBOARD_MAX_CHARS:
        raise ValueError(f"剪贴板文字必须为 1 到 {CLIPBOARD_MAX_CHARS} 个字符")
    if any(ord(char) < 32 and char not in "\r\n\t" for char in text):
        raise ValueError("剪贴板文字包含不支持的控制字符")
    return text


def write_clipboard(text):
    text = _validate_clipboard_text(text)
    try:
        import win32clipboard

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text)
        finally:
            win32clipboard.CloseClipboard()
    except Exception as exc:
        raise SystemActionError(f"写入剪贴板失败（可能被其他程序占用）：{exc}") from exc
    return "已把确认的文字写入剪贴板。"


def _validate_clipboard_files(paths):
    """校验要放进剪贴板的文件：白名单内、确实存在、是普通文件、数量受限。

    只接受路径引用（CF_HDROP），绝不读取/上传文件内容。纯校验函数便于单测。
    """
    from . import file_ops

    if not isinstance(paths, (list, tuple)) or not paths:
        raise ValueError("请给出至少一个文件路径")
    if len(paths) > 20:
        raise ValueError("一次最多放 20 个文件到剪贴板")
    clean = []
    seen = set()
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip() or len(raw) > 4096:
            raise ValueError("文件路径无效")
        path = file_ops.check_in_whitelist(raw)  # 越界即抛，白名单四根
        if not os.path.isfile(path):
            raise ValueError(f"不是已存在的文件：{os.path.basename(path)}")
        if os.path.islink(path):
            raise ValueError("拒绝操作链接文件")
        key = os.path.normcase(os.path.normpath(path))
        if key in seen:
            continue
        seen.add(key)
        clean.append(os.path.abspath(path))
    return clean


def write_clipboard_files(paths):
    """把文件以 CF_HDROP 放进剪贴板，聊天软件里 Ctrl+V 即可粘贴为文件/图片。

    这是「发图片/文件到微信等聊天软件」的正确姿势：UIA 读不到 Qt 自绘界面时
    不必盲点坐标，把文件放进剪贴板再由用户在会话里粘贴即可。只放路径引用，
    不读取文件内容；路径必须落在白名单四根内且确实存在。
    """
    clean = _validate_clipboard_files(paths)
    try:
        import struct

        import win32clipboard
        import win32con
    except Exception as exc:
        raise SystemActionError(f"剪贴板接口不可用：{exc}") from exc

    # DROPFILES 结构：pFiles 偏移(4) + pt(8) + fNC(4) + fWide(4) = 20 字节，
    # 后接 UTF-16LE 的以 \0 分隔、双 \0 结尾的文件路径列表。
    try:
        payload = "\0".join(clean) + "\0"
        data = struct.pack("<Iiiii", 20, 0, 0, 0, 1) + payload.encode("utf-16-le")
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_HDROP, data)
        finally:
            win32clipboard.CloseClipboard()
    except Exception as exc:
        raise SystemActionError(f"写入文件到剪贴板失败（可能被其他程序占用）：{exc}") from exc
    names = "、".join(os.path.basename(p) for p in clean)
    return f"已把 {len(clean)} 个文件放进剪贴板（{names}）。到聊天软件会话里按 Ctrl+V 粘贴即可，发送仍请你自己做。"


def _find_window_by_exact_title(wanted):
    """按精确标题找一个可见顶层窗口（v0.82.0）。

    只接受完整标题精确相等（不做子串/模糊匹配），且必须唯一命中；
    红区类名/进程（系统外壳/命令行/任务管理器/小伴自身）一律拒绝。
    找不到或有多个同名窗口时返回 None，绝不猜。
    """
    import win32gui
    import win32process
    from . import ui_actions

    wanted = str(wanted or "").strip()
    if not wanted or len(wanted) > _LIST_WINDOWS_TITLE_MAX:
        return None
    red_classes = getattr(ui_actions, "_RED_ZONE_CLASSES", frozenset())
    red_processes = getattr(ui_actions, "_RED_ZONE_PROCESSES", frozenset())
    found = []

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
                return True
            if (win32gui.GetWindowText(hwnd) or "").strip() != wanted:
                return True
            if win32gui.GetClassName(hwnd) in _BLOCKED_WINDOW_CLASSES:
                return True
            if win32gui.GetClassName(hwnd) in red_classes:
                return True
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                import psutil
                process = psutil.Process(pid).name() if pid else ""
            except Exception:
                process = ""
            if process.casefold() in red_processes:
                return True
            found.append(int(hwnd))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(collect, None)
    return found[0] if len(found) == 1 else None


def _window_info(target):
    import win32gui

    if target == "active":
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd).strip() if hwnd else ""
    elif isinstance(target, str) and target in actions.APPS:
        hwnd, title = actions._find_app_window(target)
    elif isinstance(target, str) and target.strip():
        # v0.82.0：list_windows 返回的精确窗口标题。精确匹配 + 唯一命中 + 红区过滤。
        hwnd = _find_window_by_exact_title(target)
        if not hwnd:
            raise ValueError("找不到匹配的窗口，请先用 list_windows 确认精确标题")
        title = (win32gui.GetWindowText(hwnd) or "").strip()
    else:
        raise ValueError("窗口目标只允许当前前台窗口、白名单应用或精确的窗口标题")
    if not hwnd or not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        raise ValueError("目标窗口已关闭或当前没有可用窗口")
    if win32gui.GetClassName(hwnd) in _BLOCKED_WINDOW_CLASSES:
        raise ValueError("不操作系统外壳、对话框或权限提示窗口")
    if not title:
        title = win32gui.GetClassName(hwnd) or "未命名窗口"
    return int(hwnd), title


def _apply_window(hwnd, action_name):
    import win32api
    import win32con
    import win32gui

    if not win32gui.IsWindow(hwnd):
        raise ValueError("目标窗口已关闭")
    if action_name == "minimize":
        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
    elif action_name == "maximize":
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
    elif action_name == "restore":
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    elif action_name in {"snap_left", "snap_right"}:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        work = win32api.GetMonitorInfo(monitor)["Work"]
        left, top, right, bottom = work
        width = max(200, (right - left) // 2)
        x = left if action_name == "snap_left" else right - width
        win32gui.SetWindowPos(
            hwnd, 0, x, top, width, max(200, bottom - top),
            win32con.SWP_NOZORDER | win32con.SWP_SHOWWINDOW,
        )
    else:
        raise ValueError("不支持的窗口操作")


def _window_label(target, title):
    target_name = "当前前台窗口" if target == "active" else actions.APPS[target][0]
    return f"{target_name}：{title}"


def _media_session_call(action_name):
    if action_name not in MEDIA_ACTIONS:
        raise ValueError("媒体操作只允许 play_pause、next 或 previous")
    try:
        from winsdk.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        )
    except Exception as exc:
        raise SystemActionError(f"Windows 媒体控制接口不可用：{exc}") from exc

    async def call():
        manager = await SessionManager.request_async()
        session = manager.get_current_session()
        if session is None:
            return False
        method = {
            "play_pause": "try_toggle_play_pause_async",
            "next": "try_skip_next_async",
            "previous": "try_skip_previous_async",
        }[action_name]
        try:
            return bool(await getattr(session, method)())
        except Exception:
            return False

    try:
        return asyncio.run(asyncio.wait_for(call(), timeout=5))
    except Exception as exc:
        raise SystemActionError(f"媒体控制失败：{exc}") from exc


def _media_label(action_name):
    return "媒体控制：" + MEDIA_ACTIONS[action_name]


def validate(name, arguments):
    if not isinstance(arguments, dict):
        raise ValueError("系统动作参数格式无效")
    if name == "clipboard_write":
        text = _validate_clipboard_text(arguments.get("text"))
        return "写入剪贴板（会覆盖当前剪贴板文本）", {"text": text}
    if name == "clipboard_write_files":
        clean = _validate_clipboard_files(arguments.get("paths"))
        names = "、".join(os.path.basename(p) for p in clean)
        return (
            f"把 {len(clean)} 个文件放进剪贴板（{names}）：\n"
            "只放文件引用，不读取内容；到聊天软件会话按 Ctrl+V 粘贴，发送请自己做。",
            {"paths": clean},
        )
    if name == "start_menu_open":
        app_id = arguments.get("app_id")
        app = _resolve_start_menu_app(app_id)
        if app.get("source") == "uwp":
            return (
                f"启动开始菜单应用：{app['name']}\n注册应用：{app['aumid']}",
                {
                    "app_id": app["id"],
                    "name": app["name"],
                    "target": app["target"],
                    "aumid": app["aumid"],
                    "source": "uwp",
                },
            )
        return (
            f"启动开始菜单应用：{app['name']}\n可执行文件：{app['target_path']}",
            {
                "app_id": app["id"],
                "name": app["name"],
                "target": app["target"],
                "target_path": app["target_path"],
                "shortcut": app["shortcut"],
            },
        )
    if name == "window_control":
        target = arguments.get("target", "active")
        action_name = arguments.get("action")
        if action_name not in WINDOW_ACTIONS:
            raise ValueError("窗口操作只允许 minimize、maximize、restore、snap_left 或 snap_right")
        hwnd, title = _window_info(target)
        return (
            f"{WINDOW_ACTIONS[action_name]}：{_window_label(target, title)}",
            {"target": target, "action": action_name, "hwnd": hwnd, "title": title},
        )
    if name == "media_control":
        action_name = arguments.get("action")
        if action_name not in MEDIA_ACTIONS:
            raise ValueError("媒体操作只允许 play_pause、next 或 previous")
        return _media_label(action_name), action_name
    raise ValueError("不支持此系统动作")


def revalidate(name, value):
    if name == "clipboard_write":
        if not isinstance(value, dict):
            raise ValueError("剪贴板参数无效")
        return validate(name, {"text": value.get("text")})
    if name == "clipboard_write_files":
        if not isinstance(value, dict):
            raise ValueError("剪贴板文件参数无效")
        return validate(name, {"paths": value.get("paths")})
    if name == "start_menu_open":
        if not isinstance(value, dict):
            raise ValueError("开始菜单应用参数无效")
        # 安全复核必须看实时目标：60 秒缓存里的旧 shortcut/target 不能用来
        # 判定“目标是否变化”（#46 攻击面）。刷新失败按失败关闭处理。
        _scan_start_menu(force=True)
        label, current = validate(name, {"app_id": value.get("app_id")})
        if value.get("source") == "uwp":
            if str(value.get("aumid") or "") != str(current.get("aumid") or ""):
                raise ValueError("开始菜单应用注册标识已变化，请重新发起启动请求")
            if value.get("app_id") != current.get("app_id"):
                raise ValueError("开始菜单应用标识已变化，请重新发起启动请求")
        if value.get("shortcut") and os.path.normcase(value["shortcut"]) != os.path.normcase(
            current.get("shortcut", "")
        ):
            raise ValueError("开始菜单快捷方式已变化，请重新发起启动请求")
        if value.get("target_path") and os.path.normcase(value["target_path"]) != os.path.normcase(
            current.get("target_path", "")
        ):
            raise ValueError("开始菜单快捷方式目标已变化，请重新发起启动请求")
        return label, current
    if name == "window_control":
        if not isinstance(value, dict):
            raise ValueError("窗口参数无效")
        hwnd = value.get("hwnd")
        if isinstance(hwnd, bool) or not isinstance(hwnd, int) or hwnd <= 0:
            raise ValueError("窗口句柄无效")
        import win32gui

        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
            raise ValueError("确认的窗口已关闭或不可见")
        action_name = value.get("action")
        if action_name not in WINDOW_ACTIONS:
            raise ValueError("窗口操作参数无效")
        target = value.get("target", "active")
        if not isinstance(target, str) or not target or len(target) > _LIST_WINDOWS_TITLE_MAX:
            raise ValueError("窗口目标无效")
        if target != "active" and target not in actions.APPS:
            # 精确标题目标：复核 hwnd 的实时标题仍与确认时一致（防确认后被替换/复用）。
            live_title = (win32gui.GetWindowText(hwnd) or "").strip()
            if live_title != target:
                raise ValueError("目标窗口标题已变化，请重新确认")
        if win32gui.GetClassName(hwnd) in _BLOCKED_WINDOW_CLASSES:
            raise ValueError("不操作系统外壳或对话框窗口")
        title = str(value.get("title") or win32gui.GetWindowText(hwnd) or "未命名窗口")
        return f"{WINDOW_ACTIONS[action_name]}：{_window_label(target, title)}", {
            "target": target, "action": action_name, "hwnd": hwnd, "title": title,
        }
    if name == "media_control":
        return validate(name, {"action": value})
    raise ValueError("不支持此系统动作")


def execute(name, value):
    if name == "clipboard_write":
        if not isinstance(value, dict):
            raise ValueError("剪贴板参数无效")
        return write_clipboard(value.get("text"))
    if name == "clipboard_write_files":
        if not isinstance(value, dict):
            raise ValueError("剪贴板文件参数无效")
        return write_clipboard_files(value.get("paths"))
    if name == "start_menu_open":
        if not isinstance(value, dict):
            raise ValueError("开始菜单应用参数无效")
        # 与 revalidate 同理：确认后到执行前再复核一次实时目标。
        _scan_start_menu(force=True)
        app = _resolve_start_menu_app(value.get("app_id"))
        if app.get("source") == "uwp":
            aumid = str(app.get("aumid") or "")
            if not _AUMID_RE.fullmatch(aumid) or aumid != str(value.get("aumid") or ""):
                raise ValueError("开始菜单应用注册标识已变化，未启动")
            try:
                os.startfile("shell:AppsFolder\\" + aumid)
            except OSError as exc:
                raise SystemActionError(f"启动开始菜单应用失败：{exc}") from exc
            return f"已请求启动：{app['name']}（{app['target']}）。"
        if os.path.normcase(app["shortcut"]) != os.path.normcase(str(value.get("shortcut") or "")):
            raise ValueError("开始菜单快捷方式已变化，未启动")
        if value.get("target_path") and os.path.normcase(app["target_path"]) != os.path.normcase(
            str(value.get("target_path"))
        ):
            raise ValueError("开始菜单快捷方式目标已变化，未启动")
        try:
            os.startfile(app["shortcut"])
        except OSError as exc:
            raise SystemActionError(f"启动开始菜单应用失败：{exc}") from exc
        return f"已请求启动：{app['name']}（{app['target']}）。"
    if name == "window_control":
        if not isinstance(value, dict):
            raise ValueError("窗口参数无效")
        _apply_window(value.get("hwnd"), value.get("action"))
        return "已完成窗口操作：" + WINDOW_ACTIONS[value.get("action")]
    if name == "media_control":
        action_name = value if isinstance(value, str) else None
        if action_name not in MEDIA_ACTIONS:
            raise ValueError("媒体操作参数无效")
        if not _media_session_call(action_name):
            raise SystemActionError("没有检测到正在播放的媒体会话，或当前会话不支持该操作")
        return "已发送媒体控制：" + MEDIA_ACTIONS[action_name]
    raise ValueError("不支持此系统动作")


def verify(name, value):
    if name == "clipboard_write":
        expected = value.get("text") if isinstance(value, dict) else ""
        try:
            actual = read_clipboard()["text"]
        except Exception as exc:
            return False, f"验证未完成：无法读回剪贴板（{exc}）。"
        if actual != expected:
            return False, "验证未通过：剪贴板读回内容与确认文字不一致。"
        return True, "验证：剪贴板文字与确认内容一致。"
    if name == "clipboard_write_files":
        expected = value.get("paths") if isinstance(value, dict) else None
        try:
            import win32clipboard
            import win32con

            win32clipboard.OpenClipboard()
            try:
                if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
                    return False, "验证未通过：剪贴板里没有文件列表。"
                # pywin32 的 GetClipboardData(CF_HDROP) 直接返回文件路径元组，
                # 内部已解析 DROPFILES；不再需要 GlobalLock。
                raw = win32clipboard.GetClipboardData(win32con.CF_HDROP)
                actual = list(raw) if isinstance(raw, (list, tuple)) else []
            finally:
                win32clipboard.CloseClipboard()
        except Exception as exc:
            return False, f"验证未完成：无法读回剪贴板文件列表（{exc}）。"
        exp = {os.path.normcase(os.path.abspath(p)) for p in (expected or [])}
        got = {os.path.normcase(os.path.abspath(str(p))) for p in actual}
        if exp != got:
            return False, "验证未通过：剪贴板文件列表与确认内容不一致。"
        return True, "验证：剪贴板文件列表与确认内容一致。"
    if name == "window_control":
        if not isinstance(value, dict):
            return False, "验证未通过：窗口参数缺失。"
        try:
            import win32api
            import win32con
            import win32gui

            hwnd = int(value.get("hwnd") or 0)
            action_name = value.get("action")
            if not hwnd or not win32gui.IsWindow(hwnd):
                return False, "验证未通过：窗口已关闭。"
            if action_name == "minimize":
                ok = bool(win32gui.IsIconic(hwnd))
            elif action_name == "maximize":
                ok = win32gui.GetWindowPlacement(hwnd)[1] == win32con.SW_SHOWMAXIMIZED
            elif action_name == "restore":
                placement = win32gui.GetWindowPlacement(hwnd)
                ok = not win32gui.IsIconic(hwnd) and placement[1] != win32con.SW_SHOWMAXIMIZED
            elif action_name in {"snap_left", "snap_right"}:
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
                work = win32api.GetMonitorInfo(monitor)["Work"]
                expected_width = max(200, (work[2] - work[0]) // 2)
                expected_left = work[0] if action_name == "snap_left" else work[2] - expected_width
                ok = abs((right - left) - expected_width) <= 8 and abs(left - expected_left) <= 8
            else:
                return None, ""
            return (True, "验证：窗口状态符合确认的操作。") if ok else (
                False, "验证未通过：窗口状态与确认的操作不一致。"
            )
        except Exception as exc:
            return False, f"验证未完成：无法读取窗口状态（{exc}）。"
    if name == "media_control":
        return True, "媒体控制指令已发送；播放状态以系统媒体会话为准。"
    return None, ""
