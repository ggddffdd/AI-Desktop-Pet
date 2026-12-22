# -*- coding: utf-8 -*-
"""v0.45.0 语音控制面：纯逻辑，不依赖 Qt，便于单测与变异。

- strip_wake_prefix：剥掉语音开头的唤醒词（chat_panel 的停止判定共用）
- fuzzy_interrupt_match：停止词模糊匹配（识别同音字/多一个字仍能叫停）
- classify_confirm_answer：确认框打开期间，语音「可以 / 不行」判定
- ConfirmGate：当前打开的确认框登记簿（语音应答、超时、停止时关框都经它）
- confirmation_timeout_seconds：确认等待超时（到点默认拒绝）
- status_severity：语音条状态消息该不该朗读 / 只弹托盘 / 不提示

安全边界不放宽：「可以」只等价于用户亲手点一次「允许」，执行前的复核
（revalidate / 目标变化重确认 / 高风险逐项确认）照旧；超时一律按拒绝处理。
"""
from __future__ import annotations

import difflib
import re
from collections import deque

# 与 chat_panel 原实现逐字相同；chat_panel 从这里导入，保证两处判定一致。
_WAKE_PREFIX = re.compile(
# v0.56.3：2026-11-28 真机实录 ASR 把「小伴」转成「小半」「小范」，旧前缀只认三种写法。
    r"^\s*(?:(?:嘿|喂)\s*)?(?:小伴|小胖|小班|小半|小范)[\s,，、:：。.!！]*"
    r"(?:(?:小伴|小胖|小班|小半|小范)[\s,，、:：。.!！]*)*"
)

# 「别停下」= 继续做，绝不能被模糊匹配成停止。
_NOT_STOP_PREFIXES = ("别停", "不停", "不要停", "别暂停", "继续", "别停下", "不许停")
_FUZZY_THRESHOLD = 0.8


def strip_wake_prefix(text):
    """剥掉语音开头的唤醒词（“小伴，停下” → “停下”），支持连续唤醒词。"""
    text = str(text or "").strip()
    return _WAKE_PREFIX.sub("", text, count=1).strip()


def fuzzy_interrupt_match(core, emergency_words, stop_words):
    """停止词模糊匹配：core 是已去标点、已剥口语修饰的短句。

    规则（三条同时满足才算命中）：
    1. 双方都不少于 3 个字，且首字相同（“停…”只跟“停…”比）；
    2. 相似度 >= 0.8（difflib，按字符序列）；
    3. core 不以「别停 / 不停 / 继续」这类否定停止的前缀开头。
    「停止播放音乐」与「停止操作」相似度 0.44，不会命中。
    """
    core = str(core or "")
    if len(core) < 3 or core.startswith(_NOT_STOP_PREFIXES):
        return ""
    for kind, words in (("emergency", emergency_words), ("stop", stop_words)):
        for word in words:
            key = re.sub(r"[\s，、]+", "", str(word))
            if not key or len(key) < 3 or key[0] != core[0]:
                continue
            if difflib.SequenceMatcher(None, key, core).ratio() >= _FUZZY_THRESHOLD:
                return kind
    return ""


# 停止判定的口语修饰：开头引导词（一次剥一个）+ 结尾语气词（逐字剥）。
_LEADING_TOKENS = (
    "麻烦你", "请你", "帮我", "给我", "麻烦", "赶紧", "现在", "马上", "立刻",
    "立即", "先", "请", "快", "你", "我",
)
_TRAILING_CHARS = set("吧呀啊啦了呗好吗么嘛哈哦呢")


def strip_speech_filler(core):
    """剥一层开头的引导词和结尾的语气词，至少保留 1 个字。

    「你现在先停下吧」→「现在先停下」→「先停下」→「停下」。
    """
    new = str(core or "")
    for token in _LEADING_TOKENS:
        if new.startswith(token) and len(new) > len(token):
            new = new[len(token):]
            break
    if new.endswith("一下") and len(new) > 2:
        new = new[:-2]
    while len(new) > 1 and new[-1] in _TRAILING_CHARS:
        new = new[:-1]
    return new


