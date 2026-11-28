"""提权通道（v0.49.0，阶段 3 的前提；v0.59.0 加入受限参数化任务）。

小伴平时以普通权限运行。个别系统命令（刷新 DNS、重新获取 IP）按 Windows 的要求
必须由管理员执行；本模块提供**唯一**的提权途径，边界如下：

1. 只认「任务名」，不认任意命令。能提权执行的任务写死在 ``ELEVATED_JOBS`` 里，
   命令框架由本模块拼好；模型、用户、调用方都传不进任意命令内容。
   v0.59.0 起支持极少数任务带「一个经过严格字符白名单校验的参数」
   （目前仅 ``firewall_rule_lookup`` 的规则名关键词）：参数值本身不是命令，
   只能填进命令模板里写死的那一个位置（``netsh advfirewall firewall show
   rule name=<参数>``；命令走 ``shell=False``，这个参数是 argv 里独立的
   一项，不需要也不应该再手动加引号），且在父进程发起请求、子进程真正
   执行前各校验一次，
   任何不在白名单字符集内的字符直接拒绝整个任务——不开放「调用方自定义命令」
   这条红线不变。
2. 每次提权弹一次系统授权窗口，由用户在 Windows 的弹窗上点「是」；不常驻
   管理员进程，不做「一次授权整次会话有效」。
3. 提权后的进程只做三件事：核对任务名（与参数）→ 执行写死的命令 → 把结果写进
   指定的结果文件后退出，不进界面、不读配置、不连单实例。
4. 结果文件必须落在小伴自己的提权目录里，文件名带随机口令，且同口令的
   「请求文件」是父进程事先写好的、任务名（与参数）一致、十分钟内有效——
   否则子进程什么都不做。
5. 用户在系统弹窗点了「否」抛 ``ElevationCancelled``：这不是出错，动作没有
   执行，由调用方按「未完成 / 已取消」记账，不能当失败去重试。

调用方只需要 ``run_elevated(job)``（或带参数的 ``run_elevated(job, param=...)``）；
已经在管理员权限下运行时直接原地执行，不再弹窗。
"""
import ctypes
import json
import os
import re
import secrets
import subprocess
import sys
import time
from ctypes import wintypes

# ---- 任务白名单（唯一来源）------------------------------------------------

# 任务名 -> 依次执行的命令（每条是参数列表，shell=False）。
ELEVATED_JOBS = {
    "flush_dns": (("ipconfig", "/flushdns"),),
    "renew_ip": (("ipconfig", "/release"), ("ipconfig", "/renew")),
    "sfc_verify": (("sfc", "/verifyonly"),),
    # v0.66.0 阶段2第九包：DISM 组件存储只读扫描。只做 /ScanHealth，
    # 绝不 /RestoreHealth（改写 WinSxS、不可逆，属红区）；命令写死无参数。
    "dism_scanhealth": (("dism", "/Online", "/Cleanup-Image", "/ScanHealth"),),
}

# v0.59.0：极少数任务需要一个参数（如防火墙规则名关键词）。参数不进
# ELEVATED_JOBS 的命令元组——那里必须保持「调用方传不进任何命令内容」的
# 不变量；参数化任务改用命令模板，PARAM_TOKEN 占位符会被替换成已校验的
# 参数值，模板本身仍是写死的、不接受调用方指定可执行文件或参数列表结构。
PARAM_TOKEN = "{PARAM}"

PARAMETERIZED_JOBS = {
    "firewall_rule_lookup": (
        ("netsh", "advfirewall", "firewall", "show", "rule", "name=" + PARAM_TOKEN),
    ),
    # v0.63.0 阶段2第六包：切换电源计划。参数只会是下面内置白名单里的 GUID
    # （由 maintenance 层从语义关键词映射而来，调用方传不进任意 GUID）。
    "set_power_plan": (
        ("powercfg", "/setactive", PARAM_TOKEN),
    ),
    # v0.64.0 阶段2第七包：重启白名单服务。两步都在同一任务里，先停后起；
    # 参数只会是下面 _RESTARTABLE_SERVICES 白名单里的服务名。
    "restart_service": (
        ("sc", "stop", PARAM_TOKEN),
        ("sc", "start", PARAM_TOKEN),
    ),
}

