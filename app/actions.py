"""Allowlisted desktop actions.

A user-approved plan may batch low-risk navigation/volume steps; high-risk
steps still require their own confirmation at execution time.
"""
import ctypes
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.parse
import webbrowser
from ctypes import wintypes

APPS = {
    "notepad": ("记事本", "notepad.exe"),
    "calculator": ("计算器", "calc.exe"),
    "explorer": ("文件资源管理器", "explorer.exe"),
    "paint": ("画图", "mspaint.exe"),
}
APP_PROCESS_NAMES = {
    "notepad": {"notepad.exe"},
    "calculator": {"calc.exe", "calculator.exe", "calculatorapp.exe"},
    "explorer": {"explorer.exe"},
    "paint": {"mspaint.exe", "paintstudio.view.exe"},
}

# v0.55.0（自检 B7）：发现层应用的「显示名/快捷方式名 → 真实进程名」别名表。
# 根因：此前只拿启动文件名 stem+".exe" 猜进程名，Edge 快捷方式叫
# "Microsoft Edge.lnk" 猜出 "microsoft edge.exe"，真实是 msedge.exe → 漏判重复打开。
# 这里只放「名字与进程名不一致」的常见软件；名字一致的走启动文件名兜底。
APP_PROCESS_ALIASES = {
    "microsoft edge": {"msedge.exe"},
    "edge": {"msedge.exe"},
    "google chrome": {"chrome.exe"},
    "chrome": {"chrome.exe"},
    "qq": {"qq.exe"},
    "tim": {"tim.exe"},
    "wechat": {"wechat.exe", "weixin.exe"},
    "微信": {"wechat.exe", "weixin.exe"},
    "dingtalk": {"dingtalk.exe"},
    "钉钉": {"dingtalk.exe"},
    "wps": {"wps.exe", "et.exe", "wpp.exe"},
    "知乎": {"zhihu.exe"},
    "notepad++": {"notepad++.exe"},
    "visual studio code": {"code.exe"},
    "code": {"code.exe"},
    "spotify": {"spotify.exe"},
    "telegram": {"telegram.exe"},
    "firefox": {"firefox.exe"},
}


def expected_process_names(title=None, launcher=None):
    """纯函数：按显示名 + 启动文件名推断目标进程名集合（小写 .exe）。

    供 find_running_app_window 复用，便于单测；不碰任何系统 API。
    结果宁可多放别名（可能多匹配到一个进程），也不漏——但调用方的
    窗口标题精确相等兜底保证不会误聚焦到无关窗口。
    """
    wanted = set()
    name = str(title or "").strip()
    low = name.lower()
    for key, names in APP_PROCESS_NAMES.items():
        if name == APPS.get(key, ("", ""))[0]:
            wanted.update(names)
    # 品牌别名：标题整名或启动文件名 stem 命中。
    stem = os.path.splitext(os.path.basename(str(launcher or "")))[0].strip().lower()
    stem_has_alias = False
    for alias, names in APP_PROCESS_ALIASES.items():
        if low == alias or stem == alias:
            wanted.update(names)
            if stem == alias:
                stem_has_alias = True
    # 微信特殊中文关键词（历史行为保留）。
    if "微信" in name or "weixin" in low or "wechat" in low:
        wanted.update({"weixin.exe", "wechat.exe"})
    # 兜底：启动文件名 stem + .exe（名字与进程名一致的多数软件）。
    # 已命中别名表的 stem 不再加猜测名（如 microsoft edge.exe 并不存在）。
    if stem and not stem_has_alias:
        wanted.add(stem + ".exe")
    return wanted

# v0.22.0 open_app 任意应用：validate 解析到的本机应用缓存（名字小写 ->
# (标题, 启动目标)）。execute/revalidate 优先复用缓存，miss 时重新发现，
# 应用被卸载时会如实报错而不是带着旧路径硬启。
_DISCOVERED_APPS = {}

# 应用名禁止出现的内容：路径分隔符/Windows 文件名非法字符/控制字符。
# open_app 只按「应用名称」发现本机安装，不接受直接给路径。
_APP_NAME_FORBIDDEN_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _validate_open_app(key):
    """open_app 允许任意本机已安装应用：先查内置四件套，再按名字发现。"""
    if not isinstance(key, str) or not key.strip():
        raise ValueError("请告诉小伴要打开哪个应用（应用名称）")
    name = key.strip()
    if len(name) > 64 or _APP_NAME_FORBIDDEN_RE.search(name):
        raise ValueError("应用名只能是名称本身，不接受路径或特殊字符")
    lower = name.lower()
    if lower in APPS:
        title, _exe = APPS[lower]
        return f"打开应用：{title}", lower
    # 内置四件套的中文显示名反查（用户喊「计算器」「画图」不用绕发现层）。
    for akey, (atitle, _exe) in APPS.items():
        if name == atitle:
            return f"打开应用：{atitle}", akey
    from . import app_catalog
    hit = app_catalog.resolve(name)
    if hit is None:
        # v1.0.11：查不到时把候选列出来，让模型照着让用户点名，
        # 不再空抛「没找到」逼它自己嘴炮补台。候选只有可读名，不含路径。
        candidates = app_catalog.suggest_candidates(name)
        hint = ("；本机相似应用：" + "、".join(candidates)) if candidates else ""
        raise ValueError(
            f"没有在本机找到叫「{name}」的应用（已查开始菜单、桌面快捷方式、"
            "系统应用注册表和 PATH）" + hint +
            "；请从候选里点一个准确名字，或确认已安装该应用"
        )
    title, _launcher = hit
    # 别名（coze/扣子）解析到的真实名字回写缓存键，执行阶段按同一键复核。
    _DISCOVERED_APPS[lower] = hit
    return f"打开应用：{title}", lower


