"""屏幕文字定位（v0.50.0 · 找会话的纯逻辑层，无 Qt、无截图、无点击）。

微信这类 Qt 自绘界面不向 Windows 无障碍接口暴露内部控件（实测只暴露 3 个壳），
靠「读控件」找不到会话。本模块改走「截图 → 文字识别 → 文字在屏幕上的位置」：
识别引擎给出每行文字和外框，这里只做三件可单测的纯逻辑事情：

1. normalize_text / score_pair：把识别结果与目标名称做归一化和相似度打分
   （Windows 识别会把中文切成带空格的碎片、把半角括号认成全角，必须先归一化）。
2. match_target：在一批带屏幕坐标的文字行里找目标，多个候选分不清时判「有歧义」。
3. to_screen / region_filter：识别图坐标 → 屏幕物理像素坐标；按区域筛选文字行。

安全约定：
- 本模块不执行点击、不截图；调用方拿到的坐标必须再经 coord_guard.guard_point。
- 阈值是显式常量，改阈值必须有对应测试变红。
"""
import unicodedata
from difflib import SequenceMatcher

MIN_SCORE = 0.80          # 认为是同一名称的最低相似度
AMBIGUOUS_GAP = 0.05      # 两个候选相似度相差不超过它 → 分不清，拒绝
MAX_CANDIDATES = 5        # 回给模型的候选上限（少回传无关文字）
MIN_REPORT_SCORE = 0.30   # 相似度低于它的行不回传（不外传无关的屏幕文字）
SCAN_SCALES = (2, 3, 4)   # 识别前的放大倍数：各认一遍再表决（实测单个倍数偶尔把「一」认成「二」）
MIN_VOTES = 2             # 至少两个倍数在同一位置找到，才认为找到


class ScreenTextError(ValueError):
    """文字定位参数无效。"""


def normalize_text(text):
    """归一化：兼容全角/半角、去掉所有空白、转小写。纯函数。"""
    raw = unicodedata.normalize("NFKC", str(text or ""))
    return "".join(raw.split()).lower()


def validate_target_name(name):
    """会话名/目标文字的合法性：非空、无控制字符、长度 1–80。返回去首尾空白后的原文。"""
    if not isinstance(name, str):
        raise ScreenTextError("目标文字必须是字符串")
    cleaned = name.strip()
    if not cleaned:
        raise ScreenTextError("请告诉小伴要找哪个会话（名称）")
    if len(cleaned) > 80:
        raise ScreenTextError("目标文字过长（最多 80 个字符）")
    if any(unicodedata.category(ch) == "Cc" for ch in cleaned):
        raise ScreenTextError("目标文字不能包含控制字符")
    return cleaned


