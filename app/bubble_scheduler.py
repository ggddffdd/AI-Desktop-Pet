"""气泡调度器：决定"什么时候开口、说什么"，然后 emit 给窗口层显示。

分层边界（重要）：
- `proactive.py` 是**事件驱动**的，代码里写死"不设定时器、不后台轮询"。那边的口子
  留给"用户做完某件事"的即时反馈。
- 本模块是**定时轮询**的（默认 5 分钟醒一次），因为"偶尔主动给点新资讯"本质就是
  定时检查。两者语义不同，所以独立成文件，不去改 proactive 的边界。

闸门顺序（从便宜到贵，任一不过就立刻 return）：
  1. enabled        总开关，默认关
  2. quiet（外部）   全屏应用 / 用户手动静音
  3. IdleGate       fullscreen → quiet_hours → idle_unknown → busy → idle
  4. 小时配额        一小时内最多 N 条
  5. 同 kind 冷却    同一个来源不连续刷
过了全部闸门才去问 provider（联网/AI 这类有成本的动作永远放在最后）。

所有 provider、时钟、空闲读取都可注入，方便单测；任何失败都静默降级为"这条不说"，
绝不因为一个 provider 崩了就让整个功能报错。
"""
import time

from PySide6.QtCore import QObject, QSettings, QTimer, Signal

from . import bubble_hints, environment
from .bubble_hints import Hint
from .idle_gate import IdleGate, read_idle_seconds

# 来源顺序：便宜的在前，花钱的在后。配置里可用 bubble.sources 覆盖。
DEFAULT_SOURCES = ("system", "greeting", "news", "ai")

DEFAULTS = {
    "enabled": False,              # 主动说话默认关，要用户在设置里打开
    "check_interval_seconds": 300,  # 5 分钟醒一次
    "hourly_limit": 1,             # 一小时最多 1 条（严格模式）
    "kind_cooldown_minutes": 180,  # 同来源 3 小时内不重复
    "idle_seconds": 600,           # 空闲满 10 分钟才开口
    "quiet_start": "23:00",
    "quiet_end": "08:00",
    "news_query": "今日热点新闻",
    "ai_enabled": False,           # AI 建议要花额度，默认关
}

# 各来源对应的 Hint.kind，用于冷却记账。
_KIND_OF_SOURCE = {
    "system": "system",
    "greeting": "greeting",
    "schedule": "schedule",
    "news": "news",
    "ai": "ai",
}

# 只有"产出 kind 与来源名一一对应"的来源才能预先查冷却。
# greeting 这一项可能产出 greeting 也可能产出 schedule，预检会误杀，所以留到拿到 Hint 再判。
_PREDICTABLE_KIND = {"system": "system", "news": "news", "ai": "ai"}


def _as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on", "是", "开")


def _as_int(value, default, low=None, high=None):
    try:
        out = int(float(value))
    except (TypeError, ValueError):
        out = default
    if low is not None:
        out = max(low, out)
    if high is not None:
        out = min(high, out)
    return out


def _as_str(value, default=""):
    text = str(value or "").strip()
    return text or default