def _resolve_open_app(key):
    """Resolve a previously validated open_app value to (title, launcher)."""
    if key in APPS:
        return APPS[key]
    from . import app_discovery
    hit = _DISCOVERED_APPS.get(key)
    if hit is None:
        # v1.0.11：与校验阶段同源，别名（coze/扣子）在执行阶段同样能解析。
        from . import app_catalog
        hit = app_catalog.resolve(key)
        if hit is None:
            raise ValueError("找不到这个应用，启动已取消")
    # v0.53.0（B9）：执行前再复核一次启动目标，缓存/注册表被改也不能
    # 把确认过的普通名字换成命令宿主。
    return app_discovery.require_safe_launcher(key, hit)

ACTION_NAMES = {
    "open_website", "browser_navigate", "browser_click", "browser_fill",
    "bsk_session_start", "bsk_session_stop", "bsk_navigate", "bsk_click", "bsk_fill",
    "clipboard_write", "clipboard_write_files", "start_menu_open", "window_control", "media_control",
    "open_app", "focus_app", "adjust_volume", "set_volume", "open_settings", "open_file",
    "type_text", "create_text_file", "clean_temp_files",
    "end_process", "toggle_startup", "rebuild_index", "network_repair", "sfc_scan",
    "firewall_rule_lookup", "set_power_plan",  # v0.63.0：切换电源计划
    "restart_service",  # v0.64.0：重启白名单服务
    "dism_scan",  # v0.66.0：DISM 组件存储只读扫描
    "edit_hosts",  # v0.67.0：编辑 hosts 系统文件
    "empty_recycle_bin",  # v0.69.0：清空回收站
    "send_mail",  # v0.73.0：发送邮件（QQ 邮箱）
    "create_calendar_event",  # v0.74.0：新建日历日程（QQ 邮箱日历，CalDAV）
    "delete_calendar_event",  # v0.75.0：删除日历日程（QQ 邮箱日历，CalDAV DELETE）
    "send_hotkey", "read_ui_tree", "diagnose_uia", "find_text_on_screen", "ui_read_control",
    "ui_click", "ui_select", "ui_fill", "mouse_click", "open_chat_conversation",
    "search_chat_conversation", "click_text_in_window",  # v0.62.0：看图点字一步式
    "mouse_scroll", "mouse_drag", "mouse_double_click", "mouse_right_click",  # v0.82.0：键鼠原语
    "append_text_file", "overwrite_text_file", "make_dir", "copy_file",
    "move_path", "delete_path", "xlsx_write_cells", "docx_write_text",
    "create_docx", "create_xlsx", "create_pptx", "create_pdf",  # v0.84.0：从零新建四类文档
    "delegate_cli", "delegate_stop", "delegate_gui", "agent_register",
}

# v0.49.0：高风险清单只保留一处——CapabilityRegistry（capabilities.high_risk_names()，
# 即确认闸门实际查的那份）。以前这里另抄一份，两份各改各的迟早会漂移。
# 旧名字 ``HIGH_RISK_ACTIONS`` 继续可用，只是改为从注册表取数。
# capabilities 在导入时要用到本模块，所以这里等真正访问时再去取。
def _high_risk_actions():
    from . import capabilities

    return frozenset(capabilities.high_risk_names())


def __getattr__(name):
    if name == "HIGH_RISK_ACTIONS":
        return _high_risk_actions()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
UNDOABLE_ACTIONS = {
    "create_text_file", "append_text_file", "overwrite_text_file",
    "make_dir", "copy_file", "move_path", "xlsx_write_cells", "docx_write_text",
    "create_docx", "create_xlsx", "create_pptx", "create_pdf",  # v0.84.0：新建文档撤销=移回收站
    "set_volume",  # v0.79.0：精确音量，旧值存 undo_receipt，可一键恢复
}
OPENABLE_EXTENSIONS = {
    ".txt", ".md", ".csv", ".json", ".log", ".pdf",
    ".docx", ".pptx", ".xlsx",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    ".mp3", ".wav", ".mp4", ".mkv", ".mov", ".avi",
}
MAX_OPEN_FILE_BYTES = 500 * 1024 * 1024
VOLUME_KEYS = {"up": 0xAF, "down": 0xAE, "mute": 0xAD}
OUTPUT_EXTENSIONS = {".txt", ".md", ".csv"}
SETTINGS_PAGES = {
    "display": ("显示", "ms-settings:display"),
    "sound": ("声音", "ms-settings:sound"),
    "network": ("网络和 Internet", "ms-settings:network-status"),
    "storage": ("存储", "ms-settings:storage"),
    "startup": ("启动应用", "ms-settings:startupapps"),
    "bluetooth": ("蓝牙", "ms-settings:bluetooth"),
    "microphone_privacy": ("麦克风隐私", "ms-settings:privacy-microphone"),
    "camera_privacy": ("摄像头隐私", "ms-settings:privacy-webcam"),
}