def score_pair(target, text):
    """目标名称与一行识别文字的相似度 0–1。纯函数。

    识别文字比目标多出一小截尾巴（如群名后面的「(25)」成员数，最多 4 个字符）时按接近满分算；
    其余情况按编辑距离相似度。
    """
    a = normalize_text(target)
    b = normalize_text(text)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = SequenceMatcher(None, a, b).ratio()
    if a in b and len(b) - len(a) <= max(4, len(a) // 3):
        return max(ratio, 0.95)
    return ratio


def to_screen(value, origin, scale):
    """识别图上的坐标 → 屏幕物理像素坐标。value 可为标量或 (x, y, w, h)。"""
    if isinstance(scale, bool) or not isinstance(scale, int):
        raise ScreenTextError("放大倍数必须是整数")
    if scale < 1:
        raise ScreenTextError("放大倍数必须 ≥ 1")
    if isinstance(value, (tuple, list)):
        if len(value) != 4:
            raise ScreenTextError("坐标必须是 (x, y, w, h)")
        ox, oy = int((origin or (0, 0))[0]), int((origin or (0, 0))[1])
        return (
            ox + int(round(value[0] / scale)), oy + int(round(value[1] / scale)),
            int(round(value[2] / scale)), int(round(value[3] / scale)),
        )
    return int(round(value / scale)) + int(origin or 0)


def rect_center(rect):
    """外框 (x, y, w, h) 的中心点 (cx, cy)。"""
    x, y, w, h = rect
    return int(round(x + w / 2.0)), int(round(y + h / 2.0))


def _line_center(line):
    return rect_center((line["x"], line["y"], line["w"], line["h"]))


def point_in_rect(point, rect):
    px, py = point
    x, y, w, h = rect
    return x <= px < x + w and y <= py < y + h


def normalize_lines(raw_lines, origin, scale):
    """把识别引擎的原始行统一成屏幕坐标的行。origin=(ox, oy) 为截图区左上角的屏幕坐标。"""
    out = []
    for raw in raw_lines or []:
        text = str((raw or {}).get("text") or "").strip()
        box = raw.get("box") if isinstance(raw, dict) else None
        if not text or not box or len(box) != 4:
            continue
        x, y, w, h = to_screen(tuple(box), origin, scale)
        if w <= 0 or h <= 0:
            continue
        out.append({"text": text, "x": x, "y": y, "w": w, "h": h, "cx": x + w // 2, "cy": y + h // 2})
    return out


def region_filter(lines, region):
    """只保留中心点落在 region=(x, y, w, h)（屏幕坐标）内的行；region 为 None 表示不筛。"""
    if not region:
        return list(lines or [])
    return [line for line in (lines or []) if point_in_rect((line["cx"], line["cy"]), region)]


def exclude_rects(lines, rects):
    """剔除中心点落在任一矩形内的行（如排除搜索输入框自身显示的那行字）。"""
    rects = [r for r in (rects or []) if r]
    if not rects:
        return list(lines or [])
    return [
        line for line in (lines or [])
        if not any(point_in_rect((line["cx"], line["cy"]), r) for r in rects)
    ]


def match_target(lines, target, min_score=MIN_SCORE, exclude=None):
    """在一批屏幕坐标文字行里找目标。纯函数，返回：

    found      是否找到唯一可信的匹配
    ambiguous  是否有多个候选分不清（此时 found 恒为 False）
    score      最佳候选相似度（无候选为 0）
    best       最佳候选行（附 score），无则 None
    candidates 相似度 ≥ MIN_REPORT_SCORE 的候选（最多 MAX_CANDIDATES 个，按分数降序）
    """
    pool = exclude_rects(lines, exclude)
    scored = []
    for line in pool:
        score = score_pair(target, line["text"])
        if score >= MIN_REPORT_SCORE:
            item = dict(line)
            item["score"] = round(score, 4)
            scored.append(item)
    scored.sort(key=lambda item: (-item["score"], item["cy"], item["cx"]))
    candidates = scored[:MAX_CANDIDATES]
    best = candidates[0] if candidates else None
    ambiguous = False
    if best is not None:
        for other in candidates[1:]:
            if other["score"] >= min_score and best["score"] - other["score"] <= AMBIGUOUS_GAP:
                ambiguous = True
                break
    found = best is not None and best["score"] >= min_score and not ambiguous
    return {
        "found": bool(found),
        "ambiguous": bool(ambiguous),
        "score": best["score"] if best else 0.0,
        "best": best,
        "candidates": candidates,
    }


def below_region(anchor, bounds):
    """给「搜索结果在搜索框下方」用的筛选区域：anchor 为搜索框行，bounds=(x, y, w, h) 为整个截图区。

    取搜索框下沿到截图区底部、横向以搜索框所在列为中心向两侧各扩 60% 截图宽度。
    """
    ax, ay, aw, ah = anchor["x"], anchor["y"], anchor["w"], anchor["h"]
    bx, by, bw, bh = bounds
    left = max(bx, ax + aw // 2 - int(bw * 0.6))
    right = min(bx + bw, ax + aw // 2 + int(bw * 0.6))
    top = ay + ah
    return (left, top, max(0, right - left), max(0, by + bh - top))


# ---- 多倍数扫描与表决 ------------------------------------------------------

def scan(image, origin=(0, 0), scales=SCAN_SCALES, recognizer=None, upscaler=None):
    """把一张原始分辨率的截图按多个倍数放大各识别一遍。

    image      PIL.Image（原始分辨率，不预先缩放——坐标要以它为准）
    origin     截图区左上角的屏幕坐标 (ox, oy)
    recognizer 可注入：接收 PNG 字节，返回 {"lines": [{"text", "box"}]}
    upscaler  可注入：接收 (image, scale)，返回放大后的 PIL.Image
    返回 {"bounds": (x, y, w, h) 屏幕坐标, "by_scale": {倍数: [行...]}}
    """
    if recognizer is None or upscaler is None:
        raise ScreenTextError("缺少识别引擎")
    scales = tuple(int(s) for s in (scales or ()))
    if not scales or any(s < 1 for s in scales):
        raise ScreenTextError("放大倍数必须是非空的正整数列表")
    by_scale = {}
    for scale in scales:
        big = upscaler(image, scale)
        buffer = __import__("io").BytesIO()
        big.save(buffer, format="PNG")
        raw = recognizer(buffer.getvalue())
        by_scale[scale] = normalize_lines((raw or {}).get("lines"), origin, scale)
    return {
        "bounds": (int(origin[0]), int(origin[1]), int(image.width), int(image.height)),
        "by_scale": by_scale,
    }


def _same_spot(a, b):
    """两行是否指向屏幕上同一处文字（中心点互相落在对方外框内）。"""
    return abs(a["cy"] - b["cy"]) <= max(a["h"], b["h"]) and abs(a["cx"] - b["cx"]) <= max(a["w"], b["w"])


def cluster_lines(lines):
    """把多个倍数的识别行按屏幕位置归堆。纯函数。返回 [[行...], ...]（每堆一个位置）。"""
    groups = []
    for line in lines or []:
        line = dict(line)
        for group in groups:
            if _same_spot(group[0], line):
                group.append(line)
                break
        else:
            groups.append([line])
    return groups


def match_clustered(lines, target, min_score=MIN_SCORE):
    """在「已按位置归堆」的识别行里找目标。与 match_target 同形，另带 votes。

    每个位置取各倍数读数里的最高分：只差一个字的长群名相似度天然约 0.92，
    某个倍数把无关的字认错不该让它和真正的目标行打成平手；
    只有当目标行在所有倍数里都带着错字、与竞争行分数持平（差 ≤ AMBIGUOUS_GAP）时才判歧义。
    votes = 该位置读数里达到 min_score 的个数。
    """
    scored = []
    for group in cluster_lines(lines):
        best = max(group, key=lambda line: score_pair(target, line["text"]))
        score = score_pair(target, best["text"])
        votes = sum(1 for line in group if score_pair(target, line["text"]) >= min_score)
        if score >= MIN_REPORT_SCORE:
            item = dict(best)
            item["score"] = round(score, 4)
            item["votes"] = votes
            item["readings"] = [line["text"] for line in group]
            scored.append(item)
    scored.sort(key=lambda item: (-item["score"], item["cy"], item["cx"]))
    candidates = scored[:MAX_CANDIDATES]
    best = candidates[0] if candidates else None
    ambiguous = False
    if best is not None:
        for other in candidates[1:]:
            if other["score"] >= min_score and best["score"] - other["score"] <= AMBIGUOUS_GAP:
                ambiguous = True
                break
    strong = best is not None and (best["votes"] >= MIN_VOTES or best["score"] >= 1.0)
    found = bool(strong and best["score"] >= min_score and not ambiguous)
    return {
        "found": found,
        "ambiguous": bool(ambiguous),
        "score": best["score"] if best else 0.0,
        "votes": best["votes"] if best else 0,
        "best": best,
        "candidates": candidates,
    }


def locate(scan_result, target, region=None, exclude=None, min_score=MIN_SCORE):
    """在多倍数扫描结果里找目标：合并各倍数的行 → 区域筛选 → 按位置归堆比较。

    region   只在这个屏幕坐标矩形里找（None 为整张截图）
    exclude  剔除中心点落在这些矩形里的行（如搜索输入框自身显示的文字）
    """
    merged = []
    for _scale, lines in sorted((scan_result.get("by_scale") or {}).items()):
        merged.extend(exclude_rects(region_filter(lines, region), exclude))
    return match_clustered(merged, target, min_score=min_score)


def relative_region(bounds, part):
    """按截图区相对位置取子区域（屏幕坐标）。

    top           上部 18%（会话标题所在带）
    left-top      左上 45% 宽 × 30% 高（搜索框所在区域）
    chat-list     左侧会话列表列：左边 38% 宽、搜索框以下（y 从 12% 起）到底部。
                  微信这类自绘 IM 的会话名只在左列出现；聊天正文里也会反复出现同一名字，
                  把查找范围锁在这一列，才能避免「整窗同名判歧义」。
    search-result 搜索态下的结果列：与 chat-list 同一矩形（微信搜索通常是把左侧
                  会话列表原地替换成搜索结果，不是另开一层）。两者坐标目前相同，
                  分开命名是为了日后两者渲染位置被证实不同时能独立调整，不用
                  回头改调用方传的区域名。
    full          整个截图区
    """
    x, y, w, h = bounds
    if part == "top":
        return (x, y, w, max(1, int(h * 0.18)))
    if part == "left-top":
        return (x, y, max(1, int(w * 0.45)), max(1, int(h * 0.30)))
    if part in ("chat-list", "search-result"):
        top = y + max(1, int(h * 0.12))
        return (x, top, max(1, int(w * 0.38)), max(1, h - (top - y)))
    if part in (None, "", "full"):
        return None
    raise ScreenTextError("不认识的区域名称")
