"""v0.45.0 语音控制面：阶段 1 判据。

覆盖：
1. 确认框语音应答判定（classify_confirm_answer）：只认短促明确的答复；
   带其它内容的句子不算应答（既不当同意也不当拒绝）。
2. 确认框登记簿（ConfirmGate）：登记/应答/超时/停止关框/注销。
3. 确认超时配置（默认 90 秒、0 = 一直等、非法值回落默认）。
4. 状态消息分级（status_severity）：失败类朗读；朗读自身失败只弹托盘（防循环）。
5. 停止词模糊匹配：多一个字仍能叫停；「别停下」「停止播放音乐」不误杀。
6. 排队语音请求等上一条播完再发（ChatPanel）。
7. 语音条：任务执行期回到唤醒词待命（A1）、speech_finished、热键开口。
8. main 接线：确认框登记+超时+语音应答、停止关框并出声、状态消息有人接收。
"""
import ast
import os
import types
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from app import voice_control
from app.chat_panel import ChatPanel, classify_voice_interrupt
from app.voice import VoiceBar

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _main_function(name):
    with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source)
    node = next(node for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name == name)
    return node, ast.get_source_segment(source, node)


def _main_source():
    with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as handle:
        return handle.read()


# ---------------------------------------------------------------- 1. 应答判定
class ConfirmAnswerTests(unittest.TestCase):
    def test_yes_words(self):
        for text in ("可以", "好的", "行", "同意", "允许", "确认", "对", "是的",
                     "没问题", "批准", "执行吧", "小伴小伴，可以", "那就同意吧",
                     "嗯", "好吧", "OK"):
            with self.subTest(text=text):
                self.assertEqual(voice_control.classify_confirm_answer(text), "yes")

    def test_no_words(self):
        for text in ("不行", "不要", "不", "不可以", "取消", "拒绝", "算了", "否",
                     "不同意", "停", "别做", "不用了", "不了", "小伴，不要吧",
                     "那就算了吧", "先不要", "不要执行"):
            with self.subTest(text=text):
                self.assertEqual(voice_control.classify_confirm_answer(text), "no")

    def test_non_answers_are_not_treated_as_approval_or_refusal(self):
        for text in ("", "。。。", "打开记事本", "帮我把这个文件改一下名字",
                     "可以再打开一个计算器吗", "不要太快", "不停", "别停下",
                     "x" * 13):
            with self.subTest(text=text):
                self.assertEqual(voice_control.classify_confirm_answer(text), "")

    def test_negation_wins_over_yes_substring(self):
        # 「不可以」含「可以」，必须整体判定为拒绝。
        self.assertEqual(voice_control.classify_confirm_answer("不可以"), "no")
        self.assertEqual(voice_control.classify_confirm_answer("不同意"), "no")


# ---------------------------------------------------------------- 2. 登记簿
class ConfirmGateTests(unittest.TestCase):
    def test_begin_and_latest(self):
        gate = voice_control.ConfirmGate()
        self.assertIsNone(gate.latest)
        first = gate.begin("打开记事本")
        second = gate.begin("创建文件")
        self.assertEqual(gate.latest, second)
        self.assertEqual(gate.active_count(), 2)
        self.assertEqual(gate.spoken_text(first), "打开记事本")
        self.assertTrue(gate.is_active(first))
        self.assertFalse(gate.is_active(999))

    def test_resolve_closes_dialog_once(self):
        closed = []
        gate = voice_control.ConfirmGate()
        token = gate.begin("打开记事本", lambda approved: closed.append(approved))
        self.assertTrue(gate.resolve(token, True, "voice"))
        self.assertFalse(gate.is_active(token))
        self.assertEqual(closed, [True])
        refused = gate.begin("创建文件", lambda approved: closed.append(approved))
        self.assertTrue(gate.resolve(refused, False, "timeout"))
        self.assertEqual(closed, [True, False], "拒绝必须按拒绝方向关框")
        # 重复应答：框已经关了，不再二次回调
        self.assertFalse(gate.resolve(token, False, "voice"))
        self.assertEqual(closed, [True, False])
        self.assertEqual(gate.take_reason(token), "voice")

    def test_reject_all_closes_every_open_dialog_as_refused(self):
        closed = []
        gate = voice_control.ConfirmGate()
        for label in ("A", "B"):
            gate.begin(label, lambda approved, label=label: closed.append((label, approved)))
        tokens = gate.reject_all("stopped")
        self.assertEqual(len(tokens), 2)
        self.assertEqual(closed, [("A", False), ("B", False)])
        self.assertEqual(gate.active_count(), 0)
        self.assertEqual(gate.take_reason(tokens[0]), "stopped")

    def test_release_does_not_call_closer(self):
        closed = []
        gate = voice_control.ConfirmGate()
        token = gate.begin("A", lambda approved: closed.append(approved))
        gate.release(token)
        self.assertEqual(closed, [])
        self.assertFalse(gate.is_active(token))
        self.assertEqual(gate.take_reason(token), "")

    def test_closer_failure_does_not_leave_dialog_registered(self):
        def boom(_approved):
            raise RuntimeError("窗口已经没了")
        gate = voice_control.ConfirmGate()
        token = gate.begin("A", boom)
        with self.assertRaises(RuntimeError):
            gate.resolve(token, False, "timeout")
        self.assertFalse(gate.is_active(token))

    def test_closer_is_optional(self):
        gate = voice_control.ConfirmGate()
        token = gate.begin("A")
        self.assertTrue(gate.resolve(token, False, "timeout"))