def _output_folder():
    """Return a fixed app-owned folder under the user's Windows Documents."""
    try:
        from win32com.shell import shell, shellcon
        documents = shell.SHGetFolderPath(0, shellcon.CSIDL_PERSONAL, None, 0)
    except Exception:
        documents = os.path.join(os.path.expanduser("~"), "Documents")
    return os.path.join(documents, "小伴输出")


def _desktop_folder():
    """v0.56.2：用户桌面的真实路径（Windows 已知文件夹；失败退回 ~/Desktop）。"""
    try:
        from win32com.shell import shell, shellcon
        return shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)
    except Exception:
        return os.path.join(os.path.expanduser("~"), "Desktop")


# v0.56.2：create_text_file 可写位置。output=小伴输出（默认，原行为），desktop=桌面（大哥 2026-11-28 拍板放开）。
_CREATE_LOCATIONS = {"output": "文档\\小伴输出", "desktop": "桌面"}


def _create_folder(location):
    return _desktop_folder() if location == "desktop" else _output_folder()


def _find_app_window(app, preferred_hwnd=None):
    """Return the first visible top-level window belonging to an allowlisted app."""
    import psutil
    import win32gui
    import win32process

    candidates = []

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.GetClassName(hwnd) == "#32770":
                return True  # Ignore file pickers and other modal dialogs.
            title = win32gui.GetWindowText(hwnd).strip()
            if not title:
                return True
            _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
            process_name = psutil.Process(pid).name().lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied, win32gui.error):
            return True
        if process_name in APP_PROCESS_NAMES[app]:
            candidates.append((hwnd, title))
        return True

    win32gui.EnumWindows(collect, None)
    if preferred_hwnd is not None:
        for candidate in candidates:
            if candidate[0] == preferred_hwnd:
                return candidate
        return None, ""
    return candidates[0] if candidates else (None, "")


def _validate_open_path(path):
    """Validate one explicit local file for default-app opening."""
    import stat

    if not isinstance(path, str) or not path.strip() or len(path) > 4096:
        raise ValueError("要打开的文件路径无效")
    path = os.path.abspath(os.path.expanduser(path.strip()))
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        raise ValueError("要打开的文件不存在或无法访问")
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if os.path.islink(path) or getattr(info, "st_file_attributes", 0) & reparse_flag:
        raise ValueError("不打开链接或重解析点文件")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("只能打开普通文件")
    if info.st_size > MAX_OPEN_FILE_BYTES:
        raise ValueError("文件超过 500MB 打开上限")
    extension = os.path.splitext(path)[1].lower()
    if extension not in OPENABLE_EXTENSIONS:
        raise ValueError("这个文件格式不在可打开白名单中")

    from . import file_index

    normalized = os.path.normcase(os.path.realpath(path))
    roots = [os.path.normcase(os.path.realpath(root)) for root in file_index.default_roots()]
    if not any(
        normalized.startswith(root + os.sep) or normalized == root
        for root in roots
    ):
        raise ValueError("只允许打开 Desktop、Documents、Downloads 中的文件")
    return path, extension


def is_high_risk(name):
    return name in _high_risk_actions()