class BubbleScheduler(QObject):
    """定时检查 + 多闸门 + 多来源，最终 emit 一条 Hint 给窗口层。"""

    # text, action（action 为空表示点击只打开普通对话）
    hint_ready = Signal(str, str)

    def __init__(
        self,
        config=None,
        parent=None,
        idle_gate=None,
        memory_reader=None,
        disk_reader=None,
        event_reader=None,
        search=None,
        ai_caller=None,
        clock=time.time,
        settings=None,
        rng=None,
    ):
        super().__init__(parent)
        self.clock = clock
        self.settings = settings or QSettings("AI Desktop Pet", "Xiaoban")
        self.rng = rng
        self.memory_reader = memory_reader or environment.memory_usage
        self.disk_reader = disk_reader or environment.disk_info
        self.event_reader = event_reader
        self.search = search
        self.ai_caller = ai_caller
        self.idle_gate = idle_gate or IdleGate(config=config, clock=clock)
        self.quiet = False
        self._config = dict(DEFAULTS)
        self._sources = tuple(DEFAULT_SOURCES)
        self._seen_news = set()
        self._seen_ai = set()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_once)
        self.apply_config(config)

    # ---------------- 配置 ----------------
    def _bubble_config(self, config):
        if not isinstance(config, dict):
            return {}
        raw = config.get("bubble")
        return raw if isinstance(raw, dict) else {}

    def apply_config(self, config):
        """就地合并配置；不重建 timer，只调间隔与开关。"""
        raw = self._bubble_config(config)
        merged = dict(DEFAULTS)
        merged["enabled"] = _as_bool(raw.get("enabled"), DEFAULTS["enabled"])
        merged["check_interval_seconds"] = _as_int(
            raw.get("check_interval_seconds"), DEFAULTS["check_interval_seconds"], low=30, high=3600
        )
        merged["hourly_limit"] = _as_int(
            raw.get("hourly_limit"), DEFAULTS["hourly_limit"], low=0, high=20
        )
        merged["kind_cooldown_minutes"] = _as_int(
            raw.get("kind_cooldown_minutes"), DEFAULTS["kind_cooldown_minutes"], low=0, high=1440
        )
        merged["news_query"] = _as_str(raw.get("news_query"), DEFAULTS["news_query"])
        merged["ai_enabled"] = _as_bool(raw.get("ai_enabled"), DEFAULTS["ai_enabled"])
        self._config = merged
        # IdleGate 自己管 idle_seconds / quiet_*，同一份 bubble 段喂给它。
        self.idle_gate.update_config(raw)
        # 来源顺序：只接受已知项，未知项丢弃，避免配置写错就全线哑掉。
        sources = raw.get("sources")
        if isinstance(sources, (list, tuple)):
            picked = tuple(
                str(item).strip().lower()
                for item in sources
                if str(item).strip().lower() in _KIND_OF_SOURCE
            )
            self._sources = picked or tuple(DEFAULT_SOURCES)
        else:
            self._sources = tuple(DEFAULT_SOURCES)
        self.timer.setInterval(merged["check_interval_seconds"] * 1000)
        if merged["enabled"]:
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()

    def config(self):
        return dict(self._config)

    def sources(self):
        return tuple(self._sources)

    # ---------------- 生命周期 ----------------
    def start(self):
        if not self._config["enabled"]:
            return
        if not self.timer.isActive():
            self.timer.start()

    def stop(self):
        self.timer.stop()

    def set_quiet(self, quiet):
        """全屏应用时静音；与 reminders 共用 fullscreen_watcher 的信号。"""
        self.quiet = bool(quiet)

    def is_running(self):
        return self.timer.isActive()

    # ---------------- 持久化 ----------------
    def _last(self, kind):
        try:
            return float(self.settings.value("bubble/last_" + kind, 0) or 0)
        except Exception:
            return 0.0

    def _mark(self, kind, now):
        try:
            self.settings.setValue("bubble/last_" + kind, float(now))
        except Exception:
            pass

    def _recent_fires(self, now, window=3600):
        """最近 window 秒内一共说了几条。用固定槽位记录，读时过滤。"""
        try:
            raw = self.settings.value("bubble/recent", [])
        except Exception:
            return []
        if not isinstance(raw, (list, tuple)):
            raw = [raw]
        out = []
        for item in raw:
            try:
                stamp = float(item)
            except (TypeError, ValueError):
                continue
            if now - stamp < window:
                out.append(stamp)
        return out

    def _record_fire(self, now):
        recent = self._recent_fires(now) + [float(now)]
        try:
            self.settings.setValue("bubble/recent", recent[-40:])
        except Exception:
            pass

    # ---------------- 闸门 ----------------
    def gate(self, now=None, fullscreen=None):
        """返回 (allowed, reason)。reason 永远非空，方便日志与单测断言。"""
        if not self._config["enabled"]:
            return False, "disabled"
        if self.quiet:
            return False, "quiet"
        allowed, reason = self.idle_gate.evaluate(now=now, fullscreen=bool(fullscreen))
        if not allowed:
            return False, reason
        limit = self._config["hourly_limit"]
        if limit > 0 and len(self._recent_fires(float(now or self.clock()))) >= limit:
            return False, "hourly_limit"
        return True, "ok"

    def _kind_ready(self, kind, now):
        cooldown = self._config["kind_cooldown_minutes"] * 60
        if cooldown <= 0:
            return True
        last = self._last(kind)
        return (not last) or (now - last >= cooldown)

    # ---------------- 出话 ----------------
    def _collect_from(self, source, now):
        """问单个来源要一句话；失败或无话可说返回 None。"""
        if source == "system":
            try:
                return bubble_hints.system_status_hint(
                    self.memory_reader, self.disk_reader, rng=self.rng
                )
            except Exception:
                return None
        if source == "greeting":
            try:
                return bubble_hints.time_greeting_hint(
                    now=now, event_reader=self.event_reader, rng=self.rng
                )
            except Exception:
                return None
        if source == "news":
            if self.search is None:
                return None
            try:
                hint = bubble_hints.news_hint(
                    self.search, self._config["news_query"], seen_titles=self._seen_news
                )
            except Exception:
                return None
            if hint is not None:
                self._seen_news.add(hint.text)
            return hint
        if source == "ai":
            if not self._config["ai_enabled"] or self.ai_caller is None:
                return None
            try:
                context = self._ai_context()
            except Exception:
                context = ""
            try:
                hint = bubble_hints.ai_suggestion_hint(
                    self.ai_caller, context, seen=self._seen_ai
                )
            except Exception:
                return None
            if hint is not None:
                self._seen_ai.add(hint.text)
            return hint
        return None

    def _ai_context(self):
        """给模型看的本机状态摘要（不含任何隐私内容）。"""
        parts = []
        try:
            mem = self.memory_reader() or {}
            if isinstance(mem, dict) and mem.get("percent") is not None:
                parts.append(
                    f"内存占用 {mem['percent']}%，"
                    f"已用 {mem.get('used_gb', '?')}/{mem.get('total_gb', '?')} GB"
                )
        except Exception:
            pass
        try:
            uptime = environment.uptime()
            if uptime:
                parts.append(f"开机 {uptime}")
        except Exception:
            pass
        local = time.localtime(self.clock())
        parts.append(f"当前时间 {local.tm_hour:02d}:{local.tm_min:02d}")
        return "；".join(parts)

    def pick_hint(self, now=None, fullscreen=None):
        """挑一条能说的。全部来源都没话就返回 (None, reason)。

        返回值第二项永远是便于排查的原因串，不弹东西。
        """
        stamp = float(self.clock() if now is None else now)
        allowed, reason = self.gate(now=stamp, fullscreen=fullscreen)
        if not allowed:
            return None, reason
        skip = []
        for source in self._sources:
            # 能确定产出 kind 的来源先预检冷却，省掉白跑 provider（联网/模型调用最贵）。
            predicted = _PREDICTABLE_KIND.get(source)
            if predicted and not self._kind_ready(predicted, stamp):
                skip.append(source + ":cooldown")
                continue
            hint = self._collect_from(source, stamp)
            if hint is None:
                skip.append(source + ":empty")
                continue
            # 拿到真实 kind 再复查一次：greeting 可能变 schedule，两者冷却独立。
            if not self._kind_ready(hint.kind, stamp):
                skip.append(source + ":cooldown")
                continue
            return hint, "ok"
        return None, ("skipped(" + ",".join(skip) + ")" if skip else "no_source")

    def check_once(self, fullscreen=None):
        """timer 回调：挑一条并 emit。返回发出的 Hint 或 None。"""
        hint, reason = self.pick_hint(fullscreen=fullscreen)
        if hint is None:
            return None
        now = float(self.clock())
        self._mark(hint.kind, now)
        self._record_fire(now)
        try:
            self.hint_ready.emit(hint.text, hint.action or "")
        except Exception:
            return None
        return hint


__all__ = ["BubbleScheduler", "DEFAULT_SOURCES", "DEFAULTS", "Hint"]