# 规则名关键词只收字母/数字/中文/空格/短横线/下划线/圆括号，拒绝一切
# shell/命令/引号转义相关符号；长度上限 64。即便 shell=False 不经 shell
# 解析，netsh 自己对带引号/特殊字符的参数解析也不可靠，这里按字符级白名单
# 做独立的第二层把关，不依赖 shell=False 单一防线。
_FIREWALL_RULE_NAME_RE = re.compile(r"^[\w\u4e00-\u9fff ()-]{1,64}$")


def _valid_firewall_rule_name(value):
    return bool(isinstance(value, str) and value and _FIREWALL_RULE_NAME_RE.match(value))


# v0.63.0：电源计划 GUID 白名单——只认 Windows 内置三计划的固定 GUID。
# powercfg /setactive 若给任意 GUID 会激活某个被改名的自定义计划，风险不可控；
# 这里按 GUID 精确白名单卡死，只有内置平衡/高性能/节能三个可被激活。
_BUILTIN_POWER_GUIDS = frozenset({
    "381b4222-f694-41f0-9685-ff5bb260df2e",  # 平衡 / Balanced
    "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",  # 高性能 / High performance
    "a1841308-3541-4fab-bc81-f71556f20b4a",  # 节能 / Power saver
})
_POWER_GUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


def _valid_power_plan_guid(value):
    if not isinstance(value, str):
        return False
    normalized = value.strip().lower()
    return bool(_POWER_GUID_RE.match(normalized) and normalized in _BUILTIN_POWER_GUIDS)


# v0.64.0：可安全重启的服务白名单 + 系统核心服务黑名单（双重把关）。
# 白名单只放"重启不会有不可逆后果、停机期间不影响系统核心功能"的服务：
# DNS 客户端缓存、Windows 时间、DHCP 客户端、打印后台。改启动类型/依赖、
# 停用服务、重启任意服务都不在本包范围（报告自己划的红区）。
_RESTARTABLE_SERVICES = frozenset({
    "dnscache", "w32time", "dhcp", "spooler",
})
_CRITICAL_SERVICES = frozenset({
    "rpcss", "lsass", "winmgmt", "eventlog", "windefend", "plugplay",
    "power", "dcomlaunch", "cryptsvc", "termservice", "services", "smss",
    "wininit", "winlogon", "svchost", "system", "ntpd",
})
_SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _valid_restart_service(value):
    if not isinstance(value, str):
        return False
    normalized = value.strip().lower()
    if not _SERVICE_NAME_RE.match(normalized):
        return False
    if normalized in _CRITICAL_SERVICES:
        return False
    return normalized in _RESTARTABLE_SERVICES


_PARAM_VALIDATORS = {
    "firewall_rule_lookup": _valid_firewall_rule_name,
    "set_power_plan": _valid_power_plan_guid,
    "restart_service": _valid_restart_service,
}

# v0.67.0 阶段2第十包：极少数"提权写一个固定系统文件"的任务。这里不拼命令
# （内容不进 argv），而是把任务名绑定到写死的目标路径，参数是要写入的完整
# 文本（从请求文件读，不经命令行）。提权进程走专门的备份+原子写分支。
# 路径写死在这里，调用方/模型传不进任何路径——这是最重要的红线。
FILE_WRITE_JOBS = {
    "hosts_write": os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32", "drivers", "etc", "hosts",
    ),
}
_HOSTS_MAX_BYTES = 64 * 1024
_HOSTS_MAX_LINES = 2000
# IPv4 每段 0-255，拒绝 999.999.999.999 等越界写法（与 environment._HOSTS_IP_RE 一致）。
_IPV4_PATTERN = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}"
_HOSTS_LINE_RE = re.compile(
    r"^\s*(?:#.*|(?:" + _IPV4_PATTERN + r")\s+[A-Za-z0-9][A-Za-z0-9._-]*(?:\s+[A-Za-z0-9][A-Za-z0-9._-]*)*\s*(?:#.*)?)\s*$"
)


def _valid_hosts_content(value):
    """hosts 内容校验：纯文本、限量、每行注释或合法 hosts 行，拒绝注入字符。"""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        data = value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    if len(data) > _HOSTS_MAX_BYTES:
        return False
    lines = value.splitlines()
    if not lines or len(lines) > _HOSTS_MAX_LINES:
        return False
    for line in lines:
        if "\x00" in line or "\r" in line:
            return False
        if not _HOSTS_LINE_RE.match(line):
            return False
    return True

