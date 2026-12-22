# -*- coding: utf-8 -*-
"""v0.45.0 变异验证：语音控制面的每个改动点改坏必红、字节级还原。

覆盖：确认框登记/语音应答/超时默认拒绝/停止与刹车关框并出声/状态消息分级朗读/
停止词模糊匹配与口语修饰/排队请求等播报/执行期麦克风待命/热键开口/接线。

铁律：绝不用 git restore。还原时写回原始字节，并核对 SHA-256 与改动前一致。
"""
import hashlib
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

T = "tests.test_v045_voice_control"
T_V044 = "tests.test_v044_unverified_not_failure"
T_SC = "tests.test_fix_shortcut"

MUTATIONS = [
    # ---- 确认框登记 / 超时 ----
    {
        "name": "A. 超时到点改成批准",
        "file": "main.py",
        "old": '                if confirm_gate.resolve(t, False, "timeout"):\n',
        "new": '                if confirm_gate.resolve(t, True, "timeout"):  # MUTATION\n',
        "tests": [f"{T}.ConfirmArmTests.test_arming_speaks_and_starts_timeout_that_refuses"],
    },
    {
        "name": "B. 确认框弹出不登记（语音/超时/停止都关不了框）",
        "file": "main.py",
        "old": '        token = confirm_gate.begin(\n            spoken, _confirmation_closer(box, is_dialog), voice_allowed=voice_allowed\n        )\n',
        "new": '        token = 0  # MUTATION\n',
        "tests": [f"{T}.ConfirmArmTests.test_dialog_variant_uses_accept_reject",
                  f"{T}.ConfirmArmTests.test_voice_yes_closes_as_approved"],
    },
    {
        "name": "C. 超时不启动定时器",
        "file": "main.py",
        "old": '        seconds = voice_control.confirmation_timeout_seconds(cfg.load())\n        if seconds > 0:\n',
        "new": '        seconds = voice_control.confirmation_timeout_seconds(cfg.load())\n        if False:  # MUTATION\n',
        "tests": [f"{T}.ConfirmArmTests.test_arming_speaks_and_starts_timeout_that_refuses"],
    },
    {
        "name": "D. 超时 0 也启动定时器（配置成一直等却照样超时）",
        "file": "main.py",
        "old": '        if seconds > 0:\n            def _on_confirm_timeout(',
        "new": '        if True:  # MUTATION\n            def _on_confirm_timeout(',
        "tests": [f"{T}.ConfirmArmTests.test_zero_timeout_starts_no_timer"],
    },
    {
        "name": "E. 用户亲手点完不注销登记",
        "file": "main.py",
        "old": '        reason = confirm_gate.take_reason(token)\n        confirm_gate.release(token)\n',
        "new": '        reason = confirm_gate.take_reason(token)  # MUTATION\n',
        "tests": [f"{T}.ConfirmArmTests.test_settle_by_hand_does_not_close_again",
                  f"{T}.ConfirmArmTests.test_timeout_after_user_clicked_does_nothing"],
    },
    {
        "name": "F. 确认期间不朗读待确认内容",
        "file": "main.py",
        "old": '        if voice_bar.listening_mode:\n            voice_bar.speak_confirmation(spoken)\n',
        "new": '        if False:  # MUTATION\n            voice_bar.speak_confirmation(spoken)\n',
        "tests": [f"{T}.ConfirmArmTests.test_arming_speaks_and_starts_timeout_that_refuses"],
    },
    {
        "name": "G. 超时原因记成「用户取消」",
        "file": "main.py",
        "old": '                refused = _confirmation_refusal(box_reason)\n',
        "new": '                refused = "用户取消"  # MUTATION\n',
        "tests": [f"{T}.MainWiringTests.test_confirm_refusal_messages_distinguish_timeout_from_user"],
    },
    {
        "name": "H. 超时默认值不是 90 秒",
        "file": "app/voice_control.py",
        "old": '        raw = system.get("confirm_timeout_seconds", 90)\n',
        "new": '        raw = system.get("confirm_timeout_seconds", 0)  # MUTATION\n',
        "tests": [f"{T}.TimeoutConfigTests.test_default_is_90_seconds"],
    },
    {
        "name": "I. 负数超时被放行",
        "file": "app/voice_control.py",
        "old": '    if value < 0:\n        return 90\n',
        "new": '    if False:  # MUTATION\n        return 90\n',
        "tests": [f"{T}.TimeoutConfigTests.test_invalid_values_fall_back_to_default"],
    },
    # ---- 语音应答 ----
    {
        "name": "J. 语音「可以」不关框",
        "file": "main.py",
        "old": '                confirm_gate.resolve(token, approved, "voice")\n',
        "new": '                pass  # MUTATION\n',
        "tests": [f"{T}.TranscriptRoutingTests.test_voice_yes_approves_open_dialog_without_queuing",
                  f"{T}.TranscriptRoutingTests.test_voice_no_refuses_open_dialog"],
    },
    {
        "name": "K. 确认期间普通内容被当成应答吞掉",
        "file": "main.py",
        "old": '            answer = voice_control.classify_confirm_answer(text)\n            if answer:\n',
        "new": '            answer = voice_control.classify_confirm_answer(text)\n            if True:  # MUTATION\n',
        "tests": [f"{T}.TranscriptRoutingTests.test_other_speech_is_forwarded_unchanged"],
    },
    {
        "name": "L. 「不可以」被当成同意（子串匹配）",
        "file": "app/voice_control.py",
        "old": '        if lowered in _YES_WORDS:\n            return "yes"\n',
        "new": '        if lowered in _YES_WORDS or "可以" in lowered:  # MUTATION\n            return "yes"\n',
        "tests": [f"{T}.ConfirmAnswerTests.test_negation_wins_over_yes_substring",
                  f"{T}.ConfirmAnswerTests.test_non_answers_are_not_treated_as_approval_or_refusal"],
    },
    {
        "name": "M. 没有确认框时「可以」也被拦下",
        "file": "main.py",
        "old": '        if token is not None and confirm_gate.is_active(token):\n            # 「停下 / 紧急刹车」不是应答',
        "new": '        if True:  # MUTATION\n            # 「停下 / 紧急刹车」不是应答',
        "tests": [f"{T}.TranscriptRoutingTests.test_no_dialog_forwards_everything"],
    },
    {
        "name": "N. 拒绝时确认框按同意关闭",
        "file": "app/voice_control.py",
        "old": '            closer(bool(approved))\n',
        "new": '            closer(True)  # MUTATION\n',
        "tests": [f"{T}.ConfirmGateTests.test_reject_all_closes_every_open_dialog_as_refused",
                  f"{T}.ConfirmGateTests.test_resolve_closes_dialog_once"],
    },
    {
        "name": "O. 应答关框后谎报「没关成」",
        "file": "app/voice_control.py",
        "old": '        if callable(closer):\n            closer(bool(approved))\n        return True\n',
        "new": '        if callable(closer):\n            closer(bool(approved))\n        return False  # MUTATION\n',
        "tests": [f"{T}.ConfirmGateTests.test_resolve_closes_dialog_once",
                  f"{T}.ConfirmArmTests.test_arming_speaks_and_starts_timeout_that_refuses"],
    },
    {
        "name": "P. 注销时仍然回调关框",
        "file": "app/voice_control.py",
        "old": '        """用户亲手点了按钮、框已自己关上：只注销登记，不再回调关框。"""\n        self._active.pop(token, None)\n',
        "new": '        """用户亲手点了按钮、框已自己关上：只注销登记，不再回调关框。"""\n        entry = self._active.pop(token, None)\n        if entry and callable(entry.get("closer")):\n            entry["closer"](False)\n',
        "tests": [f"{T}.ConfirmGateTests.test_release_does_not_call_closer"],
    },
    # ---- 停止 / 刹车关框并出声 ----
    {
        "name": "Q. 停止时不关确认框",
        "file": "main.py",
        "old": '        confirm_gate.reject_all("stopped")\n        try:\n            tray.showMessage("小伴", "已停止当前任务；已完成动作保留", msecs=5000)\n',
        "new": '        try:  # MUTATION\n            tray.showMessage("小伴", "已停止当前任务；已完成动作保留", msecs=5000)\n',
        "tests": [f"{T}.StopFeedbackTests.test_stop_closes_dialog_shows_tray_and_speaks"],
    },
    {
        "name": "R. 停止后不出声确认",
        "file": "main.py",
        "old": '            voice_bar.speak_reply("好的，已停止。")\n',
        "new": '            pass  # MUTATION\n',
        "tests": [f"{T}.StopFeedbackTests.test_stop_closes_dialog_shows_tray_and_speaks"],
    },
    {
        "name": "S. 紧急刹车不关确认框",
        "file": "main.py",
        "old": '        confirm_gate.reject_all("stopped")\n        if voice_bar.listening_mode:\n            voice_bar.speak_reply(\n                "已紧急刹车。"',
        "new": '        if voice_bar.listening_mode:  # MUTATION\n            voice_bar.speak_reply(\n                "已紧急刹车。"',
        "tests": [f"{T_V044}.BrakeIdempotentTests.test_brake_after_plain_stop_still_cancels_and_rolls_back",
                  f"{T}.MainWiringTests.test_brake_closes_dialogs_and_speaks"],
    },
    # ---- 状态消息 ----
    {
        "name": "T. 失败类状态不再朗读",
        "file": "main.py",
        "old": '        if level == "speak" and voice_bar.listening_mode:\n',
        "new": '        if False and level == "speak" and voice_bar.listening_mode:  # MUTATION\n',
        "tests": [f"{T}.StatusRoutingTests.test_failure_is_spoken_and_shown"],
    },
    {
        "name": "U. 朗读失败被再次朗读（循环）",
        "file": "app/voice_control.py",
        "old": '    if text.startswith(_NO_RESPEAK_PREFIXES):\n        return "tray"\n',
        "new": '    if False and text.startswith(_NO_RESPEAK_PREFIXES):  # MUTATION\n        return "tray"\n',
        "tests": [f"{T}.StatusSeverityTests.test_tts_failure_is_not_respoken"],
    },
    {
        "name": "V. 失败关键词失效",
        "file": "app/voice_control.py",
        "old": '    if any(marker in text for marker in _ALERT_MARKERS):\n        return "speak"\n',
        "new": '    if False and any(marker in text for marker in _ALERT_MARKERS):  # MUTATION\n        return "speak"\n',
        "tests": [f"{T}.StatusSeverityTests.test_failures_are_spoken"],
    },
    {
        "name": "W. 声纹未通过的噪音也弹提示",
        "file": "app/voice_control.py",
        "old": '    if text.startswith(_SILENT_STATUS_PREFIXES):\n        return "ignore"\n',
        "new": '    if False and text.startswith(_SILENT_STATUS_PREFIXES):  # MUTATION\n        return "ignore"\n',
        "tests": [f"{T}.StatusSeverityTests.test_noise_is_ignored"],
    },
    # ---- 停止词 ----
    {
        "name": "X. 模糊阈值失效（「停止播放音乐」被判停止）",
        "file": "app/voice_control.py",
        "old": '_FUZZY_THRESHOLD = 0.8\n',
        "new": '_FUZZY_THRESHOLD = 0.4  # MUTATION\n',
        "tests": [f"{T}.StopFuzzyTests.test_fuzzy_helper_rules",
                  f"{T}.StopFuzzyTests.test_do_not_stop_phrases_pass"],
    },
    {
        "name": "Y. 模糊匹配不再排除否定停止的前缀",
        "file": "app/voice_control.py",
        "old": '    if len(core) < 3 or core.startswith(_NOT_STOP_PREFIXES):\n        return ""\n',
        "new": '    if len(core) < 3:  # MUTATION\n        return ""\n',
        "tests": [f"{T}.StopFuzzyTests.test_fuzzy_helper_rules"],
    },
    {
        "name": "Z. 模糊匹配不再要求首字相同",
        "file": "app/voice_control.py",
        "old": '            if not key or len(key) < 3 or key[0] != core[0]:\n',
        "new": '            if not key or len(key) < 3:  # MUTATION\n',
        "tests": [f"{T}.StopFuzzyTests.test_fuzzy_helper_rules"],
    },
    {
        "name": "AA. 模糊匹配对 1–2 字的词也生效",
        "file": "app/voice_control.py",
        "old": '            if not key or len(key) < 3 or key[0] != core[0]:\n',
        "new": '            if not key or key[0] != core[0]:  # MUTATION\n',
        "tests": [f"{T}.StopFuzzyTests.test_fuzzy_helper_rules"],
    },
    {
        "name": "AB. 不剥口语修饰（「先停一下」又叫不停）",
        "file": "app/chat_panel.py",
        "old": '        stripped = voice_control.strip_speech_filler(core)\n',
        "new": '        stripped = core  # MUTATION\n',
        "tests": [f"{T}.StopFuzzyTests.test_spoken_filler_is_stripped"],
    },
    {
        "name": "AC. 剥修饰时把核心剥空",
        "file": "app/voice_control.py",
        "old": '    while len(new) > 1 and new[-1] in _TRAILING_CHARS:\n',
        "new": '    while new and new[-1] in _TRAILING_CHARS:  # MUTATION\n',
        "tests": [f"{T}.StopFuzzyTests.test_strip_speech_filler_steps"],
    },

    # ---- 排队请求等播报 ----
    {
        "name": "AE. 排队请求不等播报就发（抢话）",
        "file": "app/chat_panel.py",
        "old": '        if callable(check) and check():\n',
        "new": '        if False and callable(check) and check():  # MUTATION\n',
        "tests": [f"{T}.VoiceQueueHoldTests.test_holds_while_speech_is_playing"],
    },
    {
        "name": "AF. 回复自然结束不发结束通知",
        "file": "app/voice.py",
        "old": '        self.speech_finished.emit()\n        callback = self._speech_callback\n',
        "new": '        callback = self._speech_callback  # MUTATION\n',
        "tests": [f"{T}.VoiceBarTests.test_is_speaking_and_speech_finished"],
    },
    {
        "name": "AG. 被打断的回复不发结束通知",
        "file": "app/voice.py",
        "old": '        if was_speaking:\n            self.speech_finished.emit()\n',
        "new": '        if False:  # MUTATION\n            self.speech_finished.emit()\n',
        "tests": [f"{T}.VoiceBarTests.test_is_speaking_and_speech_finished"],
    },
    {
        "name": "AH. is_speaking 漏掉进度播报",
        "file": "app/voice.py",
        "old": '        return bool(self._reply_mode or self._progress_mode)\n',
        "new": '        return bool(self._reply_mode)  # MUTATION\n',
        "tests": [f"{T}.VoiceBarTests.test_is_speaking_and_speech_finished"],
    },
    # ---- 执行期麦克风待命 / 热键 ----
    {
        "name": "AI. 指令发出后麦克风不回待命（执行期叫不停）",
        "file": "app/voice.py",
        "old": '        QTimer.singleShot(0, self._resume_idle_capture)\n',
        "new": '        pass  # MUTATION\n',
        "tests": [f"{T}.VoiceBarTests.test_mic_returns_to_wake_word_standby_after_command"],
    },
    {
        "name": "AJ. 回待命时抢掉正在进行的聆听",
        "file": "app/voice.py",
        "old": '                or self._awaiting_wake_command or self._continuous_active\n                or self._reply_mode or self._progress_mode):\n            return\n        self._reset_vad()\n        self._start_capture()\n        if self._task_busy:',
        "new": '                or self._progress_mode):  # MUTATION\n            return\n        self._reset_vad()\n        self._start_capture()\n        if self._task_busy:',
        "tests": [f"{T}.VoiceBarTests.test_resume_does_not_touch_other_listening_states"],
    },
    {
        "name": "AK. 进入任务时不让麦克风回待命",
        "file": "app/voice.py",
        "old": '        self._task_busy = bool(busy)\n        if self._task_busy:\n            self._resume_idle_capture()\n',
        "new": '        self._task_busy = bool(busy)  # MUTATION\n',
        "tests": [f"{T}.VoiceBarTests.test_busy_note_tells_user_they_can_interrupt"],
    },
    {
        "name": "AL. 麦克风关着时热键也开指令窗",
        "file": "app/voice.py",
        "old": '        """开一个 8 秒的指令窗口：唤醒词命中、或用户按热键直接开口都走这里。"""\n        if not self.listening_mode:\n            return False\n',
        "new": '        """开一个 8 秒的指令窗口：唤醒词命中、或用户按热键直接开口都走这里。"""\n        if False:  # MUTATION\n            return False\n',
        "tests": [f"{T}.VoiceBarTests.test_hotkey_opens_command_window"],
    },
    {
        "name": "AM. 麦克风开着时热键仍去开聊天窗",
        "file": "main.py",
        "old": '        if voice_bar.listening_mode and voice_bar.begin_command():\n            return\n        open_chat("")\n',
        "new": '        open_chat("")  # MUTATION\n',
        "tests": [f"{T}.MainWiringTests.test_hotkey_speaks_when_mic_is_on"],
    },
    # ---- 接线 ----
    {
        "name": "AN. 状态消息仍无人接收",
        "file": "main.py",
        "old": '    voice_bar.status_message.connect(on_voice_status)\n',
        "new": '    pass  # MUTATION\n',
        "tests": [f"{T}.MainWiringTests.test_wiring_lines_present"],
    },
    {
        "name": "AO. 任务忙闲状态不同步给语音条",
        "file": "main.py",
        "old": '    chat.busy_changed.connect(voice_bar.set_task_busy)\n',
        "new": '    pass  # MUTATION\n',
        "tests": [f"{T}.MainWiringTests.test_wiring_lines_present"],
    },
    {
        "name": "AP. 播报结束不触发补发排队请求",
        "file": "main.py",
        "old": '    voice_bar.speech_finished.connect(chat.resume_voice_queue)\n',
        "new": '    pass  # MUTATION\n',
        "tests": [f"{T}.MainWiringTests.test_wiring_lines_present"],
    },
    {
        "name": "AQ. 不再启动自动开麦",
        "file": "main.py",
        "old": '        QTimer.singleShot(1200, lambda: voice_bar.button.setChecked(True))\n',
        "new": '        pass  # MUTATION\n',
        "tests": [f"{T}.MainWiringTests.test_wiring_lines_present"],
    },
    # ---- edge-tts 限时（真机发现偶发 30 秒不出音频） ----
    {
        "name": "AR. edge-tts 到点不回退 DeepSeek 朗读（确认框一直不出声）",
        "file": "app/voice.py",
        "old": '        index = self._speech_synth_index if self._speech_queue is not None else None\n        self._on_edge_tts_failed(\n            f"edge-tts {limit} 秒内没有返回音频", self._speak_turn, index)\n',
        "new": '        return  # MUTATION\n',
        "tests": [f"{T}.EdgeTtsDeadlineTests.test_slow_edge_falls_back_to_deepseek"],
    },
    {
        "name": "AS. 音频到达后定时器仍会触发回退",
        "file": "app/voice.py",
        "old": '        turn = self._speak_turn if turn is None else turn\n        self._edge_deadline.stop()\n        self._edge_deadline_worker = None\n',
        "new": '        turn = self._speak_turn if turn is None else turn  # MUTATION\n',
        "tests": [f"{T}.EdgeTtsDeadlineTests.test_audio_arrival_stops_deadline"],
    },
    {
        "name": "AT. 限时设成 0 仍然限时",
        "file": "app/voice.py",
        "old": '        if limit > 0:\n            self._edge_deadline_worker = worker\n',
        "new": '        if True:  # MUTATION\n            self._edge_deadline_worker = worker\n',
        "tests": [f"{T}.EdgeTtsDeadlineTests.test_zero_disables_deadline"],
    },
    {
        "name": "AU. 换了新一次合成后旧定时器仍回退",
        "file": "app/voice.py",
        "old": '        if not self.listening_mode or worker is None or self.tts_worker is not worker:\n',
        "new": '        if not self.listening_mode or worker is None:  # MUTATION\n',
        "tests": [f"{T}.EdgeTtsDeadlineTests.test_deadline_ignores_replaced_worker"],
    },
    {
        "name": "AV. edge-tts 限时默认值不是 8 秒",
        "file": "app/voice_control.py",
        "old": '        raw = system.get("edge_tts_timeout_seconds", 8)\n',
        "new": '        raw = system.get("edge_tts_timeout_seconds", 0)  # MUTATION\n',
        "tests": [f"{T}.EdgeTtsDeadlineTests.test_timeout_config"],
    },
    {
        "name": "AW. worker 自己报失败后定时器不停",
        "file": "app/voice.py",
        "old": '    def _on_edge_tts_failed(self, message, turn=None, index=None):\n        self._edge_deadline.stop()\n        self._edge_deadline_worker = None\n',
        "new": '    def _on_edge_tts_failed(self, message, turn=None, index=None):  # MUTATION\n',
        "tests": [f"{T}.EdgeTtsDeadlineTests.test_worker_failure_stops_deadline"],
    },
    {
        "name": "AX. 停止回复后定时器不停",
        "file": "app/voice.py",
        "old": '        self._speech_callback = None\n        self._clear_sentence_state()\n        self._edge_deadline.stop()\n        self._edge_deadline_worker = None\n        self.barge_detector.reset()\n',
        "new": '        self._speech_callback = None\n        self._clear_sentence_state()\n        self.barge_detector.reset()\n',
        "tests": [f"{T}.EdgeTtsDeadlineTests.test_stop_reply_and_session_off_stop_deadline"],
    },
    # ---- 打包后校正桌面快捷方式（tools/fix_shortcut.py）----
    {
        "name": "BA. 指向已正确也改写（冲掉用户自定义图标）",
        "file": "tools/fix_shortcut.py",
        "old": "    if target_is_correct(old_target, old_workdir, exe, new_dir):\n",
        "new": "    if False:  # MUTATION\n",
        "tests": [f"{T_SC}.FakeShortcutTests.test_already_correct_does_not_write_or_backup"],
    },
    {
        "name": "BB. 工作目录不对也算正确",
        "file": "tools/fix_shortcut.py",
        "old": '    return _same(target or "", exe) and _same(workdir or "", dir_)\n',
        "new": '    return _same(target or "", exe)  # MUTATION\n',
        "tests": [f"{T_SC}.FakeShortcutTests.test_wrong_workdir_only_is_repaired"],
    },
    {
        "name": "BC. 改写失败不还原备份",
        "file": "tools/fix_shortcut.py",
        "old": "        shutil.copy2(backup, lnk)\n",
        "new": "        pass  # MUTATION\n",
        "tests": [f"{T_SC}.FakeShortcutTests.test_failed_rewrite_restores_original_bytes"],
    },
    {
        "name": "BD. 读完快捷方式不校验就报成功",
        "file": "tools/fix_shortcut.py",
        "old": "        if not _same(new_target, exe):\n",
        "new": "        if False:  # MUTATION\n",
        "tests": [f"{T_SC}.FakeShortcutTests.test_readback_target_mismatch_is_restored"],
    },
    {
        "name": "BE. 读回的工作目录不校验",
        "file": "tools/fix_shortcut.py",
        "old": "        if not _same(new_workdir, new_dir):\n",
        "new": "        if False:  # MUTATION\n",
        "tests": [f"{T_SC}.FakeShortcutTests.test_readback_workdir_mismatch_is_restored"],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    return result.returncode, (result.stderr or result.stdout)[-600:]


def main():
    failed = []
    only = tuple(arg.upper() for arg in sys.argv[1:])
    selected = [m for m in MUTATIONS if not only or m["name"].upper().startswith(only)]
    if not selected:
        print("没有匹配的变异：", only)
        return 1
    for mutation in selected:
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
        with open(path, "rb") as fh:
            original = fh.read()
        before = hashlib.sha256(original).hexdigest()
        bom = original.startswith(b"\xef\xbb\xbf")
        text = original.decode("utf-8-sig" if bom else "utf-8")
        crlf = "\r\n" in text
        normalized = text.replace("\r\n", "\n")
        count = normalized.count(mutation["old"])
        if count != 1:
            failed.append((mutation["name"], f"变异点数量异常：{count}（预期 1）"))
            print(f"  [SKIP] {mutation['name']}：变异点数量 {count}")
            continue
        mutated = normalized.replace(mutation["old"], mutation["new"], 1)
        if crlf:
            mutated = mutated.replace("\n", "\r\n")
        payload = (b"\xef\xbb\xbf" if bom else b"") + mutated.encode("utf-8")
        try:
            with open(path, "wb") as fh:
                fh.write(payload)
            for target in mutation["tests"]:
                code, output = run_test(target)
                if code == 0:
                    failed.append((mutation["name"], f"判据没变红：{target}"))
                    print(f"  [FAIL] {target}")
                else:
                    print(f"  [RED OK] {target}")
        finally:
            with open(path, "wb") as fh:
                fh.write(original)
        if hashlib.sha256(open(path, "rb").read()).hexdigest() != before:
            failed.append((mutation["name"], "还原后字节不一致"))
            print("  [RESTORE FAIL] 字节不一致")
        for target in mutation["tests"]:
            code, output = run_test(target)
            if code != 0:
                failed.append((mutation["name"], f"还原后判据仍红：{target}"))
                print(f"  [RESTORE FAIL] {target}\n{output}")
            else:
                print(f"  [RESTORED GREEN] {mutation['name']} :: {target}")
    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(selected)}/{len(selected)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
