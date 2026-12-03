import os
import tempfile
import unittest

from app.memory import MemoryStore


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "memory.db")
        self.store = MemoryStore(path=self.path)

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()

    def test_messages_round_trip(self):
        self.store.add_message("user", "你好")
        self.store.add_message("assistant", "你好，我是小伴")
        messages = self.store.recent_messages()
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertEqual(messages[1]["content"], "你好，我是小伴")

    def test_recent_messages_limit_keeps_newest(self):
        for i in range(6):
            self.store.add_message("user", f"m{i}")
        messages = self.store.recent_messages(limit=2)
        self.assertEqual([m["content"] for m in messages], ["m4", "m5"])

    def test_new_session_starts_empty(self):
        self.store.add_message("user", "旧会话")
        self.store.start_new_session()
        self.assertEqual(self.store.recent_messages(), [])
        self.assertEqual(self.store.message_count(), 0)

    def test_facts_round_trip_and_format(self):
        self.store.set_fact("称呼", "叫我老张")
        self.store.set_fact("常用目录", r"D:\项目")
        facts = self.store.get_facts()
        self.assertEqual(facts["称呼"], "叫我老张")
        text = self.store.format_facts()
        self.assertIn("长期记忆", text)
        self.assertIn("叫我老张", text)
        self.store.delete_fact("称呼")
        self.assertNotIn("称呼", self.store.get_facts())

    def test_set_fact_returns_total_count(self):
        n1 = self.store.set_fact("称呼", "叫我老张")
        self.assertEqual(n1, 1)
        n2 = self.store.set_fact("常用目录", r"D:\项目")
        self.assertEqual(n2, 2)
        # 覆盖同一个 key 不增加总数
        n3 = self.store.set_fact("称呼", "叫我老王")
        self.assertEqual(n3, 2)

    def test_get_fact_exact_lookup(self):
        self.store.set_fact("称呼", "叫我老张")
        self.assertEqual(self.store.get_fact("称呼"), "叫我老张")
        self.assertIsNone(self.store.get_fact("不存在的key"))
        self.assertIsNone(self.store.get_fact(""))
        self.assertIsNone(self.store.get_fact(None))

    def test_format_facts_overflow_lists_topics_only(self):
        # v0.70.0：超预算时不整条丢弃，只列主题（key），且给出可查询的引导语。
        for i in range(60):
            self.store.set_fact(f"条目{i:03d}", "x" * 100)
        text = self.store.format_facts(max_chars=500)
        self.assertIn("仅列主题", text)
        self.assertIn("条目059", text)  # 最新的那条应该优先完整展示
        # 完整展示的内容本身不应该超预算太多
        self.assertLess(len(text), 500 + 2000)

    def test_format_facts_within_budget_has_no_overflow_note(self):
        self.store.set_fact("称呼", "叫我老张")
        text = self.store.format_facts(max_chars=2400)
        self.assertNotIn("仅列主题", text)

    def test_audit_round_trip(self):
        self.store.log_audit("open_app", "打开记事本", True, "已启动记事本")
        rows = self.store.recent_audit()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "open_app")
        self.assertEqual(rows[0]["approved"], 1)
        self.assertIn("已启动", rows[0]["result"])

    def test_rolling_summary_candidates_keep_recent_messages(self):
        for i in range(10):
            self.store.add_message("user", f"m{i}")
        candidates = self.store.summary_candidates(keep_recent=3, max_messages=10)
        self.assertEqual([m["content"] for m in candidates], [f"m{i}" for i in range(7)])
        self.store.set_summary("前七条", candidates[-1]["id"])
        self.assertEqual(self.store.get_summary()["summary"], "前七条")
        self.assertEqual(self.store.summary_candidates(keep_recent=3), [])
        self.store.clear_summary()
        self.assertEqual(self.store.get_summary()["summary"], "")

    def test_recent_messages_can_skip_summarized_prefix(self):
        self.store.add_message("user", "old")
        self.store.add_message("assistant", "old answer")
        cutoff = self.store.add_message("user", "new")
        messages = self.store.recent_messages(after_id=cutoff - 1)
        self.assertEqual([m["content"] for m in messages], ["new"])

    def test_fact_rows_include_timestamp_and_can_be_cleared(self):
        self.store.set_fact("称呼", "老张")
        rows = self.store.fact_rows()
        self.assertEqual(rows[0]["key"], "称呼")
        self.assertGreater(rows[0]["updated_at"], 0)
        self.store.clear_facts()
        self.assertEqual(self.store.get_facts(), {})

    def test_prune_keeps_newest_messages(self):
        for i in range(150):
            self.store.add_message("user", f"m{i}")
        self.store.prune_messages(keep=100)
        self.assertEqual(self.store.message_count(), 100)
        self.assertEqual(self.store.recent_messages(1)[0]["content"], "m149")