# hosts_write 的校验函数定义较晚（依赖上面的常量），在这里注册进总表。
_PARAM_VALIDATORS["hosts_write"] = _valid_hosts_content

# 哪些动作需要管理员权限。确认框会据此多提示一句「系统会弹授权窗口」。
ELEVATED_ACTIONS = frozenset({
    "network_repair", "sfc_scan", "firewall_rule_lookup", "set_power_plan",
    "restart_service", "dism_scan", "edit_hosts", "empty_recycle_bin",
})

# v0.69.0：原生 API 调用任务——不是外部命令行程序，是直接调 Windows Shell API。
# 和 ELEVATED_JOBS（命令元组）/ FILE_WRITE_JOBS（写死目标路径）并列的第三种
# 任务形态，统一在 run_job 里按任务名分流到各自的执行函数，不拼 argv、
# 不接受调用方传任何参数。目前仅 empty_recycle_bin 一项。
NATIVE_CALL_JOBS = frozenset({"empty_recycle_bin"})

# 单条命令超时覆盖：sfc /verifyonly 要扫描全部受保护系统文件，常规几秒级的
# DNS/IP 命令等不来这么久，但也不能把全局超时放宽影响它们。只读不修复，
# 但 Windows 上该命令整体耗时可能到分钟级，这里按经验值留足余量。
_JOB_TIMEOUT_OVERRIDES = {
    "sfc_verify": 300.0,
    "dism_scanhealth": 600.0,  # DISM /ScanHealth 可能到十分钟级
}

_REQUEST_MAX_AGE = 600.0      # 请求文件有效期（秒）
_COMMAND_TIMEOUT = 60.0       # 单条命令最长运行时间（秒）
_DEFAULT_WAIT = 180.0         # 等用户在系统弹窗上作答 + 子进程跑完（秒）
_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
_ERROR_CANCELLED = 1223       # 用户在系统授权窗口点了「否」
_SEE_MASK_NOCLOSEPROCESS = 0x40
_WAIT_OBJECT_0 = 0x0
_COINIT_APARTMENTTHREADED = 0x2
_ARG_JOB = "--elevated-job"
_ARG_RESULT = "--result"

_MAIN_SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"
)


class ElevationError(RuntimeError):
    """提权通道本身出了问题（启动失败、没带回结果等）。"""


class ElevationCancelled(ElevationError):
    """用户在系统授权窗口点了「否」。动作没有执行，不是失败。"""


# ---- 查询 ----------------------------------------------------------------

def action_needs_elevation(name):
    return str(name) in ELEVATED_ACTIONS


def is_elevated():
    """当前进程是否以管理员权限运行。查不到一律按「不是」处理。"""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def job_command(job, param=None):
    """返回任务的命令（不可变）。不在白名单里直接拒绝。

    零参数任务（``ELEVATED_JOBS``）忽略 ``param``；参数化任务
    （``PARAMETERIZED_JOBS``）要求 ``param`` 先通过 ``_PARAM_VALIDATORS``
    对应的校验函数，校验不过直接拒绝整个任务——不存在「先放行再在执行时
    才发现参数非法」的路径。
    """
    if not isinstance(job, str):
        raise ValueError("任务名必须是字符串")
    if job in ELEVATED_JOBS:
        return tuple(tuple(step) for step in ELEVATED_JOBS[job])
    if job in FILE_WRITE_JOBS:
        # 文件写入任务不拼 argv——内容从请求文件读，由 run_job 的专门分支处理。
        # 这里只校验任务名存在 + 内容合法，返回空命令元组。
        validator = _PARAM_VALIDATORS.get(job)
        if validator is None or not validator(param):
            raise ValueError("这个任务的内容不符合要求，已拒绝")
        return ()
    if job in NATIVE_CALL_JOBS:
        # 原生 API 调用任务：零参数，不拼 argv，由 run_job 的专门分支处理。
        return ()
    if job in PARAMETERIZED_JOBS:
        validator = _PARAM_VALIDATORS.get(job)
        if validator is None or not validator(param):
            raise ValueError("这个任务的参数不符合要求，已拒绝")
        return tuple(
            tuple(part.replace(PARAM_TOKEN, param) for part in step)
            for step in PARAMETERIZED_JOBS[job]
        )
    raise ValueError("这个任务不在可提权执行的白名单里")


