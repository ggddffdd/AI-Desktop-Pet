"""GUI 半自动派单执行器（G4，v0.25.0，方向 A：薄编排 + GUI 名册）。

语义：大哥点名「让 X（GUI 软件）干 Y」，雪糕打开 X、把 Y 填进输入框，然后
**停下等人工点发送**——绝不自动点发送按钮（这是 G4 的红线）。人工发送后，
回执由大脑用只读感知（ui_read_control / OCR）读回，读不到如实标「需人工确认」。

薄编排：不重造启动/填词能力，复用既有护栏引擎——
- 启动复用 actions.open_app（四路发现 + 名字校验 + 跳过卸载器）；
- 填词复用 ui_actions.ui_fill（窗口指纹 + 控件类型白名单 + 敏感框拒填）。
Electron/Chromium UIA 残缺时 ui_fill 找不到控件 → 如实标「填不了，需人工」，
绝不静默降级到坐标点击。

安全边界不放宽：delegate_gui 是高风险动作，逐项确认；policy 同时要求
allow_delegate_gui 与 allow_ui_fill（因为它真的填输入框）；不代管任何 Key。
opener/filler/window_finder 可注入做测试；默认实现复用既有引擎。
"""
import time

from . import agent_registry

MAX_TASK_CHARS = 20000
DEFAULT_WINDOW_WAIT = 8.0   # 启动后等窗口出现的上限（秒）
_POLL_INTERVAL = 0.4


class DelegateGuiError(ValueError):
    """GUI 派单被拒绝或执行失败。"""


def _validate_task(task):
    if not isinstance(task, str) or not task.strip():
        raise DelegateGuiError("派单任务不能为空")
    if len(task) > MAX_TASK_CHARS:
        raise DelegateGuiError(f"派单任务过长（上限 {MAX_TASK_CHARS} 字符）")
    for ch in task:
        if ord(ch) < 32 and ch not in "\n\r\t":
            raise DelegateGuiError("派单任务包含控制字符，已拒绝")
    return task


