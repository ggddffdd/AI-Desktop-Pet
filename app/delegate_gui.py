"""GUI 半自动派单执行器（G4，v0.25.0，方向 A：薄编排 + GUI 名册）。

语义：大哥点名「让 X（GUI 软件）干 Y」，雪糕打开 X、把 Y 填进输入框，然后
**停下等人工点发送**——绝不自动点发送按钮（这是 G4 的红线）。人工发送后，
回执由大脑用只读感知（ui_read_control / OCR）读回，读不到如实标「需人工确认」。

薄编排：不重造启动/填词能力，复用既有护栏引擎——
- 启动复用 actions.open_app（四路发现 + 名字校验 + 跳过卸载器）；
- 填词复用 ui_actions.ui_fill（窗口指纹 + 控件类型白名单 + 敏感框拒填）。
Electron/Chromium UIA 残缺时 ui_fill 找不到控件 → 如实标「填不了，需人工」，
绝不静默降级到坐标点击。

安全边界不放宽：delegate_gui 是高风险动作，逐项确认；prompt 填词模式要求
allow_delegate_gui、allow_ui_fill 且 ui_mode != off，open 仅打开模式只要求
allow_delegate_gui；两种模式都不代管 Key、不自动发送。
opener/filler/window_finder 可注入做测试；默认实现复用既有引擎。
"""
import hashlib
import os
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


def _validate_mode(mode):
    value = str(mode or "prompt").strip().lower()
    if value not in ("prompt", "open"):
        raise DelegateGuiError("GUI 派单模式只能是 prompt（打开并填词）或 open（仅打开）")
    return value


def is_open_only(arguments):
    """权限层用的纯判定；不解析名册、不执行任何动作。"""
    return isinstance(arguments, dict) and _validate_mode(arguments.get("mode", "prompt")) == "open"


def _registered_confirmation(value):
    """v0.31.0 前的确认值没有 registered 字段，按已登记目标兼容读取。"""
    return bool(value.get("registered", True))


def _scanned_gui_candidates():
    """只读现扫候选；open 模式不写名册，也不接受任意路径/命令。"""
    from . import agent_scanner
    return agent_scanner.collect_gui_candidates(include_launcher=True)