def value_key(value):
    """Stable digest used to check that an action still has its approved value."""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate(name, arguments):
    """Return a human-readable confirmation label and normalized value."""
    if not isinstance(arguments, dict):
        raise ValueError("操作参数格式无效")

    if name == "open_website":
        url = arguments.get("url")
        if not isinstance(url, str) or len(url) > 2048:
            raise ValueError("网址无效")
        url = url.strip()
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("只允许打开标准 HTTP 或 HTTPS 网址")
        return f"打开网站：{url}", url

    if name == "open_app":
        return _validate_open_app(arguments.get("app"))

    if name == "focus_app":
        key = arguments.get("app")
        if not isinstance(key, str) or key.lower() not in APPS:
            raise ValueError("这个应用不在允许操作的清单中")
        key = key.lower()
        title, _exe = APPS[key]
        hwnd, window_title = _find_app_window(key, arguments.get("hwnd"))
        if hwnd is None:
            raise ValueError(f"{title}目标窗口已关闭或当前没有可用窗口")
        return f"切换到{title}窗口：{window_title}", {"app": key, "hwnd": hwnd}

    if name == "adjust_volume":
        direction = arguments.get("direction")
        if direction not in VOLUME_KEYS:
            raise ValueError("音量操作只允许 up、down 或 mute")
        labels = {"up": "系统音量增加一档", "down": "系统音量降低一档", "mute": "切换系统静音状态"}
        return labels[direction], direction

    if name == "set_volume":
        # v0.79.0：精确音量。level 必须是 0-100 整数，复用引擎的纯校验函数。
        from . import system_volume
        level = system_volume.clamp_level(arguments.get("level"))
        return f"把系统音量设置为 {level}%", {"level": level}

    if name == "open_settings":
        page = arguments.get("page")
        if not isinstance(page, str) or page not in SETTINGS_PAGES:
            raise ValueError("这个 Windows 设置页面不在允许清单中")
        title, uri = SETTINGS_PAGES[page]
        return f"打开 Windows 设置：{title}（只打开页面，不代替你修改设置）", {"page": page, "uri": uri}

    if name == "open_file":
        path, _extension = _validate_open_path(arguments.get("path"))
        return f"用默认应用打开文件：{path}", {"path": path}

    if name == "type_text":
        app = arguments.get("app", "notepad")
        text = arguments.get("text")
        if app != "notepad":
            raise ValueError("目前只允许向记事本输入文字")
        if not isinstance(text, str) or not text.strip() or len(text) > 20000:
            raise ValueError("输入文字必须为 1 到 20000 个字符")
        if any(ord(char) < 32 and char not in "\r\n\t" for char in text):
            raise ValueError("输入文字包含不支持的控制字符")
        hwnd, window_title = _find_app_window("notepad", arguments.get("hwnd"))
        if arguments.get("hwnd") is not None and hwnd is None:
            raise ValueError("确认的记事本窗口已关闭，请重新发起输入请求")
        title = f"现有窗口：{window_title}" if hwnd else "将新开记事本窗口"
        return f"向记事本输入文字（{title}）", {"app": "notepad", "text": text, "hwnd": hwnd}

    if name == "create_text_file":
        filename = arguments.get("filename")
        content = arguments.get("content")
        if not isinstance(filename, str) or not 1 <= len(filename) <= 100:
            raise ValueError("文件名必须为 1 到 100 个字符")
        if filename in {".", ".."} or filename.endswith((".", " ")) or re.search(r'[<>:"/\\|?*\x00-\x1f]', filename):
            raise ValueError("文件名包含不允许的路径或控制字符")
        stem, ext = os.path.splitext(filename)
        if not stem or ext.lower() not in OUTPUT_EXTENSIONS:
            raise ValueError("只允许创建 .txt、.md 或 .csv 文件")
        if stem.rstrip(" .").upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
            raise ValueError("该文件名是 Windows 保留名称")
        if not isinstance(content, str) or not content.strip() or len(content) > 20000:
            raise ValueError("文件内容必须为 1 到 20000 个字符")
        if any(ord(char) < 32 and char not in "\r\n\t" for char in content):
            raise ValueError("文件内容包含不支持的控制字符")
        location = arguments.get("location") or "output"
        if location not in _CREATE_LOCATIONS:
            raise ValueError("location 只能是 output（小伴输出）或 desktop（桌面）")
        folder = _create_folder(location)
        path = os.path.join(folder, filename)
        if os.path.exists(path):
            raise ValueError("同名文件已存在；为防止覆盖，请换一个文件名")
        return (
            f"创建文件：{_CREATE_LOCATIONS[location]}\\{filename}",
            {"path": path, "filename": filename, "content": content, "location": location},
        )

    if name == "clean_temp_files":
        if arguments:
            raise ValueError("临时文件清理不接受路径或其他参数")
        from . import environment
        try:
            manifest = environment.confirmed_temp_cleanup_manifest()
        except (RuntimeError, OSError) as exc:
            raise ValueError(str(exc)) from exc
        count = len(manifest["files"])
        total_bytes = sum(item["size"] for item in manifest["files"])
        if not count:
            raise ValueError("最近的扫描没有找到可清理文件")
        size_mb = round(total_bytes / (1024 ** 2), 1)
        return (
            f"清理用户临时目录中超过 7 天的 {count} 个文件（约 {size_mb} MB）；不删除目录或其他位置",
            manifest,
        )

    raise ValueError("不支持此操作")


def revalidate(name, value):
    """Re-run allowlist checks immediately before the confirmed operation."""
    if name == "open_website":
        return validate(name, {"url": value})
    if name in {"open_app", "focus_app"}:
        if isinstance(value, dict):
            return validate(name, {"app": value.get("app"), "hwnd": value.get("hwnd")})
        return validate(name, {"app": value})
    if name == "adjust_volume":
        return validate(name, {"direction": value})
    if name == "set_volume":
        # value 可能带执行回写的 result；复核只认 level，避免旧值凭据干扰目标比对。
        return validate(name, {"level": value.get("level") if isinstance(value, dict) else value})
    if name == "open_settings":
        if not isinstance(value, dict):
            raise ValueError("Windows 设置页面参数无效")
        return validate(name, {"page": value.get("page")})
    if name == "type_text":
        if not isinstance(value, dict):
            raise ValueError("输入文字的参数无效")
        return validate(name, {
            "app": value.get("app"), "text": value.get("text"), "hwnd": value.get("hwnd"),
        })
    if name == "create_text_file":
        if not isinstance(value, dict):
            raise ValueError("文件创建参数无效")
        return validate(name, {
            "filename": value.get("filename"), "content": value.get("content"),
            "location": value.get("location") or "output",
        })
    if name == "clean_temp_files":
        if value != {} and not isinstance(value, dict):
            raise ValueError("清理确认数据无效")
        label, current = validate(name, {})
        if isinstance(value, dict) and value:
            # Keep the exact manifest the user confirmed.  A busy Temp folder
            # may change between the preview and the dialog; the deletion
            # routine already rechecks every file and skips changed or locked
            # entries.  Requiring whole-list equality here made real cleanup
            # fail for an otherwise safe batch.
            files = value.get("files")
            root = value.get("root")
            if not isinstance(root, str) or not isinstance(files, list):
                raise ValueError("待清理清单无效；请重新扫描并确认")
            try:
                same_root = os.path.realpath(root) == os.path.realpath(current["root"])
            except (OSError, ValueError):
                same_root = False
            if not same_root:
                raise ValueError("待清理清单已变化；请重新扫描并确认")
            total_bytes = sum(
                int(item.get("size", 0)) for item in files if isinstance(item, dict)
            )
            size_mb = round(total_bytes / (1024 ** 2), 1)
            label = (
                f"清理用户临时目录中超过 7 天的 {len(files)} 个文件"
                f"（约 {size_mb} MB）；不删除目录或其他位置"
            )
            return label, value
        return label, current
    if name == "open_file":
        if not isinstance(value, dict):
            raise ValueError("打开文件参数无效")
        return validate(name, {"path": value.get("path")})
    raise ValueError("不支持此操作")


