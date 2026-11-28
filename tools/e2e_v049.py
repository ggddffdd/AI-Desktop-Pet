# -*- coding: utf-8 -*-
"""v0.49.0 真机冒烟：提权通道在真实进程、真实入口、真实命令上的验证。

不弹系统授权窗口、不花额度、不改任何系统设置：
- 「以管理员身份启动」这一步，要么直接省掉（普通权限起子进程），要么换成替身。
  唯一需要大哥亲自点「是」的那一步，见 tools/e2e_v049_live.py。
- 子进程跑的是真实的 `python main.py --elevated-job …`：真实入口分流、真实的
  请求 / 结果文件、真实的 ipconfig。普通权限下 Windows 会拒绝刷新 DNS，正好
  用来验证「拒绝原因如实带回」，而且没有副作用。

  1~6. 真实入口进程：正常请求 / 目录外路径 / 任务名不符 / 无请求文件 / 都不进界面
  7~9. 真实执行链（main.py 的 execute_verified 与 ActionWorker 原样执行）：
       普通权限子进程 → 失败原因带回；替身提权成功 → 记「已执行」；授权被拒 → 记「未完成」
 10.   main.py 里「授权被拒」的记账函数原样执行
 11.   「以管理员身份启动」的系统调用胶水层（参数、取消、句柄）

用法：python tools/e2e_v049.py
"""
import ast
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import types
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHONUTF8"] = "0"   # 子进程按系统默认编码，和打包后的 EXE 一致

from app import capabilities, elevation  # noqa: E402
from app.action_result import normalize_action_result  # noqa: E402
import main as pet_main  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def _main_function(name):
    with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source)
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    return node


# ------------------------------------------------------------ 1~6. 真实入口进程

def spawn_entry(argv, timeout=60):
    """像提权进程那样启动 main.py，只是不带管理员身份。"""
    started = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "main.py")] + argv,
            cwd=ROOT, capture_output=True, timeout=timeout,
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        )
        return proc.returncode, (proc.stdout + proc.stderr).decode("mbcs", "replace")[-400:], time.time() - started
    except subprocess.TimeoutExpired:
        return -1, "进程 60 秒没退出（多半是掉进了正常启动、起了界面）", time.time() - started