# ---------------------------------------------------------------- 3. 超时配置
class TimeoutConfigTests(unittest.TestCase):
    def test_default_is_90_seconds(self):
        self.assertEqual(voice_control.confirmation_timeout_seconds({}), 90)
        self.assertEqual(
            voice_control.confirmation_timeout_seconds({"system": {}}), 90)
        self.assertEqual(
            voice_control.confirmation_timeout_seconds({"system": {"confirm_timeout_seconds": None}}), 90)

    def test_zero_means_wait_forever(self):
        self.assertEqual(
            voice_control.confirmation_timeout_seconds(
                {"system": {"confirm_timeout_seconds": 0}}), 0)

    def test_invalid_values_fall_back_to_default(self):
        for bad in (-5, "abc", "12x", [1], object()):
            with self.subTest(bad=bad):
                self.assertEqual(
                    voice_control.confirmation_timeout_seconds(
                        {"system": {"confirm_timeout_seconds": bad}}), 90)

    def test_upper_bound(self):
        self.assertEqual(
            voice_control.confirmation_timeout_seconds(
                {"system": {"confirm_timeout_seconds": 99999}}), 3600)

    def test_defaults_declared_in_config(self):
        from app import config as cfg
        self.assertIs(cfg.DEFAULTS["system"]["confirm_timeout_seconds"], 90)
        self.assertIs(cfg.DEFAULTS["system"]["voice_autostart"], False)


# ---------------------------------------------------------------- 4. 状态分级
class StatusSeverityTests(unittest.TestCase):
    def test_failures_are_spoken(self):
        for text in ("请求失败：401 Unauthorized", "朗读失败：edge-tts 不可用，且没有 DeepSeek Key 兜底。",
                     "没有检测到麦克风，请检查 Windows 音频输入设置。",
                     "确认窗口打开失败：xxx", "操作超时", "密钥无效", "网络断开"):
            if text.startswith("朗读失败"):
                continue  # 单独在 test_tts_failure_is_not_respoken 里判
            with self.subTest(text=text):
                self.assertEqual(voice_control.status_severity(text), "speak")

    def test_tts_failure_is_not_respoken(self):
        # 朗读失败再朗读会再失败一次，形成循环：只允许弹托盘。
        self.assertEqual(
            voice_control.status_severity("朗读失败：edge-tts 不可用，且没有 DeepSeek Key 兜底。"),
            "tray")

    def test_routine_status_only_tray(self):
        for text in ("已执行：打开记事本", "等待确认：打开记事本", "计划内执行：点击确定"):
            with self.subTest(text=text):
                self.assertEqual(voice_control.status_severity(text), "tray")

    def test_noise_is_ignored(self):
        for text in ("", "声纹未通过（相似度 0.31），已忽略", "已忽略打断前的旧语音识别结果",
                     "声纹确认不可用，已放行：模型缺失"):
            with self.subTest(text=text):
                self.assertEqual(voice_control.status_severity(text), "ignore")

    def test_none_is_ignore(self):
        self.assertEqual(voice_control.status_severity(None), "ignore")