def _focus_window(hwnd):
    """把已确认的窗口切到前台；撞 Windows 前台锁时给可读提示，不裸抛原始错误。

    v0.52.0：实测微信已打开时 open_app 识别到已有窗口，却在 SetForegroundWindow
    抛 (0, 'SetForegroundWindow', 'No error message is available')——Windows 不允许
    后台进程强行抢前台。这里先照常尝试，失败再复核一次是否已在前台，仍不行就给出
    用户能照做的提示（请手动点一下窗口），绝不反复重试或改去切别的窗口。
    """
    import win32gui

    if not win32gui.IsWindow(hwnd):
        raise RuntimeError("目标窗口已关闭")
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
    try:
        win32gui.SetForegroundWindow(hwnd)
        return
    except Exception:
        pass  # 前台锁：后台进程不能强行抢前台，下面先复核再给可读退路
    try:
        if win32gui.GetForegroundWindow() == hwnd:
            return  # 抛了错但窗口其实已在最前，视为成功
    except Exception:
        pass
    raise RuntimeError(
        "窗口已在运行，但 Windows 不允许小伴把它切到最前面（系统前台限制）。"
        "请你在任务栏手动点一下那个窗口，再跟我说一声，我接着做；"
        "我没有重复启动它，也没有改动里面的任何内容。"
    )


def find_running_app_window(title, launcher):
    """v0.36.0 防重复打开：目标已有可见窗口就返回 (hwnd, 窗口标题)，否则 None。

    open_app 执行前的护栏。用户说「已打开/已登录」时聚焦已有窗口而不是再启一份。
    判据优先级：进程名（内置表 + 品牌别名 + 启动文件名）→ 窗口标题精确相等。
    只认可见顶层窗口，排除对话框和小伴自己；任何异常都按「没找到」处理，
    宁可多启动一次也不误聚焦到别的窗口。
    """
    try:
        import psutil
        import win32gui
        import win32process
    except ImportError:  # pragma: no cover - 非 Windows 测试环境
        return None

    name = str(title or "")
    # v0.55.0（自检 B7）：统一走纯函数（内置表 + 品牌别名 + 启动文件名兜底），
    # 修掉 Edge 等「显示名 ≠ 进程名」的软件漏判重复打开。
    wanted = expected_process_names(title, launcher)
    if not wanted and not name:
        return None

    self_pid = os.getpid()
    found = []

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.GetClassName(hwnd) == "#32770":
                return True
            window_title = win32gui.GetWindowText(hwnd).strip()
            if not window_title:
                return True
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == self_pid:
                return True
            process_name = psutil.Process(pid).name().lower()
        except Exception:
            return True
        if process_name in wanted or (name and window_title == name):
            found.append((hwnd, window_title))
        return True

    try:
        win32gui.EnumWindows(collect, None)
    except Exception:
        return None
    return found[0] if found else None


def _send_unicode_text(text):
    """Type Unicode text into the foreground window without using the clipboard."""
    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG), ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class INPUTUNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", INPUTUNION)]

    send_input = ctypes.windll.user32.SendInput
    send_input.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    send_input.restype = wintypes.UINT
    units = text.encode("utf-16-le")
    count = len(units) // 2
    inputs = (INPUT * (count * 2))()
    for i in range(count):
        unit = units[i * 2] | (units[i * 2 + 1] << 8)
        down, up = inputs[i * 2], inputs[i * 2 + 1]
        down.type = up.type = 1  # INPUT_KEYBOARD
        down.union.ki = KEYBDINPUT(0, unit, 0x0004, 0, 0)  # KEYEVENTF_UNICODE
        up.union.ki = KEYBDINPUT(0, unit, 0x0006, 0, 0)  # UNICODE | KEYUP
    sent = send_input(len(inputs), inputs, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise RuntimeError("Windows 未能完整输入这段文字")


def _type_into_notepad(value):
    import win32gui

    hwnd = value.get("hwnd")
    if hwnd and not win32gui.IsWindow(hwnd):
        hwnd = None
    if hwnd is None:
        subprocess.Popen([APPS["notepad"][1]], close_fds=True)
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            hwnd, _title = _find_app_window("notepad")
            if hwnd:
                break
            time.sleep(0.15)
    if hwnd is None:
        raise RuntimeError("记事本没有及时打开，文字未输入")
    _focus_window(hwnd)
    time.sleep(0.15)
    _send_unicode_text(value["text"])
    return "已将确认过的文字输入记事本。"


def _create_text_file(value):
    location = value.get("location") or "output"
    if location not in _CREATE_LOCATIONS:
        raise ValueError("文件创建位置无效")
    folder = _create_folder(location)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, value["filename"])
    try:
        # Exclusive creation prevents overwriting a file created after confirmation.
        with open(path, "x", encoding="utf-8-sig", newline="") as output:
            output.write(value["content"])
    except FileExistsError as exc:
        raise RuntimeError("同名文件刚刚出现，未覆盖；请换一个文件名再试") from exc
    return f"已创建文件：{path}"


