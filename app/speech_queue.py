# -*- coding: utf-8 -*-
"""按句朗读：把一段回复切成句子，并决定「下一句合成哪句、哪句该播」。

为什么要按句：此前整段回复合成完才出声，第一句要等全部文字都合成好。
按句之后，第一句合成完就开始播，后面的句子在播放期间预合成。

本模块是纯状态机，不碰 Qt、网络和音频：VoiceBar 负责真正起合成线程、
播放字节流，这里只回答三个问题——
1. ``split_sentences``：这段文字该切成哪几句；
2. ``SpeechQueue.next_to_start``：现在该合成第几句（同时只预合成一句）；
3. ``SpeechQueue.take_ready`` / ``finish_playback``：该播哪句、是不是播完了。

设计约束：
- 同一时刻最多预合成一句，避免合成请求排队把 edge-tts 打限流；
- 播放顺序严格按句子顺序，音频早到就存着，不插队；
- 重置/打断后旧索引一律不认（迟到音频丢弃）。
"""
import re

DEFAULT_MAX_CHARS = 120
DEFAULT_MAX_SENTENCES = 12

# 句末标点：中文句号/叹号/问号/分号 + 英文对应。逗号不切——「好的，现在打开扣子。」
# 是一句话，切成「好的」和「现在打开扣子」反而更碎。
_SENTENCE_END = re.compile(r"(?<=[。！？!?；;])")
_ENDS_WITH_END = re.compile(r"[。！？!?；;]$")
_NEWLINE = re.compile(r"\n+")
# 长句在逗号处再切一刀（逗号留在前半句末尾，读起来自然）。
_CLAUSE_END = re.compile(r"(?<=[，,、])")


def split_sentences(text, max_chars=DEFAULT_MAX_CHARS,
                    max_sentences=DEFAULT_MAX_SENTENCES):
    """把要朗读的文字切成句子列表（保持原顺序、不丢字）。

    - 按 。！？!?；; 和换行切句；
    - 太短的碎片（不足 2 个字、或只有标点）并到下一句，避免一句只有一个「好」；
    - 单句超过 max_chars 时在逗号处再切，仍超长就硬切；
    - 最多 max_sentences 句，后面的合并进最后一句并截断——宁可少念，不要念太久。
    """
    value = str(text or "").strip()
    if not value:
        return []
    try:
        limit = max(20, int(max_chars))
    except (TypeError, ValueError, OverflowError):
        limit = DEFAULT_MAX_CHARS
    try:
        count = max(1, int(max_sentences))
    except (TypeError, ValueError, OverflowError):
        count = DEFAULT_MAX_SENTENCES
    pieces = []
    for line in _NEWLINE.split(value):
        line = line.strip()
        if not line:
            continue
        for part in _SENTENCE_END.split(line):
            part = part.strip()
            if part:
                pieces.append(part)
    # 短碎片并到相邻句：纯标点的并进前一句，前一句太短的并入当前句。
    merged = []
    for piece in pieces:
        if merged and (_only_punctuation(piece) or _too_short(merged[-1])):
            merged[-1] += piece
        else:
            merged.append(piece)
    if len(merged) >= 2 and _too_short(merged[-1]):
        tail = merged.pop()
        merged[-1] += tail
    # 超长句按逗号再切。
    chunks = []
    for piece in merged:
        chunks.extend(_split_long(piece, limit))
    if len(chunks) > count:
        head = chunks[:count - 1]
        tail = "".join(chunks[count - 1:])
        chunks = head + [tail[:limit] + ("…" if len(tail) > limit else "")]
    return [chunk for chunk in chunks if chunk]


def take_complete_sentences(text):
    """流式用：切出已经说完的句子，返回 ``(句子列表, 还没说完的尾巴)``。

    和 ``split_sentences`` 的区别：这里绝不把半句话当一句——模型还在往外吐字，
    最后一段没有句末标点就留在尾巴里，等后续增量补齐。太短的碎片也留到下一句。
    """
    value = str(text or "")
    if not value.strip():
        return [], ""
    parts = _SENTENCE_END.split(value)
    remainder = ""
    if parts and parts[-1].strip() and not _ENDS_WITH_END.search(parts[-1].strip()):
        remainder = parts.pop()
    sentences = [part.strip() for part in parts if part.strip()]
    if sentences and _too_short(sentences[-1]):
        remainder = sentences.pop() + remainder
    return sentences, remainder


