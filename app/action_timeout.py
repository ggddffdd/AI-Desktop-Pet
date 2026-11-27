"""动作级超时护栏（无 Qt、可注入时钟、纯逻辑可测）。

背景（SELF-AUDIT B8）
--------------------
动作在 QThread 里同步执行，此前没有动作级超时：某个动作卡死（CDP 等待、
无响应的 UIA 调用、网络请求），整轮就永久挂起，只能杀进程。派单动作虽有
120 秒超时，但普通动作裸奔。

设计边界（重要）
----------------
Python 无法安全硬杀正在执行的线程——强杀会让「副作用已经发生但记账为失败」
变成谎报，文件/办公写入尤其危险。所以本模块做的是**看门狗**，不是强杀：
1. 计时超过阈值 → 如实报告「执行超时，可能仍在后台运行」，解除 AI 等待，
   UI 立即恢复响应；
2. 由调用方决定要不要叫停（可对派单等可中断动作发停止信号）；
3. 动作若随后自己返回，结果照实记账，不与超时判定冲突（超时是提示，不是
   回滚）。

安全约定
--------
- 超时阈值必须是正数；0 / 负数 / 非数字表示「禁用护栏」。
- 超时判定是纯函数，失败/异常时钟一律按「未超时」保守处理（不误报）。
- 本模块不执行任何动作、不发信号、不碰 UI。
"""
import time


DEFAULT_TIMEOUT_SECONDS = 120


def _positive_seconds(value):
    """把配置值归一成正数秒；0 / 负数 / 非数字一律视为禁用（返回 0）。"""
    if isinstance(value, bool):
        return 0
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0
    if seconds <= 0:
        return 0
    return seconds


def effective_timeout(system_config, action_name=None):
    """取动作有效超时秒数：动作级覆盖 > 系统级配置 > 默认值。

    ``system_config`` 是 config 里的 system 段（可能缺字段或为 None）。
    ``action_timeout_seconds`` 为总开关；``action_timeout_overrides`` 允许
    给个别长动作单独放宽（键是动作名）。任何非法值都退回默认值而非崩溃。
    """
    cfg = system_config if isinstance(system_config, dict) else {}
    total = _positive_seconds(cfg.get("action_timeout_seconds"))
    if total == 0:
        # 显式设为 0 = 用户主动关闭护栏，不套默认值。
        if cfg.get("action_timeout_seconds") is not None and not isinstance(
                cfg.get("action_timeout_seconds"), bool):
            try:
                if float(cfg["action_timeout_seconds"]) == 0:
                    return 0
            except (TypeError, ValueError):
                pass
        return DEFAULT_TIMEOUT_SECONDS
    overrides = cfg.get("action_timeout_overrides")
    if isinstance(overrides, dict) and action_name:
        custom = _positive_seconds(overrides.get(action_name))
        if custom:
            return custom
    return total


def is_expired(started_at, now, timeout_seconds):
    """纯函数：now - started_at >= timeout_seconds 且阈值为正才算超时。

    时钟倒流、缺值、非法值一律 False（不误报超时）。
    """
    limit = _positive_seconds(timeout_seconds)
    if not limit:
        return False
    try:
        elapsed = float(now) - float(started_at)
    except (TypeError, ValueError):
        return False
    return elapsed >= limit


class Watchdog:
    """可注入时钟的看门狗：到期只触发一次回调。

    调用方每帧 check()；到期后 repeated check 不再重复回调（避免刷屏/重复
    记账）。注入 clock/now 便于测试，不依赖真实时间或 Qt 事件循环。
    """

    def __init__(self, timeout_seconds, on_timeout=None, clock=None):
        self.timeout_seconds = _positive_seconds(timeout_seconds)
        self.on_timeout = on_timeout
        self._clock = clock or time.monotonic
        self._started_at = None
        self._fired = False

    def start(self, now=None):
        """开始计时。now 可注入；默认取注入的 clock。"""
        self._started_at = self._clock() if now is None else now
        self._fired = False
        return self._started_at

    def check(self, now=None):
        """检查是否到期。到期返回 True 并触发一次回调；否则返回 False。"""
        if self._fired or self._started_at is None or not self.timeout_seconds:
            return False
        current = self._clock() if now is None else now
        if not is_expired(self._started_at, current, self.timeout_seconds):
            return False
        self._fired = True
        if self.on_timeout is not None:
            self.on_timeout(current - self._started_at)
        return True

    @property
    def fired(self):
        return self._fired


def timeout_message(label, seconds):
    """超时提示：如实说明动作可能仍在后台运行，不谎报已取消/已回滚。"""
    name = str(label or "操作").strip()
    return (
        f"「{name}」执行超过 {int(seconds)} 秒仍未返回，小伴已停止等待、界面恢复响应。"
        "这个动作可能仍在后台运行或已经产生效果；小伴不会谎报成功，也没有替你回滚。"
        "你可以说「停下」叫停可中断的任务，或稍后让我复核结果。"
    )