def _trash_file(path):
    """把用户可见的文件移入回收站，而不是永久删除。

    项目哲学是「所有文件操作可撤销」——os.remove 直删不留后路，与之一致性冲突。
    send2trash 走系统回收站，删错还能捡回。失败时 fail closed（抛异常），
    绝不悄悄退回 os.remove，否则这条保证就成了空话。
    """
    import send2trash  # 延迟导入：只在真正删除时才需要，打包已显式收录

    send2trash.send2trash(path)


def _clean_temp_files(value):
    import stat

    root = os.path.realpath(value["root"])
    deleted = 0
    failed = 0
    deleted_bytes = 0
    reasons = {
        "outside": 0, "type": 0, "size": 0, "mtime": 0,
        "ino": 0, "unreadable": 0, "remove_failed": 0,
    }
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    for item in value["files"]:
        path = item["path"]
        try:
            if os.path.commonpath((root, os.path.realpath(path))).casefold() != root.casefold():
                failed += 1
                reasons["outside"] += 1
                continue
            info = os.lstat(path)
            if (
                not stat.S_ISREG(info.st_mode)
                or os.path.islink(path)
                or getattr(info, "st_file_attributes", 0) & reparse_flag
            ):
                failed += 1
                reasons["type"] += 1
                continue
            if info.st_size != item["size"]:
                failed += 1
                reasons["size"] += 1
                continue
            if info.st_mtime_ns != item["mtime_ns"]:
                failed += 1
                reasons["mtime"] += 1
                continue
            # st_dev on Windows can change for the same path between the
            # preview and deletion.  Path containment, kind, size, mtime and
            # file id still protect against deleting a changed file.
            if info.st_ino != item["file_id"]:
                failed += 1
                reasons["ino"] += 1
                continue
            try:
                _trash_file(path)
            except Exception:
                # fail closed：回收站不可用时不退回永久删除，这个文件计为跳过。
                failed += 1
                reasons["remove_failed"] += 1
                continue
            deleted += 1
            deleted_bytes += info.st_size
        except (OSError, ValueError):
            failed += 1
            reasons["unreadable"] += 1
    detail = (
        f"路径复核 {reasons['outside']}、类型异常 {reasons['type']}、"
        f"大小变化 {reasons['size']}、时间变化 {reasons['mtime']}、"
        f"文件标识变化 {reasons['ino']}、"
        f"读取失败 {reasons['unreadable']}、移入回收站失败 {reasons['remove_failed']}"
    )
    headline = "清理完成" if failed == 0 else "清理部分完成"
    return (
        f"{headline}：{deleted} 个临时文件已移入回收站（可还原），"
        f"约 {deleted_bytes / (1024 ** 2):.1f} MB（清空回收站后才真正释放空间）；"
        f"跳过 {failed} 个无法安全处理的文件（{detail}）。"
    )


def has_undo(name):
    return name in UNDOABLE_ACTIONS


