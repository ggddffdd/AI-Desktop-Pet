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
import re
import shutil
import threading

_UNINSTALL_MARKS = ("uninstall", "卸载")

# v0.53.0（B9）：命令/脚本宿主不能靠「按名字找软件」启动。发现层此前会把
# cmd/PowerShell/wsl/python/node 等解析成可启动目标，模型一句话就能开壳。
# 这里是唯一名单：判定函数、find_app 入口、解析结果复核三处都读它。
_DANGEROUS_EXACT = frozenset({
    # shell / 终端
    "cmd", "cmdexe", "commandprompt", "powershell", "powershellise", "pwsh",
    "windowspowershell", "windowspowershellise", "powershell7", "windowsterminal",
    "terminal", "wt", "conhost", "cmder", "命令提示符", "终端", "运行",
    # 脚本宿主 / 系统配置
    "wscript", "cscript", "mshta", "rundll32", "regsvr32", "regedit", "reg",
    "注册表编辑器", "schtasks", "taskkill", "bcdedit", "diskpart", "cipher",
    "certutil", "bitsadmin", "shutdown", "format",
    # 解释器 / 包管理器（能执行任意命令）
    "wsl", "bash", "gitbash", "python", "pythonw", "python3", "node", "nodejs",
    "npm", "npx", "pip", "pip3", "conda", "anacondaprompt",
})
# 长 token 出现在名字里就算（Windows PowerShell / Anaconda Prompt / Python 3.12）；
# 短 token 要求独立单词，避免把正常软件名误伤（cmd markdown editor 仍会被挡，属保守）。
_DANGEROUS_LONG_TOKENS = (
    "powershell", "python", "wscript", "cscript", "mshta", "rundll32",
    "regsvr32", "regedit", "diskpart", "certutil", "bitsadmin", "taskkill",
    "schtasks", "bcdedit", "cipher", "terminal", "nodejs", "cmder",
)
_DANGEROUS_SHORT_TOKENS = ("cmd", "wsl", "bash", "node", "npm", "npx", "pip", "reg", "wt")
_SHORT_TOKEN_RES = tuple(
    (token, re.compile(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])"))
    for token in _DANGEROUS_SHORT_TOKENS
)


class DangerousAppError(ValueError):
    """点名要打开的是命令/脚本宿主，发现层直接拒绝。"""


def _safe_stem(value):
    """只看名字本身：路径目录和 .cmd 扩展名不算危险 token（dsh.cmd 不能误伤）。"""
    text = str(value or "").strip()
    return os.path.splitext(os.path.basename(text))[0] or text


def _has_dangerous_token(raw):
    lower = str(raw or "").lower()
    if any(token in lower for token in _DANGEROUS_LONG_TOKENS):
        return True
    return any(pattern.search(lower) for _token, pattern in _SHORT_TOKEN_RES)


def is_dangerous_app(name, launcher=None):
    """按名字（可选启动目标）判断是不是命令/脚本宿主。"""
    for item in (name, launcher):
        if not str(item or "").strip():
            continue
        shown = _safe_stem(item)
        if _normalize(shown) in _DANGEROUS_EXACT:
            return True
        if _has_dangerous_token(shown):
            return True
    return False


def _reject(name):
    raise DangerousAppError(
        f"出于安全考虑，不允许通过小伴打开「{name}」这类命令或脚本程序"
        "（cmd / PowerShell / 终端 / 解释器）；请手动打开"
    )


def require_safe_launcher(name, hit):
    """解析结果复核：快捷方式/注册表指向 shell 宿主时同样拒绝。"""
    if hit is not None and is_dangerous_app(name, hit[1] if len(hit) > 1 else None):
        _reject(name)
    return hit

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
    if is_dangerous_app(name):
        _reject(name)  # 先拒绝，不搜系统路径、不进缓存
    with _LOCK:
        if norm in _CACHE:
            return require_safe_launcher(name, _CACHE[norm])
    hit = require_safe_launcher(name, _search(norm))
    with _LOCK:
        _CACHE[norm] = hit
        return hit


def refresh():
    """Drop the cache (called after installs change or from diagnostics)."""
    with _LOCK:
        _CACHE.clear()
