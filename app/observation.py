"""ObservationService：持续视觉观察服务（v0.14.0，架构审查阶段 2）。

意见书阶段 2 要求：动作前基线、画面稳定等待、语义断言、目标重定位、
视觉坐标定位；UIA 读不到时降级到 OCR/视觉。

铁律（意见书决策 3）：**截图是证据，不是验证**。后验条件（UIA / OCR
可读文字）才算验证；读不到文字时明确 ``unknown``，绝不因为"拍到图"
就宣称动作成功。

设计边界：
- 无 Qt、无网络、无副作用执行——所有平台依赖经可注入探针提供；
  真 Windows 默认探针复用 ui_actions / environment / ocr，测试与无 GUI
  环境用假探针驱动纯逻辑。
- 视觉坐标定位只给建议（x/y/confidence/source），**绝不执行点击**——
  mouse_click 是高风险默认关的试验档，安全闸门一点不放宽。
- base64 截图只在 Snapshot.image_url 内存携带，不进签名、不进日志文本。
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .action_result import idempotency_key


@dataclass
class Snapshot:
    """一次观察快照。不含截图 base64 的文本化字段（image_url 单独内存携带）。"""

    fingerprint: Dict[str, Any] = field(default_factory=dict)
    rect: Optional[Dict[str, int]] = None
    uia_summary: str = ""
    ocr_text: str = ""
    image_url: str = ""
    at: float = 0.0
    source: str = "uia"           # uia / ocr / vision
    degraded: str = ""            # 探针失败的说明（不阻断观察，但降低断言可信度）

    def signature(self) -> str:
        """画面签名（稳定等待用）——故意不含截图字节（每帧都不同）。"""
        raw = (
            f"rect={self.rect}|uia={self.uia_summary[:8000]}|"
            f"ocr={self.ocr_text[:4000]}|fp={idempotency_key('fp', self.fingerprint)}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def readable_text(self) -> str:
        return "\n".join(t for t in (self.uia_summary, self.ocr_text) if t)

    def to_event(self) -> Dict[str, Any]:
        """事件日志形态：只留 has_image，绝不落 base64。"""
        return {
            "fingerprint": dict(self.fingerprint),
            "rect": dict(self.rect) if self.rect else None,
            "uia_summary": self.uia_summary[:2000],
            "ocr_text": self.ocr_text[:2000],
            "source": self.source,
            "has_image": bool(self.image_url),
            "signature": self.signature()[:16],
            "degraded": self.degraded,
        }


# ---- 默认 Windows 探针（延迟导入，非 Windows 不炸） --------------------

def default_window_probe(target: Dict[str, Any]) -> Dict[str, Any]:
    """按句柄四元指纹或标题定位目标窗口；移动/缩放后依旧能找回。"""
    from . import ui_actions

    target = target or {}
    hwnd = target.get("hwnd")
    if hwnd:
        fp = ui_actions._window_fingerprint(hwnd)  # 失效抛 ValueError
    else:
        title = str(target.get("title") or "").strip()
        if not title:
            raise ValueError("观察目标需要 hwnd 或 title")
        hwnd = ui_actions._find_window_by_title(title)
        if not hwnd:
            raise LookupError(f"找不到标题匹配的窗口：{title[:80]}")
        fp = ui_actions._window_fingerprint(hwnd)
    # rect 单独取：ui_actions 四元指纹刻意不含位置，移动/缩放不改指纹。
    rect = None
    try:
        import win32gui
        left, top, right, bottom = win32gui.GetWindowRect(int(hwnd))
        rect = {"left": int(left), "top": int(top),
                "right": int(right), "bottom": int(bottom)}
    except Exception:
        pass
    return {**fp, "rect": rect}


def default_uia_probe(fingerprint: Dict[str, Any]) -> str:
    """UIA 控件树摘要；Electron 等无 UIA 时抛错，由调用方降级 OCR。"""
    from . import ui_actions
    value = {k: fingerprint.get(k) for k in ("hwnd", "pid", "process", "title")}
    tree = ui_actions._execute_read_ui_tree(value)
    return str(tree.get("summary") or "")


def default_capture_probe(fingerprint: Dict[str, Any]) -> str:
    from . import environment
    return environment._capture_window_data_url(int(fingerprint["hwnd"]))


def default_ocr_probe(image_url: str) -> str:
    """本地 OCR（同步接口 app.ocr，不联网、不落盘）。"""
    from . import ocr, screen_ocr
    raw = screen_ocr.decode_data_url(image_url)
    return screen_ocr.normalize_ocr_text(ocr.recognize_image_bytes(raw))


class ObservationService:
    """可注入探针的观察服务：定位 → 快照 → 稳定等待 → 基线对比 → 后验断言。"""

    def __init__(
        self,
        *,
        window_probe: Optional[Callable] = None,
        uia_probe: Optional[Callable] = None,
        capture_probe: Optional[Callable] = None,
        ocr_probe: Optional[Callable] = None,
        clock: Optional[Callable] = None,
        sleep: Optional[Callable] = None,
    ):
        self.window_probe = window_probe or default_window_probe
        self.uia_probe = uia_probe or default_uia_probe
        self.capture_probe = capture_probe or default_capture_probe
        self.ocr_probe = ocr_probe or default_ocr_probe
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep

    # ---- 目标定位 -----------------------------------------------------
    def locate(self, target: Dict[str, Any]) -> Dict[str, Any]:
        """重新定位目标：句柄失效时按标题找回。返回新四元指纹 + rect。

        验收点：移动/缩放窗口（rect 变了、指纹没变）照常返回；窗口重建
        （hwnd 变了、标题没变）按标题找回，不把"窗口动过"误报成目标丢失。
        """
        target = dict(target or {})
        preferred_hwnd = target.get("hwnd")
        errors: List[str] = []
        try:
            fp = self.window_probe(target)
            return {"ok": True, "fingerprint": fp, "relocated": False,
                    "errors": errors}
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
        if preferred_hwnd and target.get("title"):
            try:
                fp = self.window_probe({"title": target["title"]})
                return {"ok": True, "fingerprint": fp, "relocated": True,
                        "errors": errors}
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
        return {"ok": False, "fingerprint": {}, "relocated": False,
                "errors": errors}

    # ---- 快照 ---------------------------------------------------------
    def snapshot(
        self,
        target: Dict[str, Any],
        *,
        with_uia: bool = True,
        with_ocr: bool = False,
        with_image: bool = True,
    ) -> Snapshot:
        """抓一次观察快照；任一部件失败只标记 degraded，不伪造内容。"""
        located = self.locate(target)
        if not located["ok"]:
            return Snapshot(at=self.clock(), source="vision",
                            degraded="; ".join(located["errors"]) or "目标定位失败")
        fp = located["fingerprint"]
        snap = Snapshot(
            fingerprint=fp,
            rect=dict(fp.get("rect") or {}) or None,
            at=self.clock(),
            source="uia",
        )
        if with_uia:
            try:
                snap.uia_summary = str(self.uia_probe(fp) or "")
            except Exception as exc:
                snap.degraded = f"UIA 不可用：{type(exc).__name__}"
                snap.source = "vision"
        if with_image:
            try:
                snap.image_url = str(self.capture_probe(fp) or "")
            except Exception as exc:
                snap.degraded = (snap.degraded + "; " if snap.degraded else "") + \
                    f"截图失败：{type(exc).__name__}"
        # UIA 读不到、且明确要求 OCR 时降级：OCR 是可读文字来源，仍非"验证"。
        if with_ocr and not snap.uia_summary and snap.image_url:
            try:
                snap.ocr_text = str(self.ocr_probe(snap.image_url) or "")
                if snap.ocr_text:
                    snap.source = "ocr"
            except Exception as exc:
                snap.degraded = (snap.degraded + "; " if snap.degraded else "") + \
                    f"OCR 失败：{type(exc).__name__}"
        return snap

    # ---- 稳定等待 -----------------------------------------------------
    def wait_stable(
        self,
        target: Dict[str, Any],
        *,
        max_wait: float = 1.5,
        interval: float = 0.15,
        required_frames: int = 2,
        with_ocr: bool = False,
    ) -> Tuple[Snapshot, bool]:
        """连续 N 帧签名一致才算画面稳定；超时返回 (最后一帧, False)。

        验收点：动作尚未刷新时签名在变 → 必须继续等，不把中间态当结果；
        一直变到超时 → stable=False 并如实上报，绝不硬判成功或失败。
        """
        frames = max(2, int(required_frames or 2))
        deadline = self.clock() + max(0.0, float(max_wait))
        last_sig = None
        streak = 0
        last = Snapshot(at=self.clock(), degraded="未取得任何观察")
        while self.clock() <= deadline:
            last = self.snapshot(target, with_ocr=with_ocr)
            sig = last.signature()
            if sig == last_sig:
                streak += 1
            else:
                last_sig, streak = sig, 1
            if streak >= frames:
                return last, True
            self.sleep(max(0.0, float(interval)))
        return last, False

    # ---- 基线对比 / 后验断言 ------------------------------------------
    def compare(self, before: Snapshot, after: Snapshot) -> Dict[str, Any]:
        """动作前后差异（只读分析，不做价值判断）。"""
        rect_changed = before.rect != after.rect
        uia_changed = before.uia_summary != after.uia_summary
        before_lines = set((before.ocr_text or "").splitlines())
        after_lines = set((after.ocr_text or "").splitlines())
        return {
            "rect_changed": rect_changed,
            "uia_changed": uia_changed,
            "image_changed": before.signature() != after.signature(),
            "ocr_added": sorted(line for line in after_lines - before_lines if line.strip()),
            "ocr_removed": sorted(line for line in before_lines - after_lines if line.strip()),
        }

    def assert_postcondition(
        self,
        before: Snapshot,
        after: Snapshot,
        *,
        expected_texts: Tuple[str, ...] = (),
        expect_uia_change: bool = False,
        stable: bool = True,
    ) -> Dict[str, Any]:
        """语义后验断言：只有可读文字证据才判 met；截图本身不算验证。

        返回 ``verdict``：
        - met      ：期望文字在可读文本里出现（且要求变化时确实变了）
        - not_met  ：有可读文本但期望未出现 → 明确失败，可按预算重规划
        - unknown  ：没有可读文本 / 画面未稳定 / 探针 degraded → 再观察，
                     绝不据此自动重放有副作用的动作
        """
        diff = self.compare(before, after)
        readable = after.readable_text()
        if not stable or after.degraded or not readable.strip():
            return {"verdict": "unknown", "reason": "画面未稳定或缺少可读证据",
                    "diff": diff}
        missing = [t for t in expected_texts if str(t) and str(t) not in readable]
        if missing:
            return {"verdict": "not_met", "reason": f"未观察到预期文字：{missing[:3]}",
                    "diff": diff}
        if expect_uia_change and not diff["uia_changed"]:
            return {"verdict": "not_met", "reason": "UIA 控件树未发生预期变化",
                    "diff": diff}
        return {"verdict": "met", "reason": "后验条件已由可读证据满足", "diff": diff}

    # ---- 视觉定位（只建议，不执行） -----------------------------------
    def locate_point(self, snapshot: Snapshot, description: str) -> Dict[str, Any]:
        """按可读控件矩形给一个坐标建议；找不到就如实说需要视觉模型。

        这里绝不点击：mouse_click 是高风险试验档，默认关闭，安全闸门不动。
        """
        name = str(description or "").strip()
        if not name:
            return {"found": False, "need_vision": True, "reason": "缺少定位描述"}
        if name in (snapshot.uia_summary or ""):
            return {"found": True, "need_vision": False, "source": "uia",
                    "reason": "UIA 摘要命中，但矩形需从控件树取；仅给建议不点击"}
        if name in (snapshot.ocr_text or ""):
            return {"found": True, "need_vision": True, "source": "ocr",
                    "reason": "OCR 文字命中，坐标需视觉模型确认；仅给建议不点击"}
        return {"found": False, "need_vision": True,
                "reason": "可读证据未命中，请视觉模型重新观察定位"}