# ---------------------------------------------------------------- 5. 模糊停止词
class StopFuzzyTests(unittest.TestCase):
    def test_extra_character_still_stops(self):
        for text in ("取消当前的任务", "停止当前的任务", "停止全部任务吧", "紧急取消吧"):
            with self.subTest(text=text):
                self.assertIn(classify_voice_interrupt(text), ("stop", "emergency"))

    def test_new_short_forms_stop(self):
        for text in ("停", "停停", "停下来", "终止任务", "到此为止", "不用继续",
                     "小伴小伴，停下来", "先停一下"):
            with self.subTest(text=text):
                self.assertEqual(classify_voice_interrupt(text), "stop")

    def test_spoken_filler_is_stripped(self):
        # 旧实现的贪婪正则从不生效：「先停一下」一直被当成普通内容排队。
        for text in ("先停一下", "你现在先停下吧", "请暂停", "你先停", "麻烦先停下啊",
                     "停好了", "快停下吧"):
            with self.subTest(text=text):
                self.assertEqual(classify_voice_interrupt(text), "stop")

    def test_filler_stripping_does_not_create_false_stops(self):
        for text in ("我先走了", "你先忙", "请稍等", "快好了", "马上好"):
            with self.subTest(text=text):
                self.assertEqual(classify_voice_interrupt(text), "pass")

    def test_strip_speech_filler_steps(self):
        strip = voice_control.strip_speech_filler
        self.assertEqual(strip("你现在先停下吧"), "现在先停下")
        self.assertEqual(strip("现在先停下"), "先停下")
        self.assertEqual(strip("先停下"), "停下")
        self.assertEqual(strip("停"), "停")
        self.assertEqual(strip("好吧"), "好", "语气词剥完至少留一个字")
        self.assertEqual(strip(""), "")

    def test_do_not_stop_phrases_pass(self):
        for text in ("别停下", "别停下来", "不停", "不要停", "继续", "继续执行",
                     "停止播放音乐", "暂停播放视频", "停止之后帮我打开计算器"):
            with self.subTest(text=text):
                self.assertEqual(classify_voice_interrupt(text), "pass")

    def test_fuzzy_helper_rules(self):
        emergency = ("紧急刹车",)
        stop = ("取消当前任务", "停止操作")
        self.assertEqual(voice_control.fuzzy_interrupt_match("取消当前的任务", emergency, stop), "stop")
        self.assertEqual(voice_control.fuzzy_interrupt_match("停止播放音乐", emergency, stop), "")
        self.assertEqual(voice_control.fuzzy_interrupt_match("别停下来", emergency, stop), "")
        # 首字不同不比；少于 3 字不比
        self.assertEqual(voice_control.fuzzy_interrupt_match("中止当前任务", emergency, stop), "")
        self.assertEqual(voice_control.fuzzy_interrupt_match("停", emergency, stop), "")
        self.assertEqual(voice_control.fuzzy_interrupt_match("", emergency, stop), "")
        # 否定停止的前缀即使高度相似也不命中
        self.assertEqual(
            voice_control.fuzzy_interrupt_match("继续执行吗", (), ("继续执行吧",)), "")
        # 首字不同即使高度相似也不命中
        self.assertEqual(
            voice_control.fuzzy_interrupt_match("甲消当前任务", (), ("取消当前任务",)), "")
        # 1–2 字的词不参与模糊匹配（太短，几乎任何同首字短句都能撞上）
        self.assertEqual(voice_control.fuzzy_interrupt_match("别动吧", (), ("别动",)), "")


# ---------------------------------------------------------------- 6. 排队请求
class VoiceQueueHoldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _make_chat(self):
        chat = ChatPanel({"ai": {"stream": False}, "agent": {"max_model_rounds": 2}})
        chat._busy = False
        return chat

    def test_holds_while_speech_is_playing(self):
        chat = self._make_chat()
        chat.speech_active_check = lambda: True
        chat.voice_queue.append("再打开计算器")
        sent = []
        try:
            with patch.object(chat, "send", side_effect=lambda: sent.append(chat.input.text())):
                chat._send_next_voice()
                self.assertEqual(sent, [], "上一条还在朗读，不能抢话")
                self.assertEqual(chat.voice_queue, ["再打开计算器"])
                self.assertTrue(chat._voice_hold)
                chat.speech_active_check = lambda: False
                chat.resume_voice_queue()
                self.assertEqual(sent, ["再打开计算器"])
                self.assertEqual(chat.voice_queue, [])
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_sends_immediately_when_nothing_is_playing(self):
        chat = self._make_chat()
        chat.speech_active_check = lambda: False
        chat.voice_queue.append("再打开计算器")
        sent = []
        try:
            with patch.object(chat, "send", side_effect=lambda: sent.append(1)):
                chat._send_next_voice()
                self.assertEqual(sent, [1])
                self.assertEqual(chat.voice_queue, [])
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_sends_when_check_not_injected(self):
        chat = self._make_chat()
        chat.voice_queue.append("再打开计算器")
        sent = []
        try:
            with patch.object(chat, "send", side_effect=lambda: sent.append(1)):
                chat._send_next_voice()
                self.assertEqual(sent, [1])
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_never_sends_while_busy_even_if_silent(self):
        chat = self._make_chat()
        chat._busy = True
        chat.voice_queue.append("再打开计算器")
        sent = []
        try:
            with patch.object(chat, "send", side_effect=lambda: sent.append(1)):
                chat._send_next_voice()
                self.assertEqual(sent, [])
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_resume_without_hold_is_noop(self):
        chat = self._make_chat()
        chat.speech_active_check = lambda: False
        sent = []
        try:
            with patch.object(chat, "send", side_effect=lambda: sent.append(1)):
                chat.resume_voice_queue()
                self.assertEqual(sent, [])
        finally:
            chat.shutdown()
            chat.deleteLater()

    def test_busy_changed_signal_tracks_state(self):
        chat = self._make_chat()
        seen = []
        chat.busy_changed.connect(lambda busy: seen.append(busy))
        try:
            chat._set_busy(True)
            chat._set_busy(False)
            self.assertEqual(seen, [True, False])
        finally:
            chat.shutdown()
            chat.deleteLater()