def entry_process_checks():
    print("\n== 1~6. 真实入口进程（普通权限，不弹授权窗口）==")
    directory = elevation.elevation_dir()
    crash_log = os.path.join(ROOT, "crash.log")
    crash_before = os.path.getsize(crash_log) if os.path.isfile(crash_log) else 0
    already_admin = elevation.is_elevated()

    # 1. 正常请求
    _d, token, result = elevation.create_request("flush_dns", directory)
    code, output, seconds = spawn_entry(["--elevated-job", "flush_dns", "--result", result])
    exists = os.path.isfile(result)
    payload = elevation.read_result(result) if exists else {}
    if exists:
        os.remove(result)
    os.remove(os.path.join(directory, "request-" + token + ".json"))
    check("1a. 提权入口进程执行完自己退出（退出码 0）", code == 0, f"退出码 {code}，用时 {seconds:.1f} 秒；{output.strip()[:120]}")
    check("1b. 没有掉进正常启动（几秒内退出）", 0 < seconds < 30, f"{seconds:.1f} 秒")
    check("1c. 结果文件写回了提权目录", exists and payload.get("job") == "flush_dns", str(payload)[:160])
    steps = payload.get("steps") or []
    check("1d. 真实命令跑过且每一步的返回码都记下", bool(steps) and all(s.get("returncode") is not None for s in steps),
          str([(s.get("command"), s.get("returncode")) for s in steps]))
    out = " ".join(str(s.get("output")) for s in steps)
    if already_admin:
        check("1e. 当前已是管理员：命令成功", payload.get("ok") is True, out[:120])
    else:
        check("1e. 普通权限：Windows 拒绝，原因如实带回",
              payload.get("ok") is False and "请求的操作需要提升" in out, out[:120])
        check("1f. 结果里如实标注「不是管理员权限执行的」", payload.get("elevated") is False)

    # 2. 目录外路径
    outside_dir = tempfile.mkdtemp(prefix="pet_elev_out_")
    outside = os.path.join(outside_dir, "result-" + token + ".json")
    code, output, _s = spawn_entry(["--elevated-job", "flush_dns", "--result", outside])
    check("2. 结果路径在提权目录之外：进程吃掉这次启动、什么都不写",
          code == 0 and not os.path.exists(outside) and not os.listdir(outside_dir), f"退出码 {code}")

    # 3. 任务名与请求不符
    _d, token3, result3 = elevation.create_request("flush_dns", directory)
    code, _o, _s = spawn_entry(["--elevated-job", "renew_ip", "--result", result3])
    payload3 = elevation.read_result(result3) if os.path.isfile(result3) else {}
    if os.path.isfile(result3):
        os.remove(result3)
    os.remove(os.path.join(directory, "request-" + token3 + ".json"))
    check("3. 请求的是刷新 DNS、启动参数却写重新获取 IP：任务不执行",
          code == 0 and payload3.get("ok") is False and payload3.get("steps") == []
          and "任务名对不上" in str(payload3.get("error")), str(payload3)[:160])

    # 4. 没有请求文件
    ghost = os.path.join(directory, "result-" + "ab" * 16 + ".json")
    code, _o, _s = spawn_entry(["--elevated-job", "flush_dns", "--result", ghost])
    payload4 = elevation.read_result(ghost) if os.path.isfile(ghost) else {}
    if os.path.isfile(ghost):
        os.remove(ghost)
    check("4. 没有事先写好的请求文件：任务不执行",
          code == 0 and payload4.get("ok") is False and payload4.get("steps") == []
          and "找不到对应的请求文件" in str(payload4.get("error")), str(payload4)[:160])

    # 5. 过期请求
    _d, token5, result5 = elevation.create_request("flush_dns", directory)
    request5 = os.path.join(directory, "request-" + token5 + ".json")
    with open(request5, "r", encoding="utf-8") as handle:
        body = json.load(handle)
    body["created_at"] -= elevation._REQUEST_MAX_AGE + 60
    with open(request5, "w", encoding="utf-8") as handle:
        json.dump(body, handle)
    code, _o, _s = spawn_entry(["--elevated-job", "flush_dns", "--result", result5])
    payload5 = elevation.read_result(result5) if os.path.isfile(result5) else {}
    if os.path.isfile(result5):
        os.remove(result5)
    os.remove(request5)
    check("5. 请求文件过期：任务不执行",
          code == 0 and payload5.get("ok") is False and payload5.get("steps") == []
          and "过期" in str(payload5.get("error")), str(payload5)[:160])

    # 6. 不进界面、不写崩溃日志
    crash_after = os.path.getsize(crash_log) if os.path.isfile(crash_log) else 0
    leftovers = [n for n in os.listdir(directory) if n.endswith(".json") or n.endswith(".tmp")]
    check("6a. 五次启动都没让提权进程崩溃（crash.log 没有新增）", crash_after == crash_before,
          f"{crash_before} → {crash_after} 字节")
    check("6b. 提权目录里没有留下请求 / 结果 / 临时文件", not leftovers, str(leftovers))


# ------------------------------------------------------- 7~9. 真实执行链

class _UndoVarToGlobal(ast.NodeTransformer):
    """execute_verified 用 nonlocal 连着 main() 里的 last_undo；单独抽出来执行时没有外层函数。
    只把这一句声明改成全局变量，函数体其余部分原样执行。"""

    def visit_Nonlocal(self, node):
        if node.names != ["last_undo"]:
            raise AssertionError(f"execute_verified 里出现了没见过的 nonlocal：{node.names}")
        return ast.copy_location(ast.Global(names=node.names), node)


def real_execute_verified():
    """把 main.py 里的 execute_verified 原样取出来执行（不抄写、不改写函数体）。"""
    node = _UndoVarToGlobal().visit(_main_function("execute_verified"))
    namespace = {
        "capabilities": capabilities, "normalize_action_result": normalize_action_result,
        "time": time, "_save_last_undo": lambda _v: None, "last_undo": None,
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), "main.py", "exec"), namespace)
    return namespace["execute_verified"]