def elevation_dir():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "AI-Desktop-Pet", "elevated")


# ---- 提权目录里的请求 / 结果文件 -----------------------------------------

def _request_path(directory, token):
    return os.path.join(directory, "request-" + token + ".json")


def _result_path(directory, token):
    return os.path.join(directory, "result-" + token + ".json")


def create_request(job, directory=None, param=None):
    """父进程在启动提权进程之前写好请求文件。返回 (目录, 口令, 结果文件路径)。"""
    job_command(job, param)  # 不在白名单里/参数不合法就不该走到这里
    directory = os.path.abspath(directory or elevation_dir())
    os.makedirs(directory, exist_ok=True)
    token = secrets.token_hex(16)
    payload = {"job": job, "created_at": time.time()}
    if job in PARAMETERIZED_JOBS or job in FILE_WRITE_JOBS:
        payload["param"] = param
    _write_json(_request_path(directory, token), payload)
    return directory, token, _result_path(directory, token)


def validate_result_path(path, job, directory=None, now=None):
    """子进程一侧的核对：结果路径、口令、请求文件、任务名、有效期全部对上才放行。

    返回 ``(token, param)``；任何一项不符抛 ValueError。``param`` 对零参数任务
    恒为 ``None``；对参数化任务，取请求文件里记录的值（不是命令行传来的
    ``--param``——命令行参数理论上可被同机器上其他进程观察或篡改，请求文件
    必须先知道随机口令才能定位，是更可信的来源），并在这里重新跑一次
    ``_PARAM_VALIDATORS`` 校验，双重把关。
    """
    if not isinstance(job, str) or (
        job not in ELEVATED_JOBS and job not in PARAMETERIZED_JOBS
        and job not in FILE_WRITE_JOBS and job not in NATIVE_CALL_JOBS
    ):
        raise ValueError("任务不在白名单里")
    if not isinstance(path, str) or not path:
        raise ValueError("结果文件路径无效")
    directory = os.path.normcase(os.path.abspath(directory or elevation_dir()))
    full = os.path.normcase(os.path.abspath(path))
    if os.path.dirname(full) != directory:
        raise ValueError("结果文件必须在小伴的提权目录里")
    name = os.path.basename(full)
    if not name.startswith("result-") or not name.endswith(".json"):
        raise ValueError("结果文件名无效")
    token = name[len("result-"):-len(".json")]
    if not _TOKEN_RE.match(token):
        raise ValueError("结果文件名里的口令无效")
    request_file = _request_path(directory, token)
    if not os.path.isfile(request_file):
        raise ValueError("找不到对应的请求文件")
    try:
        with open(request_file, "r", encoding="utf-8") as handle:
            request = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValueError("请求文件读不出来") from exc
    if not isinstance(request, dict) or request.get("job") != job:
        raise ValueError("请求文件里的任务名对不上")
    created_at = request.get("created_at")
    age = (time.time() if now is None else now) - float(created_at or 0)
    if not (0.0 <= age <= _REQUEST_MAX_AGE):
        raise ValueError("请求文件已过期")
    param = None
    if job in PARAMETERIZED_JOBS or job in FILE_WRITE_JOBS:
        param = request.get("param")
        validator = _PARAM_VALIDATORS.get(job)
        if validator is None or not validator(param):
            raise ValueError("请求文件里的参数不符合要求")
    return token, param