# ---------------------------------------------------------------- 7. 语音条
class VoiceBarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _bar(self):
        bar = VoiceBar({"pet": {"always_on_top": False},
                        "system": {"enable_voice_input": True}})
        bar.listening_mode = True
        bar._wake_command_timer.stop()
        return bar

    def _recognized(self, bar, text):
        bar._asr_turn = bar.turns.next()
        heard = []
        bar.transcript_ready.connect(heard.append)
        with patch("app.voice.correct_asr_app_names", side_effect=lambda t: t), \
             patch("app.voice.speaker.load_voiceprint", return_value=None):
            bar._on_recognized(text)
        self.app.processEvents()
        return heard

    def test_mic_returns_to_wake_word_standby_after_command(self):
        # A1：指令发出后执行期也能听到唤醒词（以前要到第一条进度播报才重开）。
        bar = self._bar()
        try:
            with patch.object(bar, "_start_capture") as capture:
                bar.recording = False
                heard = self._recognized(bar, "打开记事本")
                self.assertEqual(heard, ["打开记事本"])
                capture.assert_called_once()
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_busy_note_tells_user_they_can_interrupt(self):
        bar = self._bar()
        try:
            with patch.object(bar, "_start_capture"):
                bar.recording = False
                bar.set_task_busy(True)
                self.assertIn("执行中", bar.note.text())
                self.assertIn("叫停", bar.note.text())
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_resume_does_not_touch_other_listening_states(self):
        bar = self._bar()
        try:
            for attr in ("_awaiting_wake_command", "_continuous_active",
                         "_reply_mode", "_progress_mode"):
                with self.subTest(attr=attr):
                    setattr(bar, attr, True)
                    with patch.object(bar, "_start_capture") as capture:
                        bar.recording = False
                        bar._resume_idle_capture()
                        capture.assert_not_called()
                    setattr(bar, attr, False)
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_resume_skipped_when_voice_session_off_or_already_recording(self):
        bar = self._bar()
        try:
            with patch.object(bar, "_start_capture") as capture:
                bar.listening_mode = False
                bar.recording = False
                bar._resume_idle_capture()
                bar.listening_mode = True
                bar.recording = True
                bar._resume_idle_capture()
                capture.assert_not_called()
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_is_speaking_and_speech_finished(self):
        bar = self._bar()
        finished = []
        bar.speech_finished.connect(lambda: finished.append(1))
        try:
            self.assertFalse(bar.is_speaking())
            bar._reply_mode = True
            self.assertTrue(bar.is_speaking())
            with patch.object(bar, "_start_capture"):
                bar._finish_reply_playback()
            self.assertEqual(finished, [1])
            self.assertFalse(bar.is_speaking())
            bar._reply_mode = True
            bar._stop_reply()
            self.assertEqual(finished, [1, 1])
            bar._progress_mode = True
            self.assertTrue(bar.is_speaking())
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_stop_reply_without_reply_mode_emits_nothing(self):
        bar = self._bar()
        finished = []
        bar.speech_finished.connect(lambda: finished.append(1))
        try:
            bar._stop_reply()
            self.assertEqual(finished, [])
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_hotkey_opens_command_window(self):
        bar = self._bar()
        try:
            with patch.object(bar, "_start_capture") as capture:
                self.assertTrue(bar.begin_command())
                self.assertTrue(bar._awaiting_wake_command)
                self.assertTrue(bar._wake_command_timer.isActive())
                capture.assert_called_once()
                bar.listening_mode = False
                self.assertFalse(bar.begin_command())
        finally:
            bar.shutdown()
            bar.deleteLater()

    def test_speak_confirmation_delegates_to_speak_reply(self):
        bar = self._bar()
        try:
            with patch.object(bar, "speak_reply", return_value="ok") as speak:
                self.assertEqual(bar.speak_confirmation("可以吗"), "ok")
                speak.assert_called_once_with("可以吗")
        finally:
            bar.shutdown()
            bar.deleteLater()


# ---------------------------------------------------------------- 7b. edge-tts 限时
class _FakeEdgeWorker(QObject):
    """不联网的 edge-tts 替身：只有信号和空操作。"""
    audio_ready = Signal(bytes)
    failed = Signal(str)

    def __init__(self, text="", config=None, parent=None):
        super().__init__(parent)

    def start(self):
        pass

    def isRunning(self):
        return False

    def stop(self):
        pass

    def wait(self, _ms=0):
        return True

    def deleteLater(self):
        pass


class EdgeTtsDeadlineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _bar(self, limit=1):
        bar = VoiceBar({"pet": {"always_on_top": False}, "system": {"enable_voice_input": True}})
        bar.listening_mode = True
        bar._speak_turn = bar.turns.next()
        bar._tts_fallback_text = "小伴请求执行：打开记事本"
        bar._tts_fallback_config = {"system": {"edge_tts_timeout_seconds": limit}}
        return bar

    def _close(self, bar):
        bar.shutdown()
        bar.deleteLater()

    def test_timeout_config(self):
        pick = voice_control.edge_tts_timeout_seconds
        self.assertEqual(pick({}), 8)
        self.assertEqual(pick({"system": {"edge_tts_timeout_seconds": 0}}), 0)
        self.assertEqual(pick({"system": {"edge_tts_timeout_seconds": -3}}), 0)
        self.assertEqual(pick({"system": {"edge_tts_timeout_seconds": None}}), 8)
        self.assertEqual(pick({"system": {"edge_tts_timeout_seconds": "abc"}}), 8)
        self.assertEqual(pick({}, 100), 9, "长文本每 100 字多给 1 秒")
        self.assertEqual(pick({}, 3000), 38)
        self.assertEqual(pick({}, 9000), 60, "上限 60 秒")
        self.assertEqual(pick({}, "x"), 8)

    def test_default_declared_in_config(self):
        from app import config as cfg
        self.assertIs(cfg.DEFAULTS["system"]["edge_tts_timeout_seconds"], 8)

    def test_slow_edge_falls_back_to_deepseek(self):
        bar = self._bar(limit=1)
        try:
            with patch("app.voice.EdgeTtsWorker", _FakeEdgeWorker), \
                 patch.object(bar, "_try_ds_tts") as ds:
                bar._try_edge_tts()
                self.assertTrue(bar._edge_deadline.isActive(), "合成启动时必须限时")
                bar._on_edge_tts_timeout()
                ds.assert_called_once()
                self.assertIn("秒内没有返回音频", ds.call_args[0][0])
                self.assertIsNone(bar._edge_deadline_worker)
                # 再到点一次不会重复回退
                bar._on_edge_tts_timeout()
                ds.assert_called_once()
        finally:
            self._close(bar)

    def test_audio_arrival_stops_deadline(self):
        bar = self._bar(limit=1)
        try:
            with patch("app.voice.EdgeTtsWorker", _FakeEdgeWorker), \
                 patch.object(bar, "_try_ds_tts") as ds, \
                 patch.object(bar, "player", MagicMock()):
                bar._reply_mode = True
                bar._try_edge_tts()
                self.assertTrue(bar._edge_deadline.isActive())
                bar._play_reply(b"audio", bar._speak_turn)
                self.assertFalse(bar._edge_deadline.isActive(), "音频到了就不该再限时")
                bar._on_edge_tts_timeout()
                ds.assert_not_called()
        finally:
            self._close(bar)

    def test_deadline_ignores_replaced_worker(self):
        bar = self._bar(limit=1)
        try:
            with patch("app.voice.EdgeTtsWorker", _FakeEdgeWorker), \
                 patch.object(bar, "_try_ds_tts") as ds:
                bar._try_edge_tts()
                bar.tts_worker = _FakeEdgeWorker()  # 已经换成新一次合成
                bar._on_edge_tts_timeout()
                ds.assert_not_called()
        finally:
            self._close(bar)

    def test_worker_failure_stops_deadline(self):
        bar = self._bar(limit=1)
        try:
            with patch("app.voice.EdgeTtsWorker", _FakeEdgeWorker), \
                 patch.object(bar, "_try_ds_tts") as ds:
                bar._try_edge_tts()
                bar._on_edge_tts_failed("edge-tts 朗读失败：网络", bar._speak_turn)
                self.assertFalse(bar._edge_deadline.isActive())
                bar._on_edge_tts_timeout()
                ds.assert_called_once()  # 只有失败那一次回退，到点不再重复
        finally:
            self._close(bar)

    def test_zero_disables_deadline(self):
        bar = self._bar(limit=0)
        try:
            with patch("app.voice.EdgeTtsWorker", _FakeEdgeWorker):
                bar._try_edge_tts()
                self.assertFalse(bar._edge_deadline.isActive())
                self.assertEqual(bar._arm_edge_deadline(bar.tts_worker, bar._speak_turn), 0)
        finally:
            self._close(bar)

    def test_stop_reply_and_session_off_stop_deadline(self):
        for action in ("_stop_reply", "_turn_off"):
            with self.subTest(action=action):
                bar = self._bar(limit=1)
                try:
                    with patch("app.voice.EdgeTtsWorker", _FakeEdgeWorker):
                        bar._try_edge_tts()
                        self.assertTrue(bar._edge_deadline.isActive())
                        getattr(bar, action)()
                        self.assertFalse(bar._edge_deadline.isActive())
                finally:
                    self._close(bar)


