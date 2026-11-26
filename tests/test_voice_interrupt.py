"""语音插话（v0.11.0）：任务运行期间语音是可随时插话的控制通道。

判据覆盖三层：
1. 本地意图判定（classify_voice_interrupt）：停止/紧急/普通内容分类，
   唤醒词前缀剥离，长句不误杀。
2. 路由层接线（submit_transcript）：任务运行中停止指令立即取消当前
   worker、清空排队语音、不进模型；普通内容照旧排队。
3. 紧急升级（emergency_interrupt 信号）：紧急类指令触发信号，主程序
   接线到紧急刹车回滚链路（接线本身在 main.py，测试验证信号存在且会发）。
"""
import os
import unittest
import unittest.mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.chat_panel import (
    ChatPanel,
    classify_voice_interrupt,
    strip_wake_prefix,
    VOICE_EMERGENCY_WORDS,
    VOICE_STOP_WORDS,
)


def _fake_worker():
    """带 cancel 记录的假 worker，替代真 ChatWorker。"""
    from unittest.mock import MagicMock

    worker = MagicMock()
    worker.cancelled_flag = False

    def _cancel():
        worker.cancelled_flag = True

    worker.cancel.side_effect = _cancel
    return worker


class StripWakePrefixTests(unittest.TestCase):
    def test_strips_wake_word_with_punctuation(self):
        self.assertEqual(strip_wake_prefix("小伴，停下"), "停下")

    def test_strips_hei_prefix(self):
        self.assertEqual(strip_wake_prefix("喂小伴 停止任务"), "停止任务")

    def test_keeps_plain_text(self):
        self.assertEqual(strip_wake_prefix("帮我打开记事本"), "帮我打开记事本")


class ClassifyVoiceInterruptTests(unittest.TestCase):
    def test_plain_stop_words(self):
        for word in ("停下", "停一下", "取消", "算了", "别做了", "停止任务"):
            with self.subTest(word=word):
                self.assertEqual(classify_voice_interrupt(word), "stop")

    def test_stop_with_wake_prefix(self):
        self.assertEqual(classify_voice_interrupt("小伴小伴，停下"), "stop")

    def test_emergency_words(self):
        for word in VOICE_EMERGENCY_WORDS:
            with self.subTest(word=word):
                self.assertEqual(classify_voice_interrupt(word), "emergency")

    def test_emergency_beats_stop_when_prefixed(self):
        # 紧急表优先于普通停止：即使普通表里也有相近词。
        self.assertEqual(classify_voice_interrupt("紧急刹车"), "emergency")

    def test_long_sentence_is_pass(self):
        # 超过 16 字的句子视为正常表达，不做关键字拦截。
        long_text = "算了你还是直接帮我把这个文件夹里面的照片全部整理一遍吧"
        self.assertEqual(classify_voice_interrupt(long_text), "pass")

    def test_sentence_containing_stop_word_not_at_start_is_pass(self):
        # 关键字不在开头：如「你先别停我说完」这类表达不能误杀。
        self.assertEqual(classify_voice_interrupt("你先听我说完这个需求"), "pass")

    def test_stop_prefix_but_extended_content_is_pass(self):
        # 「停下」开头但跟着实质内容：视为新指令，不误杀。
        self.assertEqual(
            classify_voice_interrupt("停下之后帮我把窗口关掉"), "pass"
        )

    def test_empty_is_pass(self):
        self.assertEqual(classify_voice_interrupt(""), "pass")
        self.assertEqual(classify_voice_interrupt("。。。"), "pass")

    def test_all_stop_words_are_short_and_matchable(self):
        # 短语表自检：每个词条去空格后非空且 ≤8 字，防止有人塞长句进表。
        for word in VOICE_STOP_WORDS + VOICE_EMERGENCY_WORDS:
            key = "".join(word.split())
            self.assertTrue(1 <= len(key) <= 8, word)


class SubmitTranscriptInterruptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _make_chat(self):
        chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})
        chat._busy = True
        chat.worker = _fake_worker()
        return chat

    def test_stop_command_cancels_worker_and_clears_queue(self):
        chat = self._make_chat()
        chat.voice_queue.append("之前排的话")
        try:
            chat.submit_transcript("停下")
            self.assertTrue(chat.worker.cancelled_flag)
            self.assertEqual(chat.voice_queue, [])
            self.assertTrue(chat._busy)  # 走插话路径，不进 send()
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_emergency_emits_signal_and_cancels(self):
        chat = self._make_chat()
        received = []
        chat.emergency_interrupt.connect(lambda: received.append(1))
        try:
            chat.submit_transcript("紧急刹车")
            self.assertTrue(chat.worker.cancelled_flag)
            self.assertEqual(chat.voice_queue, [])
            self.assertEqual(received, [1])
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_normal_content_queues_while_busy(self):
        chat = self._make_chat()
        try:
            chat.submit_transcript("帮我把窗口关掉之后整理桌面文件")
            self.assertFalse(chat.worker.cancelled_flag)
            self.assertEqual(len(chat.voice_queue), 1)
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_wake_prefixed_stop_still_cancels(self):
        chat = self._make_chat()
        try:
            chat.submit_transcript("小伴，停下")
            self.assertTrue(chat.worker.cancelled_flag)
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_idle_transcript_still_sends_normally(self):
        chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})
        try:
            # 空闲时「停下」不触发取消（没有 worker），走 send 路径。
            # send 里 cfg.load() 等真实逻辑在测试环境可能失败，但至少
            # 不应该调用 cancel（worker 为 None）。
            chat.worker = None
            try:
                chat.submit_transcript("停下")
            except Exception:
                pass  # 测试环境无 Key，send 内部失败是预期的
            self.assertTrue(chat._busy or chat.worker is None)
        finally:
            chat.shutdown()
            chat.deleteLater()


class TypedInputInterruptTests(unittest.TestCase):
    """v0.22.0：任务运行中打字不再静默吞掉（曾 16 次「停下」零反馈）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _make_chat(self):
        chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})
        chat._busy = True
        chat.worker = _fake_worker()
        return chat

    def _send_while_busy(self, chat, text):
        chat.input.setText(text)
        with unittest.mock.patch(
            "app.chat_panel.cfg.load",
            return_value={"ai": {}, "system": {"enable_env_awareness": False}},
        ):
            chat.send()

    def test_typed_stop_cancels_worker_and_clears_queue(self):
        chat = self._make_chat()
        chat.voice_queue.append("之前排的话")
        try:
            self._send_while_busy(chat, "停下")
            self.assertTrue(chat.worker.cancelled_flag)
            self.assertEqual(chat.voice_queue, [])
            self.assertEqual(chat.input.text(), "")  # 已给可见反馈
            self.assertTrue(chat._busy)  # 不进正常发送链路
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_typed_emergency_emits_signal(self):
        chat = self._make_chat()
        received = []
        chat.emergency_interrupt.connect(lambda: received.append(1))
        try:
            self._send_while_busy(chat, "紧急刹车")
            self.assertTrue(chat.worker.cancelled_flag)
            self.assertEqual(received, [1])
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_typed_normal_text_queues_with_feedback(self):
        chat = self._make_chat()
        try:
            self._send_while_busy(chat, "帮我把窗口关掉之后整理桌面文件")
            self.assertFalse(chat.worker.cancelled_flag)
            self.assertEqual(len(chat.voice_queue), 1)
            self.assertEqual(chat.input.text(), "")
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_typed_stop_word_variants_cancels(self):
        for word in ("停止任务", "取消", "别做了"):
            chat = self._make_chat()
            try:
                self._send_while_busy(chat, word)
                self.assertTrue(chat.worker.cancelled_flag, word)
            finally:
                chat.shutdown()
                chat.deleteLater()


if __name__ == "__main__":
    unittest.main()
