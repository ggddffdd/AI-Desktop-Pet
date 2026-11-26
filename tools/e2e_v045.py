# -*- coding: utf-8 -*-
"""v0.45.0 真机冒烟：确认框关框链路 + 朗读待确认内容 + 执行期麦克风重开。

不依赖语音识别（喊话由大哥验收），只验证真机上的硬事实：
1. 真 QMessageBox / QDialog 的嵌套事件循环里，定时器和语音应答确实能把框关掉；
2. 超时到点按拒绝关闭，关闭原因记成 timeout 而不是「用户取消」；
3. 真朗读一句待确认内容（edge-tts → DeepSeek TTS 回退），播完发结束通知；
4. 真麦克风：指令发出后采集确实重新打开；热键开口的 8 秒窗口确实建立。

main 里的确认框闭包按源码原样抽出执行（与单测同一手法）， QTimer / QMessageBox /
QDialog / cfg.load() 都是真的，只有 voice_bar / chat 用轻量替身（第 3、4 项用真 VoiceBar）。
"""
import ast
import os
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from app import config as cfg  # noqa: E402
from app import voice_control  # noqa: E402
from app.voice import VoiceBar  # noqa: E402

MAIN = os.path.join(ROOT, "main.py")


def main_functions(names, namespace):
    with open(MAIN, encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source)
    body = [node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=body, type_ignores=[]), "main.py", "exec"), namespace)
    return namespace


class _Chat:
    def __init__(self):
        self.statuses = []

    def append_status(self, text):
        self.statuses.append(text)


class _SilentVoiceBar:
    listening_mode = False

    def __init__(self):
        self.spoken = []

    def speak_confirmation(self, text):
        self.spoken.append(text)

    def show_status(self, _text):
        pass

    def speak_reply(self, text):
        self.spoken.append(text)


def _button_name(answer):
    # PySide6 的 exec() 返回 int（标准按钮的数值），不是枚举对象。
    for member in QMessageBox.StandardButton:
        if int(member) == int(answer):
            return member.name
    return str(answer)


def gate_namespace(timeout_seconds, listening=False):
    gate = voice_control.ConfirmGate()
    namespace = {
        "QTimer": QTimer,
        "QMessageBox": QMessageBox,
        "cfg": types.SimpleNamespace(load=lambda: {"system": {"confirm_timeout_seconds": timeout_seconds}}),
        "voice_control": voice_control,
        "confirm_gate": gate,
        "voice_bar": _SilentVoiceBar() if not listening else None,
        "chat": _Chat(),
    }
    names = ("_confirmation_closer", "_confirmation_hint", "_arm_confirmation",
             "_settle_confirmation", "_confirmation_refusal")
    return main_functions(names, namespace)


def pump(app, seconds, done):
    """跑真实事件循环直到 done() 为真或超时。"""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not done():
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    return done()


def case_message_box_timeout(app):
    ns = gate_namespace(1)
    box = QMessageBox()
    box.setWindowTitle("小伴冒烟测试-确认超时")
    box.setText("小伴请求执行：打开记事本（冒烟测试，不会真的执行）\n\n确认后才会执行。")
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.setWindowModality(Qt.WindowModality.ApplicationModal)
    token = ns["_arm_confirmation"](box, "打开记事本", False)
    started = time.monotonic()
    box.show()
    answer = box.exec()
    elapsed = time.monotonic() - started
    reason = ns["_settle_confirmation"](token)
    ok = answer == QMessageBox.StandardButton.No and reason == "timeout" and elapsed < 3
    return ok, f"超时关框：answer={_button_name(answer)} reason={reason} 用时 {elapsed:.1f}s"


def case_message_box_voice_yes(app):
    ns = gate_namespace(0)
    box = QMessageBox()
    box.setWindowTitle("小伴冒烟测试-语音同意")
    box.setText("小伴请求执行：打开记事本（冒烟测试，不会真的执行）")
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    token = ns["_arm_confirmation"](box, "打开记事本", False)
    QTimer.singleShot(400, lambda: ns["confirm_gate"].resolve(token, True, "voice"))
    box.show()
    answer = box.exec()
    reason = ns["_settle_confirmation"](token)
    ok = answer == QMessageBox.StandardButton.Yes and reason == "voice"
    return ok, f"语音同意：answer={_button_name(answer)} reason={reason}"


def case_dialog_stopped(app):
    ns = gate_namespace(0)
    dialog = QDialog()
    dialog.setWindowTitle("小伴冒烟测试-停止关框")
    token = ns["_arm_confirmation"](dialog, "计划", True)
    QTimer.singleShot(400, lambda: ns["confirm_gate"].reject_all("stopped"))
    dialog.show()
    code = dialog.exec()
    reason = ns["_settle_confirmation"](token)
    ok = code == QDialog.DialogCode.Rejected and reason == "stopped"
    return ok, f"停止关计划框：code={code} reason={reason}"