# ---------------------------------------------------------------- 8. main 接线
class _FakeTimer:
    calls = []

    @classmethod
    def singleShot(cls, msec, callback):
        cls.calls.append((msec, callback))


class _FakeVoiceBar:
    def __init__(self, listening=True):
        self.listening_mode = listening
        self.spoken = []
        self.statuses = []
        self.begun = 0

    def speak_reply(self, text):
        self.spoken.append(text)

    speak_confirmation = speak_reply

    def show_status(self, text):
        self.statuses.append(text)

    def begin_command(self):
        self.begun += 1
        return True


class _FakeChat:
    def __init__(self):
        self.statuses = []
        self.submitted = []

    def append_status(self, text):
        self.statuses.append(text)

    def submit_transcript(self, text):
        self.submitted.append(text)


class _FakeBox:
    def __init__(self):
        self.events = []

    def done(self, button):
        self.events.append(("done", button))

    def accept(self):
        self.events.append(("accept",))

    def reject(self):
        self.events.append(("reject",))


def _confirmation_namespace(config=None, listening=True):
    """把 main 里与确认框相关的四个闭包抽出来，在假环境里执行。"""
    namespace = {
        "QTimer": _FakeTimer,
        "QMessageBox": QMessageBox,
        "cfg": types.SimpleNamespace(load=lambda: config or {}),
        "confirm_gate": voice_control.ConfirmGate(),
        "voice_bar": _FakeVoiceBar(listening),
        "chat": _FakeChat(),
        "voice_control": voice_control,
    }
    for name in ("_confirmation_closer", "_confirmation_hint", "_arm_confirmation",
                 "_settle_confirmation", "_confirmation_refusal"):
        exec(compile(ast.Module(body=[_main_function(name)[0]], type_ignores=[]),
                    "main.py", "exec"), namespace)
    _FakeTimer.calls.clear()
    return namespace


class ConfirmArmTests(unittest.TestCase):
    def test_arming_speaks_and_starts_timeout_that_refuses(self):
        ns = _confirmation_namespace({"system": {"confirm_timeout_seconds": 30}})
        gate = ns["confirm_gate"]
        box = _FakeBox()
        token = ns["_arm_confirmation"](box, "小伴请求执行：打开记事本", False)
        self.assertEqual(ns["voice_bar"].spoken, ["小伴请求执行：打开记事本"])
        self.assertEqual([m for m, _cb in _FakeTimer.calls], [30000])
        _msec, on_timeout = _FakeTimer.calls[0]
        on_timeout()
        self.assertEqual(box.events, [("done", QMessageBox.StandardButton.No)])
        self.assertFalse(gate.is_active(token))
        self.assertEqual(ns["_settle_confirmation"](token), "timeout")
        self.assertTrue(any("没有执行" in s for s in ns["chat"].statuses))
        self.assertEqual(len(ns["voice_bar"].spoken), 2, "超时要出声告知")

    def test_voice_yes_closes_as_approved(self):
        ns = _confirmation_namespace()
        gate = ns["confirm_gate"]
        box = _FakeBox()
        token = ns["_arm_confirmation"](box, "打开记事本", False)
        self.assertTrue(gate.resolve(token, True, "voice"))
        self.assertEqual(box.events, [("done", QMessageBox.StandardButton.Yes)])
        self.assertEqual(ns["_settle_confirmation"](token), "voice")

    def test_dialog_variant_uses_accept_reject(self):
        ns = _confirmation_namespace()
        box = _FakeBox()
        ns["_arm_confirmation"](box, "计划", True)
        ns["confirm_gate"].reject_all("stopped")
        self.assertEqual(box.events, [("reject",)])

    def test_zero_timeout_starts_no_timer(self):
        ns = _confirmation_namespace({"system": {"confirm_timeout_seconds": 0}})
        ns["_arm_confirmation"](_FakeBox(), "x", False)
        self.assertEqual(_FakeTimer.calls, [])

    def test_timeout_after_user_clicked_does_nothing(self):
        ns = _confirmation_namespace({"system": {"confirm_timeout_seconds": 5}})
        box = _FakeBox()
        token = ns["_arm_confirmation"](box, "x", False)
        _msec, on_timeout = _FakeTimer.calls[0]
        ns["_settle_confirmation"](token)  # 用户亲手点了
        on_timeout()
        self.assertEqual(box.events, [])
        self.assertEqual(ns["voice_bar"].spoken, ["x"])

    def test_no_speech_when_voice_session_off(self):
        ns = _confirmation_namespace(listening=False)
        ns["_arm_confirmation"](_FakeBox(), "x", False)
        self.assertEqual(ns["voice_bar"].spoken, [])

    def test_settle_by_hand_does_not_close_again(self):
        ns = _confirmation_namespace()
        box = _FakeBox()
        token = ns["_arm_confirmation"](box, "x", False)
        gate = ns["confirm_gate"]
        self.assertEqual(ns["_settle_confirmation"](token), "")
        self.assertEqual(box.events, [])
        self.assertFalse(gate.is_active(token), "亲手点完后登记必须注销")
        self.assertEqual(gate.active_count(), 0)

    def test_hint_mentions_voice_answer_and_timeout(self):
        ns = _confirmation_namespace({"system": {"confirm_timeout_seconds": 45}})
        self.assertIn("「可以」", ns["_confirmation_hint"]())
        self.assertIn("45 秒", ns["_confirmation_hint"]())
        self.assertEqual(
            _confirmation_namespace({"system": {"confirm_timeout_seconds": 0}})["_confirmation_hint"](),
            "\n\n语音：直接说「可以」或「不行」。")

    def test_refusal_wording_by_reason(self):
        ns = _confirmation_namespace()
        self.assertEqual(ns["_confirmation_refusal"]("timeout"), "等待确认超时，默认不执行")
        self.assertEqual(ns["_confirmation_refusal"]("stopped"), "用户停止了任务，这一步没有确认")
        self.assertEqual(ns["_confirmation_refusal"](""), "用户取消")


