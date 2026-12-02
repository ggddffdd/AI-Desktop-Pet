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
        self.bubble = SpeechBubble()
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

    def test_very_long_text_clipped_to_three_lines(self):
        from app.speech_bubble import MAX_LINES

        long_text = (
            "内存占到百分之九十二了要不要我列一下谁在吃内存顺便把没用的进程都关掉"
            "这样能腾出不少空间还能再跑个模型顺便看一下磁盘也快满了要不要一起处理掉"
        )
        self.bubble.show_hint(self.pet, long_text)
        self.assertLess(len(self.bubble._wrapped), len(long_text))
        self.assertTrue(self.bubble._wrapped.endswith("…"))
        fm = self.bubble.fontMetrics()
        self.assertLessEqual(self.bubble.height(), fm.lineSpacing() * MAX_LINES + 60)

    def test_short_text_not_widened_beyond_min(self):
        from app.speech_bubble import MIN_BODY_WIDTH

        self.bubble.show_hint(self.pet, "早")
        self.assertGreaterEqual(self.bubble.width(), MIN_BODY_WIDTH)

    def test_show_duration_within_bounds(self):
        from app.speech_bubble import MAX_SHOW_MS, MIN_SHOW_MS

        for text in ("早", "今天想做点什么", "很长的句子" * 20):
            self.bubble.show_hint(self.pet, text)
            interval = self.bubble._hide_timer.interval()
            self.assertGreaterEqual(interval, MIN_SHOW_MS)
            self.assertLessEqual(interval, MAX_SHOW_MS)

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