def _visible_chars(piece):
    return re.sub(r"[，,、。！？!?；;：:\s]", "", piece or "")


def _too_short(piece):
    """只有一两个字：和相邻句合并，听起来才像正常说话。"""
    return len(_visible_chars(piece)) < 2


def _only_punctuation(piece):
    """没有文字和数字，只有标点——并进前一句，别自成一句「。」。"""
    return not re.search(r"[\u4e00-\u9fff0-9a-z]", piece or "", re.I)


def _split_long(piece, limit):
    if len(piece) <= limit:
        return [piece]
    parts = [part for part in _CLAUSE_END.split(piece) if part.strip()]
    out, current = [], ""
    for part in parts:
        if current and len(current) + len(part) > limit:
            out.append(current)
            current = part
        else:
            current += part
        while len(current) > limit:
            out.append(current[:limit])
            current = current[limit:]
    if current:
        out.append(current)
    return out


class SpeechQueue:
    """播放队列的状态机：只记索引，音频字节由调用方保管。

    事件顺序（VoiceBar 负责执行）：
    - ``next_to_start`` → 起一个合成线程（``mark_started`` 之前调用）；
    - 音频到了 → 记进调用方的 ready 表；
    - 没有在播且下一句已就绪 → ``take_ready`` 拿出来播（``mark_playing``）；
    - 播完 → ``finish_playback``，再看是否需要继续。
    """

    def __init__(self, sentences):
        self.sentences = [str(item) for item in (sentences or [])
                          if item is not None and str(item).strip()]
        self.started = 0        # 已经开始合成的句数（= 下一句的索引上限）
        self.playing = None     # 正在播的索引；None = 没在播
        self.ready = set()      # 已拿到音频、还没播的索引
        self.played = set()     # 已播完的索引

    def __bool__(self):
        return bool(self.sentences)

    def __len__(self):
        return len(self.sentences)

    @property
    def done(self):
        """全部句子都播完了。"""
        return bool(self.sentences) and len(self.played) >= len(self.sentences)

    def append(self, sentence):
        """流式追加一句（边生成边说）。空句子忽略，返回是否追加成功。"""
        text = str(sentence or "").strip()
        if not text:
            return False
        self.sentences.append(text)
        return True

    def next_to_start(self):
        """现在该合成哪一句；None 表示不需要（都开始过了、或在播时已预合成到后一句）。

        空闲且没有就绪音频时，如果已经播过前一句（流式追加了新句子）或还没开始过，
        就接着合成下一句；刚开始合成、还没出声时不提前排队第二句，避免把
        edge-tts 打成一串并发请求。
        """
        if self.started >= len(self.sentences):
            return None
        if self.started == 0:
            return 0
        # 播放中：只预合成下一句。
        if self.playing is not None:
            return self.started if self.started <= self.playing + 1 else None
        if self.ready:
            return None
        return self.started if self.played else None

    def mark_started(self, index):
        if index is not None and index == self.started:
            self.started += 1

    def mark_ready(self, index):
        """音频到了；返回 False 表示这个索引已经作废（重复/过期），调用方丢弃。"""
        if index is None or index < 0 or index >= len(self.sentences):
            return False
        if index in self.ready or index in self.played or index == self.playing:
            return False
        if index >= self.started:
            # 还没开始合成就有音频：只可能是上一轮的迟到回调。
            return False
        self.ready.add(index)
        return True

    def take_ready(self):
        """下一句该播的索引（按顺序）；没有就返回 None。"""
        if self.playing is not None:
            return None
        for index in range(len(self.sentences)):
            if index in self.ready:
                return index
            if index not in self.played:
                return None   # 顺序播放：前一句还没好，后面的不能插队
        return None

    def mark_playing(self, index):
        if index is None:
            return False
        if index not in self.ready:
            return False
        self.ready.discard(index)
        self.playing = index
        return True

    def finish_playback(self):
        """当前句播完；返回 True 表示整段都播完了。"""
        if self.playing is not None:
            self.played.add(self.playing)
            self.playing = None
        return self.done

    def clear(self):
        self.sentences = []
        self.started = 0
        self.playing = None
        self.ready.clear()
        self.played.clear()