class DelegateGuiClient:
    def __init__(self, registry, opener=None, filler=None, window_finder=None,
                 sleep=None, window_wait=DEFAULT_WINDOW_WAIT, candidate_finder=None):
        if not isinstance(registry, agent_registry.AgentRegistry):
            raise TypeError("registry 必须是 AgentRegistry 实例")
        self.registry = registry
        self._opener = opener
        self._filler = filler
        self._window_finder = window_finder
        self._candidate_finder = candidate_finder or _scanned_gui_candidates
        self._sleep = sleep or time.sleep
        self.window_wait = max(0.0, float(window_wait))

    # ---- 名册解析（只认 channel=gui）----

    def _resolve_scanned(self, agent_name):
        """仅打开模式允许未入册目标，但必须精确命中本次只读扫描候选。"""
        from . import app_discovery
        wanted = app_discovery._normalize(agent_name)
        if not wanted:
            raise DelegateGuiError("GUI Agent 名称不能为空")
        try:
            candidates = self._candidate_finder()
        except Exception as exc:
            raise DelegateGuiError(f"扫描 GUI Agent 候选失败：{exc}") from exc
        for candidate in candidates or []:
            if not isinstance(candidate, dict) or candidate.get("channel") != "gui":
                continue
            name = str(candidate.get("name", "") or "").strip()
            if not name or app_discovery._normalize(name) != wanted:
                continue
            digest = hashlib.sha256(wanted.encode("utf-8")).hexdigest()[:16]
            return {
                "id": "scan-" + digest,
                "name": name,
                "channel": "gui",
                "app_name": str(candidate.get("app_name", "") or name),
                "window_title": name,
                "input_locator": {},
                "response_locator": {},
                "pending": True,
                "enabled": True,
                "source": str(candidate.get("source", "") or "只读扫描候选"),
                "launcher": str(candidate.get("launcher", "") or ""),
            }, False
        raise DelegateGuiError(
            f"本机扫描没有精确命中「{agent_name}」；不猜目标、不改派其他 Agent。"
        )

    def _resolve(self, agent_id, mode="prompt"):
        mode = _validate_mode(mode)
        try:
            record = self.registry.get(agent_id)  # open 模式允许 pending，但仍要求 enabled
        except KeyError:
            from . import app_discovery
            wanted = app_discovery._normalize(agent_id)
            matches = []
            if wanted:
                for item in self.registry.list():
                    if (app_discovery._normalize(item.get("name")) == wanted
                            or app_discovery._normalize(item.get("app_name")) == wanted):
                        matches.append(item)
            if len(matches) > 1:
                raise DelegateGuiError(f"「{agent_id}」对应多个已登记 Agent，请改用唯一名称或 ID")
            if matches:
                record = matches[0]
            elif mode == "open":
                return self._resolve_scanned(agent_id)
            else:
                raise DelegateGuiError(
                    f"「{agent_id}」尚未登记为 GUI Agent；先只读 agent_scan，"
                    "需要派任务时再由用户点名确认入册。仅打开可用 mode=open。"
                )
        if not record.get("enabled"):
            raise PermissionError(f"Agent 已停用，不能派单：{record['name']}")
        if str(record.get("channel")) != "gui":
            raise DelegateGuiError(
                f"{record.get('name')} 不是 GUI Agent（通道 {record.get('channel')}）；"
                "命令行 Agent 请用 delegate_cli 派单。"
            )
        if mode == "prompt" and record.get("pending"):
            raise PermissionError(
                f"Agent 待配置（输入框 locator 未补全），不能填词派单：{record['name']}"
            )
        return record, True

    # ---- 默认启动/找窗/填词（复用既有护栏引擎）----

    def _default_opener(self, app_name, launcher=None):
        from . import actions, app_discovery
        if launcher:
            # 未入册目标只来自精确扫描；启动前清缓存复核名称与快捷方式路径，
            # 避免应用发现缓存陈旧后按包含匹配打开另一个软件。
            if (not os.path.isabs(launcher)
                    or os.path.splitext(launcher)[1].lower() != ".lnk"):
                raise DelegateGuiError("扫描候选的启动目标不是有效快捷方式，已取消打开")
            app_discovery.refresh()
            hit = app_discovery.find_app(app_name)
            if hit is None:
                raise DelegateGuiError(f"扫描候选已失效：{app_name}")
            title, found_launcher = hit
            same_title = app_discovery._normalize(title) == app_discovery._normalize(app_name)
            same_launcher = os.path.normcase(os.path.abspath(found_launcher)) == os.path.normcase(
                os.path.abspath(launcher)
            )
            if not same_title or not same_launcher:
                raise DelegateGuiError("扫描候选的启动目标已变化，已取消打开")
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

    def plan(self, agent_id, task, mode="prompt"):
        """确认前校验：解析目标 + 模式/任务安全核对，不启动任何应用。"""
        mode = _validate_mode(mode)
        record, registered = self._resolve(agent_id, mode)
        if mode == "open":
            if task is not None and str(task).strip():
                raise DelegateGuiError("仅打开模式不能携带任务；要填词请用 prompt 模式")
            task = ""
        else:
            task = _validate_task(task)
        preview = task.replace("\r", " ").replace("\n", " ")[:200]
        if mode == "open":
            label = f"仅打开 {record['name']}（不填词、不发送，仍需逐项确认）"
        else:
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
            "launcher": record.get("launcher", ""),
            "task": task,
            "mode": mode,
            "registered": registered,
            "forbidden": forbidden,
        }

    def execute(self, value):
        """open：打开并确认窗口；prompt：再填提示词，然后停下等人工发送。"""
        if not isinstance(value, dict):
            raise DelegateGuiError("GUI 派单数据无效")
        mode = _validate_mode(value.get("mode", "prompt"))
        was_registered = _registered_confirmation(value)
        lookup = value.get("agent_id") if was_registered else value.get("agent_name")
        record, registered = self._resolve(lookup, mode)
        task = "" if mode == "open" else _validate_task(value.get("task", ""))
        # 执行前最后复核：目标/模式/应用名/locator/扫描启动目标未变（变了取消）。
        if bool(registered) != was_registered:
            raise DelegateGuiError("GUI 派单入册状态已变化，已取消执行")
        if record.get("name") != value.get("agent_name"):
            raise DelegateGuiError("GUI 派单目标已变化，已取消执行")
        if record.get("app_name") != value.get("app_name"):
            raise DelegateGuiError("GUI 派单应用已变化，已取消执行")
        if str(record.get("launcher", "") or "") != str(value.get("launcher", "") or ""):
            raise DelegateGuiError("GUI 派单扫描启动目标已变化，已取消执行")
        if record.get("input_locator") != value.get("input_locator"):
            raise DelegateGuiError("GUI 派单输入框 locator 已变化，已取消执行")
        if record.get("window_title") != value.get("window_title"):
            raise DelegateGuiError("GUI 派单窗口标题已变化，已取消执行")
        if record.get("response_locator") != value.get("response_locator"):
            raise DelegateGuiError("GUI 派单回执 locator 已变化，已取消执行")
        app_name = record["app_name"]
        window_title = record.get("window_title", "") or app_name
        if not registered and self._opener is None and not record.get("launcher"):
            raise DelegateGuiError("未入册扫描候选缺少精确启动目标，已取消打开")
        opener = self._opener or self._default_opener
        finder = self._window_finder or self._default_window_finder
        filler = self._filler or self._default_filler
        # 1. 打开应用（复用 open_app 护栏）。
        opened = False
        open_note = ""
        try:
            if self._opener is not None:
                open_note = str(opener(app_name) or "")
            else:
                open_note = str(self._default_opener(app_name, record.get("launcher", "")) or "")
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
        # 3. 仅 prompt 模式填词；open 模式绝不读取/猜测 locator，更绝不发送。
        filled = False
        fill_note = ""
        if mode == "prompt" and opened and hwnd:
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
        elif mode == "prompt" and opened and not hwnd:
            fill_note = f"找不到标题匹配「{window_title}」的窗口，需人工填写"
        elif mode == "prompt":
            fill_note = open_note or "应用未打开，需人工处理"
        elif opened and not hwnd:
            fill_note = f"找不到标题匹配「{window_title}」的窗口，需人工确认"
        else:
            fill_note = open_note or "应用未打开，需人工处理"
        preview = task.replace("\r", " ").replace("\n", " ")[:200]
        if mode == "open" and opened and hwnd:
            message = f"已打开 {record['name']}（仅打开，未填词、未发送）"
        elif mode == "open" and opened:
            message = f"已启动 {record['name']}，但{fill_note}"
        elif filled:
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
            "mode": mode,
            "registered": registered,
            "app_name": app_name,
            "opened": opened,
            "window_found": bool(hwnd),
            "filled": filled,
            "fill_note": fill_note,
            "needs_manual_send": mode == "prompt",   # 红线：绝不自动发送
            "needs_manual_fill": mode == "prompt" and not filled,
            "response_locator": record.get("response_locator", {}),
            "task_preview": preview,
            "ok": opened and (bool(hwnd) if mode == "open" else filled),
        }
        # 回执写回同一 dict 引用，供 verify 与 G3 账本读取（与 delegate_cli 同机制）。
        value["_delegate_receipt"] = receipt
        return receipt

    def verify(self, value, result):
        """后验只认当前模式真实达成的一步；绝不声称已发送/已完成任务。"""
        if not isinstance(result, dict):
            return False, "验证未通过：没有有效 GUI 派单回执。"
        if not result.get("opened"):
            return False, "验证未通过：应用未能打开。"
        if result.get("mode", "prompt") == "open":
            if not result.get("window_found"):
                return False, f"验证未通过：{result.get('fill_note', '')}，需人工确认窗口。"
            return True, (
                f"验证通过：{result.get('agent_name')} 已打开（仅打开，未填词、未发送）。"
            )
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
        return _require_client().plan(
            arguments.get("agent"), arguments.get("task", ""),
            arguments.get("mode", "prompt"),
        )
    raise DelegateGuiError("GUI 派单操作参数无效")


