"""Resolve arbitrary app names to launchable targets on this machine (v0.22.0).

战略转向后的定位：雪糕是大胞，应用启动不该限于四件套白名单。用户点名
「微信」「Chrome」「WeChat」时，本模块按本机真实安装情况把名字解析成
可启动目标——解析不到就不存在，找不到会如实报错，不虚构。

发现来源（按优先级）：
1. 开始菜单 .lnk（当前用户 + 所有用户，递归）
2. 桌面 .lnk（当前用户 + 公共桌面）
3. 注册表 App Paths（HKLM + HKCU，微信/部分游戏只注册在这里）
4. PATH 可执行文件（shutil.which，含 .cmd 回退，与 delegate_cli 同套路）

启动方式与安全边界：
- .lnk 用 os.startfile（等价于双击快捷方式，Shell 不参与）；
- .exe 用 argv 列表直接 spawn（shell=False）；
- 匹配跳过卸载器；名字本身不得含路径分隔符（actions 层校验）。
结果按进程缓存，refresh() 清空（设置页/诊断可手动刷新）。
"""
import os
import shutil
import threading

_UNINSTALL_MARKS = ("uninstall", "卸载")

_CACHE = {}
_LOCK = threading.Lock()


def _normalize(text):
    return "".join(str(text or "").split()).lower()


def _candidate_dirs():
    """Directories that hold .lnk shortcuts, existence-filtered."""
    home = os.path.expanduser("~")
    appdata = os.environ.get("APPDATA", os.path.join(home, "AppData", "Roaming"))
    programdata = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    dirs = [
        os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs"),
        os.path.join(programdata, "Microsoft", "Windows", "Start Menu", "Programs"),
        os.path.join(home, "Desktop"),
        os.path.join(home, "OneDrive", "Desktop"),
        os.path.join(programdata, "Microsoft", "Windows", "Start Menu", "Programs", "StartUp"),
        os.environ.get("PUBLIC", r"C:\Users\Public") and os.path.join(
            os.environ.get("PUBLIC", r"C:\Users\Public"), "Desktop"),
    ]
    seen, out = set(), []
    for d in dirs:
        if d and d not in seen and os.path.isdir(d):
            seen.add(d)
            out.append(d)
    return out


def _iter_lnk_files(dirs):
    for base in dirs:
        for root, _dirs, files in os.walk(base):
            for fn in files:
                if fn.lower().endswith(".lnk"):
                    yield os.path.join(root, fn)


def _which(name):
    """PATH lookup with .cmd fallback (npm-style launchers), no shell."""
    hit = shutil.which(name)
    if hit:
        return hit
    return shutil.which(name + ".cmd")


def _app_paths_entries():
    """Registry App Paths: key "WeChat.exe" -> (title, exe path)."""
    entries = {}
    try:
        import winreg
    except ImportError:  # pragma: no cover - non-Windows test env
        return entries
    key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, key_path) as root:
                index = 0
                while True:
                    try:
                        sub = winreg.EnumKey(root, index)
                    except OSError:
                        break
                    index += 1
                    if not sub.lower().endswith(".exe"):
                        continue
                    try:
                        with winreg.OpenKey(root, sub) as leaf:
                            exe = winreg.QueryValue(leaf, None) or ""
                    except OSError:
                        continue
                    exe = os.path.expandvars(str(exe)).strip()
                    if not exe:
                        continue
                    stem = sub[:-4]
                    entries[_normalize(stem)] = (stem, exe)
        except OSError:
            continue
    return entries


def _search(name):
    """One full pass over all sources for an already-normalized name."""
    # 1+2. shortcut files: exact stem match first, then containment
    # (shortest stem wins, so 微信 beats 微信开发者工具).
    exact, contained = None, None
    for path in _iter_lnk_files(_candidate_dirs()):
        stem = os.path.splitext(os.path.basename(path))[0]
        if any(mark in stem.lower() for mark in _UNINSTALL_MARKS):
            continue
        norm = _normalize(stem)
        if norm == name:
            exact = (stem, path)
            break
        if exact is None and contained is None and name in norm:
            contained = (stem, path)
    if exact:
        return exact
    if contained:
        return contained
    # 3. registry App Paths
    for key, entry in _app_paths_entries().items():
        if key == name or name in key:
            return entry
    # 4. PATH
    hit = _which(name)
    if hit:
        return (os.path.splitext(os.path.basename(hit))[0], hit)
    return None


def find_app(name):
    """Resolve an app name to (title, launcher_path) or None.

    launcher_path ends with .lnk (launch via os.startfile) or is an
    executable path (launch via argv list). Results are cached per name.
    """
    norm = _normalize(name)
    if not norm:
        return None
    with _LOCK:
        if norm in _CACHE:
            return _CACHE[norm]
    hit = _search(norm)
    with _LOCK:
        _CACHE[norm] = hit
        return hit


def refresh():
    """Drop the cache (called after installs change or from diagnostics)."""
    with _LOCK:
        _CACHE.clear()
