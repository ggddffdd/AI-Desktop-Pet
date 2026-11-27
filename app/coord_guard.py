"""L3 坐标点击几何护栏（无 Qt、可注入探针、纯逻辑可测）。

设计目标
--------
坐标点击（mouse_click）是最不稳的兜底手段：下发的是**绝对屏幕坐标**，
一旦屏幕分辨率、DPI 缩放、任务栏位置或目标窗口矩形在确认之后发生变化，
同一个 (x, y) 就会命中完全不同的位置。本模块把「绝对坐标」升级为
「绑定当时屏幕几何的坐标」：

1. collect()        采集几何快照（分辨率 / DPI / 工作区 / 窗口矩形 / 显示器）。
2. geometry_key()   稳定序列化，用于确认前后逐字段比对。
3. still_valid()    复核：几何任一变化即 fail closed（不是坐标微调，是整体拒绝）。
4. guard_point()    坐标级红区：屏幕外 / 任务栏 / 目标窗口矩形外一律拒绝。
5. stability_check()/tier_recommendation()
                    连续帧定位采样 → 给「是否可放默认档」的数据化结论。

安全约定
--------
- 探针默认走 Windows ctypes，不依赖 pywinauto；测试可注入 probe。
- 采集失败一律抛 GeometryUnavailable，由调用方 fail closed；绝不返回
  「空几何」让坐标点击裸奔。
- 本模块不执行任何点击，只做判断。
"""
import ctypes
import json
import math

_GEOMETRY_FIELDS = ("screen", "dpi", "work_area", "window_rect", "monitor")
# v0.55.0（自检 B5）：多显示器虚拟桌面边界，可选字段（旧快照没有也不 fail）。
_OPTIONAL_FIELDS = ("virtual_screen",)


class GeometryUnavailable(RuntimeError):
    """几何采集失败：调用方必须拒绝坐标操作，不得降级。"""


# ---- 真实探针（Windows ctypes） ------------------------------------------

