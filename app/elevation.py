"""提权通道（v0.49.0，阶段 3 的前提）。

小伴平时以普通权限运行。个别系统命令（刷新 DNS、重新获取 IP）按 Windows 的要求
必须由管理员执行；本模块提供**唯一**的提权途径，边界如下：

1. 只认「任务名」，不认命令。能提权执行的任务写死在 ``ELEVATED_JOBS`` 里，
   命令和参数由本模块拼好；模型、用户、调用方都传不进任何命令内容。
2. 每次提权弹一次系统授权窗口，由用户在 Windows 的弹窗上点「是」；不常驻
   管理员进程，不做「一次授权整次会话有效」。
3. 提权后的进程只做三件事：核对任务名 → 执行写死的命令 → 把结果写进指定的
   结果文件后退出，不进界面、不读配置、不连单实例。
4. 结果文件必须落在小伴自己的提权目录里，文件名带随机口令，且同口令的
   「请求文件」是父进程事先写好的、任务名一致、十分钟内有效——否则子进程
   什么都不做。
5. 用户在系统弹窗点了「否」抛 ``ElevationCancelled``：这不是出错，动作没有
   执行，由调用方按「未完成 / 已取消」记账，不能当失败去重试。

调用方只需要 ``run_elevated(job)``；已经在管理员权限下运行时直接原地执行，
不再弹窗。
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
}

# 哪些动作需要管理员权限。确认框会据此多提示一句「系统会弹授权窗口」。
ELEVATED_ACTIONS = frozenset({"network_repair"})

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


def job_command(job):
    """返回任务的命令（不可变）。不在白名单里直接拒绝。"""
    if not isinstance(job, str) or job not in ELEVATED_JOBS:
        raise ValueError("这个任务不在可提权执行的白名单里")
    return tuple(tuple(step) for step in ELEVATED_JOBS[job])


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


def create_request(job, directory=None):
    """父进程在启动提权进程之前写好请求文件。返回 (目录, 口令, 结果文件路径)。"""
    job_command(job)  # 不在白名单里就不该走到这里
    directory = os.path.abspath(directory or elevation_dir())
    os.makedirs(directory, exist_ok=True)
    token = secrets.token_hex(16)
    payload = {"job": job, "created_at": time.time()}
    _write_json(_request_path(directory, token), payload)
    return directory, token, _result_path(directory, token)


def validate_result_path(path, job, directory=None, now=None):
    """子进程一侧的核对：结果路径、口令、请求文件、任务名、有效期全部对上才放行。

    返回口令；任何一项不符抛 ValueError。
    """
    if not isinstance(job, str) or job not in ELEVATED_JOBS:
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
    return token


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

def run_job(job):
    """按白名单执行任务，返回结构化结果。不抛命令失败，只如实记下每一步。"""
    steps = []
    for command in job_command(job):
        record = {"command": " ".join(command), "returncode": None, "output": ""}
        try:
            # 命令输出是系统 ANSI 编码（中文 Windows 为 GBK），显式按 mbcs 解码，
            # 不依赖运行环境的 UTF-8 设置；解不出的字节替换掉，绝不抛异常。
            proc = subprocess.run(
                list(command), capture_output=True, shell=False,
                timeout=_COMMAND_TIMEOUT, encoding="mbcs", errors="replace",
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
    """
    args = [str(a) for a in (argv or [])]
    if not args or args[0] != _ARG_JOB:
        return False
    job = args[1] if len(args) > 1 else ""
    result_path = args[3] if len(args) > 3 and args[2] == _ARG_RESULT else ""
    try:
        validate_result_path(result_path, job, directory)
        payload = (runner or run_job)(job)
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
                 sleep=time.sleep, clock=time.monotonic, elevated=None):
    """执行一个需要管理员权限的白名单任务，返回结果字典。

    ``launcher(args, cwd)`` 启动提权进程并返回「是否已结束」的查询函数；
    默认走系统授权窗口，测试里换成替身。已经是管理员权限时原地执行、不弹窗。
    """
    job_command(job)
    if (is_elevated() if elevated is None else bool(elevated)):
        return run_job(job)
    directory, token, result_path = create_request(job, directory)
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
