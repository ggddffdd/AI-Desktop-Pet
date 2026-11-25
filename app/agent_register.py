"""确认入册引擎（G5，v0.26.0，名册自维护）。

语义：agent_scanner 只读扫描只「提示」候选；大哥点名「把 X 入册」后，
本引擎把**现扫命中的候选**登记进名册——逐项确认（高风险），绝不自动入册。

安全边界：
- 只接受扫描候选里有的名字（现扫复核），**绝不接受任意命令/路径注入**；
  扫描外的名字一律拒绝（手动登记走设置页，逐项核对命令模板）。
- CLI 候选：命令取扫描到的可执行文件名（basename，与 dsh.cmd 预置同约定），
  参数模板默认 ``{{task}}``（确认文案明示「模板可能需按该 Agent 调整」）。
- GUI 候选：入册即「待配置」（pending），locator 绝不猜，人工补全前不能派单。
- 不读目标 Agent 配置、不碰 Key；scanner/registry 可注入做测试。
"""
import hashlib
import os
import re

from . import agent_registry, agent_scanner

MAX_NAME_CHARS = 64


def _safe_id(name):
    """把候选名压成符合 _ID_RE 的 ASCII 标识（中文/空格名加哈希防碰撞）。

    扫描候选可能是「豆包」「Claude Desktop」这类含中文/空格的名字，直接 lower()
    会违反名册标识规则（只允许字母数字与 _ . -）。这里保留可读 ASCII slug，
    非纯 ASCII 名追加短哈希保证唯一且可落盘。
    """
    raw = str(name or "").strip().lower()
    slug = re.sub(r"[^a-z0-9_.-]+", "-", raw).strip("-.")[:64]
    if not slug:
        return "agent-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    if slug != raw:
        slug = (slug + "-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8])[:64]
    if not re.match(r"^[a-z0-9]", slug):
        slug = "a" + slug
    return slug[:64]


class AgentRegisterError(ValueError):
    """入册被拒绝或执行失败。"""


class AgentRegisterClient:
    def __init__(self, registry, scanner=None):
        if not isinstance(registry, agent_registry.AgentRegistry):
            raise TypeError("registry 必须是 AgentRegistry 实例")
        self.registry = registry
        self._scanner = scanner or agent_scanner

    def _find_candidate(self, name):
        key = str(name or "").strip().lower()
        if not key or len(key) > MAX_NAME_CHARS:
            raise AgentRegisterError("入册名字不能为空且不超过 64 字符")
        report = self._scanner.scan(self.registry)
        for cand in report.get("new_cli", []) + report.get("new_gui", []):
            if str(cand.get("name", "")).lower() == key:
                return cand
        raise AgentRegisterError(
            f"扫描候选里没有「{name}」——只允许把现扫命中的候选入册；"
            "其它名字请在设置页手动登记并核对命令模板。"
        )

    def plan(self, name):
        """确认前校验：现扫复核候选存在，不写名册。"""
        cand = self._find_candidate(name)
        channel = str(cand.get("channel", "cli"))
        if channel == "gui":
            label = (
                f"把 GUI 候选「{cand['name']}」入册（待配置：输入框 locator 需人工补全，"
                "补全前不能派单；绝不自动点发送）"
            )
        else:
            cmd = os.path.basename(str(cand.get("command", "")))
            label = (
                f"把 CLI 候选「{cand['name']}」入册并启用：命令 {cmd}，"
                f"参数模板 {agent_registry.TASK_PLACEHOLDER}"
                "（默认模板可能需按该 Agent 调整；入册后点名才派，绝不自动挑人）"
            )
        return label, {
            "agent_id": _safe_id(cand.get("name", "")),
            "agent_name": str(cand.get("name", "")),
            "channel": channel,
            "candidate": dict(cand),
        }

    def execute(self, value):
        if not isinstance(value, dict):
            raise AgentRegisterError("入册数据无效")
        cand = self._find_candidate(value.get("agent_name"))  # 执行前再复核
        channel = str(cand.get("channel", "cli"))
        name = str(cand.get("name", ""))
        agent_id = _safe_id(name)
        if channel == "gui":
            record = self.registry.register({
                "id": agent_id,
                "name": name,
                "channel": "gui",
                "app_name": str(cand.get("app_name") or name),
                "category": "GUI · 待配置",
                "capabilities": "扫描发现，locator 待人工补全",
                "pending": True,
                "enabled": True,
            })
            note = "已入册（待配置）：请在设置页补全输入框 locator 后才能派单。"
        else:
            cmd = os.path.basename(str(cand.get("command", "")))
            record = self.registry.register({
                "id": agent_id,
                "name": name,
                "channel": "cli",
                "command": cmd,
                "args_template": agent_registry.TASK_PLACEHOLDER,
                "category": "命令行 · 扫描发现",
                "capabilities": "扫描发现入册（默认模板，可能需调整）",
                "enabled": True,
            })
            note = "已入册并启用：大哥点名才派；参数模板如与该 Agent 不符请在设置页调整。"
        receipt = {
            "message": note,
            "agent_id": record["id"],
            "agent_name": record["name"],
            "channel": record.get("channel", channel),
            "pending": bool(record.get("pending")),
            "ok": True,
        }
        value["_register_receipt"] = receipt
        return receipt

    def verify(self, value, result):
        if not isinstance(result, dict) or not result.get("ok"):
            return False, "验证未通过：没有有效入册回执。"
        try:
            record = self.registry.get(result.get("agent_id"))
        except KeyError:
            return False, "验证未通过：名册里读不到刚入册的 Agent。"
        if str(record.get("name", "")) != str(result.get("agent_name", "")):
            return False, "验证未通过：名册记录与入册回执不一致。"
        return True, f"验证通过：{record['name']} 已在名册（{record.get('channel')}）。"


# ---- 模块级入口（挂进 capabilities registry，签名与既有引擎一致）----
_CLIENT = None


def configure(client):
    global _CLIENT
    if client is not None and not isinstance(client, AgentRegisterClient):
        raise TypeError("client 必须是 AgentRegisterClient 实例")
    _CLIENT = client


def client():
    return _CLIENT


def _require_client():
    if _CLIENT is None:
        raise AgentRegisterError("入册尚未启用：请先开启派单（通信录未就绪）")
    return _CLIENT


def validate(name, arguments):
    if name == "agent_register":
        if not isinstance(arguments, dict):
            raise AgentRegisterError("入册参数格式无效")
        return _require_client().plan(arguments.get("agent"))
    raise AgentRegisterError("入册操作参数无效")


def revalidate(name, value):
    if name == "agent_register":
        if not isinstance(value, dict):
            raise AgentRegisterError("入册确认数据无效")
        return _require_client().plan(value.get("agent_name"))
    raise AgentRegisterError("入册操作参数无效")


def execute(name, value):
    if name == "agent_register":
        return _require_client().execute(value)
    raise AgentRegisterError("入册操作参数无效")


def verify(name, value):
    if name == "agent_register":
        if not isinstance(value, dict):
            return False, "验证未通过：入册数据无效。"
        result = value.get("_register_receipt")
        if not isinstance(result, dict):
            result = value.get("result") if isinstance(value.get("result"), dict) else value
        return _require_client().verify(value, result)
    return False, "验证未通过：未知的入册操作。"