"""v1.0.33：隔很久再续话时，旧对话不能当本轮指代的答案（不串台）。

2026-12-18 实录：会话 s54 从 12-09 一直续到 12-18，12-13 的「打开剪映」还在
上下文里；当天「deep 有没有自动更新」→「DeepSeek Harness」→「帮我查一下他
是不是在更新」，模型把「他」绑成 5 天前的剪映，还编出「剪映在运行 CPU 0.0%」
的实测数字（任务 396 零工具动作、journal 只有 task_start/journal_closed）。

判据（纯函数优先）：
1. stale_gap_notice：≥6 小时的间隔才返回提示，写明实际天数/小时；时间戳缺失、
   非法、倒退一律空串（宁可不提，不打断正常对话）。
2. MemoryStore.last_message_at：空会话 0.0；有消息返回 created_at；新会话归零。
3. ChatPanel.send：上一条消息隔 5 天 → 给模型的 messages 在最后一条用户消息之前
   插入 system「旧对话边界」提示，旧历史仍保留（「继续上次那个」还能用）；
   上一条是刚刚 → 不插；语音回合插提示后位置仍正确。
4. 主提示词带两条新铁律：指代只绑本轮话题、没调工具不许说「查到了」报数字。
"""
import os
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import ai_client, config as cfg
from app.brain import history as history_util
from app.memory import MemoryStore


class StaleGapNoticeTests(unittest.TestCase):
    def test_default_threshold_is_six_hours(self):
        self.assertEqual(history_util.STALE_GAP_SECONDS, 6 * 3600)

    def test_recent_gap_returns_empty(self):
        now = 1_800_000_000.0
        self.assertEqual(history_util.stale_gap_notice(now - 60, now), "")
        self.assertEqual(history_util.stale_gap_notice(now - 6 * 3600 + 1, now), "")

    def test_threshold_boundary_is_inclusive(self):
        now = 1_800_000_000.0
        text = history_util.stale_gap_notice(now - 6 * 3600, now)
        self.assertIn("旧对话边界", text)
        self.assertIn("6 小时", text)

    def test_days_span_written_with_real_days(self):
        now = 1_800_000_000.0
        text = history_util.stale_gap_notice(now - 5 * 86400 - 30, now)
        self.assertIn("5 天", text)
        self.assertIn("不要", text)  # 明确禁止拿旧对象顶替
        self.assertIn("旧对话", text)

    def test_invalid_or_missing_timestamps_return_empty(self):
        now = 1_800_000_000.0
        for bad in (None, 0, "", "abc", float("nan")):
            self.assertEqual(history_util.stale_gap_notice(bad, now), "",
                             "非法时间戳 %r 不该弹提示" % (bad,))
        # 时间倒退（时钟回拨）也不提示
        self.assertEqual(history_util.stale_gap_notice(now + 100, now), "")


class LastMessageAtTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self._tmp.name, "memory.db"))

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()

    def test_empty_session_returns_zero(self):
        self.assertEqual(self.store.last_message_at(), 0.0)

    def test_returns_created_at_of_newest_message(self):
        before = time.time() - 1
        self.store.add_message("user", "第一句")
        self.store.add_message("assistant", "回一句")
        at = self.store.last_message_at()
        self.assertGreaterEqual(at, before)
        self.assertLessEqual(at, time.time() + 1)

    def test_new_session_resets_to_zero(self):
        self.store.add_message("user", "旧会话")
        self.assertGreater(self.store.last_message_at(), 0.0)
        self.store.start_new_session()
        self.assertEqual(self.store.last_message_at(), 0.0)


class ChatPanelStaleGapTests(unittest.TestCase):
    CHAT_CONFIG = {
        "ai": {},
        "agent": {"max_model_rounds": 2},
        "system": {"enable_env_awareness": False},
    }

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from app.chat_panel import ChatPanel
        self.ChatPanel = ChatPanel
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "memory.db")
        self.chat = ChatPanel(dict(self.CHAT_CONFIG))

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _send_and_capture(self, text):
        captured = {}

        def fake_start_worker(messages, **kwargs):
            captured["messages"] = [dict(m) for m in messages]

        with patch.object(self.chat, "_start_worker", side_effect=fake_start_worker), \
             patch.object(cfg, "load", return_value=self.chat.config):
            self.chat.input.setText(text)
            self.chat.send()
        return captured.get("messages") or []

    def _seed_old_message(self, text, age_seconds):
        mid = self.chat.memory.add_message("user", text)
        stamp = time.time() - age_seconds
        self.chat.memory._conn.execute(
            "UPDATE messages SET created_at=? WHERE id=?", (stamp, mid))
        self.chat.memory._conn.commit()
        # 正常情况下 ChatPanel 启动时会从库里读回历史；这里同步一下。
        self.chat.history = self.chat.memory.recent_messages(limit=40)
        return mid

    def test_old_history_gets_boundary_notice_before_user_message(self):
        self._seed_old_message("打开剪映。", 5 * 86400)
        messages = self._send_and_capture("帮我查一下他是不是在更新。")
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[-1]["role"], "user")
        boundary = messages[-2]
        self.assertEqual(boundary["role"], "system")
        self.assertIn("旧对话边界", boundary["content"])
        self.assertIn("5 天", boundary["content"])
        # 旧历史仍保留（用户说「继续上次那个」还能用），不能悄悄删掉
        joined = "\n".join(str(m.get("content")) for m in messages)
        self.assertIn("打开剪映。", joined)

    def test_recent_history_gets_no_boundary_notice(self):
        self._seed_old_message("刚说完的一句话", 60)
        messages = self._send_and_capture("再说一遍")
        joined = "\n".join(str(m.get("content")) for m in messages)
        self.assertNotIn("旧对话边界", joined)

    def test_notice_stays_adjacent_to_user_message_on_voice_turn(self):
        self.chat._voice_input_pending = True
        self._seed_old_message("打开剪映。", 5 * 86400)
        messages = self._send_and_capture("帮我看看内存占用")
        self.assertEqual(messages[-1]["role"], "user")
        self.assertIn("旧对话边界", messages[-2]["content"])
        # 语音提示仍在最前面（第 1/2 位），没把边界提示挤乱
        self.assertIn("本轮是语音对话", messages[1]["content"])


class PromptRuleTests(unittest.TestCase):
    def test_system_prompt_has_stale_referent_rule(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("指代铁律（v1.0.33）", prompt)
        self.assertIn("几天前打开过剪映，不代表今天新问题里的「他」是剪映", prompt)
        self.assertIn("旧对话", prompt)

    def test_system_prompt_bans_fabricated_search_result(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("没查证就说查到了是编造（v1.0.33）", prompt)
        self.assertIn("本轮没有任何工具返回实测数据时", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
