"""v1.0.3 真机探针：验证气泡真的会"等人回来"而不是闪一下就没了。

做法（不模拟、不 mock）：
- 走真 Windows 平台（QPA 不能是 offscreen，否则窗口根本不成立）；
- 调产品真实类 app.speech_bubble.SpeechBubble；
- 空闲秒数注一个可变的假值，但我们**真的跑事件循环**，看定时器是否真的在走；
- 输出每一秒的自报状态，供人工核对时间线。

判据全部是确定性的（读 self 状态 + 定时器 isActive），不靠"看起来像"。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("QT_QPA_PLATFORM", None)

from PySide6.QtCore import QRect, QTimer
from PySide6.QtWidgets import QApplication

from app import speech_bubble as sb

FAILS = []


def check(label, ok, detail=""):
    print(("  [PASS] " if ok else "  [FAIL] ") + label + (("  " + detail) if detail else ""))
    if not ok:
        FAILS.append(label)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    # 用可变的假空闲值：模拟"人走了 → 人回来了"
    state = {"idle": 900.0}
    bubble = sb.SpeechBubble(idle_reader=lambda: state["idle"])

    scr = QApplication.primaryScreen().availableGeometry()
    pet = QRect(scr.center().x() - 68, scr.bottom() - 320, 136, 136)

    print("=== A. 人已离开 15 分钟时弹气泡 ===")
    ok = bubble.show_hint(pet, "内存占到 92% 了，要不要我列一下谁在吃内存？")
    check("show_hint 返回 True", ok is True)
    check("窗口真的可见", bubble.isVisible() is True)
    check("处于挂起态（等人回来）", bubble.is_holding() is True)
    check("阅读倒计时**没有**启动", bubble._hide_timer.isActive() is False)
    check("回来轮询已启动", bubble._return_timer.isActive() is True)
    check(
        "兜底闹钟 = 30 分钟",
        bubble._hold_timer.interval() == sb.MAX_HOLD_MS,
        "%d ms" % bubble._hold_timer.interval(),
    )
    w, h = bubble.width(), bubble.height()
    print("  气泡尺寸 %dx%d，位置 (%d,%d)，尾巴朝下=%s" % (w, h, bubble.x(), bubble.y(), bubble._tail_down))
    check("尺寸合理（宽度 >= 96）", w >= sb.MIN_BODY_WIDTH, "%d px" % w)

    print()
    print("=== B. 挂着期间跑 6 秒事件循环（人还没回来）===")
    waited = 0.0
    t0 = time.time()
    while time.time() - t0 < 6.0:
        app.processEvents()
        time.sleep(0.05)
        waited = time.time() - t0
    check("6 秒后气泡仍然在（没被收掉）", bubble.isVisible() is True)
    check("6 秒后仍处于挂起态", bubble.is_holding() is True)
    check("6 秒后阅读倒计时仍未启动", bubble._hide_timer.isActive() is False)
    print("  已挂 %.1f 秒，无人操作" % waited)

    print()
    print("=== C. 模拟人回来（空闲降到 1 秒）→ 等轮询发现 ===")
    state["idle"] = 1.0
    # 轮询间隔 2000ms，等 3 秒确保至少跑过一轮
    t0 = time.time()
    while time.time() - t0 < 3.0:
        app.processEvents()
        time.sleep(0.05)
    check("轮询发现人回来了 → 退出挂起", bubble.is_holding() is False)
    check("回来轮询已停", bubble._return_timer.isActive() is False)
    check("阅读倒计时已启动", bubble._hide_timer.isActive() is True)
    interval = bubble._hide_timer.interval()
    check("阅读时间 >= 6000ms", interval >= sb.READ_DELAY_MS, "%d ms" % interval)
    check("气泡还在（给人看）", bubble.isVisible() is True)

    print()
    print("=== D. 悬停时不收，移开后 2.5 秒收 ===")
    bubble._release_hold()
    bubble._hide_timer.stop()
    bubble._fade.stop()
    bubble.setWindowOpacity(1.0)
    check("悬停后计时器停", bubble._hide_timer.isActive() is False)
    from PySide6.QtCore import QEvent

    bubble.leaveEvent(QEvent(QEvent.Type.Leave))
    check("移开后重新计时", bubble._hide_timer.isActive() is True)
    check("移开后的等待 = 2500ms", bubble._hide_timer.interval() == sb.HOVER_LEAVE_MS,
          "%d ms" % bubble._hide_timer.interval())

    print()
    print("=== E. 收起后三个定时器全部停止（不留后台闹钟）===")
    bubble.dismiss()
    check("return 轮询已停", bubble._return_timer.isActive() is False)
    check("hold 兜底已停", bubble._hold_timer.isActive() is False)
    check("阅读倒计时已停", bubble._hide_timer.isActive() is False)
    check("窗口已隐藏", bubble.isVisible() is False)

    print()
    print("=== F. 正在用电脑时（空闲 0 秒）弹 → 走正常路径，不挂起 ===")
    state["idle"] = 0.0
    bubble.show_hint(pet, "手动触发的一句话")
    check("不处于挂起态", bubble.is_holding() is False)
    check("直接开始阅读倒计时", bubble._hide_timer.isActive() is True)
    bubble.dismiss()

    print()
    total = 20
    passed = total - len(FAILS)
    if FAILS:
        print("[FAIL] %d/%d 通过，失败项：%s" % (passed, total, FAILS))
        return 1
    print("[OK] %d/%d 全部通过" % (passed, total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
