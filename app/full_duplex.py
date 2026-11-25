"""全双工语音协调原语（无 Qt、可注入时间、可单测）。

阶段 3 要解决的是半双工的三个具体断点：

1. 播报/识别的回调可能迟到：说话打断后，上一轮的 ASR/TTS 回调仍可能到达。
   ``TurnTracker`` 给每轮发单调递增的 turn_id，打断即失效，旧结果直接丢弃。
2. 执行中每步都念会吵死人：``ProgressAnnouncer`` 做最小间隔 + 同步骤名抑制。
3. 播报期间不能被随便打断：``BargeInDetector`` 要求连续若干帧人声才打断，
   并且打断有冷却，避免咳嗽/椅子响让小伴反复闭嘴又开口。

这里刻意不依赖 Qt / 音频设备 / 网络，所有判据都能在单元测试里跑真逻辑。
"""
import time


class TurnTracker:
    """单调轮次计数；打断后旧轮次的回调一律作废。"""

    def __init__(self):
        self._turn = 0

    def current(self):
        return self._turn

    def next(self):
        self._turn += 1
        return self._turn

    def invalidate(self):
        """使当前及所有更旧的轮次失效，返回新一轮 turn_id。"""
        return self.next()

    def is_current(self, turn):
        if turn is None or isinstance(turn, bool):
            return False
        try:
            return int(turn) == self._turn and self._turn > 0
        except (TypeError, ValueError):
            return False


class ProgressAnnouncer:
    """把运行时进度事件节流成可朗读的短句。

    - step/total 非法或 label 为空 → 不播（避免「第0步，共0步：运行中」）。
    - 两次播报至少间隔 ``min_interval`` 秒。
    - 同一个步骤名在 ``same_label_suppress`` 秒内只播一次（重试步不刷屏）。
    """

    def __init__(self, min_interval=2.5, same_label_suppress=8.0, max_chars=60):
        self.min_interval = float(min_interval)
        self.same_label_suppress = float(same_label_suppress)
        self.max_chars = int(max_chars)
        self.reset()

    def reset(self):
        self._last_time = None
        self._last_label = ""
        self._last_label_time = None

    def announce(self, step, total, label, phase="running", now=None):
        """返回要朗读的文本；被节流或事件无效时返回 None。"""
        try:
            step = int(step or 0)
            total = int(total or 0)
        except (TypeError, ValueError):
            return None
        label = " ".join(str(label or "").split())
        if step <= 0 or total <= 0 or step > total or not label:
            return None
        current = float(time.monotonic() if now is None else now)
        if self._last_time is not None and current - self._last_time < self.min_interval:
            return None
        if (
            label == self._last_label
            and self._last_label_time is not None
            and current - self._last_label_time < self.same_label_suppress
        ):
            return None
        if str(phase or "running") == "retry":
            label = label + "，重试中"
        if len(label) > self.max_chars:
            label = label[:self.max_chars] + "…"
        self._last_time = current
        self._last_label = label
        self._last_label_time = current
        return f"第{step}步，共{total}步：{label}"


class BargeInDetector:
    """说话打断检测：连续人声帧 + 冷却，噪声不误杀。

    ``speaking`` 为 False（还没开始播/已经播完）时直接不检测——全双工只
    在播报 lane 工作时开放打断，免得待机时自己说话把状态机搞乱。
    """

    def __init__(self, threshold=420.0, streak=3, cooldown=1.5):
        self.threshold = float(threshold)
        self.streak = max(1, int(streak))
        self.cooldown = float(cooldown)
        self.reset()

    def reset(self):
        self._streak = 0
        self._last_fire = None

    def feed(self, rms, speaking, now=None):
        """喂一帧（约 20ms）；返回 True 表示这一帧应当打断播报。"""
        if not speaking:
            self._streak = 0
            return False
        current = float(time.monotonic() if now is None else now)
        if self._last_fire is not None and current - self._last_fire < self.cooldown:
            return False
        try:
            level = float(rms)
        except (TypeError, ValueError):
            level = 0.0
        if level < self.threshold:
            self._streak = 0
            return False
        self._streak += 1
        if self._streak < self.streak:
            return False
        self._streak = 0
        self._last_fire = current
        return True
