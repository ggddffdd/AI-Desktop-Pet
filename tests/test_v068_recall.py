"""v0.68.0 阶段3起点：历史对话召回（RAG 方案A）双向判据。

只召回跨会话 role='user' 消息，按 bm25 排序、严格有界；FTS 不可用静默降级；
注入点在 chat_panel 上下文（config 可关）。召回是脑层改动，判据重点守住
「不外泄当前会话、不注入陈旧 assistant 回答、不无界、不崩主流程」。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import config as cfg, memory  # noqa: E402
from app.chat_panel import ChatPanel  # noqa: E402
from app.memory import MemoryStore, _recall_trigrams  # noqa: E402


class RecallHelperTests(unittest.TestCase):
    """三字片段清洗：注入字符剥离、短查询空、英文/中文混合。"""

    def test_trigrams_chinese(self):
        toks = _recall_trigrams("项目路径")
        self.assertIn("项目路", toks)
        self.assertIn("目路径", toks)

    def test_trigrams_strips_injection(self):
        # 引号/分号/星号等 FTS 语法字符必须被清洗掉，绝不能进 MATCH
        toks = _recall_trigrams('项目路径"; DROP TABLE messages; --')
        self.assertTrue(all(all(c.isalnum() for c in t) for t in toks))
        self.assertNotIn('"', "".join(toks))
        self.assertNotIn(";", "".join(toks))

    def test_trigrams_short_query_empty(self):
        self.assertEqual(_recall_trigrams("好"), [])
        self.assertEqual(_recall_trigrams(""), [])
        self.assertEqual(_recall_trigrams("ab"), [])
        self.assertEqual(_recall_trigrams(None), [])

    def test_trigrams_bounded(self):
        toks = _recall_trigrams("这是一个很长很长的中文查询文本用来测界限")
        self.assertLessEqual(len(toks), memory._RECALL_MAX_TRIGRAMS)


class RecallStoreTests(unittest.TestCase):
    """format_recall：跨会话召回、排除当前会话/assistant、有界、降级。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "m.db")
        self.m = MemoryStore(path=self.db)

    def tearDown(self):
        # 关闭 SQLite 连接（WAL 会锁文件），否则临时目录清理报 WinError 32
        try:
            self.m._conn.close()
        except Exception:
            pass

    def _seed(self):
        # 当前会话一条（不应被召回）
        self.m.add_message("user", "今天天气不错")
        # 旧会话历史
        self.m.start_new_session("old")
        self.m.add_message("user", "上次你让我查过D盘的项目路径")
        self.m.add_message("assistant", "上次的项目路径我已经发你了")  # 匹配关键词，但不应召回
        self.m.add_message("user", "我的电源计划切到高性能了")
        # 回到新会话当当前会话
        self.m.start_new_session("now")

    def test_recall_cross_session_user_only(self):
        self._seed()
        r = self.m.format_recall("电源计划")
        self.assertIn("电源计划", r)
        self.assertIn("历史对话召回", r)
        self.assertNotIn("项目路径", r)  # 未命中该词

    def test_recall_excludes_current_session(self):
        self._seed()
        self.m.add_message("user", "电源计划帮我再看看")  # 当前会话，不应召回
        r = self.m.format_recall("电源计划")
        self.assertNotIn("帮我再看看", r)

    def test_recall_excludes_assistant(self):
        self._seed()
        r = self.m.format_recall("项目路径")
        self.assertIn("上次你让我查过", r)  # 用户消息
        self.assertNotIn("我已经发你", r)   # 匹配关键词的 assistant 回答不注入

    def test_recall_bounded_items(self):
        self._seed()
        self.m.start_new_session("more")
        for i in range(6):
            self.m.add_message("user", f"电源计划相关的历史记录第{i}条")
        self.m.start_new_session("now")
        r = self.m.format_recall("电源计划", max_items=2)
        # 最多 2 条正文 + 可能 1 条省略提示
        body_lines = [l for l in r.splitlines() if l.startswith("- ")]
        self.assertLessEqual(len([l for l in body_lines if "省略" not in l]), 2)

    def test_recall_bounded_chars(self):
        self._seed()
        long_msg = "电源计划" + "长" * 400
        self.m.start_new_session("old2")
        self.m.add_message("user", long_msg)
        self.m.start_new_session("now")
        r = self.m.format_recall("电源计划", max_chars=120)
        self.assertLessEqual(len(r), 160)

    def test_recall_short_query_empty(self):
        self._seed()
        self.assertEqual(self.m.format_recall("好"), "")

    def test_recall_degrade_when_fts_unavailable(self):
        self._seed()
        # 真实模拟 FTS 不可用：表不存在 + 标志关闭
        self.m._conn.execute("DROP TABLE IF EXISTS message_fts")
        self.m._conn.commit()
        self.m._fts_ok = False
        self.assertEqual(self.m.format_recall("电源计划"), "")

    def test_recall_never_raises_on_bad_query(self):
        self._seed()
        # 极端注入串也不能抛异常，只能返回空——真断言不抛，不是「抛了也算过」。
        # v0.68.0 收尾：_recall_trigrams 调用已挪进 format_recall 自己的 try 块，
        # 不再依赖调用方（chat_panel）外层 try 才能兜住。
        r = self.m.format_recall('" OR 1=1 --')
        self.assertEqual(r, "")

    def test_recall_never_raises_on_non_string_query(self):
        """类型异常也必须在 format_recall 自己的契约内吞掉，不靠调用方兜底。"""
        self._seed()
        for bad in (None, 123, 456.0, ["not", "a", "string"], {"k": "v"}):
            with self.subTest(bad=bad):
                r = self.m.format_recall(bad)
                self.assertEqual(r, "")

    def test_backfill_indexes_existing_messages(self):
        # 模拟老库：先建表插消息，再新建 MemoryStore 触发回填
        old = MemoryStore(path=self.db)
        old.add_message("user", "旧库消息电源计划")
        old.start_new_session("z")
        old.add_message("user", "旧库第二条电源计划")
        # 明确让第二个会话是最新会话（同一时钟刻度下 updated_at 可能并列，
        # 导致 _latest_or_new_session 选错——测试数据时序问题，非生产 bug）
        old._conn.execute(
            "UPDATE sessions SET updated_at=updated_at+1 WHERE id=?",
            (int(old.session_id),),
        )
        old._conn.commit()
        old._conn.close()
        m2 = MemoryStore(path=self.db)
        try:
            self.assertEqual(m2.session_id, 2)  # 最新会话是当前会话
            r = m2.format_recall("电源计划")
            self.assertIn("旧库消息", r)          # 旧会话消息被回填召回
            self.assertNotIn("旧库第二条", r)     # 当前会话的不召回
        finally:
            m2._conn.close()


