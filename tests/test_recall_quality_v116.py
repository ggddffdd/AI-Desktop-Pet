"""v1.0.16 召回质量判据：覆盖率门槛 + 覆盖率优先排序。

背景（真机量化，非拍脑袋）：旧实现只要撞中任意 1 个三字片段就算命中，且只按
bm25 排序。真实库（679 条消息 / 50 会话）实测：
- 「今天天气怎么样」→ 召回「现在系统怎么样放宽？」（覆盖率 1/5）
- 「我的电脑配置是什么」→ 召回「请调用 get_top_processes…解释它们是什么」（1/7）
- 「帮我打开记事本」→ 「帮我打开微信」(2/5) 排在「打开记事本…」(3/5) 前面

这些垃圾会注入模型上下文并标着「早前聊过相关内容」= 给模型喂假记忆。

本组判据钉住：
1. 低覆盖率候选一律不召回（门槛默认 0.4，可显式调）
2. 覆盖率高的排在前面（同覆盖率才用 bm25 次序）
3. 护栏一条不放松：有界 / 静默降级 / 绝不抛异常 / 只跨会话 user 消息
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import memory
from app.memory import MemoryStore, _recall_trigrams


class CoverageConstantTests(unittest.TestCase):
    """门槛常量必须存在且落在合理区间。"""

    def test_min_coverage_constant_exists(self):
        self.assertTrue(hasattr(memory, "_RECALL_MIN_COVERAGE"))
        self.assertIsInstance(memory._RECALL_MIN_COVERAGE, float)

    def test_min_coverage_in_sane_range(self):
        # 太低=没拦住误召回；太高=真相关也被丢光。0.4 由真实库分布定档。
        self.assertGreaterEqual(memory._RECALL_MIN_COVERAGE, 0.3)
        self.assertLessEqual(memory._RECALL_MIN_COVERAGE, 0.6)

    def test_default_signature_uses_constant(self):
        import inspect
        sig = inspect.signature(MemoryStore.format_recall)
        self.assertIn("min_coverage", sig.parameters)
        self.assertEqual(sig.parameters["min_coverage"].default,
                         memory._RECALL_MIN_COVERAGE)


class RecallQualityTests(unittest.TestCase):
    """覆盖率门槛与排序：这是本轮的核心行为。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "m.db")
        self.m = MemoryStore(path=self.db)

    def tearDown(self):
        try:
            self.m._conn.close()
        except Exception:
            pass

    def _seed(self):
        self.m.start_new_session("old")
        # 真相关：覆盖率高
        self.m.add_message("user", "打开记事本，输入 hello world，然后按 Ctrl+S 保存")
        self.m.add_message("user", "打开记事本，在正文输入测试文字，不要保存")
        # 误召回：只撞中通用片段
        self.m.add_message("user", "现在系统怎么样放宽？")
        self.m.add_message("user", "请调用 get_top_processes 解释它们是什么")
        self.m.add_message("user", "帮我打开微信。")
        self.m.start_new_session("now")

    def _body(self, text):
        return [l for l in text.splitlines()
                if l.startswith("- ") and "省略" not in l]

    def test_generic_trigram_noise_is_dropped(self):
        """「是什么」「怎么样」这类通用片段造成的误召回必须被门槛拦住。"""
        self._seed()
        r = self.m.format_recall("今天天气怎么样")
        self.assertNotIn("系统怎么样放宽", r)
        self.assertNotIn("解释它们是什么", r)

    def test_what_is_query_does_not_pull_unrelated(self):
        self._seed()
        r = self.m.format_recall("我的电脑配置是什么")
        self.assertNotIn("get_top_processes", r)

    def test_truly_relevant_still_recalled(self):
        """门槛不能误伤真相关——这是「宁可少召回」的另一半：不能召回不到。"""
        self._seed()
        r = self.m.format_recall("帮我打开记事本")
        self.assertIn("打开记事本", r)

    def test_coverage_outranks_bm25(self):
        """覆盖率高的必须排在覆盖率低的前面（bm25 只做同覆盖率内的次序）。"""
        self.m.start_new_session("old")
        # 构造：低覆盖但 bm25 分数更「稀有」的候选，与高覆盖候选竞争
        self.m.add_message("user", "帮我打开微信。")
        self.m.add_message("user", "打开记事本，输入 hello world")
        self.m.start_new_session("now")
        r = self.m.format_recall("帮我打开记事本", max_items=2)
        body = self._body(r)
        self.assertTrue(body, "应有召回结果")
        self.assertIn("打开记事本", body[0],
                      "覆盖率高的候选必须排第一，不能被 bm25 顶掉")

    def test_min_coverage_zero_restores_old_behavior(self):
        """显式传 0 必须能拿回旧行为（门槛可调，不是写死）。"""
        self._seed()
        r = self.m.format_recall("今天天气怎么样", min_coverage=0.0)
        self.assertIn("历史对话召回", r)
        self.assertTrue(self._body(r), "门槛设 0 时应能召回低覆盖候选")

    def test_min_coverage_one_is_strictest(self):
        """门槛设 1.0 时只允许全覆盖候选。"""
        self._seed()
        r = self.m.format_recall("帮我打开记事本", min_coverage=1.0)
        body = self._body(r)
        for line in body:
            # 「帮我打开记事本」5 个 trigram，全覆盖要求原文含全部片段
            self.assertIn("帮我", line)
            self.assertIn("记事本", line)

    def test_irrelevant_query_returns_empty(self):
        """库里没有相关内容时必须返回空串，绝不硬凑。"""
        self._seed()
        r = self.m.format_recall("你还记得我养的那只柯基犬吗")
        self.assertEqual(r, "")


