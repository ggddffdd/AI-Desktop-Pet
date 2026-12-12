"""Continuous voice-chat control for the desktop pet."""
import array
from collections import deque
import queue
import io
import json
import math
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.request
import wave

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtMultimedia import (
    QAudioFormat, QAudioOutput, QAudioSource, QMediaDevices, QMediaPlayer,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from . import config as cfg, full_duplex, local_asr, net, speech_queue, speaker, voice_control
# v0.90.0：拼音工具挪到无 Qt 的 text_utils，记忆层不必再为它拖进整个 PySide6。
# 保留本模块里的 _pinyin_of 名字——voice 内部与测试都 patch/调用这个名字。
from .text_utils import _pinyin_of, _char_reading_sets, edit_distance_le, reading_sets_match

ASR_URL = "https://api.deepseek.com/v1/tools/asr"
TTS_URL = "https://api.deepseek.com/v1/tools/tts"
# DeepSeek TTS currently exposes two voices: stella (female) and tide (male).
TTS_VOICE_ID = "tide"
TTS_VOICES = ("stella", "tide")
# edge-tts（免费、免 Key）音色：沿用 DeepSeek 的男女声选择，映射到微软 neural 音色。
EDGE_VOICES = {"stella": "zh-CN-XiaoxiaoNeural", "tide": "zh-CN-YunxiNeural"}
EDGE_VOICE_FALLBACK = "zh-CN-YunxiNeural"
# edge-tts 会把半角标点逐字念出来，朗读前清掉（照搬小臭玩AI已验证的清洗规则）。
_EDGE_TTS_HALF = {ord(c): " " for c in "\"'`*_{}[]()#+-=|^~\\<>/@!$%&?.;,"}
_EDGE_TTS_REMOVE = re.compile(
    r"(?:\*\*|__|~~|``|#+\s*)"
    r"|\[[^\]]*\]\([^)]*\)"
    r"|`[^`]*`"
    r"|[【】〖〗《》〈〉「」『』“”‘’]"
    r"|[\(\)（）\[\]\{\}<>]"
    r"|[·•–—…]"
)
SUPPORTED_RATES = (8000, 16000, 22050, 24000, 32000, 44100, 48000)
MAX_AUDIO_BYTES = 8 * 1024 * 1024 - 4096
KWS_DIR = Path(cfg.resource(os.path.join("models", "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01")))
KWS_SAMPLE_RATE = 16000

# ASR 只对「本机确实存在、且仅一个同音字不同」的应用名纠错；绝不按同音字
# 泛改整句话。当前先覆盖实测误识别的「文/玩」，其它字继续保留原识别结果。
_ASR_HOMOPHONE_REPLACEMENTS = {"文": "玩", "玩": "文"}
# v1.0.23：英文动作词也算打开意图。SenseVoice 对「open Cursor」会把英文原样
# 转写出来，但旧判据只认中文动词 → 整句直接 return、英文软件名永远进不了纠错。
# 只放行明确的打开/启动动词（词边界匹配，opened/under/runner 不算），use/with
# 这类宽泛介词不收，避免普通英文提问被误改。
_ASR_ACTION_INTENT = re.compile(
    r"打开|启动|运行|进入|唤出|切换|聚焦|派给|派单|委托|交给|让|叫"
    r"|\b(?:open|launch|start|run)\b",
    re.I,
)
_ASR_NAME_CACHE_TTL = 60.0
_asr_name_cache = []
_asr_name_cache_at = 0.0

# 一句话说完的静音判定：每帧 20ms，连续多少帧安静就认为说完了。原为 35 帧
# （700ms）；真机反馈说话中间的自然停顿（想词/换气）常被提前切断，导致后半句
# 丢了没送 ASR。调到 50 帧（1000ms）减少误切，代价是说完话到开始识别的
# 等待时间也长了 300ms，这是有意识的取舍，不是无成本的改进。
_UTTERANCE_SILENCE_FRAMES = 50

_CONTINUOUS_END_WORDS = (
    "结束连续对话", "结束对话", "退出连续对话", "关闭连续对话",
    "停止连续对话", "不用聊了", "先这样", "再见",
)


def _is_continuous_end(text):
    cleaned = re.sub(r"[\s,，、:：。.!！?？~～]+", "", str(text or ""))
    return cleaned in {re.sub(r"\s+", "", word) for word in _CONTINUOUS_END_WORDS}


class _CancellableVoiceWorker(QThread):
    """网络语音 worker 的协作取消：阻塞调用无法硬停，返回后绝不发迟到结果。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def _cancelled(self):
        return self._stop_event.is_set()


def _asr_name_variants(name):
    """生成仅一个同音字不同的候选写法；短名与多字差异一律不猜。"""
    compact = "".join(str(name or "").split())
    if len(compact) < 4 or not any(ch.isascii() and ch.isalnum() for ch in compact):
        return ()
    variants = set()
    for index, char in enumerate(compact):
        replacement = _ASR_HOMOPHONE_REPLACEMENTS.get(char.lower())
        if replacement:
            variants.add(compact[:index] + replacement + compact[index + 1:])
    return tuple(variants)


def _edit_distance_le(a, b, limit=1):
    """标准编辑距离是否 ≤ limit（v1.0.26 起实现挪到无 Qt 的 text_utils）。"""
    return edit_distance_le(a, b, limit=limit)


def _reading_sets_match(seg_sets, name_sets, limit=0):
    """逐字读音集合按位相交，不一致字数 ≤ limit 则命中（实现见 text_utils）。"""
    return reading_sets_match(seg_sets, name_sets, limit=limit)


def _pinyin_fuzzy_spans(text, names, exclude_spans=None, min_len=2):
    """L2：在整句里找拼音编辑距离 ≤1 的候选片段（本机真实名册内）。

    和 L1（文/玩同音字精确替换）找变体子串的思路对称，但反过来——L1 是从
    候选名生成变体再去原文找；L2 不知道「哪个词被错听」，所以按每个候选名
    的真实字数，在原文上开同长度的滑动窗口，逐窗口算拼音编辑距离。

    长度分级收紧误配风险（短词拼音信息量低，模糊匹配更容易认错）：
    - <min_len（2）个字不猜，信息量太小。
    - 恰好 2 个字（如「微信」）：只接受拼音完全相同（距离 0），不接受近似——
      常见中文软件名很多是 2 字，必须能命中「维信→微信」这类同音不同字，
      但 2 字词拼音近似（距离 1）误配概率明显更高，不放宽。
    - 3 个字及以上：按方案接受拼音编辑距离 ≤1。

    exclude_spans（通常是引号内文字 + 已被 L1 精确命中的区域）一律跳过，
    不重复判定。

    返回 {(start, end): [(候选名, 原文片段), ...]}；同一个位置可能对应
    多个候选名（都在容忍范围内），交给上层判「有歧义」。
    """
    exclude_spans = exclude_spans or []
    seen_names = set()
    unique_names = []
    for raw_name in names or []:
        name = "".join(str(raw_name or "").split())
        if not name or name.lower() in seen_names or len(name) < min_len:
            continue
        seen_names.add(name.lower())
        unique_names.append(name)

    spans = {}
    for name in unique_names:
        name_py = _pinyin_of(name)
        # L2b：逐字全读音集合。原单读音对整词消歧（「质朴」zhi piao），
        # ASR 同音误听（「智谱」→「质朴」）对不上；多音字全集含 pu 才对得上。
        # 与单读音判定并列为两条命中路径，单读音命中时不必再算，省开销。
        name_sets = _char_reading_sets(name)
        limit = 0 if len(name) == 2 else 1
        window = len(name)
        for start in range(0, len(text) - window + 1):
            end = start + window
            if any(start < right and end > left for left, right in exclude_spans):
                continue
            segment = text[start:end]
            # 片段跨越非中文/标点边界时跳过——避免把半个英文单词卷进窗口。
            if not all("\u4e00" <= ch <= "\u9fff" for ch in segment):
                continue
            if segment == name:
                continue  # 原文就是这个名字，不算「纠错候选」
            matched = False
            segment_py = _pinyin_of(segment)
            if segment_py and name_py and _edit_distance_le(segment_py, name_py, limit=limit):
                matched = True
            if not matched and name_sets:
                # 逐字路径只认「每个音节都对、只是选了同音字」的纯同音误听，
                # 严格 limit=0：只要有一个字读音无交集就放弃。若沿用 3 字+
                # limit=1，多音字抹平后「质朴轻盈」只剩末字差异，会被误纠成
                # 「智谱清言」——判据实测抓到过这个误伤。非纯同音（掉字/多字）
                # 交给上面的单读音编辑距离路径，不放宽这条。
                segment_sets = _char_reading_sets(segment)
                if _reading_sets_match(segment_sets, name_sets, limit=0):
                    matched = True
            if matched:
                spans.setdefault((start, end), []).append((name, segment))
    return spans


def _apply_pinyin_fallback(text, names, quoted_spans):
    """L2 拼音兜底：L1 精确替换没找到任何目标时才跑。

    每个命中位置：候选数恰好 1 个才替换；≥2 个判「有歧义」，保持原文——
    不比大小、不选第一个，宁可什么都不做也不猜错。多个不重叠的位置各自
    独立判定，互不影响。
    """
    spans = _pinyin_fuzzy_spans(text, names, exclude_spans=quoted_spans)
    if not spans:
        return text
    chosen = []
    for (start, end), candidates_at_pos in spans.items():
        unique_names_here = {name for name, _segment in candidates_at_pos}
        if len(unique_names_here) != 1:
            continue  # 同一位置多个不同候选名——有歧义，不猜，跳过这个位置
        chosen.append((start, end, next(iter(unique_names_here))))
    if not chosen:
        return text
    # 多个不重叠位置各自替换；重叠按起点+长度排序取舍，和 L1 同样的规则。
    chosen.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    final = []
    occupied = []
    for start, end, name in chosen:
        if any(start < right and end > left for left, right in occupied):
            continue
        final.append((start, end, name))
        occupied.append((start, end))
    if not final:
        return text
    out = []
    cursor = 0
    for start, end, name in sorted(final):
        out.extend((text[cursor:start], name))
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def correct_asr_app_names(text, candidates=None):
    """按本机 GUI 应用名做保守 ASR 纠错，返回原文或替换后的文本。

    两层递进，边界原样保留——只在有打开/启动/派单等明确意图时纠错、不猜测
    路径、不访问目标 Agent 配置、本机确有此名才会被考虑：
    L1 同音字精确替换：长度不少于 4、含字母/数字、与真实候选仅差一个
       「文/玩」的名字，直接替换（过去唯一的机制，继续优先生效）。
    L2 拼音编辑距离兜底（v0.70.0）：L1 没找到任何替换时才跑，覆盖 L1 硬编码
       表以外的同音/近音误听（如「维信」→「微信」）。唯一候选才替换；
       同一位置有多个候选名都在容忍范围内时判「有歧义」，保持原文不猜，
       不自动挑一个——这类情况留给模型在对话里反问用户确认。
    候选默认来自只读的开始菜单/桌面快捷方式扫描，并缓存 60 秒避免每句语音
    都全盘枚举。
    """
    if not isinstance(text, str) or not text:
        return text
    # 重命名/引用是在讨论名称本身，不是让助手打开它；纠错会破坏用户原意。
    if re.search(r"改成|改为|改名为|替换成|重命名为|重命名成|更名为", text):
        return text
    # 普通文章/提问里提到相似名称时保持 ASR 原文，只修明确控制或派单意图。
    if not _ASR_ACTION_INTENT.search(text):
        return text
    quoted_spans = [
        match.span()
        for match in re.finditer(
            r'“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"]*"|\'[^\']*\'',
            text,
        )
    ]
    names = _local_gui_app_names() if candidates is None else candidates
    if not any(char in text for char in _ASR_HOMOPHONE_REPLACEMENTS):
        return _apply_pinyin_fallback(text, names, quoted_spans)
    replacements = []
    exact_spans = []
    seen = set()
    compact_names = []
    for raw_name in names or []:
        name = "".join(str(raw_name or "").split())
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        compact_names.append(name)
        exact_pattern = r"\s*".join(re.escape(char) for char in name)
        exact_spans.extend(match.span() for match in re.finditer(exact_pattern, text, flags=re.I))
    for name in compact_names:
        for variant in _asr_name_variants(name):
            pattern = r"\s*".join(re.escape(char) for char in variant)
            for match in re.finditer(pattern, text, flags=re.I):
                start, end = match.span()
                # ASCII 名称边界：不能把 XAI 修成 XAITool 的一段。
                if (variant[0].isascii() and variant[0].isalnum() and start > 0
                        and text[start - 1].isascii() and text[start - 1].isalnum()):
                    continue
                if (variant[-1].isascii() and variant[-1].isalnum() and end < len(text)
                        and text[end].isascii() and text[end].isalnum()):
                    continue
                if any(start < right and end > left for left, right in quoted_spans):
                    continue
                # 已精确命中任一真实名称时保持原样；两个同音候选并存也不能互改。
                if any(start < right and end > left for left, right in exact_spans):
                    continue
                replacements.append((start, end, name))
    if not replacements:
        return _apply_pinyin_fallback(text, names, quoted_spans)
    # 长候选优先；同一起点只取最长，重叠区域保持原样，避免两次替换互相踩踏。
    replacements.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    chosen = []
    occupied = []
    for start, end, name in replacements:
        if any(start < right and end > left for left, right in occupied):
            continue
        chosen.append((start, end, name))
        occupied.append((start, end))
    if not chosen:
        return _apply_pinyin_fallback(text, names, quoted_spans)
    out = []
    cursor = 0
    for start, end, name in sorted(chosen):
        out.extend((text[cursor:start], name))
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def _local_gui_app_names():
    """只读枚举本机 Agent/GUI 快捷方式名；失败时保留 ASR 原文。"""
    global _asr_name_cache, _asr_name_cache_at
    now = time.monotonic()
    if _asr_name_cache and now - _asr_name_cache_at < _ASR_NAME_CACHE_TTL:
        return list(_asr_name_cache)
    try:
        from . import agent_scanner
        names = [item.get("name", "") for item in agent_scanner.collect_gui_candidates()]
    except Exception:
        names = []
    _asr_name_cache = names
    _asr_name_cache_at = now
    return list(names)


class KwsWorker(QThread):
    """本地唤醒词模型：后台加载 + 后台逐帧推理，不占用 UI 线程。

    音频帧由主线程投进队列；命中唤醒词时发 wake 信号回主线程。
    模型对象只在本线程创建/使用，避免跨线程共享 sherpa stream。
    """

    loaded = Signal()
    failed = Signal(str)
    wake = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = True
        self._frames = queue.Queue(maxsize=64)
        self._spotter = None
        self._stream = None
        self._np = None
        self._channels = 1
        self._source_rate = KWS_SAMPLE_RATE

    def configure(self, channels, source_rate):
        self._channels = max(1, int(channels or 1))
        self._source_rate = int(source_rate or KWS_SAMPLE_RATE)

    def submit(self, frame):
        if not self._running:
            return
        try:
            self._frames.put_nowait(bytes(frame))
        except queue.Full:
            pass  # 掉帧好过卡界面：20ms 一帧，积压时最新声音更重要

    def stop(self):
        self._running = False

    def _load(self):
        files = {
            "tokens": KWS_DIR / "tokens.txt",
            "encoder": KWS_DIR / "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
            "decoder": KWS_DIR / "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
            "joiner": KWS_DIR / "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
            "keywords_file": KWS_DIR / "keywords.txt",
        }
        missing = [path.name for path in files.values() if not path.is_file()]
        if missing:
            raise RuntimeError("本地唤醒词模型文件缺失：" + "、".join(missing))
        try:
            import numpy as np
            import sherpa_onnx
        except ImportError as exc:
            raise RuntimeError("缺少本地唤醒词运行库，请在 Python 3.12 中安装 requirements.txt。") from exc
        self._np = np
        self._spotter = sherpa_onnx.KeywordSpotter(
            **{key: str(path) for key, path in files.items()},
            num_threads=max(1, min(2, os.cpu_count() or 1)),
            sample_rate=KWS_SAMPLE_RATE,
            keywords_score=2.5,
            keywords_threshold=0.12,
            provider="cpu",
        )
        self._stream = self._spotter.create_stream()

    def _detect(self, frame):
        np = self._np
        samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
        if self._channels > 1:
            samples = samples.reshape(-1, self._channels).mean(axis=1, dtype=np.float32)
        if self._source_rate != KWS_SAMPLE_RATE:
            count = max(1, round(len(samples) * KWS_SAMPLE_RATE / self._source_rate))
            src = np.arange(len(samples), dtype=np.float32)
            dst = np.arange(count, dtype=np.float32) * self._source_rate / KWS_SAMPLE_RATE
            samples = np.interp(dst, src, samples).astype(np.float32)
        # sherpa-onnx 2.x: accept_waveform 属于 stream，不属于 spotter。
        # 之前误写成 spotter 导致唤醒词推理必抛 AttributeError（测试用 mock 未覆盖到）。
        self._stream.accept_waveform(KWS_SAMPLE_RATE, samples)
        while self._spotter.is_ready(self._stream):
            self._spotter.decode_stream(self._stream)
            if self._spotter.get_result(self._stream):
                self._spotter.reset_stream(self._stream)
                return True
        return False

    def run(self):
        try:
            self._load()
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.loaded.emit()
        while self._running:
            try:
                frame = self._frames.get(timeout=0.1)
            except queue.Empty:
                continue
            if not self._running:
                return
            try:
                if self._detect(frame):
                    self.wake.emit()
            except Exception as exc:
                self.failed.emit(f"唤醒词识别异常：{exc}")
                return


class AsrWorker(_CancellableVoiceWorker):
    recognized = Signal(str)
    failed = Signal(str)

    def __init__(self, wav_data, api_key, config=None, parent=None):
        super().__init__(parent)
        self.wav_data = wav_data
        self.api_key = api_key
        self.config = config or {}

    def run(self):
        boundary = "----AIDesktopPetVoiceBoundary7MA4YWxkTrZu0gW"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="voice.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("ascii") + self.wav_data + f"\r\n--{boundary}--\r\n".encode("ascii")
        req = urllib.request.Request(
            ASR_URL,
            data=body,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "multipart/form-data; boundary=" + boundary,
            },
            method="POST",
        )
        try:
            with net.urlopen(req, config=self.config, timeout=90) as response:
                result = json.loads(response.read().decode("utf-8"))
            transcript = (result.get("text") or "").strip()
            if self._cancelled():
                return
            if transcript:
                self.recognized.emit(transcript)
            else:
                self.failed.emit("没有识别到语音，请再说一次。")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:220]
            if not self._cancelled():
                self.failed.emit(f"语音识别失败（HTTP {exc.code}）：{detail}")
        except Exception as exc:
            if not self._cancelled():
                self.failed.emit(f"语音识别失败：{exc}")


class LocalAsrWorker(_CancellableVoiceWorker):
    """v0.78.0：本机 SenseVoice 转写，不联网、不需要任何 API Key。

    wav_bytes 是录音线程写出的完整 16-bit PCM WAV（采样率/声道可变），由
    local_asr 服务在专用线程解码并复用已加载的模型；本 worker 只负责把结果
    或错误转成信号，不阻塞界面。
    """

    recognized = Signal(str)
    failed = Signal(str)

    def __init__(self, wav_data, parent=None):
        super().__init__(parent)
        self.wav_data = wav_data

    def run(self):
        try:
            text = local_asr.LocalAsrService.get_instance().submit(self.wav_data)
            if self._cancelled():
                return
            if text:
                self.recognized.emit(text)
            else:
                self.failed.emit("没有识别到语音，请再说一次。")
        except Exception as exc:
            if not self._cancelled():
                self.failed.emit(f"本地语音识别失败：{exc}")


def _pcm_to_float(pcm, source_rate, channels):
    """int16 PCM bytes -> mono float32 samples at 16k (speaker model input)."""
    import numpy as np
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1, dtype=np.float32)
    if source_rate != speaker.SAMPLE_RATE:
        count = max(1, round(len(samples) * speaker.SAMPLE_RATE / source_rate))
        src = np.arange(len(samples), dtype=np.float32)
        dst = np.arange(count, dtype=np.float32) * source_rate / speaker.SAMPLE_RATE
        samples = np.interp(dst, src, samples).astype(np.float32)
    return samples


class SpeakerCheckWorker(QThread):
    """Confirm the speaker is the enrolled owner before sending audio to ASR."""

    passed = Signal(float)   # cosine score when accepted
    rejected = Signal(float)  # cosine score when rejected
    failed = Signal(str)

    def __init__(self, pcm, source_rate, channels, enrolled, threshold, parent=None):
        super().__init__(parent)
        self.pcm = pcm
        self.source_rate = source_rate
        self.channels = channels
        self.enrolled = enrolled
        self.threshold = threshold

    def run(self):
        try:
            # v0.77.0：走常驻验证服务（模型只加载一次），不再每句新建
            # SpeakerVerifier 触发 38MB ONNX 重复加载。PCM 转换仍在本 worker
            # 线程完成，只把归一化后的 samples 交给专用线程比对。
            samples = _pcm_to_float(self.pcm, self.source_rate, self.channels)
            ok, score = speaker.SpeakerVerifierService.get_instance().submit(
                samples, self.enrolled, threshold=self.threshold
            )
            (self.passed if ok else self.rejected).emit(score)
        except Exception as exc:
            self.failed.emit(str(exc))


class SpeakerEnrollWorker(QThread):
    """Extract embeddings from multiple sample utterances and save the voiceprint.

    v0.93.0：接收多段 (pcm, source_rate, channels) 而不是单段——每段单独提取
    一个 embedding，全部存下来（不取平均，见 speaker.save_voiceprint 的
    docstring）。segments 必须非空，每段仍要求能提取出有效 embedding，任一
    段提取失败就整体失败，不悄悄用「录成了几段算几段」这种降级，避免用户
    以为注册完整但实际只存了部分样本。
    """

    done = Signal(str)   # saved path
    failed = Signal(str)

    def __init__(self, segments, parent=None):
        super().__init__(parent)
        self.segments = list(segments)

    def run(self):
        try:
            if not self.segments:
                raise RuntimeError("没有录到任何有效的声纹片段。")
            verifier = speaker.SpeakerVerifier()
            embeddings = []
            for pcm, source_rate, channels in self.segments:
                samples = _pcm_to_float(pcm, source_rate, channels)
                embeddings.append(verifier.embedding(samples))
            path = speaker.save_voiceprint(embeddings)
            self.done.emit(path)
        except Exception as exc:
            self.failed.emit(str(exc))


def tts_voice_id(config=None):
    """Return the configured TTS voice, defaulting to the male voice."""
    system = (config or {}).get("system", {})
    if not isinstance(system, dict):
        system = {}
    voice = str(system.get("tts_voice", TTS_VOICE_ID) or TTS_VOICE_ID).strip().lower()
    return voice if voice in TTS_VOICES else TTS_VOICE_ID


def tts_payload(text, config=None):
    """Build the small TTS request payload; separated out for tests."""
    return {
        "text": text,
        "voice_id": tts_voice_id(config),
        "format": "wav",
        "filter_markdown": True,
    }


def edge_tts_voice(config=None):
    """Map the DeepSeek voice choice to a Microsoft neural voice.

    The user-facing setting stays the same (stella/tide); only the engine behind
    it changes. Unknown values fall back to the male voice, matching tts_voice_id.
    """
    return EDGE_VOICES.get(tts_voice_id(config), EDGE_VOICE_FALLBACK)


def sanitize_edge_text(text):
    """Strip markdown/symbols edge-tts would otherwise read out literally.

    Order matters: remove whole constructs (links, code, brackets) first, then
    translate leftover half-width punctuation. Translating first would break the
    link pattern ``[x](url)`` and leave the URL to be read out loud.
    """
    cleaned = _EDGE_TTS_REMOVE.sub(" ", text or "")
    cleaned = cleaned.translate(_EDGE_TTS_HALF)
    cleaned = re.sub(r"(?m)^\s*[-*•]\s+", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def tts_proxy(config=None):
    """Explicit http(s) proxy for edge-tts; 'system'/empty means let aiohttp decide."""
    try:
        proxy = net.normalize_proxy((config or {}).get("ai", {}).get("proxy", ""))
    except (ValueError, AttributeError):
        return None
    return proxy if proxy and "://" in proxy else None


class TtsWorker(_CancellableVoiceWorker):
    audio_ready = Signal(bytes)
    failed = Signal(str)

    def __init__(self, text, api_key, config=None, parent=None):
        super().__init__(parent)
        self.text = text
        self.api_key = api_key
        self.config = config or {}

    def run(self):
        payload = json.dumps(tts_payload(self.text, self.config)).encode("utf-8")
        req = urllib.request.Request(
            TTS_URL,
            data=payload,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with net.urlopen(req, config=self.config, timeout=90) as response:
                audio = response.read()
            if not audio.startswith(b"RIFF") or b"WAVE" not in audio[:16]:
                raise ValueError("语音服务返回的音频格式无效")
            if not self._cancelled():
                self.audio_ready.emit(audio)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:220]
            if not self._cancelled():
                self.failed.emit(f"语音播报失败（HTTP {exc.code}）：{detail}")
        except Exception as exc:
            if not self._cancelled():
                self.failed.emit(f"语音播报失败：{exc}")


class EdgeTtsWorker(_CancellableVoiceWorker):
    """Free cloud TTS via edge-tts (no API key). Runs off the UI thread.

    edge_tts is imported lazily: it pulls in aiohttp and is slow to import, so a
    cold start should not pay that cost unless speech is actually requested.
    Output is mp3 bytes, which QMediaPlayer plays the same way as the DS wav.
    """

    audio_ready = Signal(bytes)
    failed = Signal(str)

    def __init__(self, text, config=None, parent=None):
        super().__init__(parent)
        self.text = text
        self.config = config or {}

    def run(self):
        try:
            import asyncio
            import edge_tts
        except ImportError as exc:
            if not self._cancelled():
                self.failed.emit(f"缺少 edge-tts 运行库：{exc}")
            return
        clean = sanitize_edge_text(self.text) or self.text
        path = os.path.join(
            cfg.APP_DATA_DIR if hasattr(cfg, "APP_DATA_DIR") else ".",
            f"pet_tts_{os.getpid()}_{id(self)}.mp3",
        )
        try:
            proxy = tts_proxy(self.config)
            voice = edge_tts_voice(self.config)
            communicate = edge_tts.Communicate(clean, voice, proxy=proxy)
            asyncio.run(communicate.save(path))
            with open(path, "rb") as f:
                audio = f.read()
            if len(audio) < 128:
                raise ValueError("edge-tts 返回的音频为空")
            if not self._cancelled():
                self.audio_ready.emit(audio)
        except Exception as exc:
            if not self._cancelled():
                self.failed.emit(f"edge-tts 朗读失败：{exc}")
        finally:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass


def cleanup_stale_tts_files(keep_names=("pet_tts_probe.mp3",)):
    """清掉上次异常退出留下的 edge-tts 临时 mp3（v1.0.27）。

    合成线程正常结束时自己删；进程被杀时删不掉，会在数据目录里越积越多。
    启动时扫一遍：只认 ``pet_tts_*.mp3``，探针文件 ``pet_tts_probe.mp3`` 和
    其它数据（库、配置、声纹）一概不碰。返回删掉的文件数。
    """
    folder = getattr(cfg, "APP_DATA_DIR", None)
    if not folder or not os.path.isdir(folder):
        return 0
    removed = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    for name in names:
        if not (name.startswith("pet_tts_") and name.endswith(".mp3")):
            continue
        if name in keep_names:
            continue
        try:
            os.remove(os.path.join(folder, name))
            removed += 1
        except OSError:
            continue
    return removed


class VoiceBar(QWidget):
    """Always-visible voice toggle anchored beneath the desktop pet."""
    transcript_ready = Signal(str)
    state_changed = Signal(str)
    status_message = Signal(str)
    # v0.45.0：一次语音回复结束（播完/被打断/合成失败），main 用它补发排队请求。
    speech_finished = Signal()
    enroll_done = Signal(str)    # 声纹录入完成，参数是保存路径
    enroll_failed = Signal(str)

    def __init__(self, config, parent=None):
        self.always_on_top = bool(config.get("pet", {}).get("always_on_top", True))
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if self.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        super().__init__(parent, flags)
        self.enabled = config.get("system", {}).get("enable_voice_input", False)
        self.system_config = config.get("system", {}) if isinstance(config, dict) else {}
        self._awaiting_wake_command = False
        self._wake_command_timer = QTimer(self)
        self._wake_command_timer.setSingleShot(True)
        self._wake_command_timer.timeout.connect(self._expire_wake_command)
        self._continuous_timer = QTimer(self)
        self._continuous_timer.setSingleShot(True)
        self._continuous_timer.timeout.connect(self._expire_continuous_listening)
        self._continuous_active = False
        self.continuous_voice_enabled = bool(
            self.system_config.get("enable_continuous_voice", True)
            if isinstance(self.system_config, dict) else True
        )
        try:
            seconds = int(self.system_config.get("continuous_listen_seconds", 15) or 15)
        except (TypeError, ValueError):
            seconds = 15
        self.continuous_listen_ms = max(3000, min(60000, seconds * 1000))
        self._continuous_timer.setInterval(self.continuous_listen_ms)
        self.listening_mode = False
        self.api_key = ""
        self.source = None
        self.capture_device = None
        self.capture_io = None
        self.audio_format = None
        self.recording = False
        self.asr_worker = None
        self.tts_worker = None
        self.speaker_worker = None
        self._tts_fallback_text = ""
        self._tts_fallback_config = {}
        self._enrolling = False
        self._enroll_frames = bytearray()
        self._enroll_segment_index = 0   # v0.93.0：多段录音注册，当前第几段
        self._enroll_segments_pcm = []   # 已完成段的 (pcm, rate, channels) 列表
        self.kws_worker = None
        self._orphan_workers = []   # 网络超时仍在跑的 worker：保持引用，避免销毁运行中的 QThread
        self._speech_callback = None
        self.playback_buffer = None
        self._audio_pending = bytearray()
        self._pre_roll = deque(maxlen=15)
        self._speech_frames = bytearray()
        self._speech_started = False
        self._speech_streak = 0
        self._silence_frames = 0
        self._noise_floor = 160.0
        self._frame_bytes = 0
        self._max_utterance_bytes = 0
        self._kws_feedback_timer = QTimer(self)
        self._kws_feedback_timer.setSingleShot(True)
        self._kws_feedback_timer.timeout.connect(self._restore_kws_idle_note)
        # v0.45.0：edge-tts 没有超时，真机偶发 30 秒以上才返回；到点没出音频就回退
        # DeepSeek 朗读，否则「确认框弹了却一直不出声」。
        self._edge_deadline = QTimer(self)
        self._edge_deadline.setSingleShot(True)
        self._edge_deadline.timeout.connect(self._on_edge_tts_timeout)
        self._edge_deadline_worker = None

        # v1.0.27：按句朗读。多句回复走队列（第一句合成完就播，播放时预合成下一句）；
        # 单句/进度播报仍走上面的一次合成。_speech_audio 存已合成、还没播的句子音频。
        self._speech_queue = None
        self._speech_audio = {}
        self._speech_synth_index = None
        self._stream_speech_open = False

        # 阶段 3 全双工：播报期间麦克风保持开启，用户开口就打断播报。
        self.turns = full_duplex.TurnTracker()
        self.progress_announcer = full_duplex.ProgressAnnouncer()
        self.barge_detector = full_duplex.BargeInDetector()
        self.progress_voice_enabled = bool(
            self.system_config.get("enable_progress_voice", True)
        )
        self._progress_mode = False
        self._announce_audio_active = False
        self._reply_mode = False
        self._reply_audio_active = False
        self._playing_turn = None
        self._progress_started = 0.0
        self._speak_turn = None
        self._asr_turn = None
        self._task_busy = False   # v0.45.0：对话层正在执行任务（由 main 同步）

        self.setWindowTitle("小伴语音对话")
        self.setFixedSize(180, 42)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(5)

        self.button = QPushButton("🎙")
        self.button.setFixedSize(38, 34)
        self.button.setCheckable(True)
        self.button.setEnabled(self.enabled)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setToolTip(
            "点击开始/停止语音监听。待机时在本机识别“小伴小伴”；回复后连续聆听，可自然接话。"
            if self.enabled else "语音功能当前关闭，不会访问麦克风。"
        )
        self.button.setStyleSheet(
            "QPushButton{background:#5146B8;color:white;border:0;border-radius:15px;"
            "font-size:16px;font-weight:600;padding:2px;}"
            "QPushButton:checked{background:#D94F70;}"
            "QPushButton:disabled{background:#9A96C9;color:#F4F3FA;}"
        )
        self.button.toggled.connect(self._on_toggle)
        layout.addWidget(self.button)

        self.note = QLabel("点话筒后喊“小伴小伴”" if self.enabled else "语音关闭")
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.note.setWordWrap(True)
        self.note.setStyleSheet(
            "color:#494754;font-size:10px;background:rgba(255,255,255,235);border-radius:8px;padding:3px;"
        )
        layout.addWidget(self.note)

        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.85)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.errorOccurred.connect(self._on_media_error)

    def reposition(self, pet):
        pet_center = pet.frameGeometry().center()
        screen = QGuiApplication.screenAt(pet_center) or QGuiApplication.primaryScreen()
        bounds = screen.availableGeometry()
        x = pet.x() + (pet.width() - self.width()) // 2
        y = pet.y() + pet.height() + 5
        if y + self.height() > bounds.bottom() + 1:
            y = pet.y() - self.height() - 5
        x = min(max(x, bounds.left()), bounds.right() - self.width() + 1)
        y = min(max(y, bounds.top()), bounds.bottom() - self.height() + 1)
        self.move(x, y)

    def show_status(self, text):
        self.note.setText(text)
        self.note.setToolTip(text)
        self.status_message.emit(text)

    def set_always_on_top(self, enabled):
        """Apply the pet's always-on-top setting to the separate voice bar."""
        enabled = bool(enabled)
        if enabled == self.always_on_top:
            return
        was_visible = self.isVisible()
        position = self.pos()
        self.always_on_top = enabled
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.move(position)
            self.show()

    def set_enabled(self, enabled):
        """Apply a settings change without restarting the app."""
        enabled = bool(enabled)
        if self.enabled == enabled:
            return
        self.enabled = enabled
        self.button.setEnabled(enabled)
        if not enabled:
            self.stop_conversation()
            self.note.setText("语音关闭")
            self.button.setToolTip("语音功能当前关闭，不会访问麦克风。")
        else:
            self.note.setText("点话筒后喊“小伴小伴”")
            self.button.setToolTip(
                "点击开始/停止语音监听。待机时在本机识别“小伴小伴”；"
                "回复后连续聆听，可自然接话。"
            )

    def _on_toggle(self, active):
        if not active:
            self.stop_conversation()
            return
        try:
            # v0.78.0：整条语音链路默认本地——唤醒词/声纹/录音/转写全在本机，
            # 不依赖任何 API Key；只有用户在设置里显式切到云端转写时才需要
            # DeepSeek Key。朗读（TTS）优先走免费 edge-tts。这里仍读取 Key 只是
            # 为云端档备用，本地档缺 Key 照样能用（见 _send_to_asr）。
            self.api_key = cfg.provider_key("deepseek") or ""
            # 模型加载放到后台：点话筒不再同步加载 3 个 ONNX 卡住界面。
            # 加载完成后由 _on_kws_loaded 再开麦克风，避免丢唤醒词。
            self.note.setText("正在加载本地唤醒模型…")
            self.kws_worker = KwsWorker(self)
            self.kws_worker.loaded.connect(self._on_kws_loaded)
            self.kws_worker.failed.connect(self._on_kws_failed)
            self.kws_worker.wake.connect(self._on_wake_detected)
            self.kws_worker.start()
        except Exception as exc:
            self._turn_off(str(exc))

    def _on_kws_loaded(self):
        if self.kws_worker is None or not self.button.isChecked():
            return
        self.listening_mode = True
        self._awaiting_wake_command = False
        self._continuous_active = False
        self._continuous_timer.stop()
        self.button.setText("⏹")
        self.note.setText("喊“小伴小伴”唤醒")
        self._start_capture()

    def _on_kws_failed(self, message):
        self._turn_off(message)

    def _on_wake_detected(self):
        if not self.listening_mode or self._awaiting_wake_command:
            return
        self.begin_command()

    def begin_command(self):
        """开一个 8 秒的指令窗口：唤醒词命中、或用户按热键直接开口都走这里。"""
        if not self.listening_mode:
            return False
        if self._progress_mode:
            # 进度播报中喊“小伴小伴”同样闭嘴，别让播报盖住指令。
            self._stop_announcement()
        if self._reply_mode:
            self._stop_reply()
        self._continuous_active = False
        self._continuous_timer.stop()
        self._kws_feedback_timer.stop()
        self._awaiting_wake_command = True
        self._wake_command_timer.start(8000)
        self._reset_vad()
        self.note.setText("已唤醒 · 请说需求（8 秒内）")
        if not self.recording:
            self._start_capture()
        self.state_changed.emit("listening")
        return True

    def set_task_busy(self, busy):
        """v0.45.0：对话层进入/离开任务执行。进入时让麦克风回到唤醒词待命。"""
        self._task_busy = bool(busy)
        if self._task_busy:
            self._resume_idle_capture()

    def is_speaking(self):
        """v0.45.0：正在合成或播放回复/进度（排队的下一条请求要等它结束）。"""
        return bool(self._reply_mode or self._progress_mode)

    def _resume_idle_capture(self):
        """v0.45.0：任务执行期间麦克风保持本地唤醒词待命。

        以前指令一发出就停采音，执行期喊「停下」或唤醒词都听不到，要到
        第一条进度播报才重开。现在指令发出后立刻回到唤醒词待命：喊
        「小伴小伴，停下」随时可停。只在不处于任何其它监听/播报状态时接管。
        """
        if (not self.listening_mode or self.recording or self._enrolling
                or self._awaiting_wake_command or self._continuous_active
                or self._reply_mode or self._progress_mode):
            return
        self._reset_vad()
        self._start_capture()
        if self._task_busy:
            self.note.setText("执行中 · 喊“小伴小伴”可随时插话或叫停")

    def _turn_off(self, message=None):
        self.listening_mode = False
        self.recording = False
        self._progress_mode = False
        self._announce_audio_active = False
        self._reply_mode = False
        self._reply_audio_active = False
        self._playing_turn = None
        self._clear_sentence_state()
        self.barge_detector.reset()
        self._edge_deadline.stop()
        self._edge_deadline_worker = None
        self.turns.invalidate()   # 迟到回调（ASR/TTS）全部作废
        self._stop_kws_worker()
        self._wake_command_timer.stop()
        self._continuous_timer.stop()
        self._continuous_active = False
        self._kws_feedback_timer.stop()
        self._awaiting_wake_command = False
        callback = self._speech_callback
        self._speech_callback = None
        self._stop_capture()
        self.player.stop()
        self.player.setSource(QUrl())
        self._clear_playback_buffer()
        if self.button.isChecked():
            self.button.blockSignals(True)
            self.button.setChecked(False)
            self.button.blockSignals(False)
        self.button.setText("🎙")
        self.note.setText(message or ("点话筒后喊“小伴小伴”" if self.enabled else "语音关闭"))
        self.state_changed.emit("idle")
        if callback:
            callback()

    def _retire_worker(self, attr):
        """安全回收一个 QThread；运行中且超时未退的保留引用直到结束。

        直接丢弃运行中的 QThread 会触发 "QThread: Destroyed while thread is
        still running" 崩溃。网络 worker 的超时是 90s，不能无限 block UI，
        所以用 orphan 列表持有引用 + deleteLater 收尾。
        """
        worker = getattr(self, attr, None)
        if worker is None:
            return
        setattr(self, attr, None)
        try:
            stop = getattr(worker, "stop", None)
            if callable(stop):
                stop()
        except Exception:
            pass
        if worker.isRunning():
            worker.wait(2000)
        if worker.isRunning():
            self._orphan_workers.append(worker)
            worker.finished.connect(
                lambda w=worker: (self._orphan_workers.remove(w), w.deleteLater())
                if w in self._orphan_workers else None
            )
        else:
            worker.deleteLater()

    def _stop_kws_worker(self):
        if self.kws_worker is not None:
            self.kws_worker.stop()
            self.kws_worker.wait(1500)
            self.kws_worker = None

    def _retire_all_workers(self):
        self._stop_kws_worker()
        self._retire_worker("asr_worker")
        self._retire_worker("tts_worker")
        self._retire_worker("speaker_worker")

    def shutdown(self):
        """应用退出时调用：停监听并等所有后台线程收尾，避免退出崩溃。"""
        try:
            self._turn_off()
        except Exception:
            pass
        self._retire_all_workers()
        for worker in list(self._orphan_workers):
            try:
                if worker.isRunning():
                    worker.wait(5000)
            except Exception:
                pass

    def stop_conversation(self):
        self._turn_off()
        self._retire_worker("asr_worker")
        self._retire_worker("tts_worker")
        self._retire_worker("speaker_worker")

    def _choose_format(self, device):
        preferred = device.preferredFormat()
        if (
            preferred.sampleFormat() == QAudioFormat.SampleFormat.Int16
            and preferred.sampleRate() == KWS_SAMPLE_RATE
            and preferred.channelCount() == 1
        ):
            return preferred
        formats = [(KWS_SAMPLE_RATE, 1)]
        formats.extend(
            (rate, channels)
            for rate in SUPPORTED_RATES if rate != KWS_SAMPLE_RATE
            for channels in (1, 2)
        )
        for rate, channels in formats:
            fmt = QAudioFormat()
            fmt.setSampleRate(rate)
            fmt.setChannelCount(channels)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            if device.isFormatSupported(fmt):
                return fmt
        raise RuntimeError(f"麦克风“{device.description()}”未报告支持的 16-bit PCM 格式。")

    def _start_capture(self):
        if not self.listening_mode or self.recording:
            return
        try:
            device = QMediaDevices.defaultAudioInput()
            if device.isNull():
                raise RuntimeError("没有检测到麦克风，请检查 Windows 音频输入设置。")
            self.capture_device = device
            self.audio_format = self._choose_format(device)
            sample_bytes = 2 * self.audio_format.channelCount()
            self._frame_bytes = max(sample_bytes, (self.audio_format.sampleRate() * sample_bytes // 50))
            self._frame_bytes -= self._frame_bytes % sample_bytes
            self._max_utterance_bytes = min(
                MAX_AUDIO_BYTES,
                self.audio_format.sampleRate() * sample_bytes * 120,
            )
            self.source = QAudioSource(device, self.audio_format, self)
            self.source.stateChanged.connect(self._on_capture_state_changed)
            self.capture_io = self.source.start()
            if self._has_capture_error():
                raise RuntimeError(self._capture_error_text())
            if self.capture_io is None:
                raise RuntimeError("Qt 未提供麦克风录音流。")
            self.capture_io.readyRead.connect(self._read_audio)
            if self.kws_worker is not None:
                self.kws_worker.configure(
                    self.audio_format.channelCount(), self.audio_format.sampleRate()
                )
            self.recording = True
            self._reset_vad()
            self.button.setText("⏹")
            self.note.setText(
                "已唤醒 · 请说需求（8 秒内）"
                if self._awaiting_wake_command else
                ("连续聆听中 · 可直接接话" if self._continuous_active else "本地待命 · 喊“小伴小伴”")
            )
            self.state_changed.emit("listening")
        except Exception as exc:
            self._turn_off(str(exc))

    def _capture_error_text(self):
        if self.source is None:
            return "Qt 音频设备不可用。"
        err = self.source.error()
        state = self.source.state()
        err_name = getattr(err, "name", str(err))
        state_name = getattr(state, "name", str(state))
        device_name = self.capture_device.description() if self.capture_device else "未知设备"
        fmt = self.audio_format
        fmt_text = f"{fmt.sampleRate()} Hz / {fmt.channelCount()} 声道 / PCM16"
        return f"Qt 录音启动失败（{err_name}，{state_name}）：{device_name}，{fmt_text}。"

    def _has_capture_error(self):
        if self.source is None:
            return True
        error = self.source.error()
        return getattr(error, "name", str(error)).split(".")[-1] != "NoError"

    def _on_capture_state_changed(self):
        # 注意：不能带参数。PySide6 6.11 的 QAudioSource.stateChanged 传的是
        # QAudio::State，带参数的槽会抛 TypeError（Cannot call meta function
        # "slot(QAudio::State)"），用无参槽即可正常接收。
        if self.recording and self.source is not None and self._has_capture_error():
            self._turn_off(self._capture_error_text())

    def _stop_capture(self):
        self.recording = False
        if self.source is not None:
            self.source.stop()
            self.source.deleteLater()
            self.source = None
        self.capture_io = None
        self.capture_device = None
        self.audio_format = None

    def _reset_vad(self):
        self._audio_pending.clear()
        self._pre_roll.clear()
        self._speech_frames.clear()
        self._speech_started = False
        self._speech_streak = 0
        self._silence_frames = 0

    def _read_audio(self):
        if not self.recording or self.capture_io is None:
            return
        self._audio_pending.extend(bytes(self.capture_io.readAll()))
        while len(self._audio_pending) >= self._frame_bytes and self.recording:
            frame = bytes(self._audio_pending[:self._frame_bytes])
            del self._audio_pending[:self._frame_bytes]
            self._process_frame(frame)

    @staticmethod
    def _rms(frame):
        samples = array.array("h")
        samples.frombytes(frame)
        if not samples:
            return 0
        total = sum(int(sample) * int(sample) for sample in samples)
        return math.sqrt(total / len(samples))

    def _process_frame(self, frame):
        if self._enrolling:
            self._enroll_frames.extend(frame)
            # 3 秒 @16k mono ≈ 96000 字节；按实际帧率估算，够长即停。
            seconds = len(self._enroll_frames) / (
                self.audio_format.sampleRate() * self.audio_format.channelCount() * 2
            ) if self.audio_format else 0
            current_segment = self._enroll_segment_index + 1
            self.note.setText(
                f"正在录入声纹… 第 {current_segment}/{self.ENROLL_SEGMENTS} 段 "
                f"{min(3, int(seconds))}/3 秒"
            )
            if seconds >= 3.0:
                self._advance_enroll_segment()
            return
        if self._progress_mode and self._announce_audio_active:
            if self.barge_detector.feed(self._rms(frame), True):
                self._on_barge_in(frame)
                return
        if self._reply_mode and self._reply_audio_active:
            if self.barge_detector.feed(self._rms(frame), True):
                self._on_barge_in(frame)
                return
        if not self._awaiting_wake_command and not self._continuous_active:
            if self._rms(frame) >= 300 and not self._kws_feedback_timer.isActive():
                self.note.setText("听到声音 · 正在本机识别唤醒词")
                self._kws_feedback_timer.start(1500)
            if self.kws_worker is not None:
                self.kws_worker.submit(frame)
            return

        level = self._rms(frame)
        threshold = max(420, int(self._noise_floor * 2.2))
        if not self._speech_started:
            self._pre_roll.append(frame)
            if level < threshold:
                # Slowly follow steady room noise, but do not let loud sounds
                # raise the gate while a speech candidate is being detected.
                self._noise_floor = max(80.0, self._noise_floor * 0.96 + level * 0.04)
            self._speech_streak = self._speech_streak + 1 if level >= threshold else 0
            if self._speech_streak >= 5:
                self._speech_started = True
                if self._reply_mode and not self._reply_audio_active:
                    # 语音正在合成但尚未出声：用户先开口时也作废旧合成，避免迟到音频覆盖新请求。
                    self._stop_reply()
                if self._awaiting_wake_command:
                    self._wake_command_timer.stop()
                self._continuous_timer.stop()
                self._speech_frames = bytearray()
                for earlier in self._pre_roll:
                    if self._rms(earlier) >= threshold:
                        self._speech_frames.extend(earlier)
                    else:
                        self._speech_frames.extend(bytes(len(earlier)))
                self._silence_frames = 0
            return

        voice = level >= threshold
        # Gate quiet frames so the ASR service receives less steady ambient
        # noise between syllables. Speech frames remain untouched.
        self._speech_frames.extend(frame if voice else bytes(len(frame)))
        self._silence_frames = 0 if voice else self._silence_frames + 1
        # 20 ms frames; _UTTERANCE_SILENCE_FRAMES frames quiet ends an utterance.
        # The upload size cap also bounds an unusually long turn on high-rate
        # stereo devices.
        if (self._silence_frames >= _UTTERANCE_SILENCE_FRAMES
                or len(self._speech_frames) >= self._max_utterance_bytes):
            self._finish_utterance()

    # v0.93.0：多段录音注册取代单次 3 秒——根因是单次约 3 秒生成的单一声纹
    # 向量样本量小、泛化差，之前只做了阈值滑块这种即时缓解（v0.68.0 记为
    # 后续待排期）。这里改成录 ENROLL_SEGMENTS 段、每段仍是 3 秒（不拉长
    # 单段时长，减少用户体感变化），分别提取各段的 embedding 存成一个列表，
    # 验证时与每个向量比对取最高分（见 speaker.py 的 verify 改动）——不取
    # 平均，平均会抹平各段之间本来就有价值的声学差异。
    ENROLL_SEGMENTS = 3

    def start_enrollment(self):
        """开始录入主人声纹：分 ENROLL_SEGMENTS 段采集，每段 3 秒。

        返回 True 表示已进入录入模式；调用方应已经开启了语音监听。
        """
        if not self.enabled:
            self.enroll_failed.emit("请先开启语音输入。")
            return False
        if not speaker.model_path().is_file():
            self.enroll_failed.emit("声纹模型缺失，无法录入。")
            return False
        # 录入模式不依赖唤醒词，直接开采集；不碰 button，避免触发 KWS 加载。
        self.listening_mode = True
        self._enrolling = True
        self._enroll_segment_index = 0
        self._enroll_segments_pcm = []
        self._enroll_frames = bytearray()
        self._awaiting_wake_command = False
        self._reset_vad()
        if not self.recording:
            self._start_capture()
        self.note.setText(f"请说一句话，录入第 1/{self.ENROLL_SEGMENTS} 段，3 秒…")
        return True

    def _advance_enroll_segment(self):
        """一段 3 秒采够后：存下这段 PCM，还有下一段就继续录，否则真正收尾。

        不停止/重启麦克风采集——段与段之间保持同一条连续录音流，只是在内部
        切换「当前段缓冲区」，用户不需要每段之间重新按按钮，体验上更接近
        「连续说几句话」而不是「反复操作三次」。
        """
        rate = self.audio_format.sampleRate() if self.audio_format else 16000
        channels = self.audio_format.channelCount() if self.audio_format else 1
        self._enroll_segments_pcm.append((bytes(self._enroll_frames), rate, channels))
        self._enroll_frames = bytearray()
        self._enroll_segment_index += 1
        if self._enroll_segment_index >= self.ENROLL_SEGMENTS:
            self._finish_enrollment()
            return
        next_segment = self._enroll_segment_index + 1
        self.note.setText(f"这段录完了，接着说第 {next_segment}/{self.ENROLL_SEGMENTS} 段…")

    def _finish_enrollment(self):
        segments = list(self._enroll_segments_pcm)
        self._enrolling = False
        self._enroll_frames = bytearray()
        self._enroll_segments_pcm = []
        self._enroll_segment_index = 0
        self._stop_capture()
        self.note.setText("正在生成声纹…")
        self._retire_worker("speaker_worker")
        self.speaker_worker = SpeakerEnrollWorker(segments, parent=self)
        self.speaker_worker.done.connect(self._on_enroll_done)
        self.speaker_worker.failed.connect(self._on_enroll_failed)
        self.speaker_worker.start()

    def _on_enroll_done(self, path):
        self.note.setText("声纹已录入，以后只听你的指令")
        self.enroll_done.emit(path)
        if self.listening_mode:
            QTimer.singleShot(400, self._start_capture)

    def _on_enroll_failed(self, message):
        self.note.setText("声纹录入失败")
        self.enroll_failed.emit(message)

    def _finish_utterance(self):
        pcm = bytes(self._speech_frames)
        if not self.audio_format:
            return
        rate = self.audio_format.sampleRate()
        channels = self.audio_format.channelCount()
        self._reset_vad()
        was_continuous = self._continuous_active
        self._continuous_timer.stop()
        if len(pcm) < rate * channels * 2 // 4:
            if was_continuous:
                self._begin_continuous_listening()
            elif self._awaiting_wake_command:
                self._wake_command_timer.start(8000)
                self._start_capture()
            else:
                self._start_capture()
            return
        self._stop_capture()
        wav_io = io.BytesIO()
        with wave.open(wav_io, "wb") as wav_file:
            wav_file.setnchannels(channels)
            wav_file.setsampwidth(2)
            wav_file.setframerate(rate)
            wav_file.writeframes(pcm)
        self.button.setText("识别中 · 再点关闭")
        self.note.setText("正在识别你刚才说的话…")
        self.state_changed.emit("thinking")
        wav_bytes = wav_io.getvalue()

        enrolled = speaker.load_voiceprint()
        enabled = bool(self.system_config.get("voiceprint_enabled", True))
        if enabled and enrolled:
            # 声纹确认：先验明说话人是不是主人，再决定要不要花 ASR 的钱。
            self._retire_worker("speaker_worker")
            self.speaker_worker = SpeakerCheckWorker(
                pcm, rate, channels, enrolled,
                float(self.system_config.get("voiceprint_threshold", 0.5) or 0.5),
                parent=self,
            )
            self.speaker_worker.passed.connect(lambda score: self._on_speaker_ok(wav_bytes))
            self.speaker_worker.rejected.connect(self._on_speaker_rejected)
            self.speaker_worker.failed.connect(lambda msg: self._on_speaker_error(wav_bytes, msg))
            self.speaker_worker.start()
        else:
            # 未注册声纹或用户关闭：保持原来的行为，直接送识别。
            self._send_to_asr(wav_bytes)

    def _send_to_asr(self, wav_bytes):
        self._retire_worker("asr_worker")  # 连续说话时先回收上一次的识别线程
        self._asr_turn = self.turns.next()  # 占一个回合槽，失败处理才认这笔账
        config = cfg.load()
        system = config.get("system", {}) if isinstance(config, dict) else {}
        engine = str(system.get("asr_engine", "local") or "local").strip().lower()
        if engine == "cloud":
            # 云端转写才需要 Key。明确告诉用户怎么配（TTS 走免费 edge-tts
            # 不受影响），不发出必然 401 的畸形请求，也不让对话静默卡死。
            if not self.api_key:
                msg = (
                    "云端语音转写需要一把 DeepSeek Key；朗读走免费通道不受影响。"
                    "想要离线零费用识别，可在设置→系统把「语音转写引擎」切回本地；"
                    "或点「设置/更换 Key」填一把 DeepSeek Key。"
                )
                self._on_asr_failed(msg)
                return
            worker = AsrWorker(wav_bytes, self.api_key, config=config, parent=self)
        else:
            # v0.78.0 本地优先：唤醒词/声纹已本地，转写也走本机 SenseVoice，
            # 整条语音链路不再依赖任何 API Key，断网可用。
            if not local_asr.model_ready():
                msg = (
                    "本地语音识别模型缺失，无法转写。请确认安装包完整；"
                    "急用可在设置→系统把「语音转写引擎」临时切到云端（需 DeepSeek Key）。"
                )
                self._on_asr_failed(msg)
                return
            worker = LocalAsrWorker(wav_bytes, parent=self)
        self.asr_worker = worker
        self.asr_worker.recognized.connect(self._on_recognized)
        self.asr_worker.failed.connect(self._on_asr_failed)
        self.asr_worker.start()

    def _on_speaker_ok(self, wav_bytes):
        if self.listening_mode:
            self._send_to_asr(wav_bytes)

    def _on_speaker_rejected(self, score):
        if not self.listening_mode:
            return
        # 不是主人（旁人/电视）：不送 ASR、不答复，直接回到待命或连续聆听。
        self.note.setText("不是主人声音，已忽略（可关掉声纹确认）")
        self.status_message.emit(f"声纹未通过（相似度 {score:.2f}），已忽略")
        if self._continuous_active:
            self._begin_continuous_listening()
        else:
            QTimer.singleShot(400, self._start_capture)

    def _on_speaker_error(self, wav_bytes, message):
        # 声纹模块自身故障不能让语音彻底失效：放行到 ASR，兼顾容错。
        self.status_message.emit(f"声纹确认不可用，已放行：{message}")
        self._send_to_asr(wav_bytes)

    def _on_recognized(self, text):
        if not self.listening_mode:
            return
        if not self.turns.is_current(self._asr_turn):
            # 打断后迟到的旧识别结果：绝不能当新指令投给聊天层。
            self.status_message.emit("已忽略打断前的旧语音识别结果")
            return
        wake_prefix = re.match(
            r"^\s*(?:(?:嘿|喂)\s*)?(?:小伴|小胖|小班|小半|小范)[\s,，、]*(?:小伴|小胖|小班|小半|小范)(?:[\s,，、:：。.!！]*)",
            text,
        )
        if wake_prefix:
            text = text[wake_prefix.end():].strip()
        text = correct_asr_app_names(text)
        if _is_continuous_end(text):
            self._end_continuous_listening()
            self.note.setText("连续对话已结束 · 喊“小伴小伴”重新唤醒")
            self._start_capture()
            return
        if not text:
            if self._continuous_active:
                self._begin_continuous_listening()
            elif self._awaiting_wake_command:
                self.note.setText("已唤醒 · 请说需求（8 秒内）")
                self._wake_command_timer.start(8000)
                self._start_capture()
            else:
                self.note.setText("本地待命 · 喊“小伴小伴”")
                self._start_capture()
            return
        self._wake_command_timer.stop()
        self._continuous_timer.stop()
        self._continuous_active = False
        self._awaiting_wake_command = False
        self.note.setText("你：" + text[:72])
        self.transcript_ready.emit(text)
        # v0.45.0：若这条指令没有引出朗读/播报（例如直接进入执行），
        # 下一拍让麦克风回到唤醒词待命；已有朗读在跑时它什么都不做。
        QTimer.singleShot(0, self._resume_idle_capture)

    # ---------- 阶段 3：全双工进度播报与说话打断 ----------
    def _stop_announcement(self, note=None):
        """立刻闭嘴；不碰麦克风和采集状态（打断后还要继续听）。"""
        if not self._progress_mode and not self._announce_audio_active:
            return
        self._progress_mode = False
        self._announce_audio_active = False
        self.barge_detector.reset()
        self.player.stop()
        self.player.setSource(QUrl())
        self._clear_playback_buffer()
        if note:
            self.note.setText(note)

    def _finish_announcement(self):
        """一次播报自然结束；已在连续会话中时重新给一轮接话时间。"""
        if not self._progress_mode:
            return
        self._progress_mode = False
        self._announce_audio_active = False
        self._progress_started = 0.0
        self.barge_detector.reset()
        if self.listening_mode:
            if self._continuous_active:
                self._begin_continuous_listening()
            else:
                self.note.setText("本地待命 · 喊“小伴小伴”")

    def _begin_continuous_listening(self):
        """回复结束后的接话窗口：默认 15 秒，开口即停止倒计时。"""
        if (not self.listening_mode or not self.continuous_voice_enabled
                or self._reply_mode or self._progress_mode):
            return
        self._awaiting_wake_command = False
        self._wake_command_timer.stop()
        self._continuous_active = True
        self._reset_vad()
        if not self.recording:
            self._start_capture()
        seconds = self.continuous_listen_ms // 1000
        self.note.setText(f"连续聆听中 · 可直接接话（{seconds} 秒）")
        # 同一接话窗口内的播放/失败回调不得重置剩余时间；只有旧窗口已停表才开新窗口。
        if not self._continuous_timer.isActive():
            self._continuous_timer.start(self.continuous_listen_ms)
        self.state_changed.emit("listening")

    def _end_continuous_listening(self):
        self._continuous_active = False
        self._continuous_timer.stop()
        self._reset_vad()

    def _expire_continuous_listening(self):
        if not self._continuous_active or self._speech_started:
            return
        self._end_continuous_listening()
        if self.listening_mode:
            self.note.setText("本地待命 · 喊“小伴小伴”唤醒")

    def on_chat_turn_finished(self):
        """取消/失败且没有语音回复时，也给一次自然接话机会。"""
        if not self.listening_mode or self._reply_mode or self._progress_mode:
            return
        if self.continuous_voice_enabled:
            self._begin_continuous_listening()
        elif not self.recording:
            self._start_capture()

    def _stop_reply(self):
        """停止普通回复合成/播放；不取消后台任务，也不触发旧完成回调。"""
        was_speaking = self._reply_mode
        self._reply_mode = False
        self._reply_audio_active = False
        self._playing_turn = None
        self._speech_callback = None
        self._clear_sentence_state()
        self._edge_deadline.stop()
        self._edge_deadline_worker = None
        self.barge_detector.reset()
        if self.tts_worker is not None:
            try:
                self.tts_worker.stop()
            except Exception:
                pass
        self.player.stop()
        self.player.setSource(QUrl())
        self._clear_playback_buffer()
        if was_speaking:
            self.speech_finished.emit()

    def _finish_reply_playback(self):
        if not self._reply_mode:
            return
        self._reply_mode = False
        self._reply_audio_active = False
        self._playing_turn = None
        self._clear_sentence_state()
        self.barge_detector.reset()
        # 先通知再接话：main 可能在这里补发排队的下一条请求（新的 speak_reply）。
        self.speech_finished.emit()
        callback = self._speech_callback
        self._speech_callback = None
        if callback:
            callback()
        elif self.continuous_voice_enabled:
            self._begin_continuous_listening()
        elif self.listening_mode and not self.recording:
            self._start_capture()

    def _on_barge_in(self, frame=None):
        """用户开口：先停止当前播报，再把这句话作为新请求识别。"""
        self.turns.invalidate()   # 旧 ASR/TTS 回调一律作废
        was_continuous = self._continuous_active
        self._stop_announcement()
        self._stop_reply()
        if was_continuous:
            self._begin_continuous_listening()
        else:
            self._wake_command_timer.stop()
            self._awaiting_wake_command = True
            self._wake_command_timer.start(8000)
            self._reset_vad()
            self.note.setText("已打断播报 · 请说需求（8 秒内）")
        if frame:
            self._pre_roll.append(bytes(frame))
        self.state_changed.emit("listening")

    def announce_progress(self, payload):
        """长任务执行中的语音进度播报；仅在语音会话内播，且随时可打断。"""
        if not self.listening_mode or not self.progress_voice_enabled:
            return False
        if not isinstance(payload, dict):
            return False
        if self._progress_mode:
            # 上一条还在播（或合成卡住）：不叠加播报；20 秒兜底强制收尾。
            if time.monotonic() - self._progress_started < 20.0:
                return False
            self._finish_announcement()
        text = self.progress_announcer.announce(
            payload.get("step"), payload.get("total"),
            payload.get("label"), payload.get("phase"),
        )
        if not text:
            return False
        self._progress_mode = True
        self._announce_audio_active = False
        self._continuous_timer.stop()
        if self._reply_mode:
            self._stop_reply()
        self._progress_started = time.monotonic()
        self._speech_callback = None
        self._speak_turn = self.turns.next()
        self._tts_fallback_text = text
        self._tts_fallback_config = cfg.load()
        if not self.recording:
            self._start_capture()
        self.note.setText("小伴：" + text[:40])
        self._try_edge_tts()
        return True

    def _restore_kws_idle_note(self):
        if (self.listening_mode and not self._awaiting_wake_command
                and not self._continuous_active and not self._reply_mode
                and not self._progress_mode and self.recording):
            self.note.setText(
                "执行中 · 喊“小伴小伴”可随时插话或叫停"
                if self._task_busy else "本地待命 · 喊“小伴小伴”"
            )

    def _expire_wake_command(self):
        if self.listening_mode and self._awaiting_wake_command:
            self._awaiting_wake_command = False
            self._reset_vad()
            self.note.setText("本地待命 · 喊“小伴小伴”唤醒")

    def _on_asr_failed(self, message):
        if not self.listening_mode:
            return
        if not self.turns.is_current(self._asr_turn):
            return
        self.note.setText(message)
        self.status_message.emit(message)
        if self._continuous_active:
            self._begin_continuous_listening()
        elif self._awaiting_wake_command:
            self._wake_command_timer.start(8000)
            self._start_capture()
        else:
            self._start_capture()

    def _enter_reply_mode(self, on_finished=None):
        """进入「朗读回复」状态：停掉接话计时、开麦等打断、清掉上一段音频。"""
        # 普通回复也开全双工：麦克风保持采集，出声后检测到人声先停播报再识别。
        self._continuous_timer.stop()
        self._progress_mode = False
        self._announce_audio_active = False
        self._reply_mode = True
        self._reply_audio_active = False
        self.barge_detector.reset()
        self._speak_turn = self.turns.next()
        if not self.recording:
            self._start_capture()
        self.player.stop()
        self._clear_playback_buffer()
        self.button.setText("小伴正在说话 · 再点关闭")
        self.state_changed.emit("talk")
        self._speech_callback = on_finished

    def speak_reply(self, answer, on_finished=None):
        if not self.listening_mode:
            if on_finished:
                on_finished()
            return
        self._enter_reply_mode(on_finished)
        spoken = self._clean_for_speech(answer)
        if not spoken:
            self._clear_sentence_state()
            self._finish_reply_playback()
            return
        self.note.setText("正在生成语音回复…")
        self._tts_fallback_config = cfg.load()
        self._clear_sentence_state()
        # v1.0.27：多句回复按句朗读——第一句合成完就开口，播放时预合成下一句。
        # 单句仍然一次合成、一次播放，行为和以前一致。
        sentences = speech_queue.split_sentences(spoken)
        if len(sentences) <= 1:
            self._tts_fallback_text = spoken[:3000]
            self._try_edge_tts()
            return
        self._speech_queue = speech_queue.SpeechQueue(sentences)
        self._pump_sentences()

    def speak_confirmation(self, text):
        """v0.45.0：朗读待确认内容；说完进入连续聆听，可直接说「可以 / 不行」。"""
        return self.speak_reply(text)

    def speak_stream_sentence(self, text):
        """v1.0.27（实验开关 system.voice_stream_tts）：边生成边朗读，来一句排一句。"""
        if not self.listening_mode:
            return False
        # 不做句内再切分：聊天层送来的已经是一整句，再切会截断长句。
        sentence = self._clean_for_speech(text)
        if not sentence:
            return False
        if not self._reply_mode:
            self._enter_reply_mode(None)
            self._speech_queue = speech_queue.SpeechQueue([])
            self._speech_audio = {}
            self._speech_synth_index = None
            self._tts_fallback_config = cfg.load()
            self.note.setText("小伴在回答你…")
        elif self._speech_queue is None:
            # 正在播单句回复（确认语、提醒等）：流式内容不叠加。
            return False
        self._stream_speech_open = True
        self._speech_queue.append(sentence)
        self._pump_sentences()
        return True

    def finish_stream_reply(self):
        """这一轮的流式文字说完了：队列播完就正常收尾，不再等新句子。"""
        if self._speech_queue is None:
            return
        self._stream_speech_open = False
        self._pump_sentences()

    def cancel_stream_reply(self):
        """出现工具调用：立即停播，回到「最终回复整段朗读」的老路。"""
        if self._reply_mode and self._speech_queue is not None:
            self._stop_reply()
        else:
            self._clear_sentence_state()

    def _clear_sentence_state(self):
        self._speech_queue = None
        self._speech_audio = {}
        self._speech_synth_index = None
        self._stream_speech_open = False

    def _pump_sentences(self):
        """按句队列的驱动：有就绪的先播；播放中预合成下一句；放完收尾。"""
        queue = self._speech_queue
        if queue is None or not self.listening_mode:
            return
        if queue.playing is None:
            index = queue.take_ready()
            if index is not None:
                audio = self._speech_audio.pop(index, None)
                if audio and queue.mark_playing(index):
                    self._play_sentence_audio(index, audio)
        if queue.done and queue.playing is None and not self._stream_speech_open:
            self._clear_sentence_state()
            self._finish_reply_playback()
            return
        index = queue.next_to_start()
        if index is None:
            return
        queue.mark_started(index)
        self._speech_synth_index = index
        self._tts_fallback_text = queue.sentences[index][:3000]
        self._try_edge_tts()

    def _play_sentence_audio(self, index, audio):
        turn = self._speak_turn
        if not self.turns.is_current(turn):
            return
        try:
            self.playback_buffer = QBuffer(self)
            self.playback_buffer.setData(QByteArray(audio))
            if not self.playback_buffer.open(QIODevice.OpenModeFlag.ReadOnly):
                raise RuntimeError("无法读取语音回复音频")
            self.player.setSourceDevice(self.playback_buffer, QUrl("reply.wav"))
            self.player.play()
            self._playing_turn = turn
            self._reply_audio_active = True
            self.note.setText("小伴在回答你…")
        except Exception as exc:
            self._on_tts_failed(str(exc), turn)

    def _on_sentence_audio(self, index, audio, turn):
        if not self.listening_mode:
            return
        turn = self._speak_turn if turn is None else turn
        queue = self._speech_queue
        if queue is None:
            # 队列已清（被打断/换轮）：这份音频作废。
            return
        self._edge_deadline.stop()
        self._edge_deadline_worker = None
        if not self.turns.is_current(turn):
            return
        if not queue.mark_ready(index):
            return
        self._speech_audio[index] = audio
        self._pump_sentences()

    def _on_tts_audio(self, audio, turn, index):
        """合成音频到了：句子队列走按句播放，单句仍走原来的整段播放。"""
        if index is None:
            self._play_reply(audio, turn)
        else:
            self._on_sentence_audio(index, audio, turn)

    def _try_edge_tts(self):
        """免费通道优先：edge-tts 失败时自动回退到付费的 DeepSeek TTS。"""
        self._retire_worker("tts_worker")  # 连续播报时先回收上一次的合成线程
        turn = self._speak_turn
        # v1.0.27：句子队列下把「这是第几句」一起带进回调，迟到的旧音频不会串到别的句上。
        index = self._speech_synth_index if self._speech_queue is not None else None
        if os.environ.get("AI_DESKTOP_PET_TTS_ENGINE", "edge").strip().lower() == "deepseek":
            self._try_ds_tts("已按设置跳过 edge-tts", index=index)
            return
        self.tts_worker = EdgeTtsWorker(
            self._tts_fallback_text, config=self._tts_fallback_config, parent=self
        )
        self.tts_worker.audio_ready.connect(
            lambda audio, t=turn, i=index: self._on_tts_audio(audio, t, i))
        self.tts_worker.failed.connect(
            lambda message, t=turn, i=index: self._on_edge_tts_failed(message, t, i))
        self.tts_worker.start()
        self._arm_edge_deadline(self.tts_worker, turn)

    def _arm_edge_deadline(self, worker, turn):
        """v0.45.0：给这一次 edge-tts 合成限时；返回限时秒数（0 = 不限时）。"""
        limit = voice_control.edge_tts_timeout_seconds(
            self._tts_fallback_config, len(self._tts_fallback_text)
        )
        self._edge_deadline.stop()
        self._edge_deadline_worker = None
        if limit > 0:
            self._edge_deadline_worker = worker
            self._edge_deadline.start(limit * 1000)
        return limit

    def _on_edge_tts_timeout(self):
        worker = self._edge_deadline_worker
        self._edge_deadline_worker = None
        if not self.listening_mode or worker is None or self.tts_worker is not worker:
            # 音频已到 / 已换新一次合成 / 会话已关：这次到点不作数。
            return
        limit = max(1, round(self._edge_deadline.interval() / 1000))
        index = self._speech_synth_index if self._speech_queue is not None else None
        self._on_edge_tts_failed(
            f"edge-tts {limit} 秒内没有返回音频", self._speak_turn, index)

    def _on_edge_tts_failed(self, message, turn=None, index=None):
        self._edge_deadline.stop()
        self._edge_deadline_worker = None
        if not self.listening_mode:
            return
        if turn is not None and not self.turns.is_current(turn):
            return
        # edge-tts 是借来的免费服务，失败不打断对话：静默回退 DS，照常播报。
        # v1.0.27：句子队列下只回退这一句，不是整段。
        self._try_ds_tts(message, index=index)

    def _try_ds_tts(self, reason="", index=None):
        if not self.listening_mode:
            return
        if not self.api_key:
            self._on_tts_failed(
                "朗读失败：edge-tts 不可用，且没有 DeepSeek Key 兜底。",
                self._speak_turn,
            )
            return
        if index is None and self._speech_queue is not None:
            index = self._speech_synth_index
        self._retire_worker("tts_worker")
        turn = self._speak_turn
        self.tts_worker = TtsWorker(
            self._tts_fallback_text, self.api_key,
            config=self._tts_fallback_config, parent=self
        )
        self.tts_worker.audio_ready.connect(
            lambda audio, t=turn, i=index: self._on_tts_audio(audio, t, i))
        self.tts_worker.failed.connect(lambda message, t=turn: self._on_tts_failed(message, t))
        self.tts_worker.start()

    def on_chat_failed(self, message):
        if not self.listening_mode:
            return
        self.note.setText("请求失败；准备继续聆听")
        self.status_message.emit(message)
        if self._continuous_active:
            self._begin_continuous_listening()
        else:
            self.on_chat_turn_finished()

    @staticmethod
    def _clean_for_speech(text):
        text = re.sub(r"```.*?```", "代码内容略。", text or "", flags=re.S)
        text = re.sub(r"https?://\S+", "链接", text)
        text = re.sub(r"!?(\[([^\]]*)\])\([^)]*\)", r"\2", text)
        text = re.sub(r"[#*_`>~]", "", text)
        return re.sub(r"\s+", " ", text).strip()

    def _play_reply(self, audio, turn=None):
        if not self.listening_mode:
            return
        turn = self._speak_turn if turn is None else turn
        self._edge_deadline.stop()
        self._edge_deadline_worker = None
        if not self.turns.is_current(turn):
            # 合成耗时几秒，期间可能已被打断/被新播报取代：旧音频不许出声。
            return
        try:
            self.playback_buffer = QBuffer(self)
            self.playback_buffer.setData(QByteArray(audio))
            if not self.playback_buffer.open(QIODevice.OpenModeFlag.ReadOnly):
                raise RuntimeError("无法读取语音回复音频")
            self.player.setSourceDevice(self.playback_buffer, QUrl("reply.wav"))
            self.player.play()
            self._playing_turn = turn
            if self._progress_mode:
                self._announce_audio_active = True
            elif self._reply_mode:
                self._reply_audio_active = True
            self.note.setText(
                "小伴在播报进度…" if self._progress_mode else "小伴在回答你…"
            )
        except Exception as exc:
            self._on_tts_failed(str(exc), turn)

    def _on_media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            turn = self._playing_turn
            if turn is None or not self.turns.is_current(turn):
                return
            self.player.setSource(QUrl())
            self._clear_playback_buffer()
            if self._progress_mode:
                self._finish_announcement()
            elif self._reply_mode and self._speech_queue is not None:
                # v1.0.27：一句播完 → 看下一句就绪没有；最后一句播完且流已关闭才收尾。
                self._playing_turn = None
                self._speech_queue.finish_playback()
                self._pump_sentences()
            elif self._reply_mode:
                self._finish_reply_playback()
            else:
                self._playing_turn = None

    def _on_media_error(self, error, error_string):
        error_name = getattr(error, "name", str(error)).split(".")[-1]
        turn = self._playing_turn
        if (error_name != "NoError" and self.listening_mode
                and turn is not None and self.turns.is_current(turn)):
            self._on_tts_failed(error_string or "音频播放失败", turn, playback=True)

    def _on_tts_failed(self, message, turn=None, playback=False):
        self._edge_deadline.stop()
        self._edge_deadline_worker = None
        if turn is not None and (
            not self.turns.is_current(turn)
            or (playback and turn != self._playing_turn)
        ):
            return
        reply_mode = self._reply_mode
        progress_mode = self._progress_mode
        self._clear_sentence_state()
        if reply_mode:
            self._finish_reply_playback()
        elif progress_mode:
            self._finish_announcement()
        self.player.stop()
        self.player.setSource(QUrl())
        self.note.setText(message)
        self.status_message.emit(message)
        self._clear_playback_buffer()
        if self.listening_mode and not reply_mode and not progress_mode:
            self._start_capture()

    def _clear_playback_buffer(self):
        if self.playback_buffer is not None:
            self.playback_buffer.close()
            self.playback_buffer.deleteLater()
            self.playback_buffer = None