def interrupt_verdict(core, emergency_words, stop_words):
    """剥完修饰后的核心句与短语表精确比对 → "emergency" / "stop" / ""。"""
    core = str(core or "")
    if not core:
        return ""
    for kind, words in (("emergency", emergency_words), ("stop", stop_words)):
        for word in words:
            if core == re.sub(r"[\s，、]+", "", str(word)):
                return kind
    return ""


# 确认框打开期间的语音应答。只认「短促、明确」的答复；带其它内容的句子
# 返回空串，按普通插话处理（不会被当成同意，也不会被当成拒绝）。
_ANSWER_LEADING = r"(?:那就|就请|请你|请|你|我|嗯|哎|哦|好啦)*"
_ANSWER_TRAILING = r"(?:吧|呀|啊|啦|了|呗|哈|哦|嘛|呢|喽)*"
_YES_WORDS = frozenset((
    "可以", "好的", "好", "行", "同意", "允许", "确认", "确定", "对", "是", "是的",
    "对的", "没错", "没问题", "嗯", "批准", "准了", "准许", "同意执行", "可以执行",
    "允许执行", "执行吧", "执行", "继续执行", "好吧", "行吧", "可以吧", "同意吧",
    "干吧", "做吧", "开始吧", "开始", "好呀", "好啦", "好的吧", "可以了", " ok", "ok",
    "同意了", "批准吧", "确认吧", "确定吧", "对的吧",
))
_NO_WORDS = frozenset((
    "不行", "不要", "不", "不可以", "不用", "不做", "别", "别做", "别执行", "取消",
    "拒绝", "否", "不是", "不对", "算了", "不批准", "不允许", "不同意", "停",
    "别动", "不继续", "不干", "别弄", "不执行", "算了吧", "取消吧", "否决", "不用了",
    "不要执行", "不准", "不许", "不了", "不要吧", "不行吧", "不做吧", "不做了",
    "停吧", "算了哈", "不 ok", "不同意执行", "先不要", "先别", "暂时不要", "不要了吧",
))


def classify_confirm_answer(text):
    """确认框打开期间的一句话 → "yes" / "no" / ""（空串=不是明确答复）。"""
    text = strip_wake_prefix(text)
    if not text or len(text) > 12:
        return ""
    cleaned = re.sub(r"[\s,，、:：。.!！?？~～]+", "", text)
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    for _ in range(3):
        if lowered in _YES_WORDS:
            return "yes"
        if lowered in _NO_WORDS:
            return "no"
        stripped = re.fullmatch(
            _ANSWER_LEADING + r"(.+)" + _ANSWER_TRAILING, lowered
        )
        if stripped is None or stripped.group(1) == lowered:
            break
        lowered = stripped.group(1)
        if not lowered:
            break
    return ""


def confirmation_timeout_seconds(config):
    """确认框等待秒数：system.confirm_timeout_seconds，默认 90；0 = 不超时。"""
    try:
        system = config.get("system", {}) if isinstance(config, dict) else {}
        raw = system.get("confirm_timeout_seconds", 90)
        if raw is None:
            return 90
        value = int(raw)
    except (TypeError, ValueError, AttributeError):
        return 90
    if value < 0:
        return 90
    return min(value, 3600)


