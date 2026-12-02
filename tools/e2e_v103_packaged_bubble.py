"""v1.0.3 包内验证：确认改动真的进了 EXE，不是只在源码里。

分四组判据：
  A. speech_bubble 的挂起逻辑进包（常量 + 三个定时器 + 方法）
  B. 旧行为特征已消失（不再无条件 _arm_hide 当场起表）
  C. main 里 ai_caller / event_reader 真的传给了调度器
  D. 设置页有「现在试一句」按钮且不碰调度器
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)

import _pyz_loader  # noqa: E402

FAILS = []


def check(label, ok, detail=""):
    print(("  [PASS] " if ok else "  [FAIL] ") + label + (("  " + detail) if detail else ""))
    if not ok:
        FAILS.append(label)


def load_pyz_modules():
    """把 EXE 里的 PYZ 挂进 sys.meta_path，直接 import 包内字节码。"""
    from PyInstaller.archive.readers import ZlibArchiveReader

    exe = os.path.join(ROOT, "dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")
    if not os.path.exists(exe):
        raise SystemExit("找不到 EXE：%s" % exe)
    pyz_path = _pyz_loader.extract_pyz(exe)
    sys.meta_path.insert(0, _pyz_loader.PyzFinder(ZlibArchiveReader(pyz_path)))
    print("[OK] PYZ 已挂载：%s" % pyz_path)


def main():
    load_pyz_modules()

    print("=== A. speech_bubble 挂起逻辑进包 ===")
    from app import speech_bubble as sb

    check("模块进包", sb is not None)
    check("RETURN_IDLE_SECONDS 存在", hasattr(sb, "RETURN_IDLE_SECONDS"),
          "= %s" % getattr(sb, "RETURN_IDLE_SECONDS", "缺"))
    check("RETURN_POLL_MS 存在", hasattr(sb, "RETURN_POLL_MS"),
          "= %s" % getattr(sb, "RETURN_POLL_MS", "缺"))
    check("READ_DELAY_MS 存在", hasattr(sb, "READ_DELAY_MS"),
          "= %s" % getattr(sb, "READ_DELAY_MS", "缺"))
    check("MAX_HOLD_MS 存在", hasattr(sb, "MAX_HOLD_MS"),
          "= %s" % getattr(sb, "MAX_HOLD_MS", "缺"))

    check("READ_DELAY_MS >= 6000", getattr(sb, "READ_DELAY_MS", 0) >= 6000)
    check("MAX_HOLD_MS == 30 分钟", getattr(sb, "MAX_HOLD_MS", 0) == 30 * 60 * 1000)
    check("默认 idle_reader 走 idle_gate.read_idle_seconds",
          sb.read_idle_seconds is not None)

    cls = sb.SpeechBubble
    for name in ("_safe_idle", "_start_reading", "_poll_return", "is_holding", "_release_hold"):
        check("方法 %s 存在" % name, callable(getattr(cls, name, None)))

    print()
    print("=== B. 旧行为特征已消失（反向判据）===")
    import inspect

    src = inspect.getsource(cls._arm_hide)
    check("_arm_hide 会读空闲秒数", "_safe_idle" in src)
    check("_arm_hide 有挂起分支", "_holding = True" in src, )
    check("_arm_hide 里不再直接用 MIN_SHOW_MS 起表", "MIN_SHOW_MS" not in src)

    reading = inspect.getsource(cls._start_reading)
    check("_start_reading 用 READ_DELAY_MS", "READ_DELAY_MS" in reading)
    check("_start_reading 不再用 MIN_SHOW_MS 当下限", "max(MIN_SHOW_MS" not in reading)

    dismiss_src = inspect.getsource(cls.dismiss)
    check("dismiss 停 return 轮询", "_return_timer.stop" in dismiss_src)
    check("dismiss 停兜底闹钟", "_hold_timer.stop" in dismiss_src)

    print()
    print("=== C. main 里的接线真的进包 ===")
    import main as main_mod

    src_main = inspect.getsource(main_mod)
    check("_bubble_ai_caller 定义存在", "_bubble_ai_caller" in src_main)
    check("_bubble_event_reader 定义存在", "_bubble_event_reader" in src_main)
    check("调度器收到 ai_caller=", "ai_caller=_bubble_ai_caller" in src_main)
    check("调度器收到 event_reader=", "event_reader=_bubble_event_reader" in src_main)
    check("调度器收到 search=", "search=_bubble_news_search" in src_main)
    check("AI 通道走 call_api", "transport" in src_main and "call_api" in src_main)
    check("AI 通道不带工具定义", "include_tools=False" in src_main)
    check("日程通道走 run_readonly_tool", "run_readonly_tool" in src_main)

    print()
    print("=== D. 设置页「现在试一句」进包 ===")
    from app.settings_panel import SettingsPanel

    check("_preview_bubble 存在", callable(getattr(SettingsPanel, "_preview_bubble", None)))
    prev = inspect.getsource(SettingsPanel._preview_bubble)
    check("预览调 show_hint", "show_hint" in prev)
    check("预览不碰调度器", "bubble_scheduler" not in prev)
    check("预览不记账", "_record_fire" not in prev and "check_once" not in prev)
    sync = inspect.getsource(SettingsPanel._sync_bubble_controls)
    check("预览按钮始终可点", "bubble_preview_btn.setEnabled(True)" in sync)

    print()
    total = 34
    passed = total - len(FAILS)
    if FAILS:
        print("[FAIL] %d/%d 通过；失败：%s" % (passed, total, FAILS))
        return 1
    print("[OK] %d/%d 全部通过" % (passed, total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
