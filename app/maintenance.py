"""系统维护闭环的修复能力引擎（Phase 3 · 短板②）。

只做"诊断之后、确认之下的那一小步修复"：
- end_process     结束一个已识别、已绑定、白名单内的应用进程
- toggle_startup  禁用一个"当前用户 Run"启动项（原值保留，可撤销恢复）
- rebuild_index   重建本地文件元数据索引
- network_repair  刷新 DNS 解析缓存 / 重新获取 IP
- sfc_scan        系统文件完整性只读校验（sfc /verifyonly，不修改任何文件）
- firewall_rule_lookup  按名称查询防火墙规则（只读，不支持列出全部）
- set_power_plan  切换电源计划到内置平衡/高性能/节能之一（提权、高风险、逐项确认）
- restart_service  重启白名单内的安全服务（提权、高风险、双重白名单、逐项确认）
- dism_scan        DISM 组件存储只读扫描（提权、高风险、不代做 RestoreHealth）
- edit_hosts      编辑系统 hosts 文件（提权、高风险、指纹绑定防盲写、可撤销）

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
4. sfc_scan 只认「sfc /verifyonly」一个任务名，同样命令写死、shell=False，
   不接受任意参数；只读扫描，不做 /scannow 式自动修复，不需要撤销逻辑。
   扫描结果的退出码/文案在不同 Windows 版本上并不总是可靠，不做自动判断，
   只把原始输出转述给用户自行判断（诚实失败原则：不猜、不伪造结论）。
5. firewall_rule_lookup 是本模块第一个"参数化"提权任务：命令模板写死在
   elevation.PARAMETERIZED_JOBS 里，规则名关键词先过字符白名单
   （elevation._valid_firewall_rule_name），不合规直接拒绝，不接受任意
   命令或任意参数结构；只读查询，不支持列出全部规则，不需要撤销逻辑。
6. set_power_plan 只认三个语义关键词（平衡/高性能/节能），本层映射成内置
   计划 GUID 后再走 elevation 参数化提权（powercfg /setactive <GUID>）——
   validator 按 GUID 精确白名单二次校验，模型/调用方传不进任意 GUID 或命令；
   执行后只读回读当前计划核对，不凭退出码嘴炮成功。改电源计划是真实系统
   副作用，默认关闭、高风险逐项确认、auto 档不豁免。
7. restart_service 只认四服务白名单（DNS 缓存/时间/DHCP/打印后台）+ 系统核心
   服务黑名单，参数走 elevation 的字符白名单 + 服务白名单双重校验；命令
   （sc stop + sc start）写死在提权模板里。停止失败/启动失败如实区分告警，
   执行后只读 WMI 回读服务状态核对。默认关闭、高风险、auto 档不豁免。
8. dism_scan 只认 dism /Online /Cleanup-Image /ScanHealth 一个只读任务名，命令
   写死、无参数、shell=False，绝不升级成 /RestoreHealth（改写 WinSxS、不可逆，
   属红区）。和 sfc 一样不解读退出码、只转述原始输出，让用户自行判断。
9. edit_hosts 写系统 hosts（风险最高）：必须先 view_hosts 拿指纹，validate 重读
   当前 hosts 比对指纹防盲写/过期；内容走 elevation.FILE_WRITE_JOBS 的 hosts_write
   任务（路径写死、validator 校验每行格式、提权进程备份 fail-closed + 原子写 +
   回读核对）。高风险逐项确认、可撤销——撤销也走提权写回备份内容，绝不普通权限
   直接写 System32。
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
    "audiodg.exe", "spoolsv.exe", "windefend.exe", "msmpeng.exe",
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


# ---- sfc_scan（系统文件只读校验）-----------------------------------------
#
# 只做 sfc /verifyonly：扫描受保护系统文件是否完整，不修改任何文件。
# 不走 /scannow（会实际改写系统文件、耗时可达十余分钟、结果不可撤销），
# 这条红线由本模块的函数边界本身保证——命令写死在 elevation.ELEVATED_JOBS
# 里，模型/调用方都传不进参数，不存在"升级成 scannow"的路径。

def _validate_sfc_scan(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("系统文件检查的参数格式无效")
    return "系统文件检查（只读，不修改任何文件，可能需要几分钟）", "sfc_verify"


def _validate_empty_recycle_bin(arguments):
    """v0.69.0：清空回收站。先查一次当前状态，把具体数字放进确认框文案——

    「确定要清空吗」这种空泛问法等于没问；用户看到的是「当前有 N 个项目、
    约 M MB，清空后无法恢复」这样可核对的具体内容。查询失败不阻断确认
    （老机器/权限受限环境可能查不到），但要如实说明查不到，不假装是 0。
    """
    if not isinstance(arguments, dict):
        raise ValueError("清空回收站的参数格式无效")
    info = elevation.query_recycle_bin()
    if info.get("ok"):
        items = info.get("items", 0)
        size_mb = info.get("bytes", 0) / (1024 ** 2)
        detail = f"当前回收站里有 {items} 个项目，约 {size_mb:.1f} MB"
    else:
        detail = f"没能查到回收站当前有多少内容（{info.get('reason', '原因不明')}）"
    return (
        f"清空回收站（{detail}）。清空后这些内容无法恢复——"
        f"这跟平时删除文件不同：平时删除会先进回收站、还能找回，"
        f"清空回收站这一步本身没有「回收站的回收站」。"
        f"执行时 Windows 会弹管理员授权窗口。",
        "empty_recycle_bin",
    )


def _revalidate_sfc_scan(value):
    return _validate_sfc_scan({})


def _revalidate_empty_recycle_bin(value):
    return _validate_empty_recycle_bin({})


def _execute_empty_recycle_bin(value):
    try:
        result = elevation.run_elevated(value, timeout=60.0)
    except elevation.ElevationCancelled:
        raise  # 用户拒绝授权：交给上层按「未完成」记账
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"清空回收站没有执行：{exc}") from exc
    steps = list(result.get("steps") or [])
    if not steps:
        raise RuntimeError("清空回收站没有带回执行记录。")
    before = result.get("before") or {}
    after = result.get("after") or {}
    via = "管理员权限" if result.get("elevated") else "当前权限"
    if not result.get("ok"):
        detail = str(steps[0].get("output") or "")
        raise RuntimeError(f"已用{via}尝试清空回收站，但没有确认清空成功：{detail}")
    return (
        f"已用{via}清空回收站。清空前 {before.get('items', '?')} 个项目/"
        f"约 {before.get('bytes', 0) / (1024 ** 2):.1f} MB，"
        f"清空后回收站确认为空（{after.get('items', '?')} 个项目）。"
    )


def _verify_empty_recycle_bin(value):
    info = elevation.query_recycle_bin()
    if not info.get("ok"):
        return None, f"清空后没能再查一次回收站状态核对（{info.get('reason', '原因不明')}）"
    if info.get("items") == 0:
        return True, "复核：回收站当前确认是空的。"
    return False, f"复核：回收站当前仍有 {info.get('items')} 个项目，清空可能没有完全生效。"


def _execute_sfc_scan(value):
    try:
        result = elevation.run_elevated(value, timeout=330.0)
    except elevation.ElevationCancelled:
        raise  # 用户拒绝授权：交给上层按「未完成」记账
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"系统文件检查没有执行：{exc}") from exc
    steps = list(result.get("steps") or [])
    output = "\n".join(str(s.get("output") or "") for s in steps).strip()
    returncode = steps[0].get("returncode") if steps else None
    if returncode is None:
        raise RuntimeError("系统文件检查没有带回执行记录。")
    via = "管理员权限" if result.get("elevated") else "当前权限"
    summary = output or "（命令没有输出任何文字）"
    return (
        f"已用{via}运行 sfc /verifyonly（退出码 {returncode}）。"
        f"原始输出如下，请自行判断是否存在需要处理的问题：\n{summary}"
    )


def _verify_sfc_scan(value):
    # 故意不解析 sfc 的中文/英文提示来猜"有没有问题"——不同 Windows 版本的
    # 文案和退出码语义都有出入，猜错了比不猜更糟。execute 已经把原始输出
    # 完整转述给用户，这里如实声明"没有自动判定"，不代替用户下结论。
    return None, "sfc /verifyonly 只读扫描已运行，但其退出码与文案在不同 Windows 版本上并不总是可靠，不做自动判断；请参考上面的原始输出自行决定是否需要进一步处理。"


# ---- firewall_rule_lookup（防火墙规则按名查询，只读）---------------------
#
# 只做 netsh advfirewall firewall show rule name=<关键词>：按规则名查一条
# 或一组同名规则的当前状态，不改任何配置、不支持列出全部（规则可能成百条，
# 全量输出会被提权通道的截断逻辑切得不成样子，也容易被当成"系统体检"滥用）。
# 命令整体走 subprocess.run(..., shell=False)，参数列表里的每一项各自是
# 一个完整的 argv 元素、不经过 shell 解析，所以 "name=带空格的规则名" 不需要
# 也不应该再手动加一层引号（那会变成规则名的一部分字面值传给 netsh）。
# 规则名参数先过 elevation._valid_firewall_rule_name 的字符白名单，
# 不合规直接拒绝，不会走到提权/命令执行那一步。

def _validate_firewall_rule_lookup(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("防火墙规则查询的参数格式无效")
    rule_name = arguments.get("rule_name")
    if not isinstance(rule_name, str) or not elevation._valid_firewall_rule_name(rule_name):
        raise ValueError(
            "规则名只能包含中英文字符、数字、空格、短横线、下划线和圆括号，长度 1-64"
        )
    return f"查询防火墙规则「{rule_name}」（只读，不修改任何配置）", rule_name


def _revalidate_firewall_rule_lookup(value):
    return _validate_firewall_rule_lookup({"rule_name": value})


def _execute_firewall_rule_lookup(value):
    try:
        result = elevation.run_elevated("firewall_rule_lookup", param=value, timeout=60.0)
    except elevation.ElevationCancelled:
        raise  # 用户拒绝授权：交给上层按「未完成」记账
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"防火墙规则查询没有执行：{exc}") from exc
    steps = list(result.get("steps") or [])
    output = "\n".join(str(s.get("output") or "") for s in steps).strip()
    returncode = steps[0].get("returncode") if steps else None
    if returncode is None:
        raise RuntimeError("防火墙规则查询没有带回执行记录。")
    via = "管理员权限" if result.get("elevated") else "当前权限"
    summary = output or "（命令没有输出任何文字，可能没有匹配到同名规则）"
    return (
        f"已用{via}查询防火墙规则「{value}」（退出码 {returncode}）。"
        f"原始输出如下：\n{summary}"
    )


def _verify_firewall_rule_lookup(value):
    # netsh 对查不到同名规则时通常仍返回退出码 0、只在输出文字里说"未找到
    # 匹配条件的规则"，不能靠退出码判断"规则是否存在"；execute 已经把原始
    # 输出转述给用户，这里如实声明不做自动判断。
    return None, "已按名称查询防火墙规则，但「规则是否存在/是否启用」需要你自己看上面的原始输出判断，退出码不能单独说明这一点。"


# ---- set_power_plan（切换电源计划，v0.63.0 阶段2第六包）-------------------
#
# 只认三个语义关键词（平衡/高性能/节能），由本层映射成 Windows 内置计划的
# 固定 GUID；调用方（含模型）传不进任意 GUID、命令或参数结构。真正的提权
# 执行走 elevation.PARAMETERIZED_JOBS["set_power_plan"]，再在白名单里按 GUID
# 精确校验一次。执行后用只读 powercfg /getactivescheme 回读核对，不嘴炮成功。
_POWER_PLAN_KEYWORDS = {
    "balanced": ("381b4222-f694-41f0-9685-ff5bb260df2e", "平衡 / Balanced"),
    "high": ("8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", "高性能 / High performance"),
    "power_saver": ("a1841308-3541-4fab-bc81-f71556f20b4a", "节能 / Power saver"),
    # 中文别名一并接受，避免模型硬记英文关键词。
    "平衡": ("381b4222-f694-41f0-9685-ff5bb260df2e", "平衡 / Balanced"),
    "高性能": ("8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", "高性能 / High performance"),
    "节能": ("a1841308-3541-4fab-bc81-f71556f20b4a", "节能 / Power saver"),
}


def _validate_set_power_plan(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("切换电源计划的参数格式无效")
    plan = arguments.get("plan")
    key = str(plan).strip().lower() if isinstance(plan, str) else ""
    if key not in _POWER_PLAN_KEYWORDS:
        raise ValueError("电源计划只支持：balanced/平衡、high/高性能、power_saver/节能")
    guid, label = _POWER_PLAN_KEYWORDS[key]
    if not elevation._valid_power_plan_guid(guid):
        raise ValueError("目标电源计划不在内置白名单里，已拒绝")
    return f"切换电源计划到「{label}」（执行时 Windows 会弹管理员授权窗口）", guid


def _revalidate_set_power_plan(value):
    if not elevation._valid_power_plan_guid(value):
        raise ValueError("确认时电源计划参数已变化或不在白名单里，已拒绝")
    label = next((lab for guid, lab in _POWER_PLAN_KEYWORDS.values() if guid == value), value)
    return f"切换电源计划到「{label}」", value


def _execute_set_power_plan(value):
    try:
        result = elevation.run_elevated("set_power_plan", param=value, timeout=90.0)
    except elevation.ElevationCancelled:
        raise  # 用户拒绝授权：交给上层按「未完成」记账
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"电源计划切换没有执行：{exc}") from exc
    steps = list(result.get("steps") or [])
    returncode = steps[0].get("returncode") if steps else None
    if returncode is None:
        raise RuntimeError("电源计划切换没有带回执行记录。")
    output = str(steps[0].get("output") or "").strip()
    if returncode != 0:
        raise RuntimeError(f"电源计划切换失败（退出码 {returncode}）：{output[:200]}")
    via = "管理员权限" if result.get("elevated") else "当前权限"
    # 回读核对：只读查当前激活计划，确认已切到目标 GUID，不嘴炮成功。
    from . import environment
    try:
        report = environment.power_plan_report()
        active = report.get("active")
    except Exception:
        active = None
    if active and str(active.get("guid", "")).lower() == value:
        verified = f"回读核对通过：当前计划为「{active.get('name') or value}」。"
    else:
        verified = "切换命令已执行，但回读当前计划未能确认目标 GUID（可能系统尚未刷新）；请用「查看当前电源计划」复查。"
    return f"已用{via}执行 powercfg /setactive（退出码 0）。{verified}"


def _verify_set_power_plan(value):
    return None, "电源计划切换命令已执行；是否在系统层面真正生效，以「查看当前电源计划」的回读结果为准，不凭命令退出码下结论。"


# ---- dism_scan（DISM 组件存储只读扫描，v0.66.0 阶段2第九包）---------------
#
# 只做 dism /Online /Cleanup-Image /ScanHealth：扫描组件存储是否损坏，不改任何
# 东西。绝不 /RestoreHealth（会改写 WinSxS 组件存储、不可逆、耗时十余分钟、
# 可能因找不到修复源失败——属红区，只给手动步骤指引，不代执行）。命令写死在
# elevation.ELEVATED_JOBS 里，模型/调用方传不进参数，不存在"升级成 RestoreHealth"的路径。

def _validate_dism_scan(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("DISM 扫描的参数格式无效")
    return "DISM 组件存储只读扫描（不改任何文件，可能需要几分钟）", "dism_scanhealth"


def _revalidate_dism_scan(value):
    return _validate_dism_scan({})


def _execute_dism_scan(value):
    try:
        result = elevation.run_elevated(value, timeout=630.0)
    except elevation.ElevationCancelled:
        raise  # 用户拒绝授权：交给上层按「未完成」记账
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"DISM 组件存储扫描没有执行：{exc}") from exc
    steps = list(result.get("steps") or [])
    output = "\n".join(str(s.get("output") or "") for s in steps).strip()
    returncode = steps[0].get("returncode") if steps else None
    if returncode is None:
        raise RuntimeError("DISM 组件存储扫描没有带回执行记录。")
    via = "管理员权限" if result.get("elevated") else "当前权限"
    summary = output or "（命令没有输出任何文字）"
    return (
        f"已用{via}运行 DISM /ScanHealth（退出码 {returncode}）。"
        f"原始输出如下，请自行判断组件存储是否存在需要处理的问题：\n{summary}"
    )


def _verify_dism_scan(value):
    # 和 sfc 一样不解析 DISM 的中文/英文提示来猜"有没有损坏"——不同 Windows
    # 版本的文案和退出码语义有出入，猜错比不猜糟。execute 已把原始输出完整
    # 转述，这里如实声明"没有自动判定"，并明确不代做 RestoreHealth。
    return None, "DISM /ScanHealth 只读扫描已运行，但退出码与文案在不同 Windows 版本上并不总是可靠，不做自动判断；请参考原始输出自行决定。组件存储损坏的修复（/RestoreHealth）会改写系统、不可逆，小伴不代做，只提供手动步骤指引。"


# ---- edit_hosts（编辑 hosts 文件，v0.67.0 阶段2第十包）--------------------
#
# 写 C:\Windows\System32\drivers\etc\hosts（系统文件，需提权）。风险最高：
# 写错会让 DNS 异常甚至断网。三道护栏：
# 1. 必须先用 view_hosts 读到当前内容，把 observed_fingerprint 传进来；validate
#    时重读当前 hosts 比对指纹——内容变了（有人改过/过期）就拒绝，杜绝盲写。
# 2. 内容走 elevation 的 hosts_write 任务：validator 校验每行格式、路径写死、
#    提权进程备份 fail-closed + 原子写 + 回读核对。
# 3. 高风险逐项确认 + 可撤销（从备份恢复）。

def _validate_edit_hosts(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("hosts 编辑的参数格式无效")
    content = arguments.get("content")
    observed = arguments.get("observed_fingerprint")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("hosts 新内容不能为空")
    if not isinstance(observed, str) or not observed.strip():
        raise ValueError("缺少当前 hosts 的内容指纹；请先用「查看 hosts 文件」读取现状")
    from . import environment
    current = environment.hosts_report()
    if not current.get("available"):
        raise ValueError("读不到当前 hosts 文件，已拒绝写入")
    if current.get("fingerprint") != observed:
        raise ValueError("hosts 内容在你查看之后发生了变化，已拒绝覆盖；请重新查看后再编辑")
    if not elevation._valid_hosts_content(content):
        raise ValueError("hosts 新内容格式不合法（只允许注释行和 IP+主机名的映射行，≤64KB/2000 行）")
    change = "新增/删除/修改映射"  # 具体差异在确认框由上层展示，这里只给摘要
    return (
        f"编辑 hosts 文件（当前内容指纹已核对；{change}；写前自动备份，可撤销；"
        f"执行时 Windows 会弹管理员授权窗口）",
        {"content": content, "observed_fingerprint": observed,
         "current_fingerprint": current["fingerprint"]},
    )


def _revalidate_edit_hosts(value):
    if not isinstance(value, dict):
        raise ValueError("确认时 hosts 参数格式无效")
    content = value.get("content")
    observed = value.get("current_fingerprint") or value.get("observed_fingerprint")
    if not elevation._valid_hosts_content(content):
        raise ValueError("确认时 hosts 新内容已变化或不合法，已拒绝")
    from . import environment
    current = environment.hosts_report()
    if not current.get("available") or current.get("fingerprint") != observed:
        raise ValueError("确认时 hosts 文件已被改动，已拒绝覆盖")
    return "编辑 hosts 文件（指纹复核通过）", value


def _execute_edit_hosts(value):
    try:
        result = elevation.run_elevated("hosts_write", param=value["content"], timeout=90.0)
    except elevation.ElevationCancelled:
        raise
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"hosts 编辑没有执行：{exc}") from exc
    steps = list(result.get("steps") or [])
    if not steps:
        raise RuntimeError("hosts 编辑没有带回执行记录。")
    step = steps[0]
    if step.get("returncode") != 0:
        raise RuntimeError(f"hosts 写入失败：{str(step.get('output'))[:200]}")
    backup = result.get("backup")
    if not backup:
        raise RuntimeError("hosts 已写入但没带回备份路径，无法撤销；请立即手动检查")
    # 回读核对
    from . import environment
    current = environment.hosts_report()
    if not current.get("available") or current.get("fingerprint") != value["current_fingerprint"]:
        # 注意写入后指纹必然变，这里要比的是"写入内容 == 当前内容"
        written_ok = current.get("content") == value["content"]
    else:
        written_ok = True
    verify_note = "回读一致" if written_ok else "回读未确认内容一致，请用「查看 hosts 文件」复查"
    return {
        "message": (
            f"hosts 文件已写入（备份：{os.path.basename(backup)}，可撤销）。{verify_note}。"
            "DNS 解析可能受 hosts 影响，如出现异常请用「撤销上次用户操作」恢复。"
        ),
        "backup": backup,
        "content": value["content"],
    }


def _verify_edit_hosts(value):
    return None, "hosts 已写入；以「查看 hosts 文件」的回读内容为准。DNS 受影响时可用「撤销上次用户操作」从备份恢复。"


def _undo_edit_hosts(value):
    # main.py 在记账时把 undo_receipt 注入到 value["result"]["backup"]
    # （和 file_ops 的撤销凭据同一约定），也从顶层 backup 兜底取。
    backup = None
    if isinstance(value, dict):
        backup = (value.get("result") or {}).get("backup") if isinstance(value.get("result"), dict) else None
        backup = backup or value.get("backup")
    if not backup or not os.path.isfile(backup):
        raise RuntimeError("hosts 备份不存在，无法自动撤销；请手动从备份恢复")
    # 恢复 hosts 同样需要管理员权限（写 System32），所以撤销也走提权
    # hosts_write 任务，把备份内容写回去；绝不普通权限直接写。
    try:
        with open(backup, "r", encoding="utf-8-sig", newline="") as source:
            original = source.read()
    except Exception as exc:
        raise RuntimeError(f"备份内容读不出来，无法撤销：{exc}") from exc
    if not elevation._valid_hosts_content(original):
        raise RuntimeError("备份内容不合法，拒绝用它覆盖 hosts；请手动恢复")
    try:
        result = elevation.run_elevated("hosts_write", param=original, timeout=90.0)
    except elevation.ElevationCancelled:
        raise RuntimeError("撤销时用户未授权管理员权限，hosts 未恢复")
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"撤销 hosts 失败：{exc}") from exc
    steps = list(result.get("steps") or [])
    if not steps or steps[0].get("returncode") != 0:
        raise RuntimeError("撤销写入未成功，请手动从备份恢复")
    # 恢复成功后再删备份（保留到确认恢复为止，fail closed）
    new_backup = result.get("backup")
    try:
        os.remove(backup)
    except OSError:
        pass
    return f"已从备份恢复 hosts 文件（本次恢复也留了备份：{os.path.basename(new_backup) if new_backup else '无'}）"


# ---- restart_service（重启白名单服务，v0.64.0 阶段2第七包）---------------
#
# 只重启 elevation._RESTARTABLE_SERVICES 白名单里的四个服务（DNS 缓存/时间/
# DHCP/打印后台），两步 sc stop + sc start 写死在提权任务模板里，参数走
# _valid_restart_service 双重校验（字符白名单 + 服务白名单 + 系统核心黑名单）。
# 模型/调用方传不进任意服务名或命令。执行后用只读 WMI 回读服务状态核对。
_RESTART_SERVICE_LABELS = {
    "dnscache": "DNS 客户端（DNS Client）",
    "w32time": "Windows 时间（Windows Time）",
    "dhcp": "DHCP 客户端（DHCP Client）",
    "spooler": "打印后台（Print Spooler）",
}


def _validate_restart_service(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("重启服务的参数格式无效")
    service = arguments.get("service")
    key = str(service).strip().lower() if isinstance(service, str) else ""
    if not elevation._valid_restart_service(key):
        raise ValueError(
            "只能重启这几个服务：dnscache（DNS 缓存）、w32time（时间）、dhcp、spooler（打印）；"
            "系统核心服务一律拒绝"
        )
    return f"重启服务「{_RESTART_SERVICE_LABELS.get(key, key)}」（会短暂中断该服务；执行时 Windows 会弹管理员授权窗口）", key


def _revalidate_restart_service(value):
    if not elevation._valid_restart_service(value):
        raise ValueError("确认时服务参数已变化或不在可重启白名单里，已拒绝")
    key = str(value).strip().lower()
    return f"重启服务「{_RESTART_SERVICE_LABELS.get(key, key)}」", key


def _execute_restart_service(value):
    from . import environment
    try:
        result = elevation.run_elevated("restart_service", param=value, timeout=120.0)
    except elevation.ElevationCancelled:
        raise  # 用户拒绝授权：交给上层按「未完成」记账
    except (elevation.ElevationError, OSError) as exc:
        raise RuntimeError(f"服务重启没有执行：{exc}") from exc
    steps = list(result.get("steps") or [])
    if len(steps) < 2:
        raise RuntimeError("服务重启没有带回完整的停止/启动记录。")
    stop_code = steps[0].get("returncode")
    start_code = steps[1].get("returncode")
    if stop_code is None or start_code is None:
        raise RuntimeError("服务重启的执行记录不完整。")
    via = "管理员权限" if result.get("elevated") else "当前权限"
    stop_out = str(steps[0].get("output") or "").strip()
    start_out = str(steps[1].get("output") or "").strip()
    if stop_code != 0:
        raise RuntimeError(
            f"停止服务失败（退出码 {stop_code}），未继续启动：{stop_out[:200]}"
        )
    if start_code != 0:
        raise RuntimeError(
            f"服务已停止但启动失败（退出码 {start_code}），服务当前可能处于停止状态，"
            f"请立即人工处理：{start_out[:200]}"
        )
    # 回读核对：只读查服务状态，确认 Running，不嘴炮成功。
    try:
        status = environment.service_status(value)
    except Exception:
        status = None
    state = str(status.get("state") or "") if status and status.get("available") else ""
    if state.lower() == "running":
        verified = f"回读核对通过：服务状态为 {state}。"
    else:
        verified = (
            "停止/启动命令都成功，但回读服务状态未能确认 Running"
            "（可能仍在启动中）；请用「查看服务状态」复查。"
        )
    return (
        f"已用{via}重启服务（停止退出码 0、启动退出码 0）。{verified}"
    )


def _verify_restart_service(value):
    return None, "服务重启的两条命令已执行；是否真正在 Running 以「查看服务状态」的回读为准，不凭退出码下结论。停止成功但启动失败的情况会在执行结果里明确告警。"


# ---- Capability 引擎入口 -------------------------------------------------

_VALIDATORS = {
    "end_process": _validate_end_process,
    "toggle_startup": _validate_toggle_startup,
    "rebuild_index": _validate_rebuild_index,
    "network_repair": _validate_network_repair,
    "sfc_scan": _validate_sfc_scan,
    "firewall_rule_lookup": _validate_firewall_rule_lookup,
    "set_power_plan": _validate_set_power_plan,
    "restart_service": _validate_restart_service,
    "dism_scan": _validate_dism_scan,
    "edit_hosts": _validate_edit_hosts,
    "empty_recycle_bin": _validate_empty_recycle_bin,
}
_REVALIDATORS = {
    "end_process": _revalidate_end_process,
    "toggle_startup": _revalidate_toggle_startup,
    "rebuild_index": _revalidate_rebuild_index,
    "network_repair": _revalidate_network_repair,
    "sfc_scan": _revalidate_sfc_scan,
    "firewall_rule_lookup": _revalidate_firewall_rule_lookup,
    "set_power_plan": _revalidate_set_power_plan,
    "restart_service": _revalidate_restart_service,
    "dism_scan": _revalidate_dism_scan,
    "edit_hosts": _revalidate_edit_hosts,
    "empty_recycle_bin": _revalidate_empty_recycle_bin,
}
_EXECUTORS = {
    "end_process": _execute_end_process,
    "toggle_startup": _execute_toggle_startup,
    "rebuild_index": _execute_rebuild_index,
    "network_repair": _execute_network_repair,
    "sfc_scan": _execute_sfc_scan,
    "firewall_rule_lookup": _execute_firewall_rule_lookup,
    "set_power_plan": _execute_set_power_plan,
    "restart_service": _execute_restart_service,
    "dism_scan": _execute_dism_scan,
    "edit_hosts": _execute_edit_hosts,
    "empty_recycle_bin": _execute_empty_recycle_bin,
}
_VERIFIERS = {
    "end_process": _verify_end_process,
    "toggle_startup": _verify_toggle_startup,
    "rebuild_index": _verify_rebuild_index,
    "network_repair": _verify_network_repair,
    "sfc_scan": _verify_sfc_scan,
    "firewall_rule_lookup": _verify_firewall_rule_lookup,
    "set_power_plan": _verify_set_power_plan,
    "restart_service": _verify_restart_service,
    "dism_scan": _verify_dism_scan,
    "edit_hosts": _verify_edit_hosts,
    "empty_recycle_bin": _verify_empty_recycle_bin,
}
_UNDOS = {
    "toggle_startup": _undo_toggle_startup,
    "edit_hosts": _undo_edit_hosts,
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