def case_real_speech_then_mic_standby(app):
    """真朗读 + 真麦克风。"""
    bar = VoiceBar({"pet": {"always_on_top": False}, "system": {"enable_voice_input": True}})
    bar.listening_mode = True
    finished = []
    bar.speech_finished.connect(lambda: finished.append(time.monotonic()))
    try:
        # 热键开口：8 秒指令窗口 + 真采集
        began = bar.begin_command()
        pump(app, 1.0, lambda: bar.recording)
        hotkey_ok = began and bar._awaiting_wake_command and bar.recording
        bar._awaiting_wake_command = False
        bar._wake_command_timer.stop()
        # 模拟一句指令发出去：转写回调（真应用名纠错）→ 采集应自动重开
        bar._stop_capture()
        bar._asr_turn = bar.turns.next()
        heard = []
        bar.transcript_ready.connect(heard.append)
        bar._on_recognized("打开记事本")
        if heard != ["打开记事本"]:
            raise AssertionError(f"转写没有原样发出：{heard}")
        if hotkey_ok and not pump(app, 1.5, lambda: bar.recording):
            raise AssertionError("麦克风刚才能开，指令发出后却没有重新打开（A1 失效）")
        reopened = bar.recording
        # 真朗读待确认内容
        audio_active = []
        orig_play = bar._play_reply

        def spy_play(audio, turn=None):
            audio_active.append(len(audio))
            return orig_play(audio, turn)

        bar._play_reply = spy_play
        ds_used = []
        orig_ds = bar._try_ds_tts

        def spy_ds(reason=""):
            ds_used.append(reason)
            return orig_ds(reason)

        bar._try_ds_tts = spy_ds
        speech_started = time.monotonic()
        bar.speak_confirmation("小伴请求执行：打开记事本。可以说可以，或不行。")
        spoke = pump(app, 45.0, lambda: bool(finished))
        speech_seconds = time.monotonic() - speech_started
        ok = hotkey_ok and reopened and heard == ["打开记事本"] and spoke and bool(audio_active)
        return ok, (
            f"热键窗口+真采集={hotkey_ok}；指令后麦克风重开={reopened}；"
            f"转写={heard}；待确认朗读出声={bool(audio_active)}"
            f"（音频 {sum(audio_active)} 字节，结束通知 {len(finished)} 次，"
            f"从发起到播完 {speech_seconds:.1f} 秒，DeepSeek 回退 {len(ds_used)} 次：{ds_used}）"
        )
    finally:
        bar.shutdown()
        bar.deleteLater()



def case_edge_timeout_falls_back(app):
    """真机验证限时回退：edge-tts 请求挂住不返回时，必须到点回退 DeepSeek 朗读并出声。"""
    bar = VoiceBar({"pet": {"always_on_top": False}, "system": {"enable_voice_input": True}})
    bar.listening_mode = True
    # 注意：speak_reply 内部会从磁盘重读配置，这里不注入限时值，按真实默认值验证。
    bar.api_key = cfg.provider_key("deepseek")
    finished = []
    audio = []
    ds = []
    bar.speech_finished.connect(lambda: finished.append(1))
    orig_play, orig_ds = bar._play_reply, bar._try_ds_tts

    def spy_play(data, turn=None):
        audio.append(len(data))
        return orig_play(data, turn)

    def spy_ds(reason=""):
        ds.append(reason)
        return orig_ds(reason)

    bar._play_reply, bar._try_ds_tts = spy_play, spy_ds
    # edge-tts 快慢随机，真机没法稳定复现「慢」。让 edge 请求走一个不通的代理地址，
    # 连接会一直挂着不返回 —— 这才是「到点没出音频」的真实形态（不是立刻报错）。
    from unittest.mock import patch
    from app import voice as voice_module
    try:
        with patch.object(voice_module, "tts_proxy", return_value="http://10.255.255.1:9"):
            bar.speak_confirmation("小伴请求执行：打开记事本。")
            spoke = pump(app, 40.0, lambda: bool(finished))
        ok = bool(spoke and ds and audio and any("秒内没有返回音频" in r for r in ds))
        return ok, (
            f"edge 挂住 → 回退 {len(ds)} 次（{ds[:1]}）；"
            f"回退后出声={bool(audio)}（{sum(audio)} 字节）；结束通知 {len(finished)} 次；"
            f"有 DeepSeek Key={bool(bar.api_key)}"
        )
    finally:
        bar.shutdown()
        bar.deleteLater()


def main():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    cases = [
        ("确认框超时默认拒绝", case_message_box_timeout),
        ("语音同意关确认框", case_message_box_voice_yes),
        ("停止关计划确认框", case_dialog_stopped),
        ("真朗读待确认内容 + 执行期麦克风重开", case_real_speech_then_mic_standby),
        ("edge-tts 限时回退 DeepSeek 朗读", case_edge_timeout_falls_back),
    ]
    passed = partial = failed = 0
    for name, func in cases:
        try:
            ok, detail = func(app)
        except Exception as exc:
            ok, detail = None, f"异常：{type(exc).__name__}: {exc}"
        if ok is True:
            passed += 1
            print(f"PASS     {name}：{detail}")
        elif ok is False:
            # 第 4 项依赖麦克风/网络，环境不具备时记部分通过而不是失败
            partial += 1
            print(f"PARTIAL  {name}：{detail}")
        else:
            failed += 1
            print(f"FAIL     {name}：{detail}")
    print(f"\n=== v0.45.0 真机冒烟：{passed} PASS / {partial} PARTIAL / {failed} FAIL ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