def revalidate(name, value):
    if name == "delegate_gui":
        if not isinstance(value, dict):
            raise DelegateGuiError("GUI 派单确认数据无效")
        lookup = value.get("agent_id") if _registered_confirmation(value) else value.get("agent_name")
        label, current = _require_client().plan(
            lookup, value.get("task", ""), value.get("mode", "prompt")
        )
        was_registered = _registered_confirmation(value)
        registered = bool(current.get("registered", True))
        if registered != was_registered:
            raise DelegateGuiError("GUI 派单入册状态已变化，请重新确认")
        # 单项确认也经过 revalidate，但 main.ActionWorker 只在批量计划中
        # 比较 value_key。所有模式都必须在返回新确认值前绑定原目标，否则
        # 已登记目标被改成 AppB，或未入册 A.lnk 变成 B.lnk，都会被静默接受。
        pinned = (
            "agent_id", "agent_name", "app_name", "window_title",
            "input_locator", "response_locator", "launcher", "task", "forbidden",
        )
        if _validate_mode(value.get("mode", "prompt")) != _validate_mode(
            current.get("mode", "prompt")
        ):
            raise DelegateGuiError("GUI 派单目标已变化，请重新确认")
        if any(value.get(key) != current.get(key) for key in pinned):
            raise DelegateGuiError("GUI 派单目标已变化，请重新确认")
        return label, current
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