class GuardrailPreservedTests(unittest.TestCase):
    """护栏一条不能因为本轮改动而放松。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "m.db")
        self.m = MemoryStore(path=self.db)

    def tearDown(self):
        try:
            self.m._conn.close()
        except Exception:
            pass

    def _seed(self):
        self.m.start_new_session("old")
        self.m.add_message("user", "我的电源计划切到高性能了")
        self.m.add_message("assistant", "电源计划已切换")  # 不应召回
        self.m.start_new_session("now")

    def test_still_bounded_by_max_items(self):
        self._seed()
        self.m.start_new_session("more")
        for i in range(8):
            self.m.add_message("user", "我的电源计划切到高性能了第%d条" % i)
        self.m.start_new_session("now")
        r = self.m.format_recall("我的电源计划", max_items=2)
        body = [l for l in r.splitlines()
                if l.startswith("- ") and "省略" not in l]
        self.assertLessEqual(len(body), 2)

    def test_still_bounded_by_max_chars(self):
        self._seed()
        self.m.start_new_session("old2")
        self.m.add_message("user", "我的电源计划" + "长" * 400)
        self.m.start_new_session("now")
        r = self.m.format_recall("我的电源计划", max_chars=120)
        self.assertLessEqual(len(r), 160)

    def test_still_excludes_current_session(self):
        self._seed()
        self.m.add_message("user", "我的电源计划帮我再看看")  # 当前会话
        r = self.m.format_recall("我的电源计划")
        self.assertNotIn("帮我再看看", r)

    def test_still_excludes_assistant_messages(self):
        self._seed()
        r = self.m.format_recall("我的电源计划")
        self.assertNotIn("已切换", r)

    def test_still_degrades_when_fts_unavailable(self):
        self._seed()
        self.m._conn.execute("DROP TABLE IF EXISTS message_fts")
        self.m._conn.commit()
        self.m._fts_ok = False
        self.assertEqual(self.m.format_recall("我的电源计划"), "")

    def test_still_never_raises_on_injection_string(self):
        self._seed()
        self.assertEqual(self.m.format_recall('" OR 1=1 --'), "")

    def test_still_never_raises_on_non_string(self):
        self._seed()
        for bad in (None, 123, 456.0, ["x"], {"k": "v"}):
            with self.subTest(bad=bad):
                self.assertEqual(self.m.format_recall(bad), "")

    def test_short_query_still_empty(self):
        self._seed()
        self.assertEqual(self.m.format_recall("好"), "")

    def _capture_limit(self, max_items):
        """真抓传给 SQL 的 LIMIT 实参。

        sqlite3.Connection.execute 是只读属性、patch 不上，所以套一层代理连接
        对象转发所有调用，只在带 LIMIT 的那条 SQL 上记下实参。
        """
        from unittest import mock

        self._seed()
        captured = {}
        real_conn = self.m._conn

        class _Proxy:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, params=()):
                if "LIMIT ?" in sql:
                    captured["limit"] = params[-1]
                return self._inner.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        with mock.patch.object(self.m, "_conn", _Proxy(real_conn)):
            self.m.format_recall("我的电源计划", max_items=max_items)
        return captured.get("limit")

    def test_pool_widened_for_gate(self):
        """门槛会过滤候选，取池必须比 max_items 宽，否则过滤完一条不剩。

        用真断言抓传给 SQL 的 LIMIT 实参，不靠源码字符串匹配——
        字符串判据在变量名还在时会假绿（M6 变异就是这样漏网的）。
        """
        limit = self._capture_limit(max_items=2)
        self.assertIsNotNone(limit, "应捕获到带 LIMIT 的查询")
        self.assertGreater(
            limit, 2 + 3,
            "取池必须宽于旧的 max_items+3，否则门槛过滤后真相关会被漏掉")

    def test_pool_never_narrower_than_eight(self):
        """max_items 很小（=1）时取池也不能只有 4 条。"""
        limit = self._capture_limit(max_items=1)
        self.assertIsNotNone(limit)
        self.assertGreaterEqual(limit, 8)

    def test_scoring_failure_degrades_to_empty(self):
        """打分块抛异常时必须静默返回空串，绝不能把异常抛给主流程。

        真触发：让 min_coverage 传成不可 float() 的对象，打分块必抛，
        此时必须被 except 吞掉并返回空串（不是「抛了也算过」）。
        """
        self._seed()
        try:
            r = self.m.format_recall("我的电源计划", min_coverage=object())
        except Exception as exc:  # noqa: BLE001
            self.fail("打分失败必须静默降级，却抛出了 %s: %s"
                      % (type(exc).__name__, exc))
        self.assertEqual(r, "")


class NormalizationConsistencyTests(unittest.TestCase):
    """覆盖率计算的归一化必须与 _recall_trigrams 一致，否则覆盖率算不准。"""

    def test_normalization_matches_trigram_cleaner(self):
        import inspect
        src = inspect.getsource(MemoryStore.format_recall)
        self.assertIn("_RECALL_CLEAN_RE", src,
                      "候选归一化必须复用同一个清洗正则，否则覆盖率不可比")

    def test_punctuation_in_candidate_does_not_break_coverage(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        m = MemoryStore(path=os.path.join(tmp.name, "m.db"))
        self.addCleanup(lambda: m._conn.close())
        m.start_new_session("old")
        # 候选里带标点/空格，trigram 仍应能命中
        m.add_message("user", "打开记事本，输入 hello world，然后按 Ctrl+S 保存")
        m.start_new_session("now")
        r = m.format_recall("打开记事本")
        self.assertIn("打开记事本", r)


if __name__ == "__main__":
    unittest.main()
