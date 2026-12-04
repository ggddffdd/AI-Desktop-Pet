"""统一动作结果契约（v0.13.0，架构审查阶段 0 第 2 条）。

背景：历史上动作返回三类形态——
1. 软件操作（ui_actions）：``{"summary", "window", "evidence", "fill_verified"}``；
2. 文件/办公写入（file_ops/office_ops）：``{"message", "backup"}``；
3. 其他能力：普通字符串。

main.execute_verified 过去只抽文本、丢掉验证结论与观察证据，再把
``verified is None``（没有验证能力）与 ``True``（验证通过）都算 completed，
把"不知道"当"成功"。v0.12.0 修了 undo 凭据断链和 fill_verified 丢弃，
但三类结果并存的根因没变。

本模块提供单一真相源 ``ActionResult``：
- ``execution_status``：executed / failed（是否实际执行）；
- ``verification``：verified / unverifiable / failed / unknown（独立于执行状态）；
- ``observation``：窗口指纹、控件读回结论、截图引用（base64 绝不进文本）；
- ``undo_receipt``：备份路径等恢复凭据（独立于结果文本）；
- ``idempotency_key``：动作名 + 规范化参数指纹（供事件日志/续跑对账）；
- ``started_at`` / ``finished_at``：时间戳。

兼容策略：既有 ActionWorker / Signal / 4 元组返回形态保持不动，
``normalize_action_result`` 只做无损归一化；本模块不依赖 Qt、不依赖 main，
可被 AgentRuntime 直接消费。
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional


VALID_EXECUTION = frozenset({"executed", "failed"})
VALID_VERIFICATION = frozenset({"verified", "unverifiable", "failed", "unknown"})


@dataclass
class ActionResult:
    """一次动作执行的结构化结果。所有字段都是普通 Python 值，可 JSON 序列化。"""

    name: str
    text: str
    execution_status: str = "executed"
    verification: str = "unknown"
    verification_note: str = ""
    observation: Dict[str, Any] = field(default_factory=dict)
    undo_receipt: Optional[str] = None
    idempotency_key: str = ""
    plan_step: Optional[int] = None
    started_at: float = 0.0
    finished_at: float = 0.0

    def __post_init__(self):
        if self.execution_status not in VALID_EXECUTION:
            raise ValueError(f"非法 execution_status: {self.execution_status}")
        if self.verification not in VALID_VERIFICATION:
            raise ValueError(f"非法 verification: {self.verification}")
        self.text = str(self.text or "")
        self.name = str(self.name or "")
        self.observation = dict(self.observation or {})

    @property
    def ok(self) -> bool:
        """真正成功 = 已执行且验证通过——unknown/unverifiable 不算成功。"""
        return self.execution_status == "executed" and self.verification == "verified"

    @property
    def image_url(self) -> Optional[str]:
        image = self.observation.get("image")
        return str(image) if isinstance(image, str) and image.startswith("data:image/") else None

    @property
    def duration_ms(self) -> float:
        if not self.started_at or not self.finished_at:
            return 0.0
        return max(0.0, (self.finished_at - self.started_at) * 1000.0)

    def to_legacy(self):
        """转回 main.py 历史 4 元组 (text, status, image_url, undo_backup)。

        status 映射保持历史语义（completed / unknown / failed），
        这样 ActionWorker Signal、chat.resolve_action 与全部既有测试不受影响。
        """
        if self.execution_status == "failed":
            status = "failed"
        elif self.verification == "verified":
            status = "completed"
        else:
            # v0.12.0 语义：验证失败/未知都报 unknown——副作用可能已发生，
            # 绝不让主链路把它当 completed 自动重放。
            status = "unknown"
        return (self.text, status, self.image_url, self.undo_receipt)

    def to_event(self) -> Dict[str, Any]:
        """事件日志条目（AgentRuntime 阶段 1 消费；不落 base64 到日志文本）。"""
        observation = dict(self.observation)
        image = observation.pop("image", None)
        return {
            "name": self.name,
            "text": self.text,
            "execution_status": self.execution_status,
            "verification": self.verification,
            "verification_note": self.verification_note,
            "observation": observation,
            "has_image": bool(image),
            "undo_receipt": self.undo_receipt,
            "idempotency_key": self.idempotency_key,
            "plan_step": self.plan_step,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


def idempotency_key(name: str, value: Any) -> str:
    """动作名 + 规范化参数的稳定指纹。供事件日志对账与精确续跑。

    对 dict 递归排序，路径类参数原样保留（大小写敏感由调用方保证）；
    非 JSON 可序列化值转 repr，绝不因异常中断执行链路。
    """
    try:
        normalized = json.dumps(value, sort_keys=True, ensure_ascii=False, default=repr)
    except Exception:
        normalized = repr(value)
    raw = f"{name}|{normalized}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def normalize_action_result(
    name: str,
    raw: Any,
    *,
    verified: Optional[bool] = None,
    verification_note: str = "",
    idempotency_key_value: str = "",
    plan_step: Optional[int] = None,
    started_at: float = 0.0,
    finished_at: Optional[float] = None,
    execution_status: str = "executed",
) -> ActionResult:
    """把三类历史结果无损归一化为 ActionResult。

    ``verified``：
    - True  → verified（执行成功且验证通过）
    - False → failed（验证失败，执行状态仍 executed——副作用可能已发生，禁止重放）
    - None  → unverifiable（没有验证能力，明确区别于"成功"）
    不传（默认 None）时同样视为 unverifiable，不再把"不知道"当 completed。

    ``execution_status``（P3-12）：是否**真的执行了**动作，默认 "executed"。
    执行前即失败（用户拒绝、执行边界 PermissionDenied、叫停拦下）的动作应传
    "failed"——它根本没产生副作用，recover() 据此走 pending（可重新执行）而非
    reobserve。已执行但验证失败仍保持 "executed"（副作用可能已发生，禁止重放）。

    ``fill_verified``（ui_actions 读回结论）在 observation 里单独保留：
    False 时 verification 降级为 failed——读回不一致就是验证失败，不能再算通过；
    None（读回失败）同样降级为 unverifiable——验证不了不等于成功（v1.0.8）。

    v1.0.8（审核报告 P1）：capabilities.verify 只拿得到**输入参数**，看不到执行
    结果，所以有副作用的动作不再凭「窗口还在」记 verified。真正的后置证据在这里
    按执行结果落地：ui_fill 的 fill_verified、open_chat 的 opened、click_text 的
    点后复扫 verified。标志位必须对机器诚实——恢复逻辑按 verification=="verified"
    判 skip，误报成功会让没做完的步骤被跳过。

    v1.0.9（审核报告 P2）：MCP 超时错误 dict 不再裸 json.dumps。text 改用 error
    文案（已写明「请求可能已提交」），timeout/hint 进 observation，
    verification_note 补「结果未知，先核对，不要直接重试」。状态仍是
    unverifiable——不自动重试、不自动核对，外部工具没有统一核对接口。
    风险分级不变（全部 high risk、逐项确认），本轮只动文案与状态传递。
    """
    text = ""
    observation: Dict[str, Any] = {}
    undo_receipt = None

    if isinstance(raw, dict):
        undo_receipt = raw.get("backup") or None
        if "summary" in raw:
            text = str(raw.get("summary") or "")
            evidence = raw.get("evidence")
            if isinstance(evidence, dict):
                observation = dict(evidence)
                image = evidence.get("image")
                if isinstance(image, str) and image.startswith("data:image/"):
                    observation["image"] = image
            window = raw.get("window")
            if window:
                observation["window"] = window
            if "fill_verified" in raw:
                fill = raw.get("fill_verified")
                observation["fill_verified"] = fill
                if fill is False:
                    verified = False
                    warning = "读回验证不一致，写入内容可能未生效。"
                    text = warning + text  # v0.12.0 行为：警告必须进结果文本
                    verification_note = warning + verification_note
                elif fill is None:
                    # v1.0.8：原来只追加提示不改标志位——人看到警告，机器仍拿到
                    # verified=True，恢复时会把没验证的填写判成 skip。这里补降级。
                    verified = None
                    warning = "读回验证无法自动完成，请目视核对。"
                    text = text + "（" + warning + "）"
                    verification_note = verification_note or warning
                elif fill is True:
                    # 读回一致是执行阶段的实测证据（读回文本 == 写入文本）。
                    # verify 看不到它，这里按证据保留 verified，别误伤真成功的填写。
                    verified = True
            # v1.0.8：点后复扫 / 标题栏读回的结论也只在执行结果里，verify 看不到。
            # 只有观察到预期文本/状态变化才记 verified；"画面变了但没指定期望"、
            # "没认出期望文字" 都只是未确认，不能算成功。
            if name == "click_text_in_window" and "verified" in raw:
                post = raw.get("verified")
                if post is True:
                    verified = True
                elif post is False or post == "partial":
                    verified = None
            if (name in ("open_chat_conversation", "search_chat_conversation")
                    and "opened" in raw):
                verified = True if raw.get("opened") is True else None
        elif "message" in raw:
            text = str(raw.get("message") or "")
            # 派单回执（delegate_cli）：真实 stdout/stderr 与状态字段必须带回，
            # 否则模型/账本只看到一句话，核心承诺「把结果原样带回来」断链（P0-1）。
            if "exit_code" in raw or "stdout" in raw:
                observation = {
                    k: raw[k] for k in (
                        "agent_id", "agent_name", "exit_code", "timed_out",
                        "cancelled", "ok", "stdout_truncated", "stderr_truncated",
                    ) if k in raw
                }
                parts = [text]
                if raw.get("stdout"):
                    parts.append("stdout:\n" + str(raw["stdout"]))
                if raw.get("stderr"):
                    parts.append("stderr:\n" + str(raw["stderr"]))
                text = "\n\n".join(parts)
        elif (str(name or "").startswith("mcp__")
              and raw.get("ok") is False and "error" in raw):
            # v1.0.9：MCP 错误回执。裸 json.dumps 会把「请求可能已提交」这句话
            # 埋在 JSON 里，用户/Agent 只看到一串标点。这里把 error 提成正文，
            # 超时标志单独留 observation，并在 note 里写明结果未知。
            # verification 仍由 mcp_bridge 的固定 None 决定（unverifiable），
            # 不在这里擅自升级成 verified 或 failed。
            text = str(raw.get("error") or "")
            observation = {
                k: raw[k] for k in ("ok", "timeout", "hint", "isError") if k in raw
            }
            if raw.get("timeout") is True:
                warning = (
                    "结果未知：外部操作可能已生效，不要直接重试，"
                    "先核对远端状态。"
                )
                text = text + "（" + warning + "）"
                verification_note = (warning + verification_note).strip()
        else:
            text = json.dumps(raw, ensure_ascii=False, default=repr)
    else:
        text = str(raw or "")

    if verified is True:
        status = "verified"
    elif verified is False:
        status = "failed"
    else:
        status = "unverifiable"

    return ActionResult(
        name=name,
        text=text,
        execution_status=execution_status,
        verification=status,
        verification_note=str(verification_note or ""),
        observation=observation,
        undo_receipt=str(undo_receipt) if undo_receipt else None,
        idempotency_key=idempotency_key_value or idempotency_key(name, raw),
        plan_step=plan_step,
        started_at=float(started_at or 0.0),
        finished_at=float(finished_at if finished_at is not None else time.time()),
    )
