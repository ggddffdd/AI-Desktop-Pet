"""系统维护闭环的修复能力引擎（Phase 3 · 短板②）。

只做"诊断之后、确认之下的那一小步修复"：
- end_process     结束一个已识别、已绑定、白名单内的应用进程
- toggle_startup  禁用一个"当前用户 Run"启动项（原值保留，可撤销恢复）
- rebuild_index   重建本地文件元数据索引
- network_repair  刷新 DNS 解析缓存 / 重新获取 IP

所有动作都注册进 CapabilityRegistry，复用同一套 validate / revalidate /
execute / verify / undo 链路；确认、复核、审计、撤销都由主程序统一处理。

红区动作（安装/卸载驱动、改系统服务、写 System32、改注册表根键、关防火墙、
动其他用户数据）**根本不在这里注册**，模型只能给出手动步骤指引，不能代执行。

安全护栏（默认守规矩）：
1. end_process 有进程名白名单 + 系统关键进程黑名单 + 可执行文件目录校验 +
   PID/创建时间绑定，确认后目标变化即拒绝；永不结束小伴自身或其启动进程。
2. toggle_startup 只碰 HKCU\\...\\Run，绝不写 HKLM / RunOnce / 启动文件夹；
   禁用前读回原命令和类型，撤销时原样写回。
3. network_repair 只认「刷新 DNS / 重新获取 IP」两个任务名，命令写死在
   elevation.ELEVATED_JOBS 里，shell=False，不接受任意命令。这两条命令 Windows 要求
   管理员权限：v0.49.0 起经 elevation.run_elevated 执行——弹一次系统授权窗口，
   用户点「是」才执行；点「否」记为「未完成」，不算失败。
"""
import os
import subprocess
import time

try:
    import psutil
except ImportError:  # pragma: no cover - 运行环境已装 psutil
    psutil = None

try:
    import winreg
    _WIN = True
except ImportError:  # pragma: no cover - 非 Windows 测试环境
    winreg = None
    _WIN = False

from . import elevation, file_index

# ---- end_process 护栏清单 ------------------------------------------------

# 允许结束的常见用户应用进程（小写）。不在清单里的一律拒绝并提示手动处理，
# 避免"看起来能结束任何进程"带来的误杀。
ALLOWED_END_NAMES = frozenset({
    "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "brave.exe",
    "notepad.exe", "calc.exe", "calculator.exe", "mspaint.exe",
    "code.exe", "cursor.exe", "devenv.exe", "pycharm64.exe", "idea64.exe",
    "excel.exe", "winword.exe", "powerpnt.exe", "outlook.exe",
    "wps.exe", "et.exe", "wpp.exe",
    "spotify.exe", "qq.exe", "wechat.exe", "wechatapp.exe", "douyin.exe",
    "discord.exe", "slack.exe", "telegram.exe", "obs64.exe",
    "python.exe", "pythonw.exe", "node.exe",
    "adobe photoshop.exe", "illustrator.exe", "premiere pro.exe",
})

# 系统关键进程：即便误入白名单也绝不结束。
CRITICAL_NAMES = frozenset({
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
    "dwm.exe", "explorer.exe", "fontdrvhost.exe", "sihost.exe", "taskhostw.exe",
    "ctfmon.exe", "conhost.exe", "runtimebroker.exe", "applicationframehost.exe",
    "shellexperiencehost.exe", "startmenuexperiencehost.exe", "searchindexer.exe",
    "audiodg.exe", "spoolsv.exe", "win Defend.exe", "msmpeng.exe",
    "securityhealthservice.exe", "taskmgr.exe", "ai-desktop-pet.exe",
})

# 只允许结束"用户安装的应用"，不允许结束 Windows 目录里的程序。
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_SOURCE = "注册表·当前用户·Run"

NETWORK_ACTIONS = {
    "flush_dns": "刷新 DNS 解析缓存",
    "renew_ip": "重新获取 IP 地址（会短暂断网）",
}
# 命令不在这里写：唯一来源是提权任务白名单。任务名必须两边一致（有测试守着）。
_NETWORK_COMMANDS = elevation.ELEVATED_JOBS


# ---- 内部工具 ------------------------------------------------------------

def _process_snapshot(pid):
    """读取进程身份快照；读不到就返回 None（绝不猜）。"""
    if psutil is None:
        return None
    try:
        proc = psutil.Process(pid)
        return {
            "pid": pid,
            "name": proc.name() or "",
            "exe": proc.exe() or "",
            "create_time": float(proc.create_time()),
        }
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, ValueError):
        return None


def _self_or_ancestor(pid):
    """拒绝结束小伴自己或启动它的父进程链。"""
    if psutil is None:
        return False
    try:
        current = psutil.Process()
        chain = {current.pid} | {p.pid for p in current.parents()}
        return int(pid) in chain
    except Exception:
        return False


def _exe_allowed(exe):
    """可执行文件必须能读到，且不在 Windows 系统目录内。"""
    if not isinstance(exe, str) or not exe.strip():
        return False  # 读不到路径 = 无法确认身份，按拒绝处理
    try:
        real = os.path.realpath(exe)
    except (OSError, ValueError):
        return False
    windows = os.path.realpath(os.environ.get("WINDIR", r"C:\Windows"))
    try:
        inside_windows = os.path.commonpath((windows, real)).casefold() == windows.casefold()
    except ValueError:
        # v0.44.0：盘符不同时 commonpath 会抛 ValueError（C:\Windows vs D:\...）。
        # 不同盘不可能在系统目录里，旧代码把它当成"不允许"，导致所有装在
        # 非系统盘的软件都结束不了。这里如实按"不在系统目录"处理。
        inside_windows = False
    return not inside_windows


def _read_hkcu_run(name):
    """返回 (command, value_type)；不存在返回 (None, None)。只读。"""
    if not _WIN:
        return None, None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            command, value_type = winreg.QueryValueEx(key, name)
            return str(command), int(value_type)
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, None


def _write_hkcu_run(name, command, value_type):
    if not _WIN:
        raise RuntimeError("仅支持 Windows")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, name, 0, int(value_type), command)


def _delete_hkcu_run(name):
    if not _WIN:
        raise RuntimeError("仅支持 Windows")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_WRITE) as key:
        winreg.DeleteValue(key, name)


def _matching_startup_entry(name):
    """启动项必须真实存在于"当前用户 Run"，不接受凭空构造的名字。"""
    from . import environment

    try:
        entries = environment.startup_entries(limit=200)
    except Exception:
        return None
    for entry in entries:
        if entry.get("name") == name and entry.get("source") == RUN_SOURCE:
            return entry
    return None


# ---- end_process ---------------------------------------------------------

def _validate_end_process(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("结束进程的参数格式无效")
    pid = arguments.get("pid")
    name = arguments.get("name")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("进程编号无效")
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise ValueError("进程名称无效")
    snap = _process_snapshot(pid)
    if snap is None:
        raise ValueError("找不到这个进程，或没有权限读取它的信息")
    if snap["name"].casefold() != name.strip().casefold():
        raise ValueError("进程名称与编号不匹配；请重新读取进程列表")
    if snap["name"].casefold() in CRITICAL_NAMES:
        raise ValueError("这是系统关键进程，不允许结束")
    if snap["name"].casefold() not in ALLOWED_END_NAMES:
        raise ValueError("这个程序不在允许结束的清单里，请在任务管理器里手动处理")
    if not _exe_allowed(snap["exe"]):
        raise ValueError("只允许结束用户安装的应用，不允许结束 Windows 系统目录中的程序")
    if _self_or_ancestor(pid):
        raise ValueError("不允许结束小伴自己或启动小伴的进程")
    label = f"结束进程：{snap['name']}（PID {pid}）\n可执行文件：{snap['exe']}"
    return label, snap


def _revalidate_end_process(value):
    if not isinstance(value, dict):
        raise ValueError("结束进程的确认数据无效")
    pid = value.get("pid")
    snap = _process_snapshot(pid)
    if snap is None:
        raise ValueError("刚才确认的进程已经退出，未执行结束操作")
    if (
        snap["name"].casefold() != str(value.get("name") or "").casefold()
        or snap["exe"].casefold() != str(value.get("exe") or "").casefold()
        or abs(snap["create_time"] - float(value.get("create_time") or 0)) > 0.01
    ):
        raise ValueError("目标进程已变化（编号可能被复用）；请重新读取进程列表再确认")
    label = f"结束进程：{snap['name']}（PID {pid}）\n可执行文件：{snap['exe']}"
    return label, snap


def _execute_end_process(value):
    pid = int(value.get("pid") or 0)
    name = str(value.get("name") or "")
    proc = psutil.Process(pid)
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except Exception:
        pass  # terminate 已发出；结果由 verify 判断，不自动重试
    return f"已向进程 {name}（PID {pid}）发送结束指令。"


def _verify_end_process(value):
    pid = int(value.get("pid") or 0)
    snap = _process_snapshot(pid)
    if snap is None:
        return True, "验证通过：进程已退出。"
    if abs(snap["create_time"] - float(value.get("create_time") or 0)) > 0.01:
        return True, "验证通过：原进程已退出，该编号现属于另一个进程。"
    return False, "验证未通过：进程仍在运行，可能暂时没有响应结束指令。"


# ---- toggle_startup ------------------------------------------------------

def _validate_toggle_startup(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("启动项操作的参数格式无效")
    if str(arguments.get("action") or "") == "enable":
        raise ValueError("恢复启动项请用「撤销上次操作」，不会重新写入任意启动命令")
    name = arguments.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 160:
        raise ValueError("启动项名称无效")
    name = name.strip()
    if _matching_startup_entry(name) is None:
        raise ValueError("这个启动项不在「当前用户的注册表启动清单」里，不允许修改")
    command, value_type = _read_hkcu_run(name)
    if command is None:
        raise ValueError("这个启动项已经不存在，请重新读取启动项清单")
    label = f"禁用开机自启：{name}\n原命令已保留，随时可以「撤销上次操作」恢复"
    value = {
        "name": name,
        "source": RUN_SOURCE,
        "original_command": command,
        "original_type": value_type,
    }
    return label, value


def _revalidate_toggle_startup(value):
    if not isinstance(value, dict):
        raise ValueError("启动项操作的确认数据无效")
    name = value.get("name")
    command, _value_type = _read_hkcu_run(name)
    if command is None:
        raise ValueError("刚才确认的启动项已经不存在，未执行禁用")
    if command != str(value.get("original_command") or ""):
        raise ValueError("启动项命令已变化；请重新读取启动项清单再确认")
    label = f"禁用开机自启：{name}\n原命令已保留，随时可以「撤销上次操作」恢复"
    return label, value


def _execute_toggle_startup(value):
    name = str(value.get("name") or "")
    # 执行前最后再确认一次原值没变，防止确认到执行之间被改动。
    command, _value_type = _read_hkcu_run(name)
    if command is None or command != str(value.get("original_command") or ""):
        raise RuntimeError("启动项命令已变化，未修改")
    _delete_hkcu_run(name)
    return f"已禁用启动项：{name}（原命令已保留，可撤销恢复）。"


def _verify_toggle_startup(value):
    name = str(value.get("name") or "")
    command, _value_type = _read_hkcu_run(name)
    if command is None:
        return True, "验证通过：该启动项已不再随机启动。"
    return False, "验证未通过：该启动项仍在启动清单里。"


def _undo_toggle_startup(value):
    name = str(value.get("name") or "")
    command = str(value.get("original_command") or "")
    value_type = int(value.get("original_type") or winreg.REG_SZ) if _WIN else 1
    current, _current_type = _read_hkcu_run(name)
    if current is not None:
        raise ValueError("该启动项已存在，拒绝覆盖；请先确认当前值")
    _write_hkcu_run(name, command, value_type)
    return f"已恢复启动项：{name}"


# ---- rebuild_index -------------------------------------------------------

def _validate_rebuild_index(arguments):
    if arguments:
        raise ValueError("重建索引不接受额外参数")
    return "重建本地文件搜索索引（只读取文件名和大小，不改动任何文件）", {}


def _revalidate_rebuild_index(value):
    return _validate_rebuild_index({})


def _execute_rebuild_index(value):
    started_at = time.time()
    index = file_index.FileIndex()
    try:
        before = int(index.status().get("indexed_count") or 0)
        index.index_roots(incremental=False)
        after = int(index.status().get("indexed_count") or 0)
    finally:
        index.close()
    # 验证必须锚定到本次执行，不能把执行前刚好新鲜的索引误判为重建成功。
    if isinstance(value, dict):
        value["_rebuild_started_at"] = started_at
    return f"索引重建完成：{before} → {after} 个文件，之后的搜索会更快、更准。"


def _verify_rebuild_index(value):
    index = file_index.FileIndex()
    try:
        status = index.status()
    finally:
        index.close()
    last_scan = float(status.get("last_scan") or 0)
    started_at = value.get("_rebuild_started_at") if isinstance(value, dict) else None
    if isinstance(started_at, (int, float)) and not isinstance(started_at, bool):
        if last_scan > 0 and last_scan >= float(started_at):
            return True, "验证通过：索引时间戳已更新到本次重建开始之后。"
        return False, "验证未通过：索引时间戳没有更新到本次重建开始之后。"
    # 兼容直接调用 verify 的旧测试/内部诊断；真实执行路径始终带本次时间锚点。
    if last_scan > 0 and time.time() - last_scan < 300:
        return True, "验证通过：索引时间戳是最近的（未提供本次执行时间锚点）。"
    return False, "验证未通过：索引没有在刚才更新。"


# ---- network_repair ------------------------------------------------------

def _validate_network_repair(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("网络修复的参数格式无效")
    action = arguments.get("action")
    # v0.49.0：参数可能是字典 / 列表这类当不了键的东西（模型偶发乱传）。
    # 以前会抛 TypeError，现在一律按「参数无效」拒绝，回给模型的话才有意义。
    if not isinstance(action, str) or action not in NETWORK_ACTIONS:
        raise ValueError("网络修复只允许刷新 DNS 或重新获取 IP")
    return "网络修复：" + NETWORK_ACTIONS[action], action


def _revalidate_network_repair(value):
    return _validate_network_repair({"action": value})


def _execute_network_repair(value):
    if value not in NETWORK_ACTIONS:
        raise ValueError("网络修复参数无效")
    try:
        result = elevation.run_elevated(value)
    except elevation.ElevationCancelled:
        raise  # 用户拒绝授权：交给上层按「未完成」记账
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"网络修复没有执行：{exc}") from exc
    steps = list(result.get("steps") or [])
    if not result.get("ok"):
        # 如实带回每一步的返回码和命令输出，不吞成一句「执行失败」。
        failed = [s for s in steps if s.get("returncode") != 0]
        detail = "；".join(
            f"{s.get('command')}（返回码 {s.get('returncode')}）：{s.get('output')}"
            for s in failed
        ) or str(result.get("error") or "没有带回执行记录")
        raise RuntimeError("网络修复命令没有成功：" + detail)
    executed = "、".join(str(s.get("command")) for s in steps)
    via = "管理员权限" if result.get("elevated") else "当前权限"
    return f"已执行网络修复（{via}）：{executed}。"


def _verify_network_repair(value):
    if value == "renew_ip":
        from . import environment

        status = environment.network_status()
        if status and status.get("active_nics"):
            return True, "验证通过：检测到已连接网络的网卡；未验证因特网可达性。"
        return False, "验证未通过：没有检测到已连接网络的网卡，请检查网线或 Wi-Fi。"
    return None, "命令退出码为 0，但没有可靠的 DNS 后置观测；不能据此断言网络恢复。"


# ---- Capability 引擎入口 -------------------------------------------------

_VALIDATORS = {
    "end_process": _validate_end_process,
    "toggle_startup": _validate_toggle_startup,
    "rebuild_index": _validate_rebuild_index,
    "network_repair": _validate_network_repair,
}
_REVALIDATORS = {
    "end_process": _revalidate_end_process,
    "toggle_startup": _revalidate_toggle_startup,
    "rebuild_index": _revalidate_rebuild_index,
    "network_repair": _revalidate_network_repair,
}
_EXECUTORS = {
    "end_process": _execute_end_process,
    "toggle_startup": _execute_toggle_startup,
    "rebuild_index": _execute_rebuild_index,
    "network_repair": _execute_network_repair,
}
_VERIFIERS = {
    "end_process": _verify_end_process,
    "toggle_startup": _verify_toggle_startup,
    "rebuild_index": _verify_rebuild_index,
    "network_repair": _verify_network_repair,
}
_UNDOS = {
    "toggle_startup": _undo_toggle_startup,
}


def validate(name, arguments):
    try:
        return _VALIDATORS[name](arguments)
    except KeyError as exc:
        raise ValueError("不支持此维护操作") from exc


def revalidate(name, value):
    try:
        return _REVALIDATORS[name](value)
    except KeyError as exc:
        raise ValueError("不支持此维护操作") from exc


def execute(name, value):
    try:
        return _EXECUTORS[name](value)
    except KeyError as exc:
        raise ValueError("不支持此维护操作") from exc


def verify(name, value):
    try:
        return _VERIFIERS[name](value)
    except KeyError as exc:
        raise ValueError("不支持此维护操作") from exc


def undo(name, value):
    try:
        return _UNDOS[name](value)
    except KeyError as exc:
        raise ValueError("该操作不支持撤销") from exc