def _write_json(path, payload):
    """先写临时文件再改名，读的一方不会读到半截内容。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def read_result(path):
    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("结果文件内容无效")
    return payload


# ---- 任务的真正执行（提权后的进程里跑这一段）-----------------------------

def _run_file_write(job, param):
    """提权进程里写一个固定系统文件（目前只 hosts_write）。

    fail-closed：写前必须成功备份；原子写（临时文件 + os.replace）；写后回读
    比对；任何一步失败都如实记在 steps 里，绝不谎报成功。目标路径只会来自
    FILE_WRITE_JOBS 的写死映射，不接收调用方路径。
    """
    target = FILE_WRITE_JOBS[job]
    step = {"command": f"write-file {target}", "returncode": None, "output": ""}
    try:
        # 1) 校验内容（子进程侧第二道，不信任请求文件里的值）
        if not _valid_hosts_content(param):
            step["output"] = "内容校验失败，已拒绝写入"
            step["returncode"] = 2
            return {
                "job": job, "ok": False, "steps": [step],
                "elevated": is_elevated(), "backup": None,
            }
        # 2) 确认目标是普通文件、不是链接/重解析点（防写到别处）
        import stat as _stat
        info = os.lstat(target)
        attr = getattr(info, "st_file_attributes", 0)
        if os.path.islink(target) or (attr & getattr(_stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            step["output"] = "目标文件是链接或重解析点，已拒绝写入"
            step["returncode"] = 3
            return {
                "job": job, "ok": False, "steps": [step],
                "elevated": is_elevated(), "backup": None,
            }
        # 3) 写前备份（fail closed）
        import shutil
        backup = f"{target}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(target, backup)
        if not os.path.isfile(backup):
            raise RuntimeError("备份文件未能创建")
        try:
            # 4) 原子写：同目录临时文件 + os.replace
            tmp = target + ".pet-tmp"
            with open(tmp, "w", encoding="utf-8-sig", newline="") as handle:
                handle.write(param)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
        except Exception:
            # 写入失败：从备份恢复，绝不留半截文件
            shutil.copy2(backup, target)
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            raise
        # 5) 回读核对
        with open(target, "r", encoding="utf-8-sig", newline="") as handle:
            written = handle.read()
        if written != param:
            shutil.copy2(backup, target)
            raise RuntimeError("写后回读内容不一致，已从备份恢复")
        step["returncode"] = 0
        step["output"] = f"已写入 {target}（备份：{os.path.basename(backup)}，回读一致）"
        return {
            "job": job, "ok": True, "steps": [step],
            "elevated": is_elevated(), "backup": backup,
        }
    except Exception as exc:
        step["returncode"] = 1
        step["output"] = f"{type(exc).__name__}: {exc}"[-2000:]
        return {
            "job": job, "ok": False, "steps": [step],
            "elevated": is_elevated(), "backup": None,
        }


def query_recycle_bin(root_path=None):
    """查询回收站当前状态（项目数 + 字节数）。普通权限可调，不需要提权。

    返回 ``{"ok": True, "items": int, "bytes": int}`` 或
    ``{"ok": False, "reason": str}``——失败如实标记，不假装回收站是空的。
    """
    import ctypes

    class _SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("i64Size", ctypes.c_int64),
            ("i64NumItems", ctypes.c_int64),
        ]

    info = _SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
    try:
        hresult = ctypes.windll.shell32.SHQueryRecycleBinW(root_path, ctypes.byref(info))
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    if hresult != 0:
        return {"ok": False, "reason": f"SHQueryRecycleBin 返回 0x{hresult & 0xFFFFFFFF:08X}"}
    return {"ok": True, "items": int(info.i64NumItems), "bytes": int(info.i64Size)}


def _run_empty_recycle_bin(job, param):
    """清空回收站（所有驱动器）：原生 Shell API 调用，不是外部命令。

    执行前后各查一次回收站状态——执行前的数字用于留痕（即使这次没加确认框
    文案里带上这个数字，日志里也有据可查）；执行后的数字是唯一可信的
    「是否真的清空了」判据，绝不凭 API 调用没报错就断言成功。
    """
    # SHERB_NOCONFIRMATION(0x1) | SHERB_NOPROGRESSUI(0x2) | SHERB_NOSOUND(0x4)：
    # 抑制系统自己的二次确认/进度条/提示音——小伴自己的确认框已经承担了
    #「问清楚」这一步，这里不需要再弹一层系统对话框。
    _SHERB_NOCONFIRMATION = 0x1
    _SHERB_NOPROGRESSUI = 0x2
    _SHERB_NOSOUND = 0x4

    before = query_recycle_bin()
    step = {"command": "SHEmptyRecycleBinW(NULL, NULL, flags)", "returncode": None, "output": ""}
    try:
        hresult = ctypes.windll.shell32.SHEmptyRecycleBinW(
            None, None,
            _SHERB_NOCONFIRMATION | _SHERB_NOPROGRESSUI | _SHERB_NOSOUND,
        )
        step["returncode"] = int(hresult)
    except Exception as exc:
        step["output"] = f"{type(exc).__name__}: {exc}"[:2000]
        return {
            "job": job, "ok": False, "steps": [step],
            "elevated": is_elevated(), "before": before, "after": None,
        }
    after = query_recycle_bin()
    # S_OK(0) 和 S_FALSE(1，回收站本来就是空的，Windows 当作成功) 都算调用层面没出错；
    # 真正的「清空成功」判据是 after 读回的项目数为 0，两者都要满足才算 ok。
    call_ok = step["returncode"] in (0, 1)
    emptied = bool(after.get("ok")) and after.get("items") == 0
    step["output"] = (
        f"调用返回 0x{step['returncode'] & 0xFFFFFFFF:08X}；"
        f"清空前 {before.get('items', '?')} 项/{before.get('bytes', '?')} 字节，"
        f"清空后 {after.get('items', '?')} 项/{after.get('bytes', '?')} 字节"
    )
    return {
        "job": job,
        "ok": bool(call_ok and emptied),
        "steps": [step],
        "elevated": is_elevated(),
        "before": before,
        "after": after,
    }


def run_job(job, param=None):
    """按白名单执行任务，返回结构化结果。不抛命令失败，只如实记下每一步。

    ``param`` 只对参数化任务有意义；零参数任务忽略它。
    """
    # 文件写入任务：走专门的备份 + 原子写分支，不执行任何外部命令。
    if job in FILE_WRITE_JOBS:
        return _run_file_write(job, param)
    # 原生 API 调用任务：直接调 Windows Shell API，不走 subprocess。
    if job in NATIVE_CALL_JOBS:
        if job == "empty_recycle_bin":
            return _run_empty_recycle_bin(job, param)
        raise ValueError("原生调用任务未实现对应的执行函数")

    steps = []
    command_timeout = _JOB_TIMEOUT_OVERRIDES.get(job, _COMMAND_TIMEOUT)
    for command in job_command(job, param):
        record = {"command": " ".join(command), "returncode": None, "output": ""}
        try:
            # 命令输出是系统 ANSI 编码（中文 Windows 为 GBK），显式按 mbcs 解码，
            # 不依赖运行环境的 UTF-8 设置；解不出的字节替换掉，绝不抛异常。
            proc = subprocess.run(
                list(command), capture_output=True, shell=False,
                timeout=command_timeout, encoding="mbcs", errors="replace",
            )
            record["returncode"] = proc.returncode
            record["output"] = ((proc.stdout or "") + (proc.stderr or "")).strip()[-2000:]
        except (OSError, subprocess.SubprocessError) as exc:
            record["output"] = f"{type(exc).__name__}: {exc}"[-2000:]
        steps.append(record)
    return {
        "job": job,
        "ok": bool(steps) and all(step["returncode"] == 0 for step in steps),
        "steps": steps,
        "elevated": is_elevated(),
    }


def handle_elevated_invocation(argv, runner=None, directory=None):
    """进程入口处的分流：是提权任务就执行并写结果、返回 True；否则返回 False。

    任何异常都变成结果文件里的 error 字段——提权进程没有控制台，
    不写进结果文件就没人知道它为什么没干活。

    ``param`` 一律从请求文件里读（``validate_result_path`` 的返回值），不信
    命令行上的 ``--param``（如果以后真加了这个命令行参数）——命令行可能被
    同机器上其他进程观察或篡改，请求文件要先知道随机口令才能定位到。
    """
    args = [str(a) for a in (argv or [])]
    if not args or args[0] != _ARG_JOB:
        return False
    job = args[1] if len(args) > 1 else ""
    result_path = args[3] if len(args) > 3 and args[2] == _ARG_RESULT else ""
    try:
        _token, param = validate_result_path(result_path, job, directory)
        payload = (runner or run_job)(job, param)
    except Exception as exc:
        payload = {
            "job": job, "ok": False, "steps": [],
            "error": f"{type(exc).__name__}: {exc}"[:2000],
        }
    if _result_path_is_shaped(result_path, directory):
        try:
            _write_json(result_path, payload)
        except OSError:
            pass
    return True


def _result_path_is_shaped(path, directory=None):
    """结果文件必须是「提权目录/result-口令.json」，口令为 32 位十六进制。

    校验没通过时也只允许往这样一个文件里写错误说明——提权进程绝不住别处写。
    """
    if not isinstance(path, str) or not path:
        return False
    directory = os.path.normcase(os.path.abspath(directory or elevation_dir()))
    full = os.path.normcase(os.path.abspath(path))
    if os.path.dirname(full) != directory:
        return False
    name = os.path.basename(full)
    return bool(
        name.startswith("result-") and name.endswith(".json")
        and _TOKEN_RE.match(name[len("result-"):-len(".json")])
    )


# ---- 启动提权进程 ---------------------------------------------------------

def self_command_line(extra, main_script=None):
    """重新启动自己并带上提权参数。打包后是 EXE 本身；源码运行是 python main.py。"""
    extra = [str(a) for a in extra]
    if getattr(sys, "frozen", False):
        return [sys.executable] + extra
    script = main_script or (_MAIN_SCRIPT if os.path.isfile(_MAIN_SCRIPT) else sys.argv[0])
    return [sys.executable, script] + extra


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def _shell_execute_runas(args, cwd, verb="runas"):
    """经系统接口启动 args；返回进程句柄。点了「否」抛 ElevationCancelled。

    ``verb`` 默认 ``runas``（管理员身份）。真机脚本用 ``open``（普通身份）走同一个
    函数，验证结构体和参数转义对不对——这样不需要弹授权窗口也能测到真实系统调用。
    """
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    info.fMask = _SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = verb
    info.lpFile = args[0]
    info.lpParameters = subprocess.list2cmdline(args[1:])
    info.lpDirectory = cwd
    info.nShow = 1  # SW_SHOWNORMAL
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    # ShellExecuteEx 要求调用线程已初始化 COM；工作线程默认没初始化。
    hr = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    try:
        ok = shell32.ShellExecuteExW(ctypes.byref(info))
        code = ctypes.get_last_error() if not ok else 0
    finally:
        if hr >= 0:
            ole32.CoUninitialize()
    if not ok:
        if code == _ERROR_CANCELLED:
            raise ElevationCancelled("你拒绝了管理员授权")
        raise ElevationError(f"无法启动管理员任务（错误码 {code}）")
    return info.hProcess


def _process_finished(handle):
    if not handle:
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    return kernel32.WaitForSingleObject(handle, 0) == _WAIT_OBJECT_0


def _close_handle(handle):
    if handle:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)


def run_elevated(job, timeout=_DEFAULT_WAIT, launcher=None, directory=None,
                 sleep=time.sleep, clock=time.monotonic, elevated=None, param=None):
    """执行一个需要管理员权限的白名单任务，返回结果字典。

    ``launcher(args, cwd)`` 启动提权进程并返回「是否已结束」的查询函数；
    默认走系统授权窗口，测试里换成替身。已经是管理员权限时原地执行、不弹窗。
    ``param`` 只对参数化任务有意义；校验在 ``job_command``/``create_request``
    里做，这里不重复判断，不合规直接向上抛 ValueError。
    """
    job_command(job, param)
    if (is_elevated() if elevated is None else bool(elevated)):
        return run_job(job, param)
    directory, token, result_path = create_request(job, directory, param)
    request_file = _request_path(directory, token)
    try:
        start = launcher or _default_launcher
        finished = start(self_command_line([_ARG_JOB, job, _ARG_RESULT, result_path]),
                         directory)
        deadline = clock() + float(timeout)
        exited_at = None
        while not os.path.isfile(result_path):
            now = clock()
            if finished and finished():
                # 进程已退出：再给文件系统一点时间，然后认定没带回结果。
                exited_at = now if exited_at is None else exited_at
                if now - exited_at > 2.0:
                    break
            if now >= deadline:
                raise ElevationError(
                    "等待管理员任务超时：系统授权窗口可能还开着，或任务没有跑完。"
                )
            sleep(0.1)
        try:
            result = read_result(result_path)
        except (OSError, ValueError) as exc:
            raise ElevationError("管理员任务带回的结果读不出来。") from exc
        if result.get("job") != job:
            raise ElevationError("管理员任务带回的结果对不上任务名。")
        return result
    finally:
        for leftover in (request_file, result_path):
            try:
                os.remove(leftover)
            except OSError:
                pass


def _default_launcher(args, cwd, verb="runas"):
    """启动提权进程；返回「是否已结束」的查询函数，进程一结束就关掉句柄。"""
    state = {"handle": _shell_execute_runas(args, cwd, verb)}

    def finished():
        if state["handle"] is None:
            return True
        if not _process_finished(state["handle"]):
            return False
        _close_handle(state["handle"])
        state["handle"] = None
        return True

    return finished