class RecallConfigTests(unittest.TestCase):
    def test_recall_default_enabled(self):
        # 默认值必须在 system 段（读取端 chat_panel/settings_panel 都读 system）；
        # 曾在 agent 段，此处 assertIn 会红，避免 get(..., True) 兜底假绿。
        d = cfg.DEFAULTS["system"]
        self.assertIn("recall_enabled", d)
        self.assertIn("recall_max_items", d)
        self.assertIn("recall_max_chars", d)
        self.assertTrue(d["recall_enabled"])
        self.assertEqual(int(d["recall_max_items"]), 2)


class RecallChatPanelTests(unittest.TestCase):
    """注入点：开启时注入召回块，关闭时完全不调用 format_recall。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.addCleanup(setattr, cfg, "MEMORY_DB", self.old_db)
        self.chat = ChatPanel({
            "ai": {"api_key": "sk-test"},
            "agent": {"summary_after_messages": 999},
            "system": {"recall_enabled": True},
        })

    def tearDown(self):
        self.chat.shutdown()
        self.chat.app.processEvents() if hasattr(self.chat, "app") else None
        self.app.processEvents()

    def _send(self, text):
        # 让 build_messages 被调用时能捕获 env_text；_start_worker 不真跑。
        import app.chat_panel as cp
        captured = {}
        orig = cp.ai_client.build_messages
        def fake_build(config, user_content, history, env_text, **kw):
            captured["env_text"] = env_text
            return [{"role": "user", "content": user_content}]
        cp.ai_client.build_messages = fake_build
        try:
            with patch.object(ChatPanel, "_start_worker", return_value=None):
                self.chat.input.setText(text)
                self.chat.send()
        finally:
            cp.ai_client.build_messages = orig
        return captured

    def test_recall_injected_when_enabled(self):
        self.chat.memory.start_new_session("old")
        self.chat.memory.add_message("user", "上次聊过电源计划")
        self.chat.memory.start_new_session("now")
        with patch.object(self.chat.memory, "format_recall",
                          return_value="RECALL_BLOCK") as mr:
            captured = self._send("电源计划现在怎么样")
        mr.assert_called_once()
        self.assertIn("RECALL_BLOCK", captured.get("env_text", ""))

    def test_recall_skipped_when_disabled(self):
        # send() 内部会 cfg.load() 重新读配置，必须 patch load 让关闭生效
        with patch("app.chat_panel.cfg.load") as fake_load, \
             patch.object(self.chat.memory, "format_recall") as mr:
            fake_load.return_value = {"system": {"recall_enabled": False}}
            captured = self._send("电源计划现在怎么样")
        mr.assert_not_called()
        self.assertNotIn("RECALL_BLOCK", captured.get("env_text", ""))


if __name__ == "__main__":
    unittest.main()
