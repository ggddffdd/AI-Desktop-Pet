"""像素级画面稳定等待 + 动作前后差异（v1.0.15）。

**为什么不用 ObservationService.wait_stable**：那个比的是 UIA 控件树签名
（语义层），只在 ``agent_runtime`` 的 recover/reobserve 路径用；而单步 UI 动作
返回给模型的证据图要的是「画面像素静下来了」，且控件树遍历慢、在 1.2 秒预算
内连拍不可靠。这里只做像素比对：**不读控件树、不做语义判断**。

设计纪律：
- **只读**：只在内存里比像素，不落盘、不记录输入；截图仍走既有 data URL。
- **绝不阻断动作**：超时也返回最后一帧并如实标 ``stable=False``；任何异常
  降级成 ``ok=False`` + reason，绝不抛出去打断动作。
- **不做价值判断**：只报「变了 / 没变 / 变了多少」，变化对不对交给模型。
  ``screen_changed=False`` 是「动作可能没生效」的**客观事实**，不是失败结论。
"""
from __future__ import annotations

import base64
import io
import time
from typing import Any, Callable, Dict, Optional

# 硬上限：给每个 UI 动作最多加这么多等待。超时必返回，绝不卡死动作。
DEFAULT_MAX_WAIT = 1.2
# 两次抓帧之间的间隔。
DEFAULT_INTERVAL = 0.12
# 连续多少帧一致才算稳定（2 = 相邻两帧一致即可）。
DEFAULT_STABLE_FRAMES = 2
# 像素差值超过它才算「变了」，用来吃掉 JPEG 有损压缩的噪声。
DEFAULT_PIXEL_THRESHOLD = 8

# v1.0.34：采样网格变化检测（固定栅格，纯 PIL，不新增依赖）。
# 阈值 6 在 1080p 下能检出「文字级（数像素）」区域变化；1 像素级微差会漏，
# 需要更细的检测时把网格调大或阈值调低（见 tests/test_frame_grid.py）。
GRID_COLS = 256
GRID_ROWS = 160
GRID_THRESHOLD = 6


def frames_identical(before: Any, after: Any) -> bool:
    """两帧是否完全一致。

    截图是 data URL 字符串：相同像素经同一编码器（固定 quality/optimize）
    必然产出相同字节，所以字符串相等即可判定画面没动——不必解码像素，
    省掉稳定等待里最贵的一步。
    """
    return bool(before) and bool(after) and before == after


def _decode(data_url: str, mode: str = "RGB"):
    from PIL import Image

    raw = base64.b64decode(str(data_url).split(",", 1)[-1])
    return Image.open(io.BytesIO(raw)).convert(mode)


def luma_grid(data_url: Any) -> Optional[bytes]:
    """把截图缩成 GRID_COLS×GRID_ROWS 的灰度网格 bytes；失败返回 None（不抛）。

    只做亮度采样，不保留色彩；用来替代「全图解码 + 全图差分」做变化快判。
    """
    if not data_url:
        return None
    try:
        from PIL import Image

        image = _decode(data_url, "L").resize((GRID_COLS, GRID_ROWS), Image.BILINEAR)
        return image.tobytes()
    except Exception:
        return None


def compare_grid(before: Any, after: Any, threshold: int = GRID_THRESHOLD,
                 size: Optional[tuple] = None) -> Optional[Dict[str, Any]]:
    """两个 luma_grid 的逐格亮度对比（纯函数）。

    任一采样格亮度差 > threshold 即判变化；``rect`` 是差异格的包围框
    ``[x, y, w, h]``。传 ``size=(宽, 高)`` 时按比例映射回原图坐标，否则返回
    网格坐标。输入缺失、长度不符或非法时返回 None（不猜）。
    """
    if not before or not after:
        return None
    expected = GRID_COLS * GRID_ROWS
    if len(before) != expected or len(after) != expected:
        return None
    try:
        threshold = int(threshold)
    except Exception:
        return None
    min_x, min_y = GRID_COLS, GRID_ROWS
    max_x = max_y = -1
    for index, (a, b) in enumerate(zip(before, after)):
        diff = a - b
        if diff > threshold or -diff > threshold:
            y, x = divmod(index, GRID_COLS)
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
    if max_x < 0:
        return {"changed": False, "rect": None}
    grid_w = max_x - min_x + 1
    grid_h = max_y - min_y + 1
    if isinstance(size, (tuple, list)) and len(size) == 2:
        try:
            width, height = int(size[0]), int(size[1])
        except Exception:
            width = height = 0
        if width > 0 and height > 0:
            scale_x = width / float(GRID_COLS)
            scale_y = height / float(GRID_ROWS)
            return {"changed": True, "rect": [
                int(min_x * scale_x), int(min_y * scale_y),
                max(1, int(round(grid_w * scale_x))),
                max(1, int(round(grid_h * scale_y))),
            ]}
    return {"changed": True, "rect": [min_x, min_y, grid_w, grid_h]}


