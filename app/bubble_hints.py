"""气泡内容源：给桌宠"想说的话"提供四种候选。

四个 provider 都是**纯逻辑 + 依赖注入**，任何失败都返回 None（宁可不说，不要弹错误）：

1. `system_status_hint`  — 本地系统状态（内存/磁盘），零网络零成本
2. `time_greeting_hint`  — 时段问候 + 日程提醒
3. `news_hint`           — 联网热榜标题（Bing 免 Key，失败静默降级）
4. `ai_suggestion_hint`  — AI 生成一句个性化建议（花 API 额度，默认关）

每个 provider 返回 `Hint(kind, text, action)` 或 None。`action` 是点击气泡时的
预填提示词；为空时点击只打开普通对话。

provider 之间互不依赖，调度器按配置顺序挑第一个能出话的。
"""
import random
import time
from dataclasses import dataclass

# 气泡文字硬上限：超过就不说，避免撑爆气泡。
# 气泡限宽约 20~24 个汉字一行、最多 3 行，所以 60 字是安全上界。
MAX_TEXT_CHARS = 60

# 把太长的句子裁到一句话（在标点处断开），保留完整语义。
_SENTENCE_ENDS = ("。", "！", "？", "；", ".", "!", "?", ";")


@dataclass(frozen=True)
class Hint:
    """一句话提示。kind 用于冷却去重，text 是气泡正文，action 是点击后的预填提示。"""
    kind: str
    text: str
    action: str = ""

    def __post_init__(self):
        # 数据本身要合法，避免空串气泡。
        if not str(self.text or "").strip():
            raise ValueError("Hint.text 不能为空")


def _clip(text, limit=MAX_TEXT_CHARS):
    """把文本收拾成适合气泡的一行：去多余空白，超长在标点处截断。

    返回值保证长度 <= limit（含省略号），气泡布局按这个上界算宽度。
    """
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    head = text[:limit]
    # 尽量在标点处断开，读起来自然一些。
    cut = max(head.rfind(ch) for ch in _SENTENCE_ENDS)
    if cut >= limit // 2:
        return head[: cut + 1]
    # 没有合适标点：留一格给省略号，别让结果比上界多一个字。
    return head[: limit - 1].rstrip() + "…"


# ---------------- 1. 本地系统状态 ----------------

# 内存占用分档：只有真的偏高才开口，正常时不打扰。
MEMORY_WARN_PERCENT = 85
MEMORY_TIGHT_PERCENT = 78
DISK_WARN_FREE_GB = 8.0


def system_status_hint(memory_reader, disk_reader=None, rng=None):
    """内存/磁盘偏紧时提一句。都正常返回 None（不打扰）。"""
    rng = rng or random
    try:
        mem = memory_reader() or {}
    except Exception:
        return None
    percent = mem.get("percent") if isinstance(mem, dict) else None
    if percent is not None:
        try:
            percent = float(percent)
        except (TypeError, ValueError):
            percent = None
    if percent is not None and percent >= MEMORY_WARN_PERCENT:
        lines = [
            "内存占到 {p:.0f}% 了，要不要我列一下谁在吃内存？",
            "内存有点紧（{p:.0f}%），顺手清一清？",
        ]
        return Hint(
            "system",
            _clip(rng.choice(lines).format(p=percent)),
            "帮我看看现在是什么程序在占内存，给出可以关掉的建议",
        )

    # 磁盘：只看固定盘里剩余最少的那个。
    if disk_reader is not None:
        try:
            disks = disk_reader() or []
        except Exception:
            disks = []
        tight = []
        for item in disks:
            try:
                drive, _pct, used_gb, total_gb = item
                free_gb = max(0.0, float(total_gb) - float(used_gb))
            except Exception:
                continue
            if free_gb <= DISK_WARN_FREE_GB:
                tight.append((str(drive).rstrip("\\"), free_gb))
        if tight:
            drive, free_gb = min(tight, key=lambda pair: pair[1])
            return Hint(
                "system",
                _clip(f"{drive} 盘只剩 {free_gb:.1f} GB，要看看哪些大文件能清吗？"),
                f"帮我看看 {drive} 盘里最大的文件有哪些，列出可以清理的",
            )

    if percent is not None and percent >= MEMORY_TIGHT_PERCENT:
        return Hint("system", _clip(f"内存 {percent:.0f}%，还在安全区，我盯着。"))
    return None


# ---------------- 2. 时段问候 + 日程 ----------------


