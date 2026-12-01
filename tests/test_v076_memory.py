"""v0.76.0 记忆层三处优化：
① FTS 索引自愈（启动按 message_id 差集回填 + _fts_ok 恢复重试），
   prune_messages 补 FTS 删除同步 + 摘要覆盖检查；
② get_fact 查不到时用拼音给一字之差近似 key 候选，回复带「是否有相近记忆」；
③ history_char_budget 支持按 provider 档位配置。

判据重点：FTS 中途翻 False 后新消息重启能召回、近似 key 能命中、
prune 后 FTS 无孤儿、摘要覆盖被剪则作废、档位解析正确。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import config as cfg  # noqa: E402
from app.brain.history import resolve_history_budget  # noqa: E402
from app.memory import MemoryStore, _FTS_TABLE  # noqa: E402


def _fts_count(store, message_id):
    with store._lock:
        row = store._conn.execute(
            "SELECT count(*) AS n FROM " + _FTS_TABLE + " WHERE message_id=?",
            (message_id,),
        ).fetchone()
    return int(row["n"]) if row else 0


class FtsSelfHealTests(unittest.TestCase):
    """① FTS 索引自愈：差集回填 + prune 删除同步 + 摘要覆盖检查。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "m.db")
        self.store = MemoryStore(path=self.db)

    def tearDown(self):
        try:
            self.store._conn.close()
        except Exception:
            pass

    def _reopen(self):
        try:
            self.store._conn.close()
        except Exception:
            pass
        self.store = MemoryStore(path=self.db)
        return self.store

    def test_fts_recover_after_midway_false(self):
        """验收①：FTS 中途翻 False 后新消息重启能召回（差集回填 + 恢复重试）。

        场景（都在旧会话，非当前会话才被 format_recall 召回）：
        - msgA 进 FTS 后，模拟 FTS 中途翻 False（删 FTS 行 + _fts_ok=False）；
        - msgB 在 FTS 关闭期间新增（不进 FTS）；
        - 重启 → 差集回填补回 msgA/msgB → 都能召回。
        """
        # 旧会话两条
        self.store.add_message("user", "被删索引的消息D盘")   # msgA：FTS 正常时已索引
        mid_a = self.store.recent_messages()[-1]["id"]
        # 模拟 FTS 中途翻 False：删掉 msgA 的 FTS 行 + 标志关闭
        with self.store._lock:
            self.store._conn.execute(
                "DELETE FROM " + _FTS_TABLE + " WHERE message_id=?", (mid_a,)
            )
            self.store._conn.commit()
        self.store._fts_ok = False
        # FTS 关闭期间新增 msgB（不进 FTS）
        self.store.add_message("user", "电源计划新消息待回填")
        # 开新会话作当前会话（让旧会话消息可被召回）
        self.store.start_new_session("now")
        # 时序问题（同 v0.68）：同一时钟刻度下 updated_at 可能并列，导致
        # _latest_or_new_session 选错会话；强制当前会话时间最新。
        with self.store._lock:
            self.store._conn.execute(
                "UPDATE sessions SET updated_at=updated_at+1 WHERE id=?",
                (int(self.store.session_id),),
            )
            self.store._conn.commit()
        # 重启：触发 _init_fts 差集回填 + 恢复 _fts_ok
        m2 = self._reopen()
        try:
            self.assertTrue(m2._fts_ok)
            # msgA（FTS 行曾被删）→ 差集回填后召回
            r = m2.format_recall("被删索引")
            self.assertIn("被删索引的消息D盘", r)
            # msgB（关闭期间新增，从未进 FTS）→ 差集回填后召回
            r2 = m2.format_recall("电源计划")
            self.assertIn("电源计划新消息待回填", r2)
        finally:
            m2._conn.close()

    def test_backfill_is_idempotent(self):
        """差集回填幂等：重复启动不产生重复 FTS 行。"""
        self.store.add_message("user", "幂等测试消息")
        mid = self.store.recent_messages()[-1]["id"]
        m2 = self._reopen()
        try:
            self.assertEqual(_fts_count(m2, mid), 1)
        finally:
            m2._conn.close()

    def test_prune_syncs_fts_delete(self):
        """① prune 后 FTS 无孤儿：被剪消息的 FTS 行同步删除。"""
        ids = []
        for i in range(150):
            mid = self.store.add_message("user", f"m{i}")
            ids.append(mid)
        self.store.prune_messages(keep=100)
        cutoff = ids[49]  # 保留最新 100 条 → 前 50 条被剪（id 0..49）
        self.assertEqual(_fts_count(self.store, ids[0]), 0)   # 被剪 → FTS 已删
        self.assertEqual(_fts_count(self.store, ids[5]), 0)
        self.assertEqual(_fts_count(self.store, ids[60]), 1)  # 保留 → FTS 仍在
        # messages 与 FTS 数量一致（无孤儿）
        with self.store._lock:
            n_msg = self.store._conn.execute(
                "SELECT count(*) FROM messages"
            ).fetchone()[0]
            n_fts = self.store._conn.execute(
                "SELECT count(*) FROM " + _FTS_TABLE
            ).fetchone()[0]
        self.assertEqual(n_msg, n_fts)

    def test_prune_clears_invalid_summary(self):
        """① 摘要覆盖检查：剪掉未概括消息 → 摘要作废清空。"""
        for i in range(150):
            self.store.add_message("user", f"m{i}")
        self.store.set_summary("旧摘要", until_id=30)  # 摘要只概括到 30
        self.store.prune_messages(keep=100)  # cutoff = id 51 > until_id 30 → 作废
        self.assertEqual(self.store.get_summary()["summary"], "")

    def test_prune_keeps_valid_summary(self):
        """① 摘要覆盖检查：剪掉的消息都已概括（until_id >= cutoff）→ 摘要保留。"""
        for i in range(150):
            self.store.add_message("user", f"m{i}")
        self.store.set_summary("完整摘要", until_id=80)  # 概括到 80 >= cutoff 51
        self.store.prune_messages(keep=100)
        self.assertEqual(self.store.get_summary()["summary"], "完整摘要")


