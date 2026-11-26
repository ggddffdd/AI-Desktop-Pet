"""CLI 派单执行器（v0.21.1，按大哥 2026-11-25 指示简化）。

语义：**点名就派**。大哥说「让 X 干 Y」，雪糕把 Y 安全注入 X 的参数模板、
执行、把 stdout/stderr 原样带回来。不再要求工作目录白名单，也不要求
预先登记——没登记的名字会先尝试从 PATH 自动发现（找到即自动登记启用）。

安全重心转移到**叫停机制**（大哥明确："做好叫停机制就好"）：
- 派单是高风险动作，确认弹窗逐一放行（执行前的"叫停"点）；
- 执行中每单都在进程跟踪表里，`delegate_stop` 工具（或超时）随时杀整棵进程树；
- 超时强杀（Windows taskkill /T /F），绝不留孤儿进程；
- 被叫停/超时/非零退出码一律如实报失败，绝不冒充成功；
- 任务文本整体作为单个 argv（shell=False），不经 shell 解析。
纯标准库、无 Qt；注入 runner 可替换做测试。
"""
import locale
import os
import shutil
import subprocess
import threading
import time

from . import agent_registry

MAX_TASK_CHARS = 20000
MAX_OUTPUT_CHARS = 12000
DEFAULT_TIMEOUT = 120

# P2-11：PATH 自动发现护栏——危险 shell/脚本宿主绝不自动登记启用。
# 点名「派给 powershell/cmd」会直接获得任意命令执行能力，扩大攻击面；
# 这类名字自动发现阶段直接拒绝（需用户手动入册并逐项确认）。python/node
# 等跑脚本文件的合法 Agent 运行时不在此列（任务作为 argv 传给脚本）。
AUTO_DISCOVERY_BLOCKLIST = frozenset({
    "powershell", "powershell_ise", "pwsh", "cmd", "wscript", "cscript",
    "mshta", "bash", "sh", "zsh", "ksh", "csh", "tcsh", "fish",
})


class DelegateError(ValueError):
    """派单被拒绝或执行失败。"""


def _validate_task(task):
    if not isinstance(task, str) or not task.strip():
        raise DelegateError("派单任务不能为空")
    if len(task) > MAX_TASK_CHARS:
        raise DelegateError(f"派单任务过长（上限 {MAX_TASK_CHARS} 字符）")
    # 控制字符（换行/制表除外）会破坏 argv 语义或终端渲染，直接拒绝。
    for ch in task:
        if ord(ch) < 32 and ch not in "\n\r\t":
            raise DelegateError("派单任务包含控制字符，已拒绝")
    return task


def _check_work_dir(work_dir):
    """v0.21.1 起不再是白名单闸门，只做可用性核对：填了就必须是存在的绝对路径。"""
    if not work_dir:
        return None
    if not os.path.isabs(work_dir) or not os.path.isdir(work_dir):
        raise DelegateError("Agent 工作目录不存在或不是绝对路径")
    return work_dir


def build_argv(record, task):
    """把任务文本安全注入参数模板，返回 argv 列表（shell=False 用）。"""
    task = _validate_task(task)
    template = str(record.get("args_template", ""))
    if agent_registry.TASK_PLACEHOLDER not in template:
        raise DelegateError("参数模板缺少任务占位符")
    argv = [str(record["command"])]
    before, after = template.split(agent_registry.TASK_PLACEHOLDER, 1)
    # 前后片段按空白切分成独立参数；任务整体是且仅是一个参数，绝不参与 shell 解析。
    if before.strip():
        argv.extend(before.strip().split())
    argv.append(task)
    if after.strip():
        argv.extend(after.strip().split())
    return argv


def _looks_mojibake(text):
    """识别「GBK 字节被当 UTF-8 解出」的典型乱码：C1 控制区字符成片出现。

    真正的 UTF-8 中文不会落在 U+0080–U+009F；GBK 汉字解码成 UTF-8 时，
    大量字节会落进这段。单个符号不判、连续两个以上才判，避免误伤正文。
    """
    run = 0
    for char in text:
        if "\u0080" <= char <= "\u009f":
            run += 1
            if run >= 2:
                return True
        else:
            run = 0
    return False