class DelegateGuiClient:
    def __init__(self, registry, opener=None, filler=None, window_finder=None,
                 sleep=None, window_wait=DEFAULT_WINDOW_WAIT):
        if not isinstance(registry, agent_registry.AgentRegistry):
            raise TypeError("registry 必须是 AgentRegistry 实例")
        self.registry = registry
        self._opener = opener
        self._filler = filler
        self._window_finder = window_finder
        self._sleep = sleep or time.sleep
        self.window_wait = max(0.0, float(window_wait))

    # ---- 名册解析（只认 channel=gui）----

    def _resolve(self, agent_id):
        record = self.registry.resolve(agent_id)  # 停用即 PermissionError
        if str(record.get("channel")) != "gui":
            raise DelegateGuiError(
                f"{record.get('name')} 不是 GUI Agent（通道 {record.get('channel')}）；"
                "命令行 Agent 请用 delegate_cli 派单。"
            )
        return record

    # ---- 默认启动/找窗/填词（复用既有护栏引擎）----

    def _default_opener(self, app_name):
        from . import actions
        _label, key = actions.validate("open_app", {"app": app_name})
        return actions.execute("open_app", key)

    def _default_window_finder(self, title):
        from . import ui_actions
        return ui_actions._find_window_by_title(title)

    def _default_filler(self, task, input_locator, window_title):
        from . import ui_actions
        _label, fill_value = ui_actions.validate("ui_fill", {
            "value": task, "locator": input_locator, "title": window_title,
        })
        result = ui_actions.execute("ui_fill", fill_value)
        verified, note = ui_actions.verify("ui_fill", fill_value)
        return {"filled": bool(verified), "note": note or str(result)}

    # ---- 引擎三段 ----

    def plan(self, agent_id, task):
        """确认前校验：解析 GUI 名册 + 任务安全核对，不启动任何应用。"""
        record = self._resolve(agent_id)
        task = _validate_task(task)
        preview = task.replace("\r", " ").replace("\n", " ")[:200]
        label = f"打开 {record['name']} 并填写提示词（人工发送，绝不自动点发送）：{preview}"
        forbidden = str(record.get("forbidden", "") or "").strip()
        if forbidden:
            label += f"｜该 Agent 禁区：{forbidden}"
        return label, {
            "agent_id": record["id"],
            "agent_name": record["name"],
            "app_name": record["app_name"],
            "window_title": record.get("window_title", ""),
            "input_locator": record.get("input_locator", {}),
            "response_locator": record.get("response_locator", {}),
            "task": task,
            "forbidden": forbidden,
        }

    def execute(self, value):
        """打开应用 → 等窗口 → 填提示词 → 停下（绝不自动发送）。"""
        if not isinstance(value, dict):
            raise DelegateGuiError("GUI 派单数据无效")
        record = self._resolve(value.get("agent_id"))
        task = _validate_task(value.get("task", ""))
        # 执行前最后复核：应用名/输入框 locator 未变（变了取消，绝不偷换目标）。
        if record.get("app_name") != value.get("app_name"):
            raise DelegateGuiError("GUI 派单应用已变化，已取消执行")
        if record.get("input_locator") != value.get("input_locator"):
            raise DelegateGuiError("GUI 派单输入框 locator 已变化，已取消执行")
        app_name = record["app_name"]
        window_title = record.get("window_title", "") or app_name
        opener = self._opener or self._default_opener
        finder = self._window_finder or self._default_window_finder
        filler = self._filler or self._default_filler
        # 1. 打开应用（复用 open_app 护栏）。
        opened = False
        open_note = ""
        try:
            open_note = str(opener(app_name) or "")
            opened = True
        except Exception as exc:
            open_note = f"打开失败：{exc}"
        # 2. 等窗口出现（启动是异步的）；找不到不硬试坐标。
        hwnd = None
        if opened:
            deadline = time.monotonic() + self.window_wait
            while True:
                try:
                    hwnd = finder(window_title)
                except Exception:
                    hwnd = None
                if hwnd:
                    break
                if time.monotonic() >= deadline:
                    break
                self._sleep(_POLL_INTERVAL)
        # 3. 填词（复用 ui_fill 护栏）；UIA 残缺/控件不匹配 → 如实标需人工。
        filled = False
        fill_note = ""
        if opened and hwnd:
            try:
                outcome = filler(task, record.get("input_locator", {}), window_title)
                if isinstance(outcome, dict):
                    filled = bool(outcome.get("filled"))
                    fill_note = str(outcome.get("note", "") or "")
                else:
                    filled = bool(outcome)
            except Exception as exc:
                filled = False
                fill_note = f"填不了（UIA 残缺或控件不匹配）：{exc}，需人工填写"
        elif opened and not hwnd:
            fill_note = f"找不到标题匹配「{window_title}」的窗口，需人工填写"
        else:
            fill_note = open_note or "应用未打开，需人工处理"
        preview = task.replace("\r", " ").replace("\n", " ")[:200]
        if filled:
            message = f"已打开 {record['name']} 并填入提示词，请人工点发送"
        elif opened:
            message = f"已打开 {record['name']}，但{fill_note}"
        else:
            message = f"{record['name']} {fill_note}"
        receipt = {
            "message": message,
            "agent_id": record["id"],
            "agent_name": record["name"],
            "channel": "gui",
            "app_name": app_name,
            "opened": opened,
            "filled": filled,
            "fill_note": fill_note,
            "needs_manual_send": True,   # 红线：绝不自动发送
            "needs_manual_fill": not filled,
            "response_locator": record.get("response_locator", {}),
            "task_preview": preview,
            "ok": opened and filled,
        }
        # 回执写回同一 dict 引用，供 verify 与 G3 账本读取（与 delegate_cli 同机制）。
        value["_delegate_receipt"] = receipt
        return receipt

    def verify(self, value, result):
        """后验只认「打开+填入」这一步是否真达成；绝不声称已发送/已完成任务。"""
        if not isinstance(result, dict):
            return False, "验证未通过：没有有效 GUI 派单回执。"
        if not result.get("opened"):
            return False, "验证未通过：应用未能打开。"
        if not result.get("filled"):
            return False, f"验证未通过：提示词未填入（{result.get('fill_note', '')}），需人工填写。"
        return True, (
            f"验证通过：{result.get('agent_name')} 已打开并填入提示词；"
            "尚未发送，请人工点发送后再读回执。"
        )


# ---- 模块级入口（挂进 capabilities registry，签名与既有引擎一致）----
_CLIENT = None


def configure(client):
    """注入配置好的 DelegateGuiClient。传 None 可整体关闭 GUI 派单。"""
    global _CLIENT
    if client is not None and not isinstance(client, DelegateGuiClient):
        raise TypeError("client 必须是 DelegateGuiClient 实例")
    _CLIENT = client


def client():
    return _CLIENT


def _require_client():
    if _CLIENT is None:
        raise DelegateGuiError("GUI 派单尚未启用：请先在设置页开启 GUI 派单开关")
    return _CLIENT


def validate(name, arguments):
    if name == "delegate_gui":
        if not isinstance(arguments, dict):
            raise DelegateGuiError("GUI 派单参数格式无效")
        return _require_client().plan(arguments.get("agent"), arguments.get("task"))
    raise DelegateGuiError("GUI 派单操作参数无效")


def revalidate(name, value):
    if name == "delegate_gui":
        if not isinstance(value, dict):
            raise DelegateGuiError("GUI 派单确认数据无效")
        return _require_client().plan(value.get("agent_id"), value.get("task", ""))
    raise DelegateGuiError("GUI 派单操作参数无效")


def execute(name, value):
    if name == "delegate_gui":
        return _require_client().execute(value)
    raise DelegateGuiError("GUI 派单操作参数无效")


def verify(name, value):
    if name == "delegate_gui":
        if not isinstance(value, dict):
            return False, "验证未通过：GUI 派单数据无效。"
        result = value.get("_delegate_receipt")
        if not isinstance(result, dict):
            result = value.get("result") if isinstance(value.get("result"), dict) else value
        return _require_client().verify(value, result)
    return False, "验证未通过：未知的 GUI 派单操作。"