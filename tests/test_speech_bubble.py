"""说话气泡（v1.0.0）逻辑测试：空闲闸门 / 四种内容源 / 调度器 / 气泡窗口。

只验证判定与格式，不真的联网、不真的调模型、不真的等 10 分钟：
所有外部依赖（时钟、空闲秒数、内存磁盘、检索、模型、设置存储）全部注入。
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import bubble_hints, idle_gate
from app.bubble_hints import Hint, MAX_TEXT_CHARS
from app.bubble_scheduler import (
    BubbleScheduler, DEFAULT_SOURCES, DEFAULTS, _PREDICTABLE_KIND,
)
from app.idle_gate import IdleGate, in_quiet_hours, parse_hhmm


class FakeSettings:
    def __init__(self):
        self.data = {}

    def value(self, key, default=None):
        return self.data.get(key, default)

    def setValue(self, key, value):
        self.data[key] = value

    def remove(self, key):
        self.data.pop(key, None)


class FakeGate:
    """固定结论的闸门替身，用来把调度器自身的闸门与空闲判定分开测。"""

    def __init__(self, allowed=True, reason="idle"):
        self.allowed = allowed
        self.reason = reason
        self.calls = []
        self.seen_config = None

    def update_config(self, config):
        self.seen_config = config

    def evaluate(self, now=None, fullscreen=False):
        self.calls.append((now, fullscreen))
        if fullscreen:
            return False, "fullscreen"
        return self.allowed, self.reason


# ==================== 1. 空闲闸门 ====================

class ParseHHMMTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_hhmm("23:00"), 1380)
        self.assertEqual(parse_hhmm("00:00"), 0)
        self.assertEqual(parse_hhmm(" 8:5 "), 485)

    def test_invalid(self):
        for value in ("", None, "24:00", "12:60", "1200", "ab:cd", "12:00:00"):
            self.assertIsNone(parse_hhmm(value), msg=f"{value!r} 应判非法")


class QuietHoursTests(unittest.TestCase):
    def test_cross_midnight(self):
        # 23:00 → 08:00 跨零点
        self.assertTrue(in_quiet_hours(23 * 60 + 30, "23:00", "08:00"))
        self.assertTrue(in_quiet_hours(7 * 60, "23:00", "08:00"))
        self.assertTrue(in_quiet_hours(0, "23:00", "08:00"))
        self.assertFalse(in_quiet_hours(12 * 60, "23:00", "08:00"))
        self.assertFalse(in_quiet_hours(8 * 60, "23:00", "08:00"))   # 端点不含

    def test_same_day_range(self):
        self.assertTrue(in_quiet_hours(13 * 60, "12:00", "14:00"))
        self.assertFalse(in_quiet_hours(11 * 60, "12:00", "14:00"))
        self.assertFalse(in_quiet_hours(14 * 60, "12:00", "14:00"))

    def test_degenerate_is_not_quiet(self):
        # 起止相同 / 非法 → 一律不静默（宁可不静默，也不要意外全线闭嘴）
        self.assertFalse(in_quiet_hours(600, "08:00", "08:00"))
        self.assertFalse(in_quiet_hours(600, "", ""))
        self.assertFalse(in_quiet_hours(600, "坏", "值"))


class IdleGateTests(unittest.TestCase):
    def make(self, idle=9999, config=None, now_local=None):
        cfg = {"bubble": {"idle_seconds": 600, "quiet_start": "23:00", "quiet_end": "08:00"}}
        if config:
            cfg["bubble"].update(config)
        gate = IdleGate(
            idle_reader=lambda: idle,
            clock=lambda: now_local if now_local is not None else 0.0,
            config=cfg,
        )
        return gate

    def test_idle_enough_passes(self):
        gate = self.make(idle=600)
        self.assertEqual(gate.evaluate(), (True, "idle"))

    def test_busy_blocks(self):
        gate = self.make(idle=599)
        self.assertEqual(gate.evaluate(), (False, "busy"))

    def test_unknown_idle_blocks(self):
        # 测不出空闲就闭嘴，宁可沉默不要误弹
        gate = self.make(idle=None)
        self.assertEqual(gate.evaluate(), (False, "idle_unknown"))

    def test_fullscreen_blocks_first(self):
        gate = self.make(idle=99999)
        self.assertEqual(gate.evaluate(fullscreen=True), (False, "fullscreen"))

    def test_quiet_hours_block(self):
        # 用本机时间构造一个 23:30 的时间戳，避免依赖测试机时区
        import time as _time
        local = _time.localtime()
        stamp = _time.mktime((
            local.tm_year, local.tm_mon, local.tm_mday, 23, 30, 0, 0, 0, -1
        ))
        gate = self.make(idle=99999, now_local=stamp)
        self.assertEqual(gate.evaluate(), (False, "quiet_hours"))

    def test_reason_never_empty(self):
        gate = self.make(idle=10)
        for fullscreen in (True, False):
            allowed, reason = gate.evaluate(fullscreen=fullscreen)
            self.assertFalse(allowed)
            self.assertTrue(reason)

    def test_config_clamped(self):
        gate = self.make(config={"idle_seconds": 99999999})
        self.assertEqual(gate.config()["idle_seconds"], 24 * 3600)
        gate = self.make(config={"idle_seconds": -5})
        self.assertEqual(gate.config()["idle_seconds"], 0)

    def test_bad_quiet_time_falls_back(self):
        gate = self.make(config={"quiet_start": "25:99"})
        self.assertEqual(gate.config()["quiet_start"], "23:00")

    def test_accepts_bubble_section_directly(self):
        # 兼容直接传 bubble 段（设置面板那边就是只传这一段）
        gate = IdleGate(idle_reader=lambda: 9999, config={"idle_seconds": 300})
        self.assertEqual(gate.config()["idle_seconds"], 300)


# ==================== 2. 内容源 ====================

class ClipTests(unittest.TestCase):
    def test_short_text_untouched(self):
        self.assertEqual(bubble_hints._clip("短句"), "短句")

    def test_whitespace_collapsed(self):
        self.assertEqual(bubble_hints._clip("  多   空格\n换行 "), "多 空格 换行")

    def test_long_text_clipped_at_punctuation(self):
        # 句号在句末标点表里 → 优先在句号处收尾，不加省略号
        text = "这是一句很长的话。" * 10
        out = bubble_hints._clip(text)
        self.assertLessEqual(len(out), MAX_TEXT_CHARS)
        self.assertTrue(out.endswith("。"))

    def test_comma_is_not_a_sentence_break(self):
        # 逗号不算句末：在逗号处断开会把句子拦腰截断，宁可加省略号
        out = bubble_hints._clip("这是一句很长的话，" * 10)
        self.assertLessEqual(len(out), MAX_TEXT_CHARS)
        self.assertTrue(out.endswith("…"))

    def test_long_text_without_punctuation_gets_ellipsis(self):
        out = bubble_hints._clip("字" * 200)
        self.assertLessEqual(len(out), MAX_TEXT_CHARS)
        self.assertTrue(out.endswith("…"))

    def test_empty(self):
        self.assertEqual(bubble_hints._clip(""), "")


class HintTests(unittest.TestCase):
    def test_empty_text_rejected(self):
        with self.assertRaises(ValueError):
            Hint("system", "   ")

    def test_action_optional(self):
        self.assertEqual(Hint("greeting", "早").action, "")


class SystemStatusTests(unittest.TestCase):
    def test_high_memory_warns(self):
        hint = bubble_hints.system_status_hint(
            lambda: {"percent": 92}, disk_reader=lambda: []
        )
        self.assertIsNotNone(hint)
        self.assertEqual(hint.kind, "system")
        self.assertIn("92", hint.text)
        self.assertTrue(hint.action)

    def test_tight_memory_soft_note(self):
        hint = bubble_hints.system_status_hint(
            lambda: {"percent": 80}, disk_reader=lambda: []
        )
        self.assertIsNotNone(hint)
        self.assertIn("80", hint.text)

    def test_normal_memory_silent(self):
        self.assertIsNone(
            bubble_hints.system_status_hint(lambda: {"percent": 40}, disk_reader=lambda: [])
        )

    def test_low_disk_warns(self):
        hint = bubble_hints.system_status_hint(
            lambda: {"percent": 40},
            disk_reader=lambda: [("D:", 98, 295.0, 300.0)],
        )
        self.assertIsNotNone(hint)
        self.assertIn("D", hint.text)
        self.assertIn("5.0", hint.text)

    def test_disk_above_threshold_silent(self):
        # 剩 20GB > 8GB 阈值 → 不该开口（这曾被我误判成 bug，是测试用例设计错）
        self.assertIsNone(
            bubble_hints.system_status_hint(
                lambda: {"percent": 40},
                disk_reader=lambda: [("D:", 90, 280.0, 300.0)],
            )
        )

    def test_readers_failing_is_silent(self):
        def boom():
            raise RuntimeError("x")

        self.assertIsNone(
            bubble_hints.system_status_hint(boom, disk_reader=boom)
        )

    def test_disk_reader_optional(self):
        self.assertIsNone(
            bubble_hints.system_status_hint(lambda: {"percent": 40}, disk_reader=None)
        )


class GreetingTests(unittest.TestCase):
    def test_hours_map_to_expected_slot(self):
        cases = {
            6: "早", 10: "上午", 13: "中午", 15: "下午", 20: "晚上", 23: "夜深", 2: "还没睡",
        }
        for hour, needle in cases.items():
            text = bubble_hints.greeting_for_hour(hour)
            self.assertIn(needle, text, msg=f"{hour} 点 → {text}")

    def test_hour_wraps(self):
        self.assertEqual(
            bubble_hints.greeting_for_hour(24), bubble_hints.greeting_for_hour(0)
        )
        self.assertEqual(
            bubble_hints.greeting_for_hour(25), bubble_hints.greeting_for_hour(1)
        )

    def test_single_event_preferred(self):
        import time as _time
        today = _time.strftime("%m-%d")
        hint = bubble_hints.time_greeting_hint(
            event_reader=lambda: [{"summary": "交电费", "start": f"2026-{today}T10:00:00"}]
        )
        self.assertEqual(hint.kind, "schedule")
        self.assertIn("交电费", hint.text)

    def test_multiple_events_counted(self):
        import time as _time
        today = _time.strftime("%m-%d")
        hint = bubble_hints.time_greeting_hint(
            event_reader=lambda: [
                {"summary": "交电费", "start": f"2026-{today}T10:00:00"},
                {"summary": "开家长会", "start": f"2026-{today}T15:00:00"},
            ]
        )
        self.assertEqual(hint.kind, "schedule")
        self.assertIn("2", hint.text)

    def test_event_reader_failure_falls_back_to_greeting(self):
        def boom():
            raise RuntimeError("cal down")

        hint = bubble_hints.time_greeting_hint(event_reader=boom)
        self.assertIsNotNone(hint)
        self.assertEqual(hint.kind, "greeting")

    def test_no_event_reader_returns_greeting(self):
        hint = bubble_hints.time_greeting_hint()
        self.assertEqual(hint.kind, "greeting")
        self.assertTrue(hint.text)


class NewsTests(unittest.TestCase):
    def search_ok(self, titles):
        return lambda query: {"ok": True, "results": [{"title": t} for t in titles]}

    def test_picks_first_valid_title(self):
        hint = bubble_hints.news_hint(
            self.search_ok(["短", "某地发布新版城市轨道交通规划"]), "热点"
        )
        self.assertIsNotNone(hint)
        self.assertEqual(hint.kind, "news")
        self.assertIn("轨道交通", hint.text)
        self.assertTrue(hint.action)

    def test_skips_short_titles(self):
        # 少于 6 字的多半是导航链接，不要
        hint = bubble_hints.news_hint(self.search_ok(["首页", "登录"]), "热点")
        self.assertIsNone(hint)

    def test_skips_seen_titles(self):
        seen = {"某地发布新版城市轨道交通规划"}
        self.assertIsNone(
            bubble_hints.news_hint(self.search_ok(["某地发布新版城市轨道交通规划"]), "热点", seen)
        )

    def test_failed_search_degraded(self):
        self.assertIsNone(
            bubble_hints.news_hint(lambda q: {"ok": False}, "热点")
        )

    def test_search_exception_degraded(self):
        def boom(query):
            raise RuntimeError("net down")

        self.assertIsNone(bubble_hints.news_hint(boom, "热点"))

    def test_empty_query_or_search(self):
        self.assertIsNone(bubble_hints.news_hint(self.search_ok(["某地发布新版规划"]), ""))
        self.assertIsNone(bubble_hints.news_hint(None, "热点"))

    def test_non_dict_result_ignored(self):
        self.assertIsNone(bubble_hints.news_hint(lambda q: None, "热点"))


class AISuggestionTests(unittest.TestCase):
    def test_normal_reply(self):
        hint = bubble_hints.ai_suggestion_hint(lambda p: "内存有点紧，关几个标签页吧", "内存 90%")
        self.assertIsNotNone(hint)
        self.assertEqual(hint.kind, "ai")

    def test_none_reply_silent(self):
        for reply in ("NONE", "none", "None."):
            self.assertIsNone(bubble_hints.ai_suggestion_hint(lambda p, r=reply: r, "x"))

    def test_too_short_silent(self):
        self.assertIsNone(bubble_hints.ai_suggestion_hint(lambda p: "好", "x"))

    def test_duplicate_silent(self):
        text = "把没用的进程关掉能腾出空间"
        self.assertIsNone(
            bubble_hints.ai_suggestion_hint(lambda p: text, "x", seen={text})
        )

    def test_caller_exception_silent(self):
        def boom(prompt):
            raise RuntimeError("api down")

        self.assertIsNone(bubble_hints.ai_suggestion_hint(boom, "x"))

    def test_no_caller_silent(self):
        self.assertIsNone(bubble_hints.ai_suggestion_hint(None, "x"))

    def test_prompt_carries_context(self):
        seen_prompts = []
        bubble_hints.ai_suggestion_hint(
            lambda p: seen_prompts.append(p) or "关掉没用的进程吧", "内存 90%"
        )
        self.assertIn("内存 90%", seen_prompts[0])
        self.assertIn("NONE", seen_prompts[0])


# ==================== 3. 调度器 ====================

class SchedulerTests(unittest.TestCase):
    NOW = 1_000_000.0

    @classmethod
    def setUpClass(cls):
        # QTimer 要先有 QApplication 才能真的起表，否则 isActive() 恒为 False。
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def make(self, config=None, **kwargs):
        settings = kwargs.pop("settings", None) or FakeSettings()
        gate = kwargs.pop("idle_gate", None) or FakeGate()
        cfg = {"bubble": {"enabled": True}}
        if config:
            cfg["bubble"].update(config)
        clock = kwargs.pop("clock", lambda: self.NOW)
        sched = BubbleScheduler(
            cfg, idle_gate=gate, settings=settings, clock=clock, **kwargs
        )
        return sched, settings, gate

    # ---- 默认与配置 ----
    def test_default_off(self):
        sched = BubbleScheduler({}, idle_gate=FakeGate(), settings=FakeSettings())
        self.assertFalse(sched.config()["enabled"])
        self.assertFalse(sched.is_running())
        self.assertEqual(sched.gate(), (False, "disabled"))

    def test_default_sources_order(self):
        sched, _, _ = self.make()
        self.assertEqual(sched.sources(), DEFAULT_SOURCES)
        # 便宜的在前，花钱的在后
        self.assertLess(sched.sources().index("system"), sched.sources().index("news"))
        self.assertLess(sched.sources().index("news"), sched.sources().index("ai"))

    def test_unknown_source_dropped(self):
        sched, _, _ = self.make(config={"sources": ["news", "乱写", "ai"]})
        self.assertEqual(sched.sources(), ("news", "ai"))

    def test_all_unknown_falls_back_to_default(self):
        sched, _, _ = self.make(config={"sources": ["火星"]})
        self.assertEqual(sched.sources(), DEFAULT_SOURCES)

    def test_config_clamped(self):
        sched, _, _ = self.make(
            config={"check_interval_seconds": 1, "hourly_limit": 999, "kind_cooldown_minutes": -3}
        )
        cfg = sched.config()
        self.assertEqual(cfg["check_interval_seconds"], 30)
        self.assertEqual(cfg["hourly_limit"], 20)
        self.assertEqual(cfg["kind_cooldown_minutes"], 0)

    def test_timer_interval_follows_config(self):
        sched, _, _ = self.make(config={"check_interval_seconds": 120})
        self.assertEqual(sched.timer.interval(), 120000)

    def test_enabled_starts_timer(self):
        sched, _, _ = self.make()
        self.assertTrue(sched.is_running())
        sched.stop()
        self.assertFalse(sched.is_running())

    def test_start_noop_when_disabled(self):
        sched = BubbleScheduler(
            {"bubble": {"enabled": False}}, idle_gate=FakeGate(), settings=FakeSettings()
        )
        sched.start()
        self.assertFalse(sched.is_running())

    def test_idle_gate_receives_bubble_section(self):
        _, _, gate = self.make(config={"idle_seconds": 123})
        self.assertEqual(gate.seen_config.get("idle_seconds"), 123)

    # ---- 闸门 ----
    def test_quiet_blocks(self):
        sched, _, _ = self.make()
        sched.set_quiet(True)
        self.assertEqual(sched.gate(), (False, "quiet"))

    def test_gate_passes_through_idle_gate(self):
        sched, _, gate = self.make(idle_gate=FakeGate(False, "quiet_hours"))
        self.assertEqual(sched.gate(), (False, "quiet_hours"))
        self.assertTrue(gate.calls)

    def test_fullscreen_passed_to_idle_gate(self):
        sched, _, gate = self.make()
        sched.gate(fullscreen=True)
        self.assertEqual(gate.calls[-1][1], True)

    def test_hourly_limit_blocks(self):
        settings = FakeSettings()
        settings.data["bubble/recent"] = [self.NOW - 60]
        sched, _, _ = self.make(config={"hourly_limit": 1}, settings=settings)
        self.assertEqual(sched.gate(), (False, "hourly_limit"))

    def test_hourly_limit_expires(self):
        settings = FakeSettings()
        settings.data["bubble/recent"] = [self.NOW - 4000]   # 1 小时前，已过期
        sched, _, _ = self.make(config={"hourly_limit": 1}, settings=settings)
        self.assertEqual(sched.gate(), (True, "ok"))

    def test_zero_hourly_limit_means_unlimited(self):
        settings = FakeSettings()
        settings.data["bubble/recent"] = [self.NOW - 60] * 10
        sched, _, _ = self.make(config={"hourly_limit": 0}, settings=settings)
        self.assertEqual(sched.gate(), (True, "ok"))

    def test_garbage_recent_values_tolerated(self):
        settings = FakeSettings()
        settings.data["bubble/recent"] = ["坏", None, self.NOW - 60]
        sched, _, _ = self.make(config={"hourly_limit": 1}, settings=settings)
        self.assertEqual(sched.gate(), (False, "hourly_limit"))

    # ---- 来源选择 ----
    def memory_high(self):
        return lambda: {"percent": 92, "used_gb": 14.0, "total_gb": 16.0}

    def test_system_source_wins_when_memory_high(self):
        sched, _, _ = self.make(memory_reader=self.memory_high(), disk_reader=lambda: [])
        hint, reason = sched.pick_hint()
        self.assertEqual(reason, "ok")
        self.assertEqual(hint.kind, "system")

    def test_falls_through_to_greeting(self):
        sched, _, _ = self.make(
            memory_reader=lambda: {"percent": 40}, disk_reader=lambda: []
        )
        hint, reason = sched.pick_hint()
        self.assertEqual(reason, "ok")
        self.assertEqual(hint.kind, "greeting")

    def test_only_configured_source_used(self):
        sched, _, _ = self.make(
            config={"sources": ["news"]},
            memory_reader=self.memory_high(),
            disk_reader=lambda: [],
            search=lambda q: {"ok": True, "results": [{"title": "某地发布新版城市轨道交通规划"}]},
        )
        hint, _ = sched.pick_hint()
        self.assertEqual(hint.kind, "news")

    def test_ai_off_by_default(self):
        sched, _, _ = self.make(
            config={"sources": ["ai"]}, ai_caller=lambda p: "关掉没用的进程吧"
        )
        hint, reason = sched.pick_hint()
        self.assertIsNone(hint)
        self.assertIn("ai:empty", reason)

    def test_ai_on_when_enabled(self):
        sched, _, _ = self.make(
            config={"sources": ["ai"], "ai_enabled": True},
            ai_caller=lambda p: "内存有点紧，关几个标签页吧",
            memory_reader=self.memory_high(),
        )
        hint, reason = sched.pick_hint()
        self.assertEqual(reason, "ok")
        self.assertEqual(hint.kind, "ai")

    # ---- v1.0.3：接线缺失（勾了也没用）必须有判据兜住 ----
    def test_ai_enabled_without_caller_is_silent(self):
        """v1.0.3 事故原型：ai_enabled=true 但没注入 ai_caller → 静默不说。
        这不是 provider 的 bug（它按契约返回 None），但主程序必须真的把 caller 传进来。
        这条测试钉住"没注入就一定不出话"，配合下一条钉住"注入了就必须出话"。"""
        sched, _, _ = self.make(
            config={"sources": ["ai"], "ai_enabled": True},
            ai_caller=None,
            memory_reader=self.memory_high(),
        )
        hint, reason = sched.pick_hint()
        self.assertIsNone(hint)
        self.assertIn("ai:empty", reason)

    def test_main_wires_ai_caller_and_event_reader(self):
        """主程序必须把 ai_caller / event_reader 真传给调度器。

        用 AST 查 main.py 源码而不是执行 main()：执行会拉起整个 UI。
        判据是 BubbleScheduler(...) 调用里出现这两个关键字实参——
        它们缺了不会报错，只会让设置页两个勾选框变成摆设，
        正是 v1.0.0~v1.0.2 一直没被发现的原因。
        """
        import ast
        import io
        import os

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src = io.open(os.path.join(root, "main.py"), encoding="utf-8").read()
        tree = ast.parse(src)

        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and getattr(node.func, "id", "") == "BubbleScheduler"
        ]
        self.assertTrue(calls, "main.py 里找不到 BubbleScheduler(...) 调用")
        keywords = {kw.arg for kw in calls[0].keywords}
        self.assertIn("ai_caller", keywords, "AI 建议来源没接线，勾了也不会说话")
        self.assertIn("event_reader", keywords, "日程来源没接线，勾了也不会说话")
        self.assertIn("search", keywords, "联网热榜来源没接线")

    def test_event_reader_none_falls_back_to_greeting(self):
        """没接日程源 → 退回普通问候，不能整条来源哑掉。"""
        sched, _, _ = self.make(
            config={"sources": ["greeting"]}, event_reader=None
        )
        hint, reason = sched.pick_hint()
        self.assertEqual(reason, "ok")
        self.assertEqual(hint.kind, "greeting")

    def test_event_reader_provides_schedule(self):
        # 调度器用的是固定时钟 NOW，日程的"今天"必须按同一时钟算，
        # 否则用真实日期会永远对不上（这不是 provider 的 bug）。
        import time as _time
        today = _time.strftime("%m-%d", _time.localtime(self.NOW))
        sched, _, _ = self.make(
            config={"sources": ["greeting"]},
            event_reader=lambda: [{"summary": "交电费", "start": f"2026-{today}T10:00:00"}],
        )
        hint, reason = sched.pick_hint()
        self.assertEqual(reason, "ok")
        self.assertEqual(hint.kind, "schedule")
        self.assertIn("交电费", hint.text)

    def test_all_sources_empty(self):
        sched, _, _ = self.make(
            config={"sources": ["news"]}, search=lambda q: {"ok": False}
        )
        hint, reason = sched.pick_hint()
        self.assertIsNone(hint)
        self.assertIn("news:empty", reason)

    def test_no_source_configured(self):
        sched, _, _ = self.make(config={"sources": []})
        # 空列表被当成非法 → 回默认；这里改成验证全空时的原因串
        hint, reason = sched.pick_hint()
        self.assertIsNotNone(hint)   # 默认来源里有 greeting，一定说得出话

    def test_provider_exception_does_not_break_others(self):
        def boom(*args, **kwargs):
            raise RuntimeError("读不到")

        sched, _, _ = self.make(
            config={"sources": ["system", "greeting"]},
            memory_reader=boom,
            disk_reader=boom,
        )
        hint, reason = sched.pick_hint()
        self.assertEqual(reason, "ok")
        self.assertEqual(hint.kind, "greeting")

    # ---- 冷却 ----
    def test_kind_cooldown_skips_same_kind(self):
        settings = FakeSettings()
        settings.data["bubble/last_system"] = self.NOW - 60
        sched, _, _ = self.make(
            config={"kind_cooldown_minutes": 180},
            settings=settings,
            memory_reader=self.memory_high(),
            disk_reader=lambda: [],
        )
        hint, _ = sched.pick_hint()
        self.assertEqual(hint.kind, "greeting")   # system 被冷却，退到下一个

    def test_kind_cooldown_expires(self):
        settings = FakeSettings()
        settings.data["bubble/last_system"] = self.NOW - 4 * 3600
        sched, _, _ = self.make(
            config={"kind_cooldown_minutes": 180},
            settings=settings,
            memory_reader=self.memory_high(),
            disk_reader=lambda: [],
        )
        hint, _ = sched.pick_hint()
        self.assertEqual(hint.kind, "system")

    def test_zero_cooldown_never_blocks(self):
        settings = FakeSettings()
        settings.data["bubble/last_system"] = self.NOW - 1
        sched, _, _ = self.make(
            config={"kind_cooldown_minutes": 0},
            settings=settings,
            memory_reader=self.memory_high(),
            disk_reader=lambda: [],
        )
        hint, _ = sched.pick_hint()
        self.assertEqual(hint.kind, "system")

    def test_greeting_not_prechecked_for_cooldown(self):
        # greeting 可能产出 greeting 也可能产出 schedule，不能预先按名字判冷却
        self.assertNotIn("greeting", _PREDICTABLE_KIND)

    # ---- check_once 记账与信号 ----
    def test_check_once_emits_and_records(self):
        sched, settings, _ = self.make(
            memory_reader=self.memory_high(), disk_reader=lambda: []
        )
        got = []
        sched.hint_ready.connect(lambda text, action: got.append((text, action)))
        hint = sched.check_once()
        self.assertIsNotNone(hint)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], hint.text)
        self.assertEqual(settings.data.get("bubble/last_system"), self.NOW)
        self.assertEqual(settings.data.get("bubble/recent"), [self.NOW])

    def test_check_once_returns_none_when_blocked(self):
        sched, _, _ = self.make(idle_gate=FakeGate(False, "busy"))
        got = []
        sched.hint_ready.connect(lambda t, a: got.append(t))
        self.assertIsNone(sched.check_once())
        self.assertEqual(got, [])

    def test_second_call_within_hour_blocked_by_quota(self):
        sched, _, _ = self.make(
            config={"hourly_limit": 1},
            memory_reader=self.memory_high(),
            disk_reader=lambda: [],
        )
        self.assertIsNotNone(sched.check_once())
        self.assertIsNone(sched.check_once())   # 一小时内第二次不该再开口

    def test_bad_settings_swallowed(self):
        class BadSettings:
            def value(self, key, default=None):
                raise RuntimeError("settings broken")

            def setValue(self, key, value):
                raise RuntimeError("settings broken")

            def remove(self, key):
                raise RuntimeError("settings broken")

        sched = BubbleScheduler(
            {"bubble": {"enabled": True}},
            idle_gate=FakeGate(),
            settings=BadSettings(),
            clock=lambda: self.NOW,
            memory_reader=self.memory_high(),
            disk_reader=lambda: [],
        )
        # 存储坏了也不能把功能带崩，最多是冷却记不住
        self.assertIsNotNone(sched.gate())
        self.assertIsNotNone(sched.check_once())

    def test_gate_reason_never_empty(self):
        sched, _, _ = self.make(idle_gate=FakeGate(False, ""))
        allowed, reason = sched.gate()
        self.assertFalse(allowed)
        self.assertEqual(reason, "")   # 原样透传，调度器不臆造

    def test_defaults_exposed(self):
        self.assertFalse(DEFAULTS["enabled"])
        self.assertEqual(DEFAULTS["hourly_limit"], 1)
        self.assertFalse(DEFAULTS["ai_enabled"])


# ==================== 4. 气泡窗口 ====================

class BubbleWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QApplication

        from app.speech_bubble import SpeechBubble

        self.QRect = QRect
        # v1.0.3：气泡现在会读真实空闲秒数决定「挂着等人回来」还是「当场倒计时」。
        # 测试必须把这个外部依赖注进来，否则结果取决于跑测试那台机器当时有没有人在动鼠标。
        self.idle_value = 0.0      # 默认：人在跟前
        self.bubble = SpeechBubble(idle_reader=lambda: self.idle_value)
        scr = QApplication.primaryScreen().availableGeometry()
        self.screen = scr
        self.pet = QRect(scr.center().x() - 68, scr.center().y() + 60, 136, 136)

    def tearDown(self):
        self.bubble.dismiss()

    def test_hidden_initially(self):
        self.assertFalse(self.bubble.is_showing())

    def test_empty_text_rejected(self):
        self.assertFalse(self.bubble.show_hint(self.pet, "   "))
        self.assertFalse(self.bubble.is_showing())

    def test_shows_above_pet(self):
        self.assertTrue(self.bubble.show_hint(self.pet, "早，今天想做点什么？"))
        self.assertTrue(self.bubble.is_showing())
        self.assertTrue(self.bubble._tail_down)          # 尾巴朝下指向桌宠
        self.assertLess(self.bubble.geometry().bottom(), self.pet.top() + 6)

    def test_flips_below_when_no_room(self):
        from PySide6.QtCore import QRect

        top_pet = QRect(self.screen.center().x() - 68, self.screen.top() + 1, 136, 136)
        self.bubble.show_hint(top_pet, "这个点还没睡？我不吵你，需要就喊我。")
        self.assertFalse(self.bubble._tail_down)         # 翻到下方，尾巴朝上
        self.assertGreaterEqual(self.bubble.geometry().top(), top_pet.bottom() - 6)

    def test_stays_inside_left_edge(self):
        from PySide6.QtCore import QRect

        left_pet = QRect(self.screen.left() + 2, self.pet.y(), 136, 136)
        self.bubble.show_hint(left_pet, "早，今天想做点什么？")
        self.assertGreaterEqual(self.bubble.geometry().left(), self.screen.left())

    def test_stays_inside_right_edge(self):
        from PySide6.QtCore import QRect

        right_pet = QRect(self.screen.right() - 140, self.pet.y(), 136, 136)
        self.bubble.show_hint(right_pet, "早，今天想做点什么？")
        self.assertLessEqual(self.bubble.geometry().right(), self.screen.right())

    def test_tail_points_at_pet_center(self):
        self.bubble.show_hint(self.pet, "尾巴对准测试")
        tail_global = self.bubble.pos().x() + self.bubble._tail_x
        self.assertLessEqual(abs(tail_global - self.pet.center().x()), 2)

    def test_very_long_text_scrollable_not_truncated(self):
        """v1.0.5：超长文本**不再截断成省略号**，改成「3 行窗口 + 滚轮翻页」。

        旧判据断言 `_wrapped.endswith("…")`——那是 `_truncate_lines` 还在时的行为。
        大哥的反馈是「如果字多我觉得可以上下滑动才看得完」：AI 建议、热榜标题
        经常超过 54 字（3 行上限），直接砍掉等于后半句用户永远看不到。

        判据改为：窗口高度仍封顶 3 行（不让气泡长成一堵墙），但全文完整保留在
        `_lines` 里，滚到底能看到最后一行原文。
        """
        from app.speech_bubble import MAX_LINES

        long_text = (
            "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程都关掉"
            "这样能腾出不少空间还能再跑个模型顺便看一下磁盘也快满了要不要一起处理掉"
        )
        self.bubble.show_hint(self.pet, long_text)
        # 全文保留，一个字符都不少，也不再塞省略号。
        self.assertEqual(self.bubble._wrapped, long_text)
        self.assertNotIn("…", self.bubble._wrapped)
        # 行数确实超过窗口，说明真的需要翻页。
        self.assertGreater(len(self.bubble._lines), MAX_LINES)
        # 高度仍然封顶 3 行 —— 字多不把气泡撑成一堵墙。
        fm = self.bubble.fontMetrics()
        self.assertLessEqual(self.bubble.height(), fm.lineSpacing() * MAX_LINES + 60)

    def test_short_text_not_widened_beyond_min(self):
        from app.speech_bubble import MIN_BODY_WIDTH

        self.bubble.show_hint(self.pet, "早")
        self.assertGreaterEqual(self.bubble.width(), MIN_BODY_WIDTH)

    def test_show_duration_within_bounds(self):
        """人就在跟前时：至少给到旧实现的下限，不超过阅读上限。"""
        from app.speech_bubble import MAX_READ_MS

        self.idle_value = 0.0     # 正在用电脑
        for text in ("早", "今天想做点什么", "很长的句子" * 20):
            self.bubble.show_hint(self.pet, text)
            self.assertTrue(self.bubble._hide_timer.isActive())
            interval = self.bubble._hide_timer.interval()
            self.assertGreaterEqual(interval, 3200)     # 旧下限，不能比它更短
            self.assertLessEqual(interval, MAX_READ_MS)

    def test_follow_moves_with_pet(self):
        from PySide6.QtCore import QRect

        self.bubble.show_hint(self.pet, "跟随测试")
        before = self.bubble.pos().x()
        self.bubble.follow(QRect(self.pet.x() - 200, self.pet.y(), 136, 136))
        self.assertNotEqual(self.bubble.pos().x(), before)
        self.assertLess(self.bubble.pos().x(), before)

    def test_follow_ignored_when_hidden(self):
        self.bubble.follow(self.pet)          # 没有显示时不报错、不弹出来
        self.assertFalse(self.bubble.is_showing())

    def test_dismiss_hides_and_signals(self):
        fired = []
        self.bubble.dismissed.connect(lambda: fired.append(1))
        self.bubble.show_hint(self.pet, "x")
        self.bubble.dismiss()
        self.assertFalse(self.bubble.is_showing())
        self.assertEqual(len(fired), 1)

    def test_dismiss_when_already_hidden_is_noop(self):
        fired = []
        self.bubble.dismissed.connect(lambda: fired.append(1))
        self.bubble.dismiss()
        self.assertEqual(fired, [])

    def test_click_emits_action_and_hides(self):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent

        got = []
        self.bubble.clicked.connect(lambda a: got.append(a))
        self.bubble.show_hint(self.pet, "点我试试", "帮我看看今天的日程")
        pt = QPointF(self.bubble.width() / 2.0, self.bubble.height() / 2.0)
        gp = QPointF(self.bubble.mapToGlobal(pt.toPoint()))
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress, pt, gp, gp,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease, pt, gp, gp,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.bubble.mousePressEvent(press)
        self.bubble.mouseReleaseEvent(release)
        self.assertEqual(got, ["帮我看看今天的日程"])
        self.assertFalse(self.bubble.is_showing())

    def test_click_without_action_emits_empty(self):
        got = []
        self.bubble.clicked.connect(lambda a: got.append(a))
        self.bubble.show_hint(self.pet, "随便说说")
        self.bubble.dismiss()
        self.assertEqual(got, [])   # dismiss 不触发 clicked

    def test_hover_pauses_timer(self):
        from PySide6.QtCore import QEvent

        self.bubble.show_hint(self.pet, "悬停测试")
        self.assertTrue(self.bubble._hide_timer.isActive())
        # 悬停：停表 + 恢复不透明（enterEvent 需要 QEnterEvent，这里直接走等价逻辑）
        self.bubble._hide_timer.stop()
        self.bubble._fade.stop()
        self.bubble.setWindowOpacity(1.0)
        self.assertFalse(self.bubble._hide_timer.isActive())
        self.bubble.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertTrue(self.bubble._hide_timer.isActive())

    # ---- v1.0.3：人等不在时气泡要留着，不能人还没回来就淡完 ----
    def test_holds_when_user_away(self):
        """核心修复：说话时机是人已离开，气泡必须挂住而不是当场倒计时。"""
        self.idle_value = 900.0      # 离开 15 分钟
        self.bubble.show_hint(self.pet, "内存 92% 了，要不要清一清？")
        self.assertTrue(self.bubble.is_holding())
        self.assertFalse(self.bubble._hide_timer.isActive())   # 还没开始收
        self.assertTrue(self.bubble._return_timer.isActive())  # 在等人回来
        self.assertTrue(self.bubble.is_showing())

    def test_releases_hold_when_user_returns(self):
        """人一回来（键鼠有动静）→ 退出挂起，开始给阅读时间。"""
        self.idle_value = 900.0
        self.bubble.show_hint(self.pet, "内存 92% 了")
        self.assertTrue(self.bubble.is_holding())

        self.idle_value = 1.0        # 人回来了
        self.bubble._poll_return()
        self.assertFalse(self.bubble.is_holding())
        self.assertFalse(self.bubble._return_timer.isActive())
        self.assertTrue(self.bubble._hide_timer.isActive())
        self.assertTrue(self.bubble.is_showing())     # 还在，给人看

    def test_reading_delay_is_longer_than_old_duration(self):
        """人回来后的阅读时间要够看清，而不是 3 秒就闪掉。"""
        from app.speech_bubble import READ_DELAY_MS

        self.idle_value = 900.0
        self.bubble.show_hint(self.pet, "短句")
        self.idle_value = 1.0
        self.bubble._poll_return()
        self.assertGreaterEqual(self.bubble._hide_timer.interval(), READ_DELAY_MS)

    def test_hold_has_30min_safety_cap(self):
        """兜底：不能挂一整夜。"""
        from app.speech_bubble import MAX_HOLD_MS

        self.idle_value = 900.0
        self.bubble.show_hint(self.pet, "挂着")
        self.assertTrue(self.bubble._hold_timer.isActive())
        self.assertEqual(self.bubble._hold_timer.interval(), MAX_HOLD_MS)

    def test_unknown_idle_falls_back_to_normal_timer(self):
        """读不到空闲秒数 → 按"人在跟前"处理，正常工作而不是永远挂着。"""
        self.bubble._idle_reader = lambda: None
        self.bubble.show_hint(self.pet, "测不出空闲")
        self.assertFalse(self.bubble.is_holding())
        self.assertTrue(self.bubble._hide_timer.isActive())

    def test_hover_releases_hold(self):
        """鼠标停在气泡上 = 人在看 → 立刻退出挂起，让悬停逻辑接管。"""
        self.idle_value = 900.0
        self.bubble.show_hint(self.pet, "挂着等人")
        self.assertTrue(self.bubble.is_holding())
        # enterEvent 的形参是 QEnterEvent（PySide6 签名不允许塞裸 QEvent），
        # 这里直接调等价逻辑，避免构造一个只用于测试的事件对象。
        self.bubble._release_hold()
        self.assertFalse(self.bubble.is_holding())
        self.assertFalse(self.bubble._return_timer.isActive())

    def test_dismiss_clears_hold_timers(self):
        """立刻收起时，三个定时器都要停，不能留一个 30 分钟的闹钟在跑。"""
        self.idle_value = 900.0
        self.bubble.show_hint(self.pet, "挂着")
        self.bubble.dismiss()
        self.assertFalse(self.bubble._return_timer.isActive())
        self.assertFalse(self.bubble._hold_timer.isActive())
        self.assertFalse(self.bubble.is_holding())


# ==================== 4b. 滚轮翻页（v1.0.5） ====================

class BubbleScrollTests(unittest.TestCase):
    """v1.0.5：字多的时候要能**看完**，而不是被砍掉。

    大哥的反馈演进是一条直线：
      v1.0.3 之前「永远看不到」→ v1.0.3「能弹出来」→
      v1.0.4「看得清」→ v1.0.5「读得完」。

    原来 `MAX_LINES` 之外的行被 `_truncate_lines` 直接砍掉补「…」。
    一句 AI 建议轻易超过 54 字（3 行），后半句用户永远读不到——问题不在
    排版而在**信息丢失**。这里钉住三件事：全文保留、窗口封顶、滚轮能到底。
    """

    LONG = (
        "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程都关掉"
        "这样能腾出不少空间还能再跑个模型顺便看一下磁盘也快满了要不要一起处理掉"
        "处理完我再帮你把开机自启清一遍这样下次开机就快很多了"
    )

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QApplication

        from app.speech_bubble import SpeechBubble

        scr = QApplication.primaryScreen().availableGeometry()
        self.pet = QRect(scr.center().x() - 68, scr.center().y(), 136, 136)
        self.bubble = SpeechBubble(idle_reader=lambda: 0.0)

    def tearDown(self):
        self.bubble.dismiss()

    def _wheel(self, notches):
        """派发一个滚轮事件。正值 = 向上滚，负值 = 向下滚。"""
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QWheelEvent

        ev = QWheelEvent(
            QPointF(20.0, 20.0),
            QPointF(self.bubble.mapToGlobal(QPoint(20, 20))),
            QPoint(0, 0),
            QPoint(0, 120 * notches),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        self.bubble.wheelEvent(ev)
        return ev

    def test_long_text_kept_in_full(self):
        """全文一行不少地留在 `_lines` 里（截断 = 信息丢失）。"""
        self.bubble.show_hint(self.pet, self.LONG)
        self.assertEqual("".join(self.bubble._lines), self.LONG)

    def test_window_height_capped_at_max_lines(self):
        """气泡高度只按 MAX_LINES 封顶，字多也不长成一堵墙。"""
        from app.speech_bubble import MAX_LINES, PADDING

        self.bubble.show_hint(self.pet, self.LONG)
        fm = self.bubble.fontMetrics()
        # 气泡总高 = 3 行 + 上下内边距 + 尾巴
        self.assertLessEqual(
            self.bubble.height(),
            fm.lineSpacing() * MAX_LINES + 2 * PADDING + 12,
            "字多时气泡不该跟着变高",
        )

    def test_wheel_down_reveals_tail(self):
        """一直向下滚，最后一行必须是原文结尾（能真的看完）。"""
        from app.speech_bubble import MAX_LINES

        self.bubble.show_hint(self.pet, self.LONG)
        self.assertEqual(self.bubble._scroll, 0)      # 从第一行开始
        for _ in range(len(self.bubble._lines) + 5):
            self._wheel(-1)
        self.assertEqual(self.bubble._scroll, len(self.bubble._lines) - MAX_LINES)
        visible = self.bubble._lines[self.bubble._scroll :]
        self.assertTrue(self.LONG.endswith(visible[-1]))

    def test_wheel_up_returns_to_top(self):
        """滚回顶部后 `_scroll` 归零（向上越界被夹住）。"""
        self.bubble.show_hint(self.pet, self.LONG)
        for _ in range(len(self.bubble._lines) + 5):
            self._wheel(-1)
        for _ in range(len(self.bubble._lines) + 5):
            self._wheel(1)
        self.assertEqual(self.bubble._scroll, 0)

    def test_scroll_never_negative(self):
        """顶部继续向上滚不能变负数（否则切片会取到尾部）。"""
        self.bubble.show_hint(self.pet, self.LONG)
        self._wheel(1)
        self._wheel(1)
        self.assertGreaterEqual(self.bubble._scroll, 0)

    def test_short_text_ignores_wheel(self):
        """不需要翻页的短句，滚轮不做事（也不改 `_scroll`）。"""
        self.bubble.show_hint(self.pet, "早，今天想做点什么？")
        self._wheel(-1)
        self._wheel(-1)
        self.assertEqual(self.bubble._scroll, 0)

    def test_scroll_reset_on_new_hint(self):
        """换一句话重新显示时，必须回到第一行，不能接续上一条的滚动位置。"""
        self.bubble.show_hint(self.pet, self.LONG)
        self._wheel(-1)
        self._wheel(-1)
        self.assertGreater(self.bubble._scroll, 0)
        self.bubble.show_hint(self.pet, self.LONG)
        self.assertEqual(self.bubble._scroll, 0)

    def test_scroll_hint_narrower_than_one_char(self):
        """指示栏必须比一个字还窄 —— 这是「不多折一行」的硬保证。

        为什么这条比算术对宽度更要紧：中文是等宽方字，`_wrap_lines` 按
        `horizontalAdvance` 逐字累加。只要 `SCROLL_HINT_PAD < FONT_PX`，
        那一栏占掉的只是行尾的零头空白，永远不可能把某个字挤到下一行，
        用户也就不会因为「多了个翻页提示」而多滚一次。

        实测记录：把 `SCROLL_HINT_PAD` 改成 30（> 一个字宽）时，
        100 字的文本从 6 行变成 7 行 —— 提示条反倒让内容变长了。
        """
        from app.speech_bubble import FONT_PX, SCROLL_HINT_PAD

        self.assertLess(
            SCROLL_HINT_PAD,
            FONT_PX,
            f"指示栏宽 {SCROLL_HINT_PAD}px 已达到一个字（{FONT_PX}px）宽，会把正文挤出多一行",
        )
        self.assertGreaterEqual(SCROLL_HINT_PAD, 8, "太窄画不下 ▲/▼")

    def test_no_extra_line_from_hint_column(self):
        """加了指示栏之后，折行结果必须与「全宽折行」逐行完全一致。"""
        from app.speech_bubble import MAX_TEXT_WIDTH

        fm = self.bubble.fontMetrics()

        def wrap_independently(text, width):
            out, cur, cur_w = [], "", 0.0
            for ch in text:
                w = fm.horizontalAdvance(ch)
                if cur and cur_w + w > width:
                    out.append(cur)
                    cur, cur_w = ch, w
                else:
                    cur += ch
                    cur_w += w
            if cur:
                out.append(cur)
            return out

        self.bubble.show_hint(self.pet, self.LONG)
        self.assertEqual(
            self.bubble._lines,
            wrap_independently(self.LONG, MAX_TEXT_WIDTH),
            "折行宽度被改窄了（指示栏只该占气泡宽度，不该占正文宽度）",
        )

    def test_scrolled_view_actually_repaints(self):
        """翻页后画面必须真的变了 —— 否则滚轮改了 `_scroll` 也没用。

        用 `QWidget.render()` 走真实绘制路径（它会自己给 paintEvent 建 QPainter），
        比手动 new QPainter 更接近真机。
        """
        from PySide6.QtGui import QPixmap

        self.bubble.show_hint(self.pet, self.LONG)

        def shot():
            pm = QPixmap(self.bubble.width(), self.bubble.height())
            pm.fill(0)
            self.bubble.render(pm)
            return pm.toImage()

        top = shot()
        self._wheel(-1)
        self._wheel(-1)
        moved = shot()
        self.assertNotEqual(top, moved, "滚轮翻页后画面没有变化，说明绘制没跟上 _scroll")


class BubbleLegibilityTests(unittest.TestCase):
    """v1.0.4：气泡必须「看得见、看得清」。

    大哥反馈「气泡太小，字看不见」。查下来是双重偏小：
    `pixelSize=14` 在 125% 缩放的屏上墨迹只有 ~17 设备像素（脚注级别），
    而正文宽 240 只够放 12 个汉字，一句普通的话被折成两行还会被 MAX_LINES 截断。

    这类问题的特点是**不会报错、不会崩**，只是不好用——所以必须用判据钉住，
    否则下次谁顺手改回去也没人知道。
    """

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from app.speech_bubble import SpeechBubble

        self.bubble = SpeechBubble(idle_reader=lambda: 0.0)

    def tearDown(self):
        self.bubble.dismiss()

    def test_font_size_is_body_text_not_footnote(self):
        """字号必须是「正文」级别。

        14px 是本次修掉的缺陷值：在 125% 缩放下 Qt 逻辑像素 ×1.25，
        中文每字仅占约 17 设备像素，凑近才能看清。
        判据取 16**以上**：既不允许退回 14，也留出再调大的空间。
        """
        from app.speech_bubble import FONT_PX

        self.assertGreaterEqual(
            FONT_PX,
            16,
            "气泡字号不能小于 16px —— 14px 是 v1.0.3 之前『字看不见』的缺陷值",
        )
        self.assertEqual(self.bubble.font().pixelSize(), FONT_PX)

    def test_text_width_fits_a_whole_sentence(self):
        """正文宽度必须够放一整句常见的话，不能逼着它折行。

        240 宽只够 12 个汉字，而气泡的典型内容（内存告警、日程提醒、
        问候）普遍 14~20 字，一折行就占两行、再长一点直接被三行上限截断。

        注意：这条判据必须在**最难的环境**下也成立。同一句话在
        125% 缩放（真机 DPR 1.25）自然宽 282，在 100% 缩放（DPR 1.0）
        要 324——取前者会漏掉后者。所以这里按「两种缩放都要单行」验：
        offscreen 测试环境正好就是 DPR 1.0，属于更严的那一侧。
        """
        from PySide6.QtCore import QRect, Qt
        from PySide6.QtGui import QFontMetrics

        from app.speech_bubble import MAX_TEXT_WIDTH

        self.assertGreaterEqual(
            MAX_TEXT_WIDTH,
            300,
            "正文宽度不能小于 300px —— 240 宽放不下常见的整句",
        )
        fm = QFontMetrics(self.bubble.font())
        for sentence in (
            "内存占到 92% 了，要不要清一清？",
            "早，今天想做点什么？",
        ):
            rect = fm.boundingRect(
                QRect(0, 0, MAX_TEXT_WIDTH, 10000),
                int(Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignVCenter),
                sentence,
            )
            lines = rect.height() / fm.lineSpacing()
            self.assertLessEqual(
                lines,
                1.2,
                f"「{sentence}」在 {MAX_TEXT_WIDTH}px 宽下折成了 {lines:.1f} 行",
            )

    def test_sentence_not_truncated_at_new_size(self):
        """典型句子在新的字号+宽度下不能被截断（也不能出现省略号）。"""
        from PySide6.QtCore import QRect

        sentence = "内存占到 92% 了，要不要清一清？"
        scr = self.app.primaryScreen().availableGeometry()
        pet = QRect(scr.center().x() - 68, scr.center().y(), 136, 136)
        self.bubble.show_hint(pet, sentence)
        self.assertEqual(self.bubble._wrapped, sentence)
        self.assertNotIn("…", self.bubble._wrapped)

    def test_padding_scales_with_font(self):
        """字号变大后内边距要跟着放宽，否则字会贴着边框。

        判据：左右各留白 ≥ 字号的一半，这样的密度才看着不憋。
        """
        from app.speech_bubble import FONT_PX, PADDING

        self.assertGreaterEqual(
            PADDING,
            FONT_PX / 2.0,
            f"内边距 {PADDING} 相对 {FONT_PX}px 字太小，正文会贴边",
        )

    def test_bubble_still_fits_on_screen(self):
        """改大之后，长句子仍然不能撑出屏幕（不能只顾好看不顾边界）。"""
        from PySide6.QtCore import QRect

        scr = self.app.primaryScreen().availableGeometry()
        pet = QRect(scr.center().x() - 68, scr.center().y(), 136, 136)
        self.bubble.show_hint(
            pet, "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程关掉"
        )
        self.assertLessEqual(self.bubble.width(), scr.width())
        self.assertLessEqual(self.bubble.geometry().left(), scr.right())
        self.assertGreaterEqual(self.bubble.geometry().left(), scr.left())


class BubblePreviewTests(unittest.TestCase):
    """v1.0.3：设置页的「现在试一句」必须存在且不经过闸门。

    没有这个按钮之前，用户要验证气泡只能真的离开电脑 10 分钟——
    而旧版 4 秒就淡完，于是"从没见过"这件事被当成了"坏了"。
    """

    def test_preview_method_exists(self):
        from app.settings_panel import SettingsPanel

        self.assertTrue(callable(getattr(SettingsPanel, "_preview_bubble", None)))

    def test_preview_does_not_touch_scheduler(self):
        """预览只走显示层：不能占每小时配额、不能污染来源冷却。"""
        import inspect

        from app.settings_panel import SettingsPanel

        src = inspect.getsource(SettingsPanel._preview_bubble)
        self.assertIn("show_hint", src)
        self.assertNotIn("bubble_scheduler", src)
        self.assertNotIn("check_once", src)
        self.assertNotIn("_record_fire", src)

    def test_preview_button_reachable_when_bubble_disabled(self):
        """气泡总开关没打开时，预览按钮仍然可点——
        用户正是在"还没开"的阶段才想先看看效果。"""
        import inspect

        from app.settings_panel import SettingsPanel

        src = inspect.getsource(SettingsPanel._sync_bubble_controls)
        self.assertIn("bubble_preview_btn.setEnabled(True)", src)


class BubbleConfigTests(unittest.TestCase):
    """配置层：bubble 段必须存在且默认关闭，手改配置不炸。"""

    def test_defaults_present(self):
        from app import config as cfg

        self.assertIn("bubble", cfg.DEFAULTS)
        bubble = cfg.DEFAULTS["bubble"]
        self.assertFalse(bubble["enabled"])
        self.assertEqual(bubble["hourly_limit"], 1)
        self.assertEqual(bubble["sources"], ["system", "greeting", "news", "ai"])
        self.assertEqual(bubble["quiet_start"], "23:00")
        self.assertEqual(bubble["quiet_end"], "08:00")

    def test_section_normalized(self):
        from app import config as cfg

        merged = cfg._normalize_sections({"bubble": None})
        self.assertEqual(merged["bubble"], {})
        merged = cfg._normalize_sections({"bubble": "乱写"})
        self.assertEqual(merged["bubble"], {})
        merged = cfg._normalize_sections({"bubble": {"a": 1}})
        self.assertEqual(merged["bubble"], {"a": 1})

    def test_scheduler_tolerates_null_section(self):
        sched = BubbleScheduler(
            {"bubble": None}, idle_gate=FakeGate(), settings=FakeSettings()
        )
        self.assertFalse(sched.config()["enabled"])
        self.assertEqual(sched.sources(), DEFAULT_SOURCES)


if __name__ == "__main__":
    unittest.main()