def undo(name, value):
    """Undo one safe, app-owned side effect; never touch unrelated files.

    Only a file created in Documents\\小伴输出 and whose content still matches
    the confirmed content can be removed.  A modified file is deliberately
    left in place so undo cannot destroy later edits.
    """
    import stat

    if name == "set_volume":
        # v0.79.0：旧音量存在 undo_receipt → main.py 注入 value["result"]["backup"]。
        # 信息不全时拒绝撤销，绝不猜一个「大约 50%」去改用户系统。
        from . import system_volume
        backup = value.get("result", {}).get("backup") if isinstance(value, dict) else None
        try:
            old = system_volume.clamp_level(backup)
        except ValueError:
            raise ValueError("撤销音量所需的旧值不完整")
        actual = system_volume.set_volume(old)
        return f"已把系统音量恢复到调整前的 {actual}%。"

    if name != "create_text_file":
        raise ValueError("该操作不支持撤销")
    if not isinstance(value, dict):
        raise ValueError("撤销参数无效")
    path = value.get("path")
    expected = value.get("content")
    if not isinstance(path, str) or not path or not isinstance(expected, str):
        raise ValueError("撤销参数不完整")
    actual_path = os.path.realpath(path)
    # v0.56.2：小伴输出或桌面里由小伴创建的文件都可撤销（仍要求内容未改、进回收站）。
    allowed = False
    for root_folder in (_output_folder(), _desktop_folder()):
        folder = os.path.realpath(root_folder)
        try:
            if os.path.commonpath((folder, actual_path)).casefold() == folder.casefold():
                allowed = True
                break
        except ValueError:
            continue
    if not allowed:
        raise ValueError("只能撤销小伴输出目录或桌面中的文件")
    try:
        info = os.lstat(actual_path)
    except OSError as exc:
        raise ValueError("要撤销的文件不存在或无法访问") from exc
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if (
        not stat.S_ISREG(info.st_mode)
        or os.path.islink(actual_path)
        or getattr(info, "st_file_attributes", 0) & reparse_flag
    ):
        raise ValueError("拒绝撤销链接、重解析点或非普通文件")
    try:
        with open(actual_path, "r", encoding="utf-8-sig", newline="") as source:
            current = source.read()
    except OSError as exc:
        raise ValueError(f"无法读取要撤销的文件：{exc}") from exc
    if current != expected:
        raise ValueError("文件内容已变化，拒绝撤销以保护后续修改")
    try:
        _trash_file(actual_path)
    except Exception as exc:
        # fail closed：宁可撤销失败，也不把文件永久删除。
        raise RuntimeError(f"文件移入回收站失败，未永久删除：{exc}") from exc
    return f"已撤销创建文件（已移入回收站，可还原）：{actual_path}"


def verify(name, value):
    """Check a completed action where a durable postcondition is available.

    Returns ``(verified, note)``. Verification never retries an action and
    never changes its already-executed side effects; the caller only feeds the
    note back to the model/user.
    """
    if name == "create_text_file":
        path = value.get("path") if isinstance(value, dict) else None
        if not path or not os.path.isfile(path):
            return False, "验证未通过：目标文件不存在。"
        try:
            with open(path, "r", encoding="utf-8-sig", newline="") as source:
                actual = source.read()
        except OSError as exc:
            return False, f"验证未通过：无法读回文件（{exc}）。"
        if actual != value.get("content", ""):
            return False, "验证未通过：文件内容与确认内容不一致。"
        return True, "验证通过：文件已存在，内容与确认内容一致。"

    if name == "clean_temp_files":
        files = value.get("files") if isinstance(value, dict) else None
        if not isinstance(files, list):
            return False, "验证未通过：缺少清理清单。"
        remaining = 0
        for item in files:
            path = item.get("path") if isinstance(item, dict) else ""
            if path and os.path.exists(path):
                remaining += 1
        if remaining:
            return False, f"验证未完全通过：清单中仍有 {remaining} 个文件存在，可能被占用。"
        return True, "验证通过：清单中的临时文件已不存在。"

    if name == "focus_app":
        try:
            import win32gui
            hwnd = int(value.get("hwnd") or 0) if isinstance(value, dict) else 0
            if hwnd and win32gui.GetForegroundWindow() == hwnd:
                return True, "验证通过：目标窗口已在前台。"
        except Exception as exc:
            return False, f"验证未完成：无法读取前台窗口（{exc}）。"
        return False, "验证未通过：目标窗口没有成为前台窗口。"

    # v0.44.0：启动类动作补「窗口确实出现了」的校验。以前一律返回「无法验证」，
    # 上层把它当失败：计划里后面的步骤全部中止，模型被告知失败还会重复打开。
    if name == "open_app":
        return _wait_for_app_window(value, "应用")
    if name == "open_settings":
        return _wait_for_process_window({"systemsettings.exe"}, "Windows 设置")

    # 下面这些动作只做到「系统已受理」，没有可靠的自动验证手段。如实说明是
    # 「已执行、未验证」，不冒充验证通过，也不说成失败。
    if name == "open_website":
        return None, "已执行：系统已受理打开网页的请求；网页是否真的打开没有自动验证。"
    if name == "open_file":
        return None, "已执行：系统已受理打开文件的请求；由哪个程序打开没有自动验证。"
    if name == "adjust_volume":
        return None, "已执行：音量按键已发出；当前音量没有自动验证。"
    if name == "set_volume":
        # 精确音量在 execute 里已读回实际值，这里再独立回读一次作为验证结论。
        from . import system_volume
        try:
            actual = system_volume.get_volume()
        except Exception as exc:
            return None, f"执行后无法回读音量：{exc}"
        target = value.get("level") if isinstance(value, dict) else value
        if actual == target:
            return True, f"已回读确认音量为 {actual}%。"
        return False, f"音量回读为 {actual}%，与目标的 {target}% 不一致，请目视核对。"
    if name == "type_text":
        return None, "已执行：文字已模拟键盘输入；输入框里的实际内容没有自动验证。"

    return None, ""


# v0.44.0：启动类动作的验证等待上限。应用冷启动通常 1~3 秒。
_LAUNCH_VERIFY_SECONDS = 4.0


