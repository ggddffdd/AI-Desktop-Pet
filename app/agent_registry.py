"""Agent 通信录（v0.21.0 派单闭环）。

定位（2026-11-25 大哥重新定义）：雪糕是大脑，其他 Agent 才是手脚。
本模块只做「找得到、喊得应」——记录电脑上有哪些**可被程序派单**的 Agent，
以及各自的命令模板、类别、禁区。**不做智能选人**：派给谁由大哥点名。

设计约束：
- 纯标准库、无 Qt、无网络；路径由调用方注入，便于测试与多实例隔离。
- 名册落盘为 JSON；只有显式登记（register）的 Agent 才能被 resolve 到。
- 只登记 CLI 型 Agent（有可执行命令 + 参数模板）；GUI 型不进本名册，
  GUI 半自动派单是后置项（见 ROADMAP 第 8 项）。
- 不存任何 API Key，也不读取目标 Agent 的配置。
"""
import json
import os
import re
import tempfile

# 命令模板里唯一允许的占位符；任务文本只从这里注入。
TASK_PLACEHOLDER = "{{task}}"
_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
# 命令/模板在 subprocess(shell=False) 下作为 argv 传递，本身不经 shell 解释；
# 但登记时仍拒绝经典 shell 控制符，避免 Windows 上 .cmd 转发层或未来误加 shell=True
# 时被拼接执行。Windows 路径里的 : / \ ( ) 是合法字符（如 Program Files (x86)），
# 自动发现会解析出这类路径，不能误杀。
_SHELL_META_RE = re.compile(r"[|&;<>$`!?*\n\r]")
# 花括号单独校验：除 {{task}} 占位符外不允许出现，避免误把别的模板当占位符展开。
_BRACE_RE = re.compile(r"[{}]")


def _load(path):
    if not path or not os.path.isfile(path):
        return {"version": 1, "agents": {}}
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {"version": 1, "agents": {}}
    if not isinstance(data, dict) or not isinstance(data.get("agents"), dict):
        return {"version": 1, "agents": {}}
    return data


def _atomic_write(path, data):
    directory = os.path.dirname(os.path.abspath(path)) or os.getcwd()
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".agents-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def validate_agent(agent):
    """校验一条名册记录，返回规范化后的 dict；不合格直接抛 ValueError。"""
    if not isinstance(agent, dict):
        raise ValueError("Agent 记录格式无效")
    agent_id = str(agent.get("id", "") or "").strip().lower()
    if not _ID_RE.match(agent_id):
        raise ValueError("Agent 标识只能含字母数字与 _ . -，且不超过 64 字符")
    name = str(agent.get("name", "") or "").strip()
    if not name or len(name) > 80:
        raise ValueError("Agent 名称不能为空且不超过 80 字符")
    command = str(agent.get("command", "") or "").strip()
    if not command or len(command) > 500:
        raise ValueError("执行命令不能为空且不超过 500 字符")
    if _SHELL_META_RE.search(command):
        raise ValueError("执行命令不允许包含 shell 元字符")
    args_template = str(agent.get("args_template", "") or "")
    if len(args_template) > 2000:
        raise ValueError("参数模板过长")
    if TASK_PLACEHOLDER not in args_template:
        raise ValueError(f"参数模板必须包含 {TASK_PLACEHOLDER} 占位符")
    template_rest = args_template.replace(TASK_PLACEHOLDER, "")
    if _SHELL_META_RE.search(template_rest) or _BRACE_RE.search(template_rest):
        raise ValueError("参数模板不允许包含 shell 元字符或其它占位符")
    work_dir = str(agent.get("work_dir", "") or "").strip()
    if work_dir and not os.path.isabs(work_dir):
        raise ValueError("工作目录必须是绝对路径")
    enabled = bool(agent.get("enabled", True))
    category = str(agent.get("category", "") or "通用")[:40]
    forbidden = str(agent.get("forbidden", "") or "")[:300]
    # P3-15：通道字段（ROADMAP 第 8 项要求名册必带通道）。本名册只收 CLI 型，
    # 默认 "cli"；GUI 半自动派单是后置项，届时以 "gui" 区分。capabilities 为
    # 自由文本能力描述（供大脑判断派给谁时参考，不做智能选人）。
    channel = str(agent.get("channel", "") or "cli").strip().lower()[:20] or "cli"
    capabilities = str(agent.get("capabilities", "") or "")[:300]
    return {
        "id": agent_id,
        "name": name,
        "command": command,
        "args_template": args_template,
        "work_dir": work_dir,
        "category": category,
        "forbidden": forbidden,
        "channel": channel,
        "capabilities": capabilities,
        "enabled": enabled,
    }


class AgentRegistry:
    """磁盘-backed 的 CLI Agent 通信录。"""

    def __init__(self, path):
        self.path = os.path.abspath(path) if path else ""
        self._data = _load(self.path)

    def list(self):
        """返回全部记录（含停用项），供设置页展示。"""
        return [dict(v) for v in self._data["agents"].values()]

    def names(self):
        return frozenset(self._data["agents"])

    def get(self, agent_id):
        record = self._data["agents"].get(str(agent_id or "").strip().lower())
        if record is None:
            raise KeyError(f"通信录里没有这个 Agent：{agent_id}")
        return dict(record)

    def resolve(self, agent_id):
        """派单入口：只返回已启用的 CLI Agent，停用的等同不存在。"""
        record = self.get(agent_id)
        if not record.get("enabled"):
            raise PermissionError(f"Agent 已停用，不能派单：{record['name']}")
        return record

    def register(self, agent):
        record = validate_agent(agent)
        self._data["agents"][record["id"]] = record
        self._save()
        return record

    def remove(self, agent_id):
        agent_id = str(agent_id or "").strip().lower()
        if agent_id not in self._data["agents"]:
            raise KeyError(f"通信录里没有这个 Agent：{agent_id}")
        del self._data["agents"][agent_id]
        self._save()

    def set_enabled(self, agent_id, enabled):
        record = self.get(agent_id)
        record["enabled"] = bool(enabled)
        self._data["agents"][record["id"]] = record
        self._save()
        return record

    def _save(self):
        if not self.path:
            raise ValueError("未指定通信录路径，无法保存")
        _atomic_write(self.path, self._data)


def default_registry():
    """出厂预置：只有已经在本机验证过 headless 调用的 CLI Agent。

    v0.21.1 按大哥指示「点名就派」：预置项默认启用；未登记的名字会走
    PATH 自动发现（delegate_cli._resolve）。
    """
    return [
        {
            "id": "dsh",
            "name": "dsh",
            # Windows 上 npm 的 PATH 入口是 dsh.cmd；shell=False 下可直接执行
            # （Python 3.12 实测），而裸 dsh 只会找到无法直接 spawn 的 .ps1。
            "command": "dsh.cmd",
            "args_template": "--profile headless " + TASK_PLACEHOLDER,
            "category": "命令行 · 通用",
            "forbidden": "",
            "channel": "cli",
            "capabilities": "通用命令行任务（headless 派单）",
            "enabled": True,
        },
    ]