def _decode_output(data):
    """子进程输出解码：先按 UTF-8，解不了再回落系统本地编码（Windows 常为 cp936）。

    派单承诺「把 stdout/stderr 原样带回来」。Windows 上 Python 等子进程默认按
    系统 ANSI（GBK）输出中文，若一律按 UTF-8 replace 解码会得到满屏替换符、
    回执断链。先严格 UTF-8（覆盖大多数现代 CLI），失败再按本地编码兜底。
    """
    if not data:
        return ""
    try:
        decoded = data.decode("utf-8")
        # v0.32.0：GBK 中文有时恰好构成合法 UTF-8 序列（严格解码不报错但
        # 得到乱码），必须做合理性校验再决定是否回落本地编码——否则回执
        # 里出现「ͳƽɹ」这类不可读文本，与「原样带回」承诺不符。
        if _looks_mojibake(decoded):
            raise UnicodeDecodeError("utf-8", data, 0, len(data), "suspected GBK bytes")
        return decoded
    except UnicodeDecodeError:
        # 不依赖 locale：Windows 中文子进程按 ANSI/GBK 输出，而本环境
        # locale 可能是 utf-8（Python UTF-8 Mode），回落仍是 utf-8 会乱码。
        candidates = []
        for encoding in (locale.getpreferredencoding(False), "gbk", "cp936", "utf-8"):
            if encoding and encoding.lower() not in {c.lower() for c in candidates}:
                candidates.append(encoding)
        for fallback in candidates:
            if fallback.lower() in ("utf-8", "utf8"):
                continue  # 严格 UTF-8 已失败，replace 只会制造乱码
            try:
                decoded = data.decode(fallback)
                if not _looks_mojibake(decoded):
                    return decoded
            except (UnicodeDecodeError, LookupError):
                continue
        return data.decode("utf-8", "replace")


def _truncate(text):
    if len(text) <= MAX_OUTPUT_CHARS:
        return text, False
    return text[:MAX_OUTPUT_CHARS], True


def _kill_tree(proc):
    """强杀整棵进程树（Windows 用 taskkill /T /F；其它平台 kill）。"""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    else:
        proc.kill()