def _rectangle(struct):
    return (int(struct.left), int(struct.top), int(struct.right), int(struct.bottom))


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def win32_probe(hwnd):
    """采集真实几何。失败抛 GeometryUnavailable（不返回半截数据）。"""
    hwnd = int(hwnd or 0)
    if not hwnd:
        raise GeometryUnavailable("缺少窗口句柄，无法采集几何")
    try:
        user32 = ctypes.windll.user32
        # 进程默认 DPI 感知下 GetSystemMetrics 返回主屏物理像素。
        screen = (int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1)))
        # v0.55.0（自检 B5）：虚拟桌面四边界（左上角 + 宽高），覆盖所有副屏。
        # SM_XVIRTUALSCREEN=76 / Y=77 / CXVIRTUALSCREEN=78 / CYVIRTUALSCREEN=79。
        virtual_screen = (
            int(user32.GetSystemMetrics(76)), int(user32.GetSystemMetrics(77)),
            int(user32.GetSystemMetrics(78)), int(user32.GetSystemMetrics(79)),
        )
        work = RECT()
        # SPI_GETWORKAREA = 0x0030
        if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0):
            raise OSError("SPI_GETWORKAREA failed")
        work_area = _rectangle(work)
        win_rect = RECT()
        if not user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(win_rect)):
            raise OSError("GetWindowRect failed")
        window_rect = _rectangle(win_rect)
        try:
            dpi = int(user32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
        except (AttributeError, OSError, ValueError):
            dpi = 0  # 老系统无该 API：记为 0，但采集本身仍算成功
        monitors = int(user32.GetSystemMetrics(80))  # SM_CMONITORS
    except GeometryUnavailable:
        raise
    except Exception as exc:
        raise GeometryUnavailable(f"几何采集失败：{exc}") from exc
    if screen[0] <= 0 or screen[1] <= 0:
        raise GeometryUnavailable("屏幕分辨率不可用")
    if window_rect[2] <= window_rect[0] or window_rect[3] <= window_rect[1]:
        raise GeometryUnavailable("目标窗口没有有效矩形")
    return {
        "screen": list(screen),
        "dpi": dpi,
        "work_area": list(work_area),
        "window_rect": list(window_rect),
        "monitor": monitors,
        "virtual_screen": list(virtual_screen),
    }


def collect(hwnd, probe=None):
    """采集几何快照。probe 可注入用于测试；默认走 win32 ctypes。"""
    fn = probe or win32_probe
    try:
        data = fn(hwnd)
    except GeometryUnavailable:
        raise
    except Exception as exc:
        raise GeometryUnavailable(f"几何探针异常：{exc}") from exc
    if not isinstance(data, dict) or any(f not in data for f in _GEOMETRY_FIELDS):
        raise GeometryUnavailable("几何快照字段不完整")
    result = {key: _norm(data[key]) for key in _GEOMETRY_FIELDS}
    # v0.55.0：可选字段有就归一收录；旧快照没有也不 fail（保持向后兼容）。
    for key in _OPTIONAL_FIELDS:
        if key in data and data[key] is not None:
            result[key] = _norm(data[key])
    return result


def _norm(value):
    if isinstance(value, (list, tuple)):
        return [_norm(item) for item in value]
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


# ---- 确认前后比对 --------------------------------------------------------

def geometry_key(geometry):
    """稳定序列化的几何指纹；字段顺序固定，供逐字段审计。"""
    if not isinstance(geometry, dict):
        raise GeometryUnavailable("几何数据损坏")
    fingerprint = {field: geometry.get(field) for field in _GEOMETRY_FIELDS}
    # v0.55.0：有虚拟桌面字段就纳入指纹（副屏接入/移出必须触发复核）。
    for field in _OPTIONAL_FIELDS:
        if field in geometry:
            fingerprint[field] = geometry.get(field)
    return json.dumps(fingerprint, sort_keys=True, ensure_ascii=False)


def still_valid(baseline, current):
    """复核：几何任一关键字段变化即返回 False（fail closed）。"""
    if not isinstance(baseline, dict) or not isinstance(current, dict):
        return False
    for field in _GEOMETRY_FIELDS:
        if _norm(baseline.get(field)) != _norm(current.get(field)):
            return False
    # v0.55.0：虚拟桌面边界也参与比对；任一侧有该字段就必须一致。
    for field in _OPTIONAL_FIELDS:
        if field in baseline or field in current:
            if _norm(baseline.get(field)) != _norm(current.get(field)):
                return False
    return True


def changed_fields(baseline, current):
    """给确认框/审计用的差异说明（中文）。"""
    labels = {
        "screen": "屏幕分辨率", "dpi": "DPI 缩放", "work_area": "任务栏/工作区",
        "window_rect": "目标窗口位置尺寸", "monitor": "显示器数量",
    }
    out = []
    for field, label in labels.items():
        if _norm((baseline or {}).get(field)) != _norm((current or {}).get(field)):
            out.append(label)
    if "virtual_screen" in (baseline or {}) or "virtual_screen" in (current or {}):
        if _norm((baseline or {}).get("virtual_screen")) != _norm(
                (current or {}).get("virtual_screen")):
            out.append("虚拟桌面边界（多屏布局）")
    return out


# ---- 坐标级红区 ----------------------------------------------------------

def point_inside(x, y, geometry):
    """坐标是否落在目标窗口矩形内（含边界）。"""
    rect = (geometry or {}).get("window_rect") or []
    if len(rect) != 4:
        return False
    left, top, right, bottom = (_norm(v) for v in rect)
    return left <= x <= right and top <= y <= bottom


def point_in_red_zone(x, y, geometry):
    """坐标是否命中红区：屏幕外 / 任务栏（工作区外）/ 显示器之外。

    返回 None 表示安全；否则返回中文原因（供确认/拒绝直接展示）。

    v0.55.0（自检 B5）多显示器：屏幕外判定优先用虚拟桌面四边界
    ``virtual_screen=[left, top, width, height]``，覆盖主屏 + 所有副屏；
    没有该字段时回退到旧主屏逻辑（0,0,sw,sh）。work_area 只描述主屏，
    对落在副屏的坐标不适用，跳过任务栏判定（副屏任务栏由窗口矩形约束兜底）。
    """
    if not isinstance(geometry, dict):
        return "几何数据缺失，无法确认点击落点"
    screen = geometry.get("screen") or []
    work = geometry.get("work_area") or []
    virtual = geometry.get("virtual_screen") or []

    if len(virtual) == 4:
        vl, vt, vw, vh = (_norm(v) for v in virtual)
        if not (vl <= x < vl + vw and vt <= y < vt + vh):
            return "坐标落在所有显示器之外"
        on_primary = (
            len(screen) == 2 and
            0 <= x < _norm(screen[0]) and 0 <= y < _norm(screen[1])
        )
    else:
        if len(screen) == 2:
            sw, sh = (_norm(screen[0]), _norm(screen[1]))
            if not (0 <= x < sw and 0 <= y < sh):
                return "坐标落在屏幕之外"
        on_primary = True

    # 任务栏判定只对主屏有效：副屏没有 work_area 数据，不能用主屏工作区误杀
    # 副屏的合法坐标（B5 根因：副屏 x > 主屏宽时被误判任务栏）。
    if len(work) == 4 and on_primary:
        wl, wt, wr, wb = (_norm(v) for v in work)
        if not (wl <= x < wr and wt <= y < wb):
            return "坐标落在任务栏或工作区之外"
    return None


def guard_point(x, y, geometry):
    """坐标总闸：几何完整性 + 屏幕/任务栏红区 + 必须在目标窗口内。安全返回 None。"""
    if not isinstance(geometry, dict) or not any(
        isinstance(geometry.get(f), (list, tuple, int)) for f in _GEOMETRY_FIELDS
    ):
        return "几何数据缺失，无法确认点击落点"
    if isinstance(x, bool) or not isinstance(x, int) or \
       isinstance(y, bool) or not isinstance(y, int):
        return "坐标必须是整数"
    reason = point_in_red_zone(x, y, geometry)
    if reason:
        return reason
    if not point_inside(x, y, geometry):
        return "坐标不在目标窗口矩形内，可能点到其它软件"
    return None


# ---- 连续帧稳定性 --------------------------------------------------------

def stability_check(samples, tolerance=2):
    """评估同一逻辑目标在连续多帧中的定位稳定性。

    samples: [{"screen":..,"dpi":..,"window_rect":[l,t,r,b],"point":[x,y]}, ...]
    tolerance: 允许的窗口边缘/落点漂移像素数（默认 2px）。
    返回统计 dict，供 tier_recommendation 决策与文档记录。
    """
    samples = list(samples or [])
    if not samples:
        return {"samples": 0, "max_drift": None, "screen_changes": 0,
                "dpi_changes": 0, "stable": False}
    base = samples[0]
    base_rect = _norm(base.get("window_rect") or [])
    base_point = _norm(base.get("point") or [])
    max_drift = 0
    screen_changes = 0
    dpi_changes = 0
    for sample in samples[1:]:
        if _norm(sample.get("screen") or []) != _norm(base.get("screen") or []):
            screen_changes += 1
        if _norm(sample.get("dpi")) != _norm(base.get("dpi")):
            dpi_changes += 1
        rect = _norm(sample.get("window_rect") or [])
        if len(rect) == 4 and len(base_rect) == 4:
            max_drift = max(max_drift, max(abs(a - b) for a, b in zip(rect, base_rect)))
        point = _norm(sample.get("point") or [])
        if len(point) == 2 and len(base_point) == 2:
            max_drift = max(max_drift, max(abs(a - b) for a, b in zip(point, base_point)))
    stable = (
        screen_changes == 0 and dpi_changes == 0
        and max_drift <= tolerance
        and not any(math.isnan(float(v)) for v in (max_drift,))
    )
    return {
        "samples": len(samples),
        "max_drift": max_drift,
        "screen_changes": screen_changes,
        "dpi_changes": dpi_changes,
        "stable": bool(stable),
    }


def tier_recommendation(stats, min_samples=8):
    """把稳定性统计转成档位结论。

    产品默认：坐标点击维持「默认关闭 + 仅试验档」。只有连续帧完全稳定
    （零漂移、零屏幕/DPI 变化、样本充足）才返回 allow_default=True 作为
    *候选项*；是否真的放开仍由人决定，并在文档写明绝对坐标跨设备风险。
    """
    stats = stats or {}
    stable = bool(stats.get("stable"))
    enough = int(stats.get("samples") or 0) >= min_samples
    zero_drift = (stats.get("max_drift") or 0) == 0
    clean = not stats.get("screen_changes") and not stats.get("dpi_changes")
    allow_default = bool(stable and enough and zero_drift and clean)
    reasons = []
    if not stable:
        reasons.append("连续帧定位不稳定（有漂移或屏幕/DPI 变化）")
    if not enough:
        reasons.append(f"样本不足（需 ≥{min_samples} 帧）")
    if not zero_drift:
        reasons.append(f"存在像素漂移（{stats.get('max_drift')}px）")
    if not clean:
        reasons.append("屏幕或 DPI 发生变化")
    if allow_default:
        reasons.append("本机连续帧稳定；但绝对坐标跨分辨率/缩放/主题仍不可控，建议维持试验档")
    else:
        reasons.append("维持默认关闭 + 仅试验档")
    return {"allow_default": allow_default, "tier": "trial", "reasons": reasons}
