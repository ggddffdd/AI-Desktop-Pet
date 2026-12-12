# -*- coding: utf-8 -*-
"""语音回复的短答渲染：屏幕保留全文，朗读只取第一段结论。

模型仍可能输出多段解释、编号选项和 Markdown；TTS 不能把整篇念完。
本模块只做确定性的文本收敛，不调用模型、不读配置：

- ``VOICE_REPLY_HINT`` 告诉模型本轮是语音轮，第一段必须先给结论；
- ``speakable_reply`` 从完整回复里取第一段，最多两句，并做长度兜底。

不改变屏幕聊天记录、任务结果或权限边界。
"""
import re

VOICE_REPLY_HINT = (
    "【本轮是语音对话】用户用语音提问。屏幕会显示完整回复，但语音只会朗读第一段。"
    "第一段必须先给结论，最多两句话、最多一个追问，控制在 60 字左右；"
    "不要复述编号选项、不要重复能力声明、不要念 Markdown、路径或长列表。"
    "需要步骤或选项时，空一行后再写，留给屏幕阅读。"
)

# v1.0.26：只在本轮输入来自语音转写时注入。告诉模型「专名可能是同音错字」，
# 以及名字对不上时怎么做——此前模型不知道输入来自语音，只会按字面找不到。
VOICE_INPUT_HINT = (
    "【本轮输入来自语音转写】转写常把专名整词听成同音错字（「智谱清言」成「质朴青言」，"
    "「微信」成「维信」），照字面找不到名字不等于本机没有。规则：\n"
    "1. 应用、窗口、Agent、网站、项目或文件按字面找不到时，先把名字原样传给 resolve_name，"
    "不要自己改写名字，也不要只回「没听清」。\n"
    "2. 返回 unique=true（唯一候选）：直接按候选的真实名字继续，照常进入确认框，"
    "确认框里显示的就是真实名字，不必停下来再问一遍。\n"
    "3. 返回多个候选：用一句话列出来让用户选。\n"
    "4. 一个候选都没有：只问名字怎么写这一件事，并说明已经找过。\n"
    "5. 以上只改「叫什么名字」，不改权限：动作照常逐项确认，高风险不放宽。"
    "这是「绝不自行替换目标」在本轮的唯一例外，仅限 unique=true。"
)

MAX_SPOKEN_CHARS = 160
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;])\s*")
_LIST_LINE = re.compile(r"^\s*(?:[-*•]\s+|\d{1,2}[.、)）:：]\s+)")
_FENCE = re.compile(r"```.*?```", re.S)
_URL = re.compile(r"https?://\S+")
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MARKDOWN = re.compile(r"[#*_`>~]+")


def _clean(text):
    text = _FENCE.sub("代码内容略。", str(text or ""))
    text = _MARKDOWN_LINK.sub(r"\1", text)
    text = _URL.sub("链接", text)
    text = _MARKDOWN.sub("", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def _first_body_paragraph(text):
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        lines = [line for line in paragraph.splitlines() if line.strip()]
        if lines and all(_LIST_LINE.match(line) for line in lines):
            continue
        if lines and len(paragraph) < 20 and paragraph.endswith(("：", ":")):
            continue
        return " ".join(line.strip() for line in lines)
    return ""


def _clip_sentences(text, max_chars):
    sentences = [part.strip() for part in _SENTENCE_SPLIT.split(text) if part.strip()]
    if not sentences:
        sentences = [text]
    picked = []
    for sentence in sentences[:2]:
        candidate = "".join(picked + [sentence])
        if picked and len(candidate) > max_chars:
            break
        picked.append(sentence)
    result = "".join(picked).strip()
    if len(result) <= max_chars:
        return result
    clipped = result[:max_chars]
    cut = max(clipped.rfind("。"), clipped.rfind("！"), clipped.rfind("？"),
              clipped.rfind("；"), clipped.rfind("，"))
    if cut >= max_chars // 2:
        clipped = clipped[:cut + 1]
    return clipped.rstrip() + "…"


def speakable_reply(text, max_chars=MAX_SPOKEN_CHARS):
    """返回适合 TTS 的短句；空回复返回空串。"""
    try:
        limit = max(40, int(max_chars))
    except (TypeError, ValueError, OverflowError):
        limit = MAX_SPOKEN_CHARS
    cleaned = _clean(text)
    if not cleaned:
        return ""
    paragraph = _first_body_paragraph(cleaned) or cleaned
    return _clip_sentences(paragraph, limit)