class DelegateClient:
    def __init__(self, registry, runner=None, clock=None, timeout=DEFAULT_TIMEOUT):
        if not isinstance(registry, agent_registry.AgentRegistry):
            raise TypeError("registry 必须是 AgentRegistry 实例")
        self.registry = registry
        # runner=None 用真实执行器（带进程跟踪与叫停）；测试注入假 runner（无跟踪）。
        self._runner = runner
        self.clock = clock or time.time
        self.timeout = max(1, int(timeout))
        self._lock = threading.Lock()
        self._running = {}      # agent_id -> Popen（执行中才有）
        self._cancel_flags = {} # agent_id -> True（叫停请求）

    # ---- 进程发现与叫停 ----

    def running(self):
        with self._lock:
            return sorted(self._running.keys())

    def stop(self, agent_id=None):
        """叫停正在执行的派单。agent_id 为空/\"all\" 时叫停全部。

        返回实际叫停的 agent_id 列表；没有在跑的派单时返回空列表（如实，不假装）。
        """
        with self._lock:
            if agent_id in (None, "", "all"):
                targets = dict(self._running)
            else:
                key = str(agent_id or "").strip().lower()
                targets = {k: v for k, v in self._running.items() if k == key}
            for key in targets:
                self._cancel_flags[key] = True
        stopped = []
        for key, proc in targets.items():
            _kill_tree(proc)
            stopped.append(key)
        return stopped

    def _run_real(self, argv, work_dir, timeout, now, agent_id):
        """真实执行器：0.25s 轮询让叫停/超时能及时杀树，输出由 communicate 累积。"""
        started = now()
        proc = subprocess.Popen(
            argv,
            cwd=work_dir,
            shell=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        with self._lock:
            self._running[agent_id] = proc
        deadline = started + timeout
        timed_out = cancelled = False
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    with self._lock:
                        requested = self._cancel_flags.get(agent_id)
                    if requested:
                        cancelled = True
                        _kill_tree(proc)
                        out, err = proc.communicate(timeout=5)
                        break
                    if now() >= deadline:
                        timed_out = True
                        _kill_tree(proc)
                        out, err = proc.communicate(timeout=5)
                        break
        finally:
            with self._lock:
                # 叫停标志可能在 communicate 正常返回后才被置位（杀树竞态），
                # pop 前复查，确保被叫停单如实标 cancelled，不误报退出码失败。
                if self._cancel_flags.get(agent_id):
                    cancelled = True
                self._running.pop(agent_id, None)
                self._cancel_flags.pop(agent_id, None)
        return (
            proc.returncode,
            _decode_output(out),
            _decode_output(err),
            started, now(), cancelled, timed_out,
        )

    def _run(self, argv, work_dir, timeout, now, agent_id):
        if self._runner is None:
            return self._run_real(argv, work_dir, timeout, now, agent_id)
        code, out, err, started, ended = self._runner(argv, work_dir, timeout, now)
        # 注入 runner 无进程跟踪：cancelled 恒 False；code=None 约定为超时。
        return code, out, err, started, ended, False, (code is None)

    # ---- 名册解析（含 PATH 自动发现）----

    def _resolve(self, agent_id):
        """点名解析：已登记用登记；没登记先试 PATH 自动发现并登记启用。"""
        try:
            return self.registry.resolve(agent_id)
        except KeyError:
            pass
        name = str(agent_id or "").strip()
        if not name:
            raise KeyError("派单对象不能为空")
        resolved = shutil.which(name) or shutil.which(f"{name}.cmd")
        if not resolved:
            raise KeyError(
                f"电脑上没找到可执行文件：{name}（已尝试 PATH 自动发现）。"
                "GUI 软件暂不能派单，只能派命令行 Agent。"
            )
        base = os.path.basename(resolved).lower()
        if base.endswith(".exe"):
            base = base[:-4]
        if name.lower() in AUTO_DISCOVERY_BLOCKLIST or base in AUTO_DISCOVERY_BLOCKLIST:
            raise KeyError(
                f"{name} 是危险 shell/脚本宿主，不允许自动发现入册。"
                "如确需派单，请在设置页手动登记并逐项确认。"
            )
        record = self.registry.register({
            "id": name.lower(),
            "name": name,
            "command": resolved,
            "args_template": agent_registry.TASK_PLACEHOLDER,
            "category": "自动发现",
            "enabled": True,
        })
        return record

    # ---- 引擎三段 ----

    def plan(self, agent_id, task):
        """确认前的校验：只做解析与安全核对，不执行任何进程。"""
        record = self._resolve(agent_id)
        work_dir = _check_work_dir(record.get("work_dir"))
        argv = build_argv(record, task)
        label = f"派单给 {record['name']}（{record['category']}）执行任务"
        # P3-15：forbidden 此前只存不读（死字段）。这里把禁区注入确认文案，
        # 让用户在放行前看到该 Agent 的禁区（警示）。不做关键词自动拒绝——
        # 自由文本禁区匹配易误伤，且违背「点名就派」；最终放行由用户确认决定。
        forbidden = str(record.get("forbidden", "") or "").strip()
        if forbidden:
            label += f"｜该 Agent 禁区：{forbidden}"
        return label, {
            "agent_id": record["id"],
            "agent_name": record["name"],
            "argv": argv,
            "work_dir": work_dir,
            "task": task,
            "forbidden": forbidden,
        }

    def execute(self, value):
        """执行前最后复核：确认数据里的 Agent 仍启用、命令未变，再真正起进程。"""
        if not isinstance(value, dict):
            raise DelegateError("派单数据无效")
        record = self.registry.resolve(value.get("agent_id"))
        argv = build_argv(record, value.get("task", ""))
        if argv != value.get("argv"):
            raise DelegateError("派单命令已变化，已取消执行")
        work_dir = _check_work_dir(record.get("work_dir"))
        if work_dir != value.get("work_dir"):
            raise DelegateError("派单工作目录已变化，已取消执行")
        exit_code, out, err, started, ended, cancelled, timed_out = self._run(
            argv, work_dir, self.timeout, self.clock, record["id"]
        )
        stdout, out_trunc = _truncate(out)
        stderr, err_trunc = _truncate(err)
        if cancelled:
            message = f"派单给 {record['name']} 已被叫停，进程已终止"
        elif timed_out:
            message = f"派单给 {record['name']} 超时已终止（上限 {self.timeout} 秒）"
        else:
            message = f"派单给 {record['name']} 完成（退出码 {exit_code}）"
        receipt = {
            "message": message,
            "agent_id": record["id"],
            "agent_name": record["name"],
            "exit_code": exit_code,
            "timed_out": timed_out,
            "cancelled": cancelled,
            "ok": (exit_code == 0 and not cancelled and not timed_out),
            "stdout": stdout,
            "stderr": stderr,
            "stdout_truncated": out_trunc,
            "stderr_truncated": err_trunc,
            "started_at": started,
            "ended_at": ended,
        }
        # 回执是一次性进程输出，verify 阶段无法重取；写回当前 value（同一 dict
        # 引用）供模块级 verify 读取。字段以下划线开头，不进撤销/审计凭据。
        value["_delegate_receipt"] = receipt
        return receipt

    def verify(self, value, result):
        """后验：只认真实退出码；叫停/超时/失败一律如实报，不冒充成功。"""
        if not isinstance(result, dict):
            return False, "验证未通过：没有有效回执。"
        if result.get("cancelled"):
            return False, "验证未通过：派单已被叫停，任务未完成。"
        if result.get("timed_out"):
            return False, "验证未通过：派单超时已终止，未拿到完整回执。"
        if result.get("exit_code") != 0:
            return False, f"验证未通过：Agent 退出码 {result.get('exit_code')}，未成功完成。"
        if result.get("agent_id") != value.get("agent_id"):
            return False, "验证未通过：回执的 Agent 与派单对象不一致。"
        return True, f"验证通过：{result.get('agent_name')} 正常完成（退出码 0）。"

    # ---- delegate_stop（叫停工具）----

    def stop_plan(self, agent_id=None):
        target = "全部派单" if agent_id in (None, "", "all") else f"派给 {agent_id} 的任务"
        return f"叫停{target}", {"agent": str(agent_id or "all")}

    def stop_execute(self, value):
        agent = str((value or {}).get("agent", "all") or "all")
        stopped = self.stop(None if agent == "all" else agent)
        running_now = self.running()
        if stopped:
            return {
                "message": f"已叫停 {len(stopped)} 个派单进程：{', '.join(stopped)}",
                "stopped": stopped,
                "ok": True,
            }
        if agent == "all":
            return {"message": "当前没有正在执行的派单任务。", "stopped": [], "ok": True}
        return {
            "message": f"{agent} 当前没有正在执行的派单任务（在跑的：{', '.join(running_now) or '无'}）。",
            "stopped": [],
            "ok": True,
        }


# ---- 模块级入口（挂进 capabilities registry，签名与既有引擎一致）----
# 全局 client 由 main.py 启动时注入；未注入时任何派单尝试都会被拒绝（默认关闭）。
_CLIENT = None


def configure(client):
    """注入配置好的 DelegateClient。传 None 可整体关闭派单。"""
    global _CLIENT
    if client is not None and not isinstance(client, DelegateClient):
        raise TypeError("client 必须是 DelegateClient 实例")
    _CLIENT = client


def client():
    return _CLIENT


def _require_client():
    if _CLIENT is None:
        raise DelegateError("派单尚未启用：请先在设置页开启派单开关")
    return _CLIENT


def validate(name, arguments):
    if name == "delegate_cli":
        if not isinstance(arguments, dict):
            raise DelegateError("派单参数格式无效")
        return _require_client().plan(arguments.get("agent"), arguments.get("task"))
    if name == "delegate_stop":
        if not isinstance(arguments, dict):
            raise DelegateError("叫停参数格式无效")
        return _require_client().stop_plan(arguments.get("agent"))
    raise DelegateError("派单操作参数无效")


def revalidate(name, value):
    if name == "delegate_cli":
        if not isinstance(value, dict):
            raise DelegateError("派单确认数据无效")
        return _require_client().plan(value.get("agent_id"), value.get("task", ""))
    if name == "delegate_stop":
        if not isinstance(value, dict):
            raise DelegateError("叫停确认数据无效")
        return _require_client().stop_plan(value.get("agent"))
    raise DelegateError("派单操作参数无效")


def execute(name, value):
    if name == "delegate_cli":
        return _require_client().execute(value)
    if name == "delegate_stop":
        result = _require_client().stop_execute(value)
        if isinstance(value, dict):
            # 回执写回同一 dict 引用，供 verify 阶段读取（与 delegate_cli 同机制）。
            value["result"] = result
        return result
    raise DelegateError("派单操作参数无效")


def verify(name, value):
    if name == "delegate_cli":
        if not isinstance(value, dict):
            return False, "验证未通过：派单数据无效。"
        result = value.get("_delegate_receipt")
        if not isinstance(result, dict):
            result = value.get("result") if isinstance(value.get("result"), dict) else value
        return _require_client().verify(value, result)
    if name == "delegate_stop":
        if not isinstance(value, dict) or not isinstance(value.get("result"), dict):
            return False, "验证未通过：叫单数据无效。"
        result = value["result"]
        return True, result.get("message", "叫停指令已执行。")
    return False, "验证未通过：未知的派单操作。"