def _find_window_of_processes(process_names, exclude_self=True):
    """返回第一个属于指定进程名的可见顶层窗口 (hwnd, 标题)；没有返回 None。"""
    try:
        import psutil
        import win32gui
        import win32process
    except ImportError:  # pragma: no cover - 非 Windows 测试环境
        return None
    wanted = {str(n).casefold() for n in process_names}
    self_pid = os.getpid() if exclude_self else -1
    found = []

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.GetClassName(hwnd) == "#32770":
                return True
            window_title = win32gui.GetWindowText(hwnd).strip()
            if not window_title:
                return True
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == self_pid:
                return True
            process_name = psutil.Process(pid).name().casefold()
        except Exception:
            return True
        if process_name in wanted:
            found.append((hwnd, window_title))
        return True

    try:
        win32gui.EnumWindows(collect, None)
    except Exception:
        return None
    return found[0] if found else None


def _wait_for_process_window(process_names, what):
    """等目标进程的窗口出现；超时如实报「已执行、未验证」，绝不报失败。"""
    deadline = time.monotonic() + _LAUNCH_VERIFY_SECONDS
    while True:
        found = _find_window_of_processes(process_names)
        if found:
            return True, f"验证通过：已看到{what}的窗口「{found[1]}」。"
        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    return (
        None,
        f"已执行：已发出打开{what}的请求，但 {int(_LAUNCH_VERIFY_SECONDS)} 秒内没有检测到它的窗口"
        "（启动慢或程序没有窗口时会出现）。不要重复打开；需要时请目视核对。",
    )


def _wait_for_app_window(value, what):
    """open_app 的验证：等到该应用的窗口出现算通过；等不到算未验证。"""
    title = what
    try:
        title, launcher = _resolve_open_app(value)
        deadline = time.monotonic() + _LAUNCH_VERIFY_SECONDS
        found = find_running_app_window(title, launcher)
        while found is None and time.monotonic() < deadline:
            time.sleep(0.25)
            found = find_running_app_window(title, launcher)
    except Exception as exc:
        return None, f"验证未完成：无法确认{title}的窗口是否出现（{exc}）。"
    if found is not None:
        return True, f"验证通过：已看到{title}的窗口「{found[1]}」。"
    return (
        None,
        f"已执行：已发出启动{title}的请求，但 {int(_LAUNCH_VERIFY_SECONDS)} 秒内没有检测到它的窗口"
        "（启动慢、后台程序或由快捷方式间接启动时会出现）。不要重复打开；"
        "下一步操作它的窗口前请先用 read_ui_tree 确认窗口标题。",
    )


def execute(name, value):
    """Execute a validated action only after the UI has received confirmation."""
    if name == "open_website":
        if not webbrowser.open(value, new=2):
            raise RuntimeError("Windows 没有成功打开默认浏览器")
        return "已请求默认浏览器打开网页。"
    if name == "open_app":
        title, launcher = _resolve_open_app(value)
        # v0.36.0：用户说「已打开/已登录」时不重复启动第二份，直接切到已有窗口。
        # 检测本身失败按「没找到」处理，绝不因护栏卡住用户正常打开应用。
        try:
            existing = find_running_app_window(title, launcher)
        except Exception:
            existing = None
        if existing is not None:
            hwnd, _window_title = existing
            _focus_window(hwnd)
            return f"{title}已在运行，已切换到它的窗口（没有重复启动）。"
        if str(launcher).lower().endswith(".lnk"):
            # 快捷方式等价于双击启动（ShellExecute），Shell 不参与。
            os.startfile(launcher)
        else:
            subprocess.Popen([launcher], close_fds=True)
        return f"已启动{title}。"
    if name == "focus_app":
        app = value["app"]
        hwnd = value["hwnd"]
        _focus_window(hwnd)
        return f"已切换到{APPS[app][0]}。"
    if name == "adjust_volume":
        vk = VOLUME_KEYS[value]
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 0x0002, 0)  # KEYEVENTF_KEYUP
        return {"up": "系统音量已增加一档。", "down": "系统音量已降低一档。", "mute": "已切换系统静音状态。"}[value]
    if name == "set_volume":
        # v0.79.0：先读旧值存 undo_receipt（经 main.py 注入 value["result"]["backup"]），
        # 再设置。失败不吞——COM 异常由引擎转成可读中文抛给调用方。
        from . import system_volume
        old = system_volume.get_volume()
        level = system_volume.clamp_level(value["level"])
        actual = system_volume.set_volume(level)
        return {
            "message": f"系统音量已从 {old}% 调整为 {actual}%。",
            "backup": str(old),  # 撤销凭据：旧音量百分比
        }
    if name == "open_settings":
        page = value.get("page") if isinstance(value, dict) else None
        if page not in SETTINGS_PAGES or value.get("uri") != SETTINGS_PAGES[page][1]:
            raise ValueError("设置页面未通过白名单复核")
        os.startfile(SETTINGS_PAGES[page][1])
        return f"已打开 Windows 设置：{SETTINGS_PAGES[page][0]}。你可以在设置窗口中自行查看和修改。"
    if name == "open_file":
        path, _extension = _validate_open_path(value.get("path"))
        os.startfile(path)
        return f"已请求 Windows 用默认应用打开文件：{path}"
    if name == "type_text":
        return _type_into_notepad(value)
    if name == "create_text_file":
        return _create_text_file(value)
    if name == "clean_temp_files":
        return _clean_temp_files(value)
    raise ValueError("操作未通过校验")