def greeting_for_hour(hour):
    """按时段给问候语。深夜单独处理（提醒休息，不说"早上好"）。"""
    hour = int(hour) % 24
    if 5 <= hour < 9:
        return "早，今天想做点什么？"
    if 9 <= hour < 12:
        return "上午好，需要我搭把手吗？"
    if 12 <= hour < 14:
        return "中午了，记得吃口饭再干活。"
    if 14 <= hour < 18:
        return "下午好，还有哪件事卡着？"
    if 18 <= hour < 22:
        return "晚上了，今天还顺利吗？"
    if 22 <= hour < 24:
        return "夜深了，早点收工吧。"
    return "这个点还没睡？我不吵你，需要就喊我。"


def time_greeting_hint(now=None, event_reader=None, rng=None):
    """时段问候；日程源可用时优先播报今天的日程。"""
    rng = rng or random
    stamp = time.time() if now is None else now
    local = time.localtime(stamp)
    greeting = greeting_for_hour(local.tm_hour)

    # 日程优先：有今天就有的日程就先说日程，问候作兜底。
    if event_reader is not None:
        try:
            events = event_reader() or []
        except Exception:
            events = []
        today = time.strftime("%m-%d", local)
        todays = []
        for item in events:
            text = ""
            if isinstance(item, dict):
                text = str(item.get("summary") or item.get("title") or "")
                start = str(item.get("start") or item.get("start_time") or "")
                if start and today not in start.replace("-", "-"):
                    continue
            elif isinstance(item, (list, tuple)) and item:
                text = str(item[0] or "")
            else:
                text = str(item or "")
            text = text.strip()
            if text:
                todays.append(text)
        if todays:
            if len(todays) == 1:
                return Hint(
                    "schedule",
                    _clip(f"今天有一件事：{todays[0]}"),
                    "帮我看看今天的日程安排，提醒我该准备什么",
                )
            return Hint(
                "schedule",
                _clip(f"今天有 {len(todays)} 件事，第一件是「{todays[0]}」"),
                "帮我看看今天的日程安排，提醒我该准备什么",
            )

    return Hint("greeting", _clip(greeting), "")


# ---------------- 3. 联网热榜 ----------------


def news_hint(search, query, seen_titles=None, max_items=3):
    """联网检索一条资讯标题。失败/无结果返回 None。

    `search` 是注入的检索函数（生产用 web_tools.search），返回
    {"ok": bool, "results": [{"title": ...}, ...]}。
    `seen_titles` 是已播报过的标题集合，避免重复。
    """
    query = str(query or "").strip()
    if not query or search is None:
        return None
    try:
        result = search(query) or {}
    except Exception:
        return None
    if not isinstance(result, dict) or not result.get("ok"):
        return None
    results = result.get("results") or []
    seen = seen_titles or set()
    picked = None
    for item in results[: max(1, int(max_items)) * 2]:
        title = ""
        if isinstance(item, dict):
            title = str(item.get("title") or "")
        else:
            title = str(item or "")
        title = " ".join(title.split())
        if len(title) < 6:
            continue
        if title in seen:
            continue
        picked = title
        break
    if not picked:
        return None
    return Hint(
        "news",
        _clip(f"看到一条：{picked}"),
        f"帮我讲讲这条新闻：{picked}",
    )


# ---------------- 4. AI 生成建议 ----------------

AI_SUGGESTION_PROMPT = (
    "你是桌面宠物，要主动跟主人说一句有用的话。"
    "规则：只输出一句话，不超过 30 个汉字，不要寒暄、不要解释、不要引号。"
    "内容基于下面这份本机状态，给一条具体可执行的建议；没有值得说的就输出 NONE。"
)


def ai_suggestion_hint(caller, context, seen=None):
    """调模型生成一句建议。`caller(prompt) -> str` 由调用方注入，便于测试与失败降级。

    返回 None 的情况：调用失败、模型说 NONE、内容太短或重复。
    """
    if caller is None:
        return None
    context = " ".join(str(context or "").split())[:400]
    try:
        reply = caller(AI_SUGGESTION_PROMPT + "\n\n[本机状态] " + context)
    except Exception:
        return None
    text = " ".join(str(reply or "").split())
    if not text or text.upper().strip(".").strip() == "NONE":
        return None
    if text in (seen or set()):
        return None
    if len(text) < 4:
        return None
    return Hint("ai", _clip(text), "")