class FactConfidenceTests(unittest.TestCase):
    """v1.0.7：候选记忆与已确认记忆分开管。

    这套机制存在的理由：放宽写入后会存进「模型推断的偏好」，若不区分置信度，
    一句临时说法就会被当既定事实永久注入。这里钉住三件事——默认是已确认、
    候选不混进已确认、确认后才会升级。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "memory.db")
        self.store = MemoryStore(path=self.path)

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()

    def test_default_confidence_is_confirmed(self):
        """老调用点（含记忆面板手动添加）不传 confidence，必须仍算已确认。"""
        self.store.set_fact("称呼", "大哥")
        self.assertEqual(self.store.get_facts(), {"称呼": "大哥"})
        self.assertEqual(self.store.get_candidate_facts(), {})

    def test_candidate_does_not_leak_into_confirmed(self):
        self.store.set_fact("称呼", "大哥")
        self.store.set_fact("偏好", "喜欢简短", confidence="candidate")
        self.assertIn("称呼", self.store.get_facts())
        self.assertNotIn("偏好", self.store.get_facts(), "候选不能混进已确认")
        self.assertEqual(self.store.get_candidate_facts(), {"偏好": "喜欢简短"})

    def test_fact_rows_expose_confidence(self):
        self.store.set_fact("a", "1")
        self.store.set_fact("b", "2", confidence="candidate")
        marks = {r["key"]: r["confidence"] for r in self.store.fact_rows()}
        self.assertEqual(marks, {"a": "confirmed", "b": "candidate"})

    def test_confirm_fact_promotes_candidate(self):
        self.store.set_fact("偏好", "喜欢简短", confidence="candidate")
        self.assertTrue(self.store.confirm_fact("偏好"))
        self.assertEqual(self.store.get_facts(), {"偏好": "喜欢简短"})
        self.assertEqual(self.store.get_candidate_facts(), {})

    def test_confirm_fact_returns_false_when_already_confirmed(self):
        """幂等：重复确认不该报成功，否则调用方会以为改动了什么。"""
        self.store.set_fact("称呼", "大哥")
        self.assertFalse(self.store.confirm_fact("称呼"))
        self.assertFalse(self.store.confirm_fact("不存在的键"))

    def test_confirm_fact_upgrades_after_overwrite_as_candidate(self):
        """已确认的记忆被改写为候选后，应当需要重新确认。"""
        self.store.set_fact("称呼", "大哥")
        self.store.set_fact("称呼", "老王", confidence="candidate")
        self.assertNotIn("称呼", self.store.get_facts())
        self.assertTrue(self.store.confirm_fact("称呼"))
        self.assertEqual(self.store.get_facts(), {"称呼": "老王"})

    def test_format_facts_marks_candidates_separately(self):
        self.store.set_fact("称呼", "大哥")
        self.store.set_fact("偏好", "喜欢简短", confidence="candidate")
        text = self.store.format_facts()
        self.assertIn("长期记忆", text)
        self.assertIn("- 称呼: 大哥", text)
        self.assertIn("未经用户确认", text, "候选段必须明确标注未确认")
        self.assertIn("- 偏好: 喜欢简短", text)

    def test_format_facts_omits_candidate_section_when_none(self):
        self.store.set_fact("称呼", "大哥")
        text = self.store.format_facts()
        self.assertNotIn("未经用户确认", text)

    def test_format_facts_returns_empty_without_any_fact(self):
        self.assertEqual(self.store.format_facts(), "")

    def test_confirmed_budget_not_starved_by_candidates(self):
        """候选多了也不能把已确认记忆挤成「仅列主题」——预算要分开。"""
        self.store.set_fact("重要", "x" * 800)
        for i in range(20):
            self.store.set_fact(f"候选{i}", "y" * 100, confidence="candidate")
        text = self.store.format_facts(max_chars=2400)
        self.assertIn("- 重要: " + "x" * 800, text, "已确认记忆必须完整可见")
        self.assertIn("其余候选已省略", text)

    def test_budget_split_is_two_thirds_not_full(self):
        """预算按 2/3 切：已确认超 2/3 就降级为「仅列主题」，候选拿剩下那份。

        这条专钉 `confirmed_budget` 的算法本身。原来只有
        `test_confirmed_budget_not_starved_by_candidates`，但它用 800 字符的
        已确认记忆 + 2400 预算——把 budget 改成 `max_chars` 后 800 照样装得下，
        改坏也是绿（实测：变异跑出「24 passed」）。所以必须有超过 2/3 的已确认
        内容，才能区分「2/3 截断」和「独占全部预算」两种实现。
        """
        self.store.set_fact("重要", "x" * 2000)  # 超过 2400 的 2/3（1600）
        for i in range(10):
            self.store.set_fact(f"候选{i}", "y" * 60, confidence="candidate")
        text = self.store.format_facts(max_chars=2400)
        # ① 已确认侧：超 2/3 必须降级（独占 2400 的实现不会降级）
        self.assertNotIn(
            "- 重要: " + "x" * 2000, text,
            "已确认记忆超过 2/3 预算时必须降级为仅列主题，不能独占全部预算",
        )
        self.assertIn("仅列主题", text)
        self.assertIn("重要", text, "降级后仍要能看见主题名")
        # ② 候选侧：拿剩下的约 800 字符，60 字符 × 10 条应当全部显示
        #   （若候选预算被写死成 200 下限，只能显示一两条）
        shown = sum(1 for i in range(10) if ("- 候选%d: " % i) in text)
        self.assertGreaterEqual(
            shown, 8, "候选预算不应被压到 200 下限（那样只显示约 2 条）"
        )
        self.assertNotIn("其余候选已省略", text)

    def test_confirm_fact_is_core_tool_never_routed_away(self):
        """`confirm_fact` 必须在 `_CORE` 里，否则工具路由裁剪会把它裁掉。

        v1.0.7 除了存储层还改了两处「接线」：`_CORE` 加 `confirm_fact`
        （否则开 `enable_tool_routing` 时它会被裁掉，用户说「对，就是这样」
        模型却拿不到确认工具）、`TOOL_LABELS` 加中文名。这两处漏了都不报错，
        只让功能变摆设——正是 v1.0.3 那两个「从没接线的配置项」同一类问题。
        """
        from app.brain import prompts, tool_routes

        self.assertIn("confirm_fact", tool_routes._CORE)
        self.assertIn("confirm_fact", prompts.TOOL_LABELS)
        # 与它同类的记忆工具都该在核心集里（不是本轮新增的，作为参照基准）
        for sibling in ("remember_fact", "recall_fact"):
            self.assertIn(sibling, tool_routes._CORE)

    def test_old_database_gets_confidence_column(self):
        """老库（facts 无 confidence 列）升级后已有事实必须是 confirmed。"""
        import sqlite3

        old_path = os.path.join(self._tmp.name, "old.db")
        conn = sqlite3.connect(old_path)
        conn.execute(
            "CREATE TABLE facts (key TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "updated_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO facts(key, value, updated_at) VALUES ('老键', '老值', 1.0)"
        )
        conn.commit()
        conn.close()

        store = MemoryStore(path=old_path)
        try:
            self.assertEqual(store.get_facts(), {"老键": "老值"},
                             "老库已有事实不能因为升级变成候选而消失")
            self.assertEqual(store.fact_rows()[0]["confidence"], "confirmed")
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