class TranscriptRoutingTests(unittest.TestCase):
    def _run(self, text, gate=None):
        ns = {"confirm_gate": gate or voice_control.ConfirmGate(),
              "voice_bar": _FakeVoiceBar(), "chat": _FakeChat(),
              "classify_voice_interrupt": classify_voice_interrupt,
              "voice_control": voice_control}
        exec(compile(ast.Module(body=[_main_function("on_voice_transcript")[0]], type_ignores=[]),
                    "main.py", "exec"), ns)
        ns["on_voice_transcript"](text)
        return ns

    def test_voice_yes_approves_open_dialog_without_queuing(self):
        closed = []
        gate = voice_control.ConfirmGate()
        gate.begin("打开记事本", lambda approved: closed.append(approved))
        ns = self._run("可以", gate)
        self.assertEqual(closed, [True])
        self.assertEqual(ns["chat"].submitted, [])
        self.assertEqual(ns["voice_bar"].spoken, ["好的，开始执行。"])

    def test_voice_no_refuses_open_dialog(self):
        closed = []
        gate = voice_control.ConfirmGate()
        gate.begin("打开记事本", lambda approved: closed.append(approved))
        ns = self._run("不行", gate)
        self.assertEqual(closed, [False])
        self.assertEqual(ns["chat"].submitted, [])

    def test_stop_word_goes_to_stop_path_and_leaves_dialog_to_it(self):
        gate = voice_control.ConfirmGate()
        gate.begin("打开记事本", lambda approved: self.fail("停止链路负责关框"))
        ns = self._run("停下", gate)
        self.assertEqual(ns["chat"].submitted, ["停下"])
        self.assertEqual(gate.active_count(), 1)

    def test_other_speech_is_forwarded_unchanged(self):
        gate = voice_control.ConfirmGate()
        gate.begin("打开记事本", lambda approved: None)
        ns = self._run("帮我打开计算器", gate)
        self.assertEqual(ns["chat"].submitted, ["帮我打开计算器"])

    def test_no_dialog_forwards_everything(self):
        ns = self._run("可以", voice_control.ConfirmGate())
        self.assertEqual(ns["chat"].submitted, ["可以"])


class StopFeedbackTests(unittest.TestCase):
    def _run_stopped(self, listening=True):
        closed = []
        gate = voice_control.ConfirmGate()
        gate.begin("打开记事本", lambda approved: closed.append(approved))
        tray = []
        namespace = {
            "interrupt_stop": MagicMock(),
            "stop_current_task": lambda *_a, **_k: [],
            "chat": _FakeChat(),
            "_active_action_workers": [],
            "delegate_cli": types.SimpleNamespace(client=lambda: types.SimpleNamespace(stop=lambda _x: None)),
            "tray": types.SimpleNamespace(showMessage=lambda *a, **k: tray.append(a)),
            "confirm_gate": gate,
            "voice_bar": _FakeVoiceBar(listening),
        }
        exec(compile(ast.Module(body=[_main_function("_stop_current")[0]], type_ignores=[]),
                    "main.py", "exec"), namespace)
        namespace["_stop_current"]()
        return namespace, closed, tray

    def test_stop_closes_dialog_shows_tray_and_speaks(self):
        ns, closed, tray = self._run_stopped()
        self.assertEqual(closed, [False], "停止必须关掉开着的确认框")
        self.assertEqual(tray, [("小伴", "已停止当前任务；已完成动作保留")])
        self.assertEqual(ns["voice_bar"].spoken, ["好的，已停止。"])

    def test_stop_without_voice_session_does_not_speak(self):
        ns, closed, tray = self._run_stopped(listening=False)
        self.assertEqual(closed, [False])
        self.assertEqual(ns["voice_bar"].spoken, [])


