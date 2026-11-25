"""Agent 通信录（v0.21.0 派单闭环）。

定位（2026-11-25 大哥重新定义）：雪糕是大脑，其他 Agent 才是手脚。
本模块只做「找得到、喊得应」——记录电脑上有哪些**可被程序派单**的 Agent，
以及各自的命令模板、类别、禁区。**不做智能选人**：派给谁由大哥点名。

设计约束：
- 纯标准库、无 Qt、无网络；路径由调用方注入，便于测试与多实例隔离。
- 名册落盘为 JSON；只有显式登记（register）的 Agent 才能被 resolve 到。
- 登记两类通道：cli（命令行全自动派单，有命令模板）与 gui（G4 半自动派单，
  应用名 + UIA locator，打开→填词→人工发送）。通道字段区分，绝不智能选人。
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
# 名册的自由文本可被人工编辑；进入大脑上下文前，路径、命令、参数与密钥样式整体脱敏，
# 避免「不暴露 command/work_dir 字段」被可编辑文本夹带绕过。
_SENSITIVE_SUGGESTION_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\|(?<!\w)/(?:[^\s/]+/)+)[^\s,;，；]*"
    r"|(?<![\w.-])[\w.-]+\.(?:exe|cmd|bat|ps1|com)\b"
    r"|(?<!\w)-{1,2}[A-Za-z][A-Za-z0-9_-]*"
    r"|\bsk-[A-Za-z0-9]{16,}\b"
    r"|\b(?:api[_-]?key|token|secret)\b\s*[:=]\s*\S+",
    re.I,
)


def _safe_suggestion_text(value):
    """只读视图用的自由文本脱敏；命中敏感样式时整段隐藏，不做猜测式部分改写。"""
    text = str(value or "")
    if _SENSITIVE_SUGGESTION_RE.search(text) or _SHELL_META_RE.search(text):
        return "[敏感内容已隐藏]"
    return text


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


def _clean_locator(loc):
    """规范化 UIA locator：只留 auto_id/name/index/control_type，字符串截断。"""
    if not isinstance(loc, dict):
        return {}
    out = {}
    for key in ("auto_id", "name", "control_type"):
        val = str(loc.get(key, "") or "").strip()
        if val:
            out[key] = val[:200]
    idx = loc.get("index")
    if isinstance(idx, int) and not isinstance(idx, bool):
        out["index"] = idx
    return out


# GUI 应用名禁止路径分隔符/特殊字符（与 actions.open_app 同约定）。
_GUI_APP_FORBIDDEN = re.compile(r'[\\/:*?"<>|\n\r]')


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
    # P3-15：通道字段（ROADMAP 第 8 项要求名册必带通道）。cli=命令行全自动派单；
    # gui=半自动派单（G4，v0.25.0：打开→填提示词→人工发送，绝不自动点发送）。
    channel = str(agent.get("channel", "") or "cli").strip().lower()[:20] or "cli"
    capabilities = str(agent.get("capabilities", "") or "")[:300]
    category = str(agent.get("category", "") or "通用")[:40]
    forbidden = str(agent.get("forbidden", "") or "")[:300]
    enabled = bool(agent.get("enabled", True))
    if channel == "gui":
        # G4：GUI Agent 没有命令模板，靠应用名启动 + UIA locator 填词/读回执。
        app_name = str(agent.get("app_name", "") or "").strip()
        if not app_name or len(app_name) > 64:
            raise ValueError("GUI Agent 必须提供应用名 app_name（不超过 64 字符）")
        if _GUI_APP_FORBIDDEN.search(app_name):
            raise ValueError("GUI 应用名只能是名称本身，不接受路径或特殊字符")
        window_title = str(agent.get("window_title", "") or "").strip()[:120]
        input_locator = _clean_locator(agent.get("input_locator"))
        # G5（v0.26.0）：扫描候选经用户确认入册时可先「待配置」（pending）——
        # locator 绝不猜，人工补全前 resolve 拒绝派单。
        pending = bool(agent.get("pending", False))
        has_locator = any(input_locator.get(k) for k in ("auto_id", "name")) or \
            isinstance(input_locator.get("index"), int)
        if not has_locator and not pending:
            raise ValueError("GUI Agent 必须提供输入框 locator（auto_id / name / index）")
        response_locator = _clean_locator(agent.get("response_locator"))
        return {
            "id": agent_id,
            "name": name,
            "command": "",
            "args_template": "",
            "work_dir": "",
            "category": category,
            "forbidden": forbidden,
            "channel": "gui",
            "capabilities": capabilities,
            "app_name": app_name,
            "window_title": window_title,
            "input_locator": input_locator,
            "response_locator": response_locator,
            "pending": pending and not has_locator,
            "enabled": enabled,
        }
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

    def delegation_view(self, allowed_channels=None):
        """返回供大脑建议派给谁的只读名册视图，绝不选择或派单。

        只暴露建议所需字段；命令、路径、工作目录与 GUI locator 不离开本模块，
        可编辑自由文本中的路径/命令样式整体脱敏。停用、待配置与通道未开启的记录
        单独列出，避免被误当成可派对象。allowed_channels=None 表示不做通道过滤。
        """
        available = []
        unavailable = []
        channel_filter = None if allowed_channels is None else {
            str(channel) for channel in allowed_channels
        }
        records = sorted(self.list(), key=lambda item: str(item.get("name", "")).lower())
        for record in records:
            channel = str(record.get("channel", "cli") or "cli")
            item = {
                "id": str(record.get("id", "") or ""),
                "name": _safe_suggestion_text(record.get("name", "")),
                "channel": channel,
                "category": _safe_suggestion_text(record.get("category", "")),
                "capabilities": _safe_suggestion_text(record.get("capabilities", "")),
                "forbidden": _safe_suggestion_text(record.get("forbidden", "")),
            }
            if not record.get("enabled"):
                item["status"] = "disabled"
                unavailable.append(item)
            elif channel_filter is not None and channel not in channel_filter:
                item["status"] = "channel_disabled"
                unavailable.append(item)
            elif channel == "gui" and record.get("pending"):
                item["status"] = "pending"
                unavailable.append(item)
            else:
                item["status"] = "available"
                available.append(item)
        return {
            "available": available,
            "unavailable": unavailable,
            "suggestion_only": True,
            "auto_selected": None,
            "note": "只读名册：仅供建议；不会自动选 Agent、派单或发送，等用户点名。",
        }

    def names(self):
        return frozenset(self._data["agents"])

    def get(self, agent_id):
        record = self._data["agents"].get(str(agent_id or "").strip().lower())
        if record is None:
            raise KeyError(f"通信录里没有这个 Agent：{agent_id}")
        return dict(record)

    def resolve(self, agent_id):
        """派单入口：只返回已启用的 Agent，停用/待配置的等同不可派。"""
        record = self.get(agent_id)
        if not record.get("enabled"):
            raise PermissionError(f"Agent 已停用，不能派单：{record['name']}")
        if record.get("channel") == "gui" and record.get("pending"):
            raise PermissionError(
                f"Agent 待配置（输入框 locator 未补全），不能派单：{record['name']}"
            )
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