class SimilarFactTests(unittest.TestCase):
    """② get_fact 查不到 → 一字之差（同音）近似 key 候选，回复带「是否有相近记忆」。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "m.db"))

    def tearDown(self):
        try:
            self.store._conn.close()
        except Exception:
            pass

    def _pinyin_map(self, mapping):
        def _fake(text):
            return mapping.get(text)
        # v0.90.0：_pinyin_of 挪到无 Qt 的 text_utils，记忆层从那里导入；
        # patch 必须跟着挪，否则打在 voice 上根本拦不住记忆层的调用。
        return patch("app.text_utils._pinyin_of", side_effect=_fake)

    def test_similar_hit_one_char_same_sound(self):
        self.store.set_fact("称呼", "叫我老张")
        with self._pinyin_map({"称呼": "chenghu", "称户": "chenghu"}):
            hits = self.store.similar_fact_keys("称户")
        self.assertIn("称呼", hits)

    def test_similar_no_hit_when_multi_char_diff(self):
        self.store.set_fact("常用目录", r"D:\项目")
        # 两个字都不同（拼音整体不同）→ 不命中
        with self._pinyin_map({"常用目录": "changyongmulu", "常月目录": "changyuemulu"}):
            hits = self.store.similar_fact_keys("常月目录")
        self.assertEqual(hits, [])

    def test_similar_no_hit_different_sound(self):
        self.store.set_fact("称呼", "叫我老张")
        with self._pinyin_map({"称呼": "chenghu", "称高": "chenggao"}):
            hits = self.store.similar_fact_keys("称高")
        self.assertEqual(hits, [])

    def test_similar_no_hit_same_key(self):
        self.store.set_fact("称呼", "叫我老张")
        with self._pinyin_map({"称呼": "chenghu"}):
            hits = self.store.similar_fact_keys("称呼")  # 精确存在，不应列自己
        self.assertEqual(hits, [])

    def test_similar_empty_on_short_key(self):
        self.store.set_fact("称呼", "叫我老张")
        hits = self.store.similar_fact_keys("称")
        self.assertEqual(hits, [])

    def test_similar_bounded(self):
        for k in ("称户", "称乎", "称忽", "称呼"):
            self.store.set_fact(k, "v")
        with self._pinyin_map(
            {"称呼": "chenghu", "称户": "chenghu", "称乎": "chenghu",
             "称忽": "chenghu", "称忽": "chenghu"}
        ):
            hits = self.store.similar_fact_keys("称呼")
        self.assertLessEqual(len(hits), 3)

    def test_recall_fact_reports_similar(self):
        """ai_client._recall_fact 查不到时回复带「是否有相近记忆」。"""
        from app import ai_client
        self.store.set_fact("称呼", "叫我老张")
        ai = ai_client.ChatWorker.__new__(ai_client.ChatWorker)
        ai.memory_store = self.store
        with self._pinyin_map({"称呼": "chenghu", "称户": "chenghu"}):
            r = ai._recall_fact({"key": "称户"})
        self.assertFalse(r["ok"])
        self.assertFalse(r["found"])
        self.assertIn("称呼", r["similar"])
        self.assertIn("是否有相近记忆", r["error"])
        self.assertIn("称呼", r["error"])

    def test_recall_fact_no_similar_no_note(self):
        from app import ai_client
        self.store.set_fact("称呼", "叫我老张")
        ai = ai_client.ChatWorker.__new__(ai_client.ChatWorker)
        ai.memory_store = self.store
        with self._pinyin_map({"称呼": "chenghu", "称高": "chenggao"}):
            r = ai._recall_fact({"key": "称高"})
        self.assertFalse(r["ok"])
        self.assertNotIn("similar", r)
        self.assertNotIn("是否有相近记忆", r["error"])


class HistoryBudgetProviderTests(unittest.TestCase):
    """③ history_char_budget 按 provider 档位配置。"""

    def test_default_when_no_provider_config(self):
        cfg_dict = {"ai": {"provider": "deepseek"}, "agent": {"history_char_budget": 24000}}
        self.assertEqual(resolve_history_budget(cfg_dict), 24000)

    def test_provider_tier_used(self):
        cfg_dict = {
            "ai": {"provider": "agnes"},
            "agent": {"history_char_budget": 24000,
                      "history_char_budget_by_provider": {"agnes": 18000}},
        }
        self.assertEqual(resolve_history_budget(cfg_dict), 18000)

    def test_unconfigured_provider_falls_back_to_global(self):
        cfg_dict = {
            "ai": {"provider": "glm"},
            "agent": {"history_char_budget": 24000,
                      "history_char_budget_by_provider": {"agnes": 18000}},
        }
        self.assertEqual(resolve_history_budget(cfg_dict), 24000)

    def test_invalid_value_falls_back_default(self):
        cfg_dict = {
            "ai": {"provider": "deepseek"},
            "agent": {"history_char_budget": "abc",
                      "history_char_budget_by_provider": {"deepseek": 0}},
        }
        self.assertEqual(resolve_history_budget(cfg_dict), 24000)

    def test_provider_defaults_deepseek(self):
        cfg_dict = {"agent": {"history_char_budget": 24000}}
        self.assertEqual(resolve_history_budget(cfg_dict), 24000)

    def test_default_config_has_tier_key(self):
        self.assertIn("history_char_budget_by_provider", cfg.DEFAULTS["agent"])


if __name__ == "__main__":
    unittest.main()