def run_real_pipeline(launcher, elevated=None):
    """真实 ActionWorker + 真实 revalidate / execute / verify；只有「启动提权进程」可替换。"""
    signals = {"ok": [], "failed": [], "declined": []}
    policy = capabilities.policy_from_config({"permissions": {"allow_network_repair": True}})
    # 和 main.py 一样：先按真实规则校验，把「校验后的值」交给执行线程复核。
    label, value = capabilities.validate("network_repair", {"action": "flush_dns"}, policy=policy)
    signals["label"] = label
    worker = pet_main.ActionWorker(
        "network_repair", {"label": label, "value": value},
        policy=policy, executor=real_execute_verified(), batch=False,
    )
    worker.ok.connect(lambda *a: signals["ok"].append(a))
    worker.failed.connect(lambda *a: signals["failed"].append(a))
    worker.declined.connect(lambda *a: signals["declined"].append(a))
    with patch.object(elevation, "is_elevated", return_value=False), \
            patch.object(elevation, "_default_launcher", launcher):
        worker.run()
    signals["verification"] = worker._verification
    return signals


def subprocess_launcher(record):
    """替身：照 self_command_line 的结果真的起一个子进程，只是不加管理员身份。"""
    def launcher(args, cwd):
        record.append(list(args))
        proc = subprocess.run(args, cwd=cwd, capture_output=True, timeout=60,
                              env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
        record.append(proc.returncode)
        return lambda: True
    return launcher


def fake_child_launcher(payload):
    """替身：像提权成功的子进程那样，按真实入口规则把结果写回去。"""
    def launcher(args, cwd):
        argv = args[args.index("--elevated-job"):]

        def finished():
            elevation.handle_elevated_invocation(
                argv, runner=lambda job, param=None: dict(payload, job=job), directory=cwd)
            return True
        return finished
    return launcher


def declined_launcher(seen):
    def launcher(args, cwd):
        seen.append(list(args))
        raise elevation.ElevationCancelled("你拒绝了管理员授权")
    return launcher


def pipeline_checks():
    print("\n== 7~9. 真实执行链（ActionWorker + main.py 的 execute_verified 原样执行）==")
    directory = elevation.elevation_dir()

    record = []
    sig = run_real_pipeline(subprocess_launcher(record))
    message = str(sig["failed"][0][1]) if sig["failed"] else ""
    if not elevation.is_elevated():
        check("7a. 普通权限子进程：结果记为「操作失败」，不是「授权被拒」",
              len(sig["failed"]) == 1 and not sig["declined"] and not sig["ok"], f"failed={len(sig['failed'])} declined={len(sig['declined'])} ok={len(sig['ok'])}")
        check("7b. 失败原因带命令、返回码和 Windows 的原话",
              "ipconfig /flushdns" in message and "返回码 1" in message and "请求的操作需要提升" in message,
              message[:160])
    else:
        check("7a/7b. 当前已是管理员：子进程直接成功", len(sig["ok"]) == 1, message[:160])
    check("7c. 启动的确实是「自己 + 提权参数」",
          record and os.path.basename(record[0][0]).lower().startswith("python") and record[0][1].endswith("main.py")
          and record[0][2:4] == ["--elevated-job", "flush_dns"] and record[0][4] == "--result",
          str(record[0])[:200])
    check("7d. 子进程退出码 0", record and record[1] == 0, f"退出码 {record[1] if record else '?'}")
    check("7e. 提权目录用完是干净的", not [n for n in os.listdir(directory) if n.endswith(".json")],
          str(os.listdir(directory)))

    sig = run_real_pipeline(fake_child_launcher(
        {"ok": True, "elevated": True, "steps": [{"command": "ipconfig /flushdns", "returncode": 0, "output": ""}]}))
    text = str(sig["ok"][0][1]) if sig["ok"] else ""
    status = sig["ok"][0][2] if sig["ok"] else ""
    check("8a. 提权成功：记为已执行，文字写明「管理员权限」",
          len(sig["ok"]) == 1 and not sig["failed"] and not sig["declined"]
          and "已执行网络修复（管理员权限）：ipconfig /flushdns" in text, text[:160])
    check("8b. 刷新 DNS 没有可靠的事后验证：结论是「已执行但无法验证」，不冒充「已验证」",
          status == "unknown" and sig["verification"] == "unverifiable", f"status={status} verification={sig['verification']}")

    seen = []
    sig = run_real_pipeline(declined_launcher(seen))
    check("9a. 授权被拒：走「未完成」出口，不走「失败」出口",
          len(sig["declined"]) == 1 and not sig["failed"] and not sig["ok"]
          and "拒绝" in str(sig["declined"][0][1]),
          f"declined={len(sig['declined'])} failed={len(sig['failed'])} ok={len(sig['ok'])}")
    check("9b. 授权被拒时连子进程都没起，提权目录也是干净的",
          len(seen) == 1 and not [n for n in os.listdir(directory) if n.endswith(".json")],
          f"启动尝试 {len(seen)} 次")


# ------------------------------------------------- 10. 授权被拒的记账（main.py 原函数）

class _FakeChat:
    def __init__(self):
        self.logged = []
        self.resolved = []
        self.statuses = []

    def log_action(self, *args, **kwargs):
        self.logged.append((args, kwargs))

    def resolve_action(self, *args, **kwargs):
        self.resolved.append((args, kwargs))

    def append_status(self, text):
        self.statuses.append(text)


def bookkeeping_checks():
    print("\n== 10. main.py 里「授权被拒」的记账函数原样执行 ==")
    chat, voice = _FakeChat(), types.SimpleNamespace(show_status=lambda text: chat.statuses.append(text))
    for was_batch in (False, True):
        namespace = {
            "chat": chat, "voice_bar": voice, "name": "network_repair",
            "action_id": 77, "plan_step": 3, "request_id": "req-1",
        }
        exec(compile(ast.Module(body=[_main_function("on_declined")], type_ignores=[]),
                     "main.py", "exec"), namespace)
        namespace["on_declined"]("网络修复：刷新 DNS 解析缓存", "你拒绝了管理员授权", was_batch)
    first = chat.logged[0]
    check("10a. 任务日志记为「已取消」，且标明用户没有批准", len(chat.logged) == 2
          and first[1].get("status") == "cancelled" and first[0][2] is False
          and first[1].get("action_id") == 77 and first[1].get("plan_step") == 3,
          f"status={first[1].get('status')} approved={first[0][2]}")
    check("10b. 回给大脑的是「没有执行」+ 状态「已取消」",
          chat.resolved[0][0][1] is False and chat.resolved[0][1].get("status") == "cancelled"
          and "没有执行" in chat.resolved[0][0][2], str(chat.resolved[0][0][2]))
    check("10c. 逐项确认与计划内两种说法都写对",
          chat.resolved[0][0][2].startswith("未完成：") and chat.resolved[1][0][2].startswith("计划内操作未完成："),
          str(chat.resolved[1][0][2]))
    check("10d. 界面状态行同步显示", len(chat.statuses) == 2 and "没有执行" in chat.statuses[0])


# ------------------------------------- 11. 「以管理员身份启动」的系统调用胶水层

def shell_glue_checks():
    print("\n== 11. 系统调用胶水层（ShellExecuteEx 参数 / 取消 / 句柄），不弹窗口 ==")
    seen = {"calls": [], "closed": [], "uninit": 0}

    def make_dll(exe_ok, exe_error):
        def fake_exec(pointer):
            info = ctypes.cast(pointer, ctypes.POINTER(elevation._SHELLEXECUTEINFOW)).contents
            seen["calls"].append({
                "cbSize": info.cbSize, "fMask": info.fMask, "verb": info.lpVerb, "file": info.lpFile,
                "params": info.lpParameters, "directory": info.lpDirectory, "nShow": info.nShow,
            })
            ctypes.set_last_error(exe_error)
            if exe_ok:
                info.hProcess = 4321
            return 1 if exe_ok else 0

        def fake_windll(name, use_last_error=False):
            if name == "shell32":
                return types.SimpleNamespace(ShellExecuteExW=fake_exec)
            if name == "ole32":
                return types.SimpleNamespace(
                    CoInitializeEx=lambda _r, _m: 0,
                    CoUninitialize=lambda: seen.__setitem__("uninit", seen["uninit"] + 1))
            return types.SimpleNamespace(
                WaitForSingleObject=lambda _h, _ms: elevation._WAIT_OBJECT_0,
                CloseHandle=lambda h: seen["closed"].append(h))
        return fake_windll

    args = [r"C:\Apps\AI-Desktop-Pet.exe", "--elevated-job", "flush_dns", "--result",
            r"C:\Users\小 臭\AppData\Local\AI-Desktop-Pet\elevated\result-abc.json"]
    cwd = r"C:\Apps"
    with patch.object(ctypes, "WinDLL", make_dll(exe_ok=True, exe_error=0)):
        finished = elevation._default_launcher(args, cwd)
        first = finished()
        again = finished()
    call = seen["calls"][0] if seen["calls"] else {}
    check("11a. 用 runas（管理员身份）启动自己，参数原样转交",
          call.get("verb") == "runas" and call.get("file") == args[0]
          and call.get("params") == subprocess.list2cmdline(args[1:])
          and call.get("directory") == cwd and call.get("nShow") == 1
          and call.get("fMask") == elevation._SEE_MASK_NOCLOSEPROCESS
          and call.get("cbSize") == ctypes.sizeof(elevation._SHELLEXECUTEINFOW), str(call)[:200])
    check("11b. 进程一结束就关掉句柄，且只关一次", first is True and again is True
          and seen["closed"] == [4321], f"closed={seen['closed']}")
    check("11c. COM 初始化与反初始化成对", seen["uninit"] == 1, f"CoUninitialize 调用 {seen['uninit']} 次")

    with patch.object(ctypes, "WinDLL", make_dll(exe_ok=False, exe_error=1223)):
        try:
            elevation._default_launcher(args, cwd)
            outcome = "没抛异常"
        except Exception as exc:
            outcome = exc
    check("11d. 用户点「否」（错误码 1223）→ 识别为「授权被拒」",
          isinstance(outcome, elevation.ElevationCancelled), f"{type(outcome).__name__}: {outcome}")

    with patch.object(ctypes, "WinDLL", make_dll(exe_ok=False, exe_error=5)):
        try:
            elevation._default_launcher(args, cwd)
            outcome = "没抛异常"
        except Exception as exc:
            outcome = exc
    check("11e. 其他启动失败 → 是通道错误，不会被当成「授权被拒」",
          isinstance(outcome, elevation.ElevationError)
          and not isinstance(outcome, elevation.ElevationCancelled) and "5" in str(outcome),
          f"{type(outcome).__name__}: {outcome}")

    with patch.object(elevation.sys, "frozen", True, create=True), \
            patch.object(elevation.sys, "executable", r"C:\Apps\AI-Desktop-Pet.exe"):
        line = elevation.self_command_line(["--elevated-job", "flush_dns", "--result", "x"])
    check("11f. 打包后启动的是 EXE 本身（不是 python）", line[0] == r"C:\Apps\AI-Desktop-Pet.exe"
          and line[1:] == ["--elevated-job", "flush_dns", "--result", "x"], str(line))


def real_shell_checks():
    print("\n== 12. 真实系统调用（ShellExecuteEx，普通身份、不弹窗口）==")
    work = tempfile.mkdtemp(prefix="pet_elev_real_")
    marker = os.path.join(work, "带 空格 的目录", "结果 文件.txt")
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    # 子进程：把收到的参数原样写进一个路径带空格、带中文的文件，再以 7 退出。
    code = (
        "import sys\n"
        "open(sys.argv[1], 'w', encoding='utf-8').write('|'.join(sys.argv[2:]))\n"
        "sys.exit(7)\n"
    )
    args = [sys.executable, "-c", code, marker, "第二 个参数", "中文参数", 'quote"inside']
    finished = elevation._default_launcher(args, work, verb="open")
    deadline = time.time() + 30
    while not finished() and time.time() < deadline:
        time.sleep(0.05)
    done = finished()
    check("12a. 真实系统调用能起进程，并在限定时间内结束", done, f"{time.time():.1f}")
    text = ""
    if os.path.isfile(marker):
        with open(marker, "r", encoding="utf-8") as handle:
            text = handle.read()
    check("12b. 带空格、带中文、带引号的参数原样到达子进程",
          text == "|".join(["第二 个参数", "中文参数", 'quote"inside']), text)
    check("12c. 用普通身份启动时进程确实结束、句柄已释放", finished() is True)


def main():
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
    except Exception:
        pass
    entry_process_checks()
    pipeline_checks()
    bookkeeping_checks()
    shell_glue_checks()
    real_shell_checks()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    print(f"\n=== v0.49.0 真机冒烟：{passed}/{len(RESULTS)} 通过 ===")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAIL  {name}  {detail}")
    return 0 if passed == len(RESULTS) and RESULTS else 1


if __name__ == "__main__":
    sys.exit(main())