def changed_ratio(
    before: Any,
    after: Any,
    *,
    threshold: int = DEFAULT_PIXEL_THRESHOLD,
) -> Optional[float]:
    """变化像素占比（0.0~1.0）；尺寸不同或解码失败返回 None（不猜）。"""
    if not before or not after:
        return None
    try:
        from PIL import ImageChops

        a = _decode(before)
        b = _decode(after)
        if a.size != b.size:
            return None
        total = a.size[0] * a.size[1]
        if total <= 0:
            return None
        diff = ImageChops.difference(a, b).convert("L")
        mask = diff.point(lambda v: 255 if v > threshold else 0)
        changed = mask.histogram()[255]
        return round(changed / total, 6)
    except Exception:
        return None


def compare_frames(before: Any, after: Any) -> Dict[str, Any]:
    """动作前后画面对比：只报客观事实，不判对错。

    ``known=False`` 表示没有基线或比对不了——**绝不据此宣称动作没生效**。
    """
    if not before or not after:
        return {"known": False, "screen_changed": None, "changed_ratio": None,
                "reason": "缺少动作前基线或动作后画面"}
    if frames_identical(before, after):
        return {"known": True, "screen_changed": False, "changed_ratio": 0.0,
                "reason": ""}
    ratio = changed_ratio(before, after)
    if ratio is None:
        # 尺寸变了（窗口被移动/缩放/重排）——画面确实变了，但占比算不出。
        return {"known": True, "screen_changed": True, "changed_ratio": None,
                "reason": "前后画面尺寸不同，无法计算变化占比"}
    return {"known": True, "screen_changed": ratio > 0.0,
            "changed_ratio": ratio, "reason": ""}


def wait_for_stable(
    capture: Callable[[], Any],
    *,
    max_wait: float = DEFAULT_MAX_WAIT,
    interval: float = DEFAULT_INTERVAL,
    stable_frames: int = DEFAULT_STABLE_FRAMES,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Dict[str, Any]:
    """连拍到画面稳定为止，返回最后一帧。

    - 连续 ``stable_frames`` 帧完全一致 → ``stable=True``，取稳定后的那一帧；
    - 到 ``max_wait`` 仍不一致 → **照常返回最后一帧**并 ``stable=False``；
    - 抓帧抛错或返回空 → ``ok=False`` + ``error``，调用方降级不阻断动作。

    绝不无限循环：每轮都会检查 deadline。
    """
    repeats_needed = max(1, int(stable_frames or DEFAULT_STABLE_FRAMES) - 1)
    start = clock()
    deadline = start + max(0.0, float(max_wait))
    last: Any = None
    frame: Any = None
    repeats = 0
    frames = 0
    while True:
        try:
            frame = capture()
        except Exception as exc:
            return {"ok": False, "frame": None, "stable": False, "frames": frames,
                    "waited_ms": int((clock() - start) * 1000),
                    "error": f"{type(exc).__name__}: {exc}"}
        frames += 1
        if not frame:
            return {"ok": False, "frame": None, "stable": False, "frames": frames,
                    "waited_ms": int((clock() - start) * 1000),
                    "error": "截图返回空"}
        if last is not None and frames_identical(last, frame):
            repeats += 1
            if repeats >= repeats_needed:
                return {"ok": True, "frame": frame, "stable": True, "frames": frames,
                        "waited_ms": int((clock() - start) * 1000), "error": None}
        else:
            repeats = 0
        last = frame
        now = clock()
        if now >= deadline:
            return {"ok": True, "frame": frame, "stable": False, "frames": frames,
                    "waited_ms": int((clock() - start) * 1000), "error": None}
        sleep(min(max(0.0, float(interval)), max(0.0, deadline - now)))