def edge_tts_timeout_seconds(config, char_count=0):
    """edge-tts 多少秒没出音频就放弃、回退 DeepSeek 朗读。

    system.edge_tts_timeout_seconds 默认 8 秒，0 = 不设超时。长文本每 100 字
    加 1 秒，上限 60 秒。真机实测同一句话有时 3 秒出音频、有时 30 秒以上，
    而旧代码对 edge-tts 没有任何超时，确认框会一直不出声。
    """
    try:
        system = config.get("system", {}) if isinstance(config, dict) else {}
        raw = system.get("edge_tts_timeout_seconds", 8)
        if raw is None:
            base = 8
        else:
            base = int(raw)
    except (TypeError, ValueError, AttributeError):
        base = 8
    if base <= 0:
        return 0
    try:
        chars = max(0, int(char_count or 0))
    except (TypeError, ValueError):
        chars = 0
    return min(60, base + chars // 100)


def status_severity(text):
    """语音条状态消息分级："speak"（朗读+托盘）/ "tray"（只弹托盘）/ "ignore"。"""
    text = str(text or "").strip()
    if not text:
        return "ignore"
    if text.startswith(_SILENT_STATUS_PREFIXES):
        return "ignore"
    if text.startswith(_NO_RESPEAK_PREFIXES):
        return "tray"
    if any(marker in text for marker in _ALERT_MARKERS):
        return "speak"
    return "tray"


_SILENT_STATUS_PREFIXES = (
    "声纹未通过",          # 旁人/电视说话时的常规忽略，不值得提示
    "已忽略打断前",        # 迟到的旧识别结果
    "声纹确认不可用",      # 声纹模块自身故障，已放行；每句都会出现
)
# 朗读自身失败：再朗读一遍会再失败一次，形成循环，所以只弹托盘。
_NO_RESPEAK_PREFIXES = ("朗读失败", "语音合成失败", "没有 DeepSeek Key 兜底")
_ALERT_MARKERS = (
    "失败", "无法", "不可用", "错误", "超时", "被拒", "已拒绝", "失效",
    "没有检测到", "未连接", "断开", "没有打开", "异常", "请检查", "余额",
    "没有权限", "未授权", "密钥", "Key 无效",
)


def voice_allowed_for_action(action_name, config=None):
    """v1.0.45（Opensky 借鉴）：高危动作的确认框默认不认语音批准，必须鼠标点击或按键。

    低风险动作保持语音可用；``system.voice_approve_high_risk=true`` 可放宽为允许
    （默认 False）。拿不准风险级别时按高危保守处理。
    """
    try:
        from . import capabilities
        high = bool(capabilities.is_high_risk(action_name))
    except Exception:
        high = True
    if not high:
        return True
    try:
        system = (config or {}).get("system", {}) if isinstance(config, dict) else {}
        return bool(system.get("voice_approve_high_risk", False))
    except Exception:
        return False


class ConfirmGate:
    """当前打开的确认框登记簿。

    - begin：弹框前登记，拿到 token；closer(approved) 负责真正关框
    - resolve：语音应答 / 超时 / 停止时调用，关框并记下原因
    - reject_all：停止任务时把所有还开着的确认框按拒绝关闭
    只做登记与回调，不依赖 Qt；closer 由 main 提供。
    """

    def __init__(self):
        self._active = {}
        self._order = deque()
        self._reasons = {}
        self._counter = 0

    def begin(self, spoken_text, closer=None, voice_allowed=True):
        self._counter += 1
        token = self._counter
        self._active[token] = {
            "spoken": str(spoken_text or ""),
            "closer": closer,
            "voice_allowed": bool(voice_allowed),
        }
        self._order.append(token)
        return token

    def voice_allowed(self, token):
        """该确认框是否允许语音应答（默认 True，兼容旧调用）。"""
        entry = self._active.get(token)
        if not entry:
            return True
        return bool(entry.get("voice_allowed", True))

    @property
    def latest(self):
        return self._order[-1] if self._order else None

    def is_active(self, token):
        return token in self._active

    def active_count(self):
        return len(self._active)

    def spoken_text(self, token):
        entry = self._active.get(token)
        return entry["spoken"] if entry else ""

    def resolve(self, token, approved, reason=""):
        if token not in self._active:
            return False
        entry = self._active.pop(token)
        try:
            self._order.remove(token)
        except ValueError:
            pass
        self._reasons[token] = str(reason or "")
        closer = entry.get("closer")
        if callable(closer):
            closer(bool(approved))
        return True

    def release(self, token):
        """用户亲手点了按钮、框已自己关上：只注销登记，不再回调关框。"""
        self._active.pop(token, None)
        try:
            self._order.remove(token)
        except ValueError:
            pass

    def reject_all(self, reason=""):
        tokens = list(self._order)
        for token in tokens:
            self.resolve(token, False, reason)
        return tokens

    def take_reason(self, token):
        """取走某次确认的关闭原因（voice / timeout / stopped / 空=用户亲手点）。"""
        return self._reasons.pop(token, "")
