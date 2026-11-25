"""CLI 派单执行器（v0.21.0）。

语义（大哥 2026-11-25 明确）：**不自动挑人**。大哥点名"让 X 干 Y"，
雪糕把 Y 安全注入 X 的参数模板、执行、把 stdout/stderr 原样带回来。

安全设计（默认守规矩）：
- 只允许执行通信录里**已启用**的 Agent；命令与参数模板在登记时就校验过无 shell 元字符。
- 用 subprocess 列表参数 + shell=False，杜绝 shell 注入；任务文本整体作为单个 argv。
- 工作目录必须是白名单内已存在的绝对路径，否则拒绝。
- 超时强杀整棵进程树（Windows 用 taskkill /T /F），绝不留下孤儿进程。
- 回执结构化：退出码 / stdout / stderr / 截断标记 / 错误；失败如实报，不冒充成功。
- 纯标准库、无 Qt；进程执行器可注入，便于真库测试与 E2E。
"""
import os
import subprocess
import time

from . import agent_registry

MAX_TASK_CHARS = 20000
MAX_OUTPUT_CHARS = 12000
DEFAULT_TIMEOUT = 120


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


def _check_work_dir(work_dir, allowed_roots):
    if not work_dir:
        return None
    if not os.path.isabs(work_dir) or not os.path.isdir(work_dir):
        raise DelegateError("Agent 工作目录不存在或不是绝对路径")
    roots = [os.path.abspath(r) for r in (allowed_roots or []) if r]
    if not roots:
        raise DelegateError("未配置派单工作目录白名单，已拒绝执行")
    real = os.path.realpath(work_dir)
    for root in roots:
        try:
            if os.path.commonpath([real, os.path.realpath(root)]) == os.path.realpath(root):
                return work_dir
        except ValueError:
            continue
    raise DelegateError("Agent 工作目录不在白名单内")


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


def _truncate(text):
    if len(text) <= MAX_OUTPUT_CHARS:
        return text, False
    return text[:MAX_OUTPUT_CHARS], True


def _run_subprocess(argv, work_dir, timeout, now):
    """真实进程执行器：返回 (exit_code, stdout, stderr, started, ended)。可整体替换做测试。"""
    started = now()
    proc = subprocess.Popen(
        argv,
        cwd=work_dir,
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )
        else:
            proc.kill()
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
        return None, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), started, now()
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), started, now()


class DelegateClient:
    def __init__(self, registry, allowed_roots=None, runner=None, clock=None, timeout=DEFAULT_TIMEOUT):
        if not isinstance(registry, agent_registry.AgentRegistry):
            raise TypeError("registry 必须是 AgentRegistry 实例")
        self.registry = registry
        self.allowed_roots = list(allowed_roots or [])
        self.runner = runner or _run_subprocess
        self.clock = clock or time.time
        self.timeout = max(1, int(timeout))

    def plan(self, agent_id, task):
        """确认前的校验：只做解析与安全核对，不执行任何进程。"""
        record = self.registry.resolve(agent_id)
        work_dir = _check_work_dir(record.get("work_dir"), self.allowed_roots)
        argv = build_argv(record, task)
        label = f"派单给 {record['name']}（{record['category']}）执行任务"
        return label, {
            "agent_id": record["id"],
            "agent_name": record["name"],
            "argv": argv,
            "work_dir": work_dir,
            "task": task,
        }

    def execute(self, value):
        """执行前最后复核：确认数据里的 Agent 仍启用、命令未变，再真正起进程。"""
        if not isinstance(value, dict):
            raise DelegateError("派单数据无效")
        record = self.registry.resolve(value.get("agent_id"))
        argv = build_argv(record, value.get("task", ""))
        if argv != value.get("argv"):
            raise DelegateError("派单命令已变化，已取消执行")
        work_dir = _check_work_dir(record.get("work_dir"), self.allowed_roots)
        if work_dir != value.get("work_dir"):
            raise DelegateError("派单工作目录已变化，已取消执行")
        exit_code, out, err, started, ended = self.runner(
            argv, work_dir, self.timeout, self.clock
        )
        stdout, out_trunc = _truncate(out)
        stderr, err_trunc = _truncate(err)
        timed_out = exit_code is None
        receipt = {
            "message": (
                f"派单给 {record['name']} {'超时已终止' if timed_out else '完成'}"
                f"（退出码 {exit_code}）"
            ),
            "agent_id": record["id"],
            "agent_name": record["name"],
            "exit_code": exit_code,
            "timed_out": timed_out,
            "ok": (exit_code == 0),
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
        """后验：只认真实退出码；失败/超时一律如实报失败，不冒充成功。"""
        if not isinstance(result, dict):
            return False, "验证未通过：没有有效回执。"
        if result.get("timed_out"):
            return False, "验证未通过：派单超时已终止，未拿到完整回执。"
        if result.get("exit_code") != 0:
            return False, f"验证未通过：Agent 退出码 {result.get('exit_code')}，未成功完成。"
        if result.get("agent_id") != value.get("agent_id"):
            return False, "验证未通过：回执的 Agent 与派单对象不一致。"
        return True, f"验证通过：{result.get('agent_name')} 正常完成（退出码 0）。"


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
        raise DelegateError("派单尚未启用：请先在设置页开启并配置 CLI Agent 通信录")
    return _CLIENT


def validate(name, arguments):
    if name != "delegate_cli":
        raise DelegateError("派单操作参数无效")
    if not isinstance(arguments, dict):
        raise DelegateError("派单参数格式无效")
    return _require_client().plan(arguments.get("agent"), arguments.get("task"))


def revalidate(name, value):
    if name != "delegate_cli" or not isinstance(value, dict):
        raise DelegateError("派单确认数据无效")
    return _require_client().plan(value.get("agent_id"), value.get("task", ""))


def execute(name, value):
    if name != "delegate_cli":
        raise DelegateError("派单操作参数无效")
    return _require_client().execute(value)


def verify(name, value):
    if name != "delegate_cli" or not isinstance(value, dict):
        return False, "验证未通过：派单数据无效。"
    result = value.get("_delegate_receipt")
    if not isinstance(result, dict):
        result = value.get("result") if isinstance(value.get("result"), dict) else value
    return _require_client().verify(value, result)
