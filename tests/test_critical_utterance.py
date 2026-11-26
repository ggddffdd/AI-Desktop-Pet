"""v0.41.0 语音关键信息复核：扫描器只标记不改词 + 复核提示一次性注入。"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import critical_utterance as cu


class FlagSegmentsTests(unittest.TestCase):
    """三类命中：金额数字、日期时间、否定词+动作。"""

    def test_amount_big_unit(self):
        self.assertEqual(
            [x["text"] for x in cu.flag_critical_segments("转15万给张三")],
            ["15万"],
        )

    def test_amount_vs_fifty_both_flagged(self):
        """关键听错场景：15万 vs 50万 两处都标出来，供确认。"""
        kinds = cu.flag_critical_segments("是15万还是50万")
        self.assertEqual([x["text"] for x in kinds], ["15万", "50万"])

    def test_amount_currency_unit(self):
        self.assertEqual(
            [x["text"] for x in cu.flag_critical_segments("付款200元")],
            ["200元"],
        )

    def test_amount_chinese_digits(self):
        self.assertEqual(
            [x["text"] for x in cu.flag_critical_segments("一万五千元整")],
            ["一万五千元"],
        )

    def test_date_month_day(self):
        self.assertEqual(
            [x["text"] for x in cu.flag_critical_segments("11月6日开会")],
            ["11月6日"],
        )

    def test_date_iso(self):
        self.assertEqual(
            [x["text"] for x in cu.flag_critical_segments("2026-11-06交付")],
            ["2026-11-06"],
        )

    def test_time_and_weekday(self):
        codes = cu.flag_critical_segments("周一3点30分出发")
        texts = [x["text"] for x in codes]
        self.assertIn("周一", texts)
        self.assertIn("3点30分", texts)

    def test_negation_action(self):
        self.assertEqual(
            [x["text"] for x in cu.flag_critical_segments("不要发这条消息")],
            ["不要发"],
        )
        self.assertEqual(
            [x["text"] for x in cu.flag_critical_segments("别删那个文件")],
            ["别删"],
        )

    def test_kind_labels_are_stable(self):
        neg = cu.flag_critical_segments("不要发")
        self.assertEqual(neg[0]["kind"], "negation_action")
        self.assertEqual(cu.flag_critical_segments("15万")[0]["kind"], "amount")
        self.assertEqual(cu.flag_critical_segments("周一")[0]["kind"], "datetime")


class NoFalsePositiveTests(unittest.TestCase):
    """不误伤：普通文本、孤立数字、时间量词都不该标成金额。"""

    def test_plain_text(self):
        for text in ("打开记事本", "帮我写一段代码", "查一下天气", "把报告发给媳妇儿"):
            self.assertEqual(cu.flag_critical_segments(text), [], text)

    def test_minutes_not_money(self):
        """「30分钟」是时间不是钱，去掉分这个货币单位后不应误报。"""
        self.assertEqual(cu.flag_critical_segments("30分钟后提醒我"), [])

    def test_ordinal_number_not_money(self):
        self.assertEqual(cu.flag_critical_segments("第3个文件发给他"), [])

    def test_non_string_and_empty(self):
        for bad in (None, 123, "", "   ", [], {}):
            self.assertEqual(cu.flag_critical_segments(bad), [], repr(bad))


class DeduplicationTests(unittest.TestCase):
    def test_dedupe_keeps_order(self):
        codes = cu.flag_critical_segments("15万，15万，20万")
        texts = [x["text"] for x in codes]
        self.assertEqual(texts.count("15万"), 1)
        self.assertLessEqual(len(texts), cu._PER_KIND_LIMIT)

    def test_total_limit(self):
        many = "、".join(f"{i}万" for i in range(20))
        self.assertLessEqual(len(cu.flag_critical_segments(many)), cu._TOTAL_LIMIT)


class ReviewHintTests(unittest.TestCase):
    def test_empty_when_no_hit(self):
        self.assertEqual(cu.build_review_hint("打开记事本"), "")

    def test_hint_lists_all_three_kinds(self):
        hint = cu.build_review_hint("转15万，11月6日，不要发")
        self.assertIn("金额数字", hint)
        self.assertIn("日期时间", hint)
        self.assertIn("否定词+动作", hint)
        self.assertIn("15万", hint)
        self.assertIn("11月6日", hint)
        self.assertIn("不要发", hint)

    def test_hint_asks_one_confirmation_not_autofix(self):
        hint = cu.build_review_hint("15万")
        self.assertIn("确认其中最关键的一处", hint)
        self.assertIn("一次只问一处", hint)
        # 提示里不得擅自替用户改数字，只提供确认话术。
        self.assertIn("可能听错", hint)


if __name__ == "__main__":
    unittest.main()