class StatusRoutingTests(unittest.TestCase):
    def _run(self, text, listening=True):
        tray = []
        ns = {"voice_control": voice_control,
              "tray": types.SimpleNamespace(showMessage=lambda *a, **k: tray.append((a, k))),
              "voice_bar": _FakeVoiceBar(listening)}
        exec(compile(ast.Module(body=[_main_function("on_voice_status")[0]], type_ignores=[]),
                    "main.py", "exec"), ns)
        ns["on_voice_status"](text)
        return tray, ns["voice_bar"]

    def test_failure_is_spoken_and_shown(self):
        tray, bar = self._run("请求失败：401 Unauthorized")
        self.assertEqual(len(tray), 1)
        self.assertEqual(tray[0][1], {"msecs": 8000})
        self.assertEqual(bar.spoken, ["小伴提醒：请求失败：401 Unauthorized"])

    def test_routine_status_only_tray(self):
        tray, bar = self._run("已执行：打开记事本")
        self.assertEqual(tray[0][1], {"msecs": 3000})
        self.assertEqual(bar.spoken, [])

    def test_ignored_status_produces_nothing(self):
        tray, bar = self._run("声纹未通过（相似度 0.31），已忽略")
        self.assertEqual(tray, [])
        self.assertEqual(bar.spoken, [])

    def test_failure_not_spoken_when_voice_session_off(self):
        tray, bar = self._run("请求失败", listening=False)
        self.assertEqual(len(tray), 1)
        self.assertEqual(bar.spoken, [])


class MainWiringTests(unittest.TestCase):
    def test_every_dialog_path_registers_with_gate(self):
        for func, arg in (("confirm_action", "box"), ("confirm_text_entry", "dialog"),
                         ("confirm_plan", "dialog")):
            with self.subTest(func=func):
                segment = _main_function(func)[1]
                self.assertIn(f"_arm_confirmation({arg},", segment)
                self.assertIn("_settle_confirmation(", segment)

    def test_wiring_lines_present(self):
        source = _main_source()
        for needle in (
            "voice_bar.status_message.connect(on_voice_status)",
            "chat.busy_changed.connect(voice_bar.set_task_busy)",
            "chat.speech_active_check = voice_bar.is_speaking",
            "voice_bar.speech_finished.connect(chat.resume_voice_queue)",
            'confirm_gate.reject_all("stopped")',
            "voice_bar.speak_reply(\"好的，已停止。\")",
            'conf.get("system", {}).get("voice_autostart")',
            "QTimer.singleShot(1200, lambda: voice_bar.button.setChecked(True))",
            "voice_bar.begin_command()",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, source)

    def test_hotkey_speaks_when_mic_is_on(self):
        ns = {"voice_bar": _FakeVoiceBar(True), "open_chat": lambda _t: self.fail("麦克风开着不该开聊天窗")}
        exec(compile(ast.Module(body=[_main_function("on_hotkey")[0]], type_ignores=[]),
                    "main.py", "exec"), ns)
        ns["on_hotkey"]()
        self.assertEqual(ns["voice_bar"].begun, 1)

    def test_hotkey_opens_chat_when_mic_is_off(self):
        opened = []
        ns = {"voice_bar": _FakeVoiceBar(False), "open_chat": lambda t: opened.append(t)}
        exec(compile(ast.Module(body=[_main_function("on_hotkey")[0]], type_ignores=[]),
                    "main.py", "exec"), ns)
        ns["on_hotkey"]()
        self.assertEqual(opened, [""])

    def test_brake_closes_dialogs_and_speaks(self):
        segment = _main_function("_interrupt_all")[1]
        self.assertIn('confirm_gate.reject_all("stopped")', segment)
        self.assertIn("已紧急刹车", segment)

    def test_config_defaults_and_settings_expose_new_keys(self):
        with open(os.path.join(ROOT, "app", "settings_panel.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('"voice_autostart": bool(self.voice_autostart_check.isChecked())', source)
        self.assertIn('"confirm_timeout_seconds": int(self.confirm_timeout_spin.value())', source)

    def test_confirm_refusal_messages_distinguish_timeout_from_user(self):
        segment = _main_function("confirm_action")[1]
        self.assertIn('_confirmation_refusal(box_reason)', segment)
        self.assertNotIn('"用户取消了这项操作。"', segment,
                         "超时/停止不能记成「用户取消」")


if __name__ == "__main__":
    unittest.main()
