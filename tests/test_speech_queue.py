"""v1.0.27：按句朗读的纯状态机（app/speech_queue.py）——不碰 Qt/网络/音频。

判据：
1. 切句不丢字、逗号不切、太短的碎片并进相邻句、超长句再切；
2. 队列同时只预合成一句，播放严格按顺序，早到的音频存着不插队；
3. 过期/重复/未开始合成的音频一律丢弃（打断后旧回调不能出声）。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.speech_queue import SpeechQueue, split_sentences, take_complete_sentences


class SplitSentencesTests(unittest.TestCase):
    def test_empty_input(self):
        for value in (None, "", "   ", "\n\n"):
            self.assertEqual(split_sentences(value), [], repr(value))

    def test_comma_is_not_a_boundary(self):
        # 「好的，现在打开扣子。」是一句话；切碎反而更不像人说话。
        self.assertEqual(split_sentences("好的，现在打开扣子。"), ["好的，现在打开扣子。"])

    def test_sentence_punctuation_and_newlines(self):
        self.assertEqual(split_sentences("打开了。还要别的吗？"),
                         ["打开了。", "还要别的吗？"])
        self.assertEqual(split_sentences("第一句！\n第二句；第三句"),
                         ["第一句！", "第二句；", "第三句"])

    def test_no_character_is_lost(self):
        text = "已打开微信。需要我帮你发消息吗？如果要，请告诉我发给谁。"
        joined = "".join(split_sentences(text))
        self.assertEqual(joined.replace(" ", ""), text.replace(" ", ""))

    def test_short_fragments_merge_with_a_neighbour(self):
        # 「好。」单独一句听起来很生硬，并到下一句。
        self.assertEqual(split_sentences("好。微信已经打开了。"), ["好。微信已经打开了。"])
        self.assertEqual(split_sentences("打开了吗？嗯。"), ["打开了吗？嗯。"])
        # 只有标点的碎片并进前一句，不单独成句。
        self.assertEqual(split_sentences("真的！ 。 好的。"), ["真的！。", "好的。"])

    def test_long_sentence_splits_at_commas(self):
        head, tail = "甲" * 60, "乙" * 60
        chunks = split_sentences(head + "，" + tail + "。", max_chars=80)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(chunks[0].startswith("甲"))
        self.assertTrue(chunks[0].endswith("，"))
        self.assertTrue(chunks[1].startswith("乙"))
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 80)

    def test_overlong_clause_is_hard_cut(self):
        chunks = split_sentences("丙" * 250 + "。", max_chars=100)
        self.assertEqual([len(chunk) for chunk in chunks], [100, 100, 51])

    def test_sentence_cap_keeps_the_tail_as_one_truncated_chunk(self):
        text = "".join(f"第{index}句。" for index in range(1, 21))
        chunks = split_sentences(text, max_chars=20, max_sentences=12)
        self.assertEqual(len(chunks), 12)
        self.assertEqual(chunks[0], "第1句。")
        self.assertTrue(chunks[-1].endswith("…"), "截断要让朗读听起来是有意收尾")
        self.assertLessEqual(len(chunks[-1]), 21)

    def test_ascii_period_is_not_a_boundary(self):
        # 小数点、文件名里的点太常见，ASCII 句点不切；中文回复本来也用「。」。
        self.assertEqual(split_sentences("文件是 a.txt，大小 3.5 MB。"),
                         ["文件是 a.txt，大小 3.5 MB。"])

    def test_bad_limits_fall_back_to_defaults(self):
        text = "第一句。" * 30
        chunks = split_sentences(text, max_chars="abc", max_sentences=None)
        self.assertTrue(chunks)
        self.assertLessEqual(len(chunks), 12)


class SpeechQueueTests(unittest.TestCase):
    def test_empty_queue_is_falsy_and_done_never_true(self):
        queue = SpeechQueue([])
        self.assertFalse(queue)
        self.assertFalse(queue.done)
        self.assertIsNone(queue.next_to_start())
        self.assertIsNone(queue.take_ready())

    def test_happy_path_two_sentences(self):
        queue = SpeechQueue(["第一句。", "第二句。"])
        self.assertEqual(len(queue), 2)
        self.assertEqual(queue.next_to_start(), 0)
        queue.mark_started(0)
        # 还没开播：不再往前预合成。
        self.assertIsNone(queue.next_to_start())
        self.assertTrue(queue.mark_ready(0))
        self.assertEqual(queue.take_ready(), 0)
        self.assertTrue(queue.mark_playing(0))
        # 播放中才预合成下一句。
        self.assertEqual(queue.next_to_start(), 1)
        queue.mark_started(1)
        self.assertTrue(queue.mark_ready(1))
        self.assertIsNone(queue.take_ready(), "正在播时不抢")
        self.assertFalse(queue.finish_playback(), "还有一句没播")
        self.assertEqual(queue.take_ready(), 1)
        queue.mark_playing(1)
        self.assertTrue(queue.finish_playback())
        self.assertTrue(queue.done)

    def test_appended_sentence_starts_after_the_played_one(self):
        # 流式：第一句播完后才追加第二句；空闲且没有就绪音频 → 接着合成它。
        queue = SpeechQueue(["第一句。"])
        queue.mark_started(0)
        queue.mark_ready(0)
        queue.mark_playing(0)
        queue.finish_playback()
        self.assertTrue(queue.done)
        self.assertIsNone(queue.next_to_start(), "没有新句子可合成")
        queue.append("第二句。")
        self.assertEqual(queue.next_to_start(), 1)
        queue.mark_started(1)
        self.assertFalse(queue.done)
        queue.mark_ready(1)
        self.assertEqual(queue.take_ready(), 1)
        queue.mark_playing(1)
        self.assertTrue(queue.finish_playback())

    def test_late_audio_waits_for_the_previous_sentence(self):
        queue = SpeechQueue(["一。", "二。"])
        queue.mark_started(0)
        queue.mark_started(1)
        queue.mark_ready(1)          # 第二句先合成完
        self.assertIsNone(queue.take_ready(), "第一句没好之前不能插队")
        queue.mark_ready(0)
        queue.mark_playing(0)
        queue.finish_playback()
        self.assertEqual(queue.take_ready(), 1)

    def test_stale_and_duplicate_audio_is_rejected(self):
        queue = SpeechQueue(["一。", "二。"])
        self.assertFalse(queue.mark_ready(0), "没开始合成就不可能有音频")
        queue.mark_started(0)
        self.assertTrue(queue.mark_ready(0))
        self.assertFalse(queue.mark_ready(0), "重复音频只播一次")
        queue.mark_playing(0)
        self.assertFalse(queue.mark_ready(0), "正在播的索引不重复收")
        self.assertFalse(queue.mark_ready(7), "越界索引直接丢")

    def test_only_one_sentence_is_prefetched(self):
        queue = SpeechQueue(["一。", "二。", "三。", "四。"])
        queue.mark_started(0)
        queue.mark_ready(0)
        queue.mark_playing(0)
        self.assertEqual(queue.next_to_start(), 1)
        queue.mark_started(1)
        self.assertEqual(queue.started, 2)
        self.assertIsNone(queue.next_to_start(), "播放中只预合成一句，不排队")
        queue.finish_playback()
        # 下一句已就绪：先播，不继续合成。
        queue.mark_ready(1)
        self.assertIsNone(queue.next_to_start())
        queue.mark_playing(1)
        self.assertEqual(queue.next_to_start(), 2)

    def test_mark_started_ignores_out_of_order(self):
        queue = SpeechQueue(["一。", "二。"])
        queue.mark_started(0)
        queue.mark_started(2)   # 跳号不算
        self.assertEqual(queue.started, 1)

    def test_clear_drops_everything(self):
        queue = SpeechQueue(["一。", "二。"])
        queue.mark_started(0)
        queue.mark_ready(0)
        queue.mark_playing(0)
        queue.clear()
        self.assertEqual(queue.sentences, [])
        self.assertIsNone(queue.playing)
        self.assertIsNone(queue.take_ready())
        self.assertFalse(queue.done)
        self.assertFalse(queue.mark_ready(0))

    def test_blank_sentences_are_dropped(self):
        queue = SpeechQueue(["一。", " ", None, "二。"])
        self.assertEqual(queue.sentences, ["一。", "二。"])


class TakeCompleteSentencesTests(unittest.TestCase):
    """流式增量：只说已经说完的句子，半句留在尾巴里等后续增量。"""

    def test_partial_tail_is_kept(self):
        self.assertEqual(take_complete_sentences("第一句。第二句还没"),
                         (["第一句。"], "第二句还没"))

    def test_all_complete_returns_empty_tail(self):
        self.assertEqual(take_complete_sentences("第一句。第二句。"),
                         (["第一句。", "第二句。"], ""))

    def test_short_fragment_waits_with_the_next_sentence(self):
        # 「好。」单独合成太生硬——留到下一句一起说。
        self.assertEqual(take_complete_sentences("好。微信"), ([], "好。微信"))

    def test_empty_and_blank(self):
        for value in (None, "", "   ", "还没有标点"):
            self.assertEqual(take_complete_sentences(value), ([], str(value or "").strip()))

    def test_newline_does_not_complete_a_sentence(self):
        # 换行不是句末：模型可能只是排版，半句跨行不能提前合成。
        self.assertEqual(take_complete_sentences("第一段\n还没说完"),
                         ([], "第一段\n还没说完"))

    def test_progressive_feed(self):
        buffer = ""
        spoken = []
        for delta in ("已", "打开微信", "。需要", "我帮你", "发消息吗？"):
            buffer += delta
            complete, buffer = take_complete_sentences(buffer)
            spoken.extend(complete)
        self.assertEqual(spoken, ["已打开微信。", "需要我帮你发消息吗？"])
        self.assertEqual(buffer, "")


if __name__ == "__main__":
    unittest.main()
