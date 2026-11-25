"""阶段 3 全双工语音内核判据（纯逻辑，不需要麦克风）。"""
import unittest

from app.full_duplex import BargeInDetector, ProgressAnnouncer, TurnTracker


class TurnTrackerTests(unittest.TestCase):
    def test_turns_are_monotonic(self):
        turns = TurnTracker()
        first = turns.next()
        second = turns.next()
        self.assertEqual(second, first + 1)
        self.assertTrue(turns.is_current(second))
        self.assertFalse(turns.is_current(first))

    def test_invalidate_kills_old_callbacks(self):
        turns = TurnTracker()
        old = turns.next()
        new = turns.invalidate()
        self.assertGreater(new, old)
        self.assertFalse(turns.is_current(old))
        self.assertTrue(turns.is_current(new))

    def test_none_and_zero_are_never_current(self):
        turns = TurnTracker()
        self.assertFalse(turns.is_current(None))
        self.assertFalse(turns.is_current(0))
        self.assertFalse(turns.is_current("not-a-number"))
        turns.next()
        self.assertFalse(turns.is_current(None))


class ProgressAnnouncerTests(unittest.TestCase):
    def _announcer(self):
        return ProgressAnnouncer(min_interval=2.5, same_label_suppress=8.0)

    def test_invalid_progress_is_not_spoken(self):
        ann = self._announcer()
        for args in ((0, 5, "打开文件"), (3, 0, "打开文件"), (6, 5, "打开文件"), (1, 5, "")):
            with self.subTest(args=args):
                self.assertIsNone(ann.announce(*args, now=100.0))

    def test_valid_progress_is_formatted(self):
        ann = self._announcer()
        self.assertEqual(
            ann.announce(2, 5, "打开文件", now=100.0),
            "第2步，共5步：打开文件",
        )

    def test_min_interval_suppresses_rapid_updates(self):
        ann = self._announcer()
        self.assertIsNotNone(ann.announce(1, 5, "打开文件", now=100.0))
        self.assertIsNone(ann.announce(2, 5, "写入内容", now=101.0))
        self.assertIsNotNone(ann.announce(3, 5, "写入内容", now=103.0))

    def test_same_label_suppressed_longer_than_different_label(self):
        ann = self._announcer()
        self.assertIsNotNone(ann.announce(1, 5, "打开文件", now=100.0))
        # 间隔已足够，但同一个步骤名 8 秒内不重复念。
        self.assertIsNone(ann.announce(2, 5, "打开文件", now=103.0))
        self.assertIsNotNone(ann.announce(3, 5, "保存文件", now=106.0))

    def test_retry_label_marked(self):
        ann = self._announcer()
        text = ann.announce(1, 3, "打开文件", phase="retry", now=100.0)
        self.assertIn("重试中", text)

    def test_long_label_is_truncated(self):
        ann = self._announcer()
        text = ann.announce(1, 2, "打开" * 60, now=100.0)
        self.assertLessEqual(len(text), 60 + len("第1步，共2步：") + 1)

    def test_reset_allows_replay(self):
        ann = self._announcer()
        ann.announce(1, 3, "打开文件", now=100.0)
        ann.reset()
        self.assertIsNotNone(ann.announce(1, 3, "打开文件", now=100.1))


class BargeInDetectorTests(unittest.TestCase):
    def _detector(self):
        return BargeInDetector(threshold=420.0, streak=3, cooldown=1.5)

    def test_no_interrupt_when_not_speaking(self):
        detector = self._detector()
        for i in range(5):
            self.assertFalse(detector.feed(900, False, now=100.0 + i * 0.02))

    def test_requires_consecutive_frames(self):
        detector = self._detector()
        self.assertFalse(detector.feed(900, True, now=100.0))
        self.assertFalse(detector.feed(900, True, now=100.02))
        self.assertTrue(detector.feed(900, True, now=100.04))

    def test_quiet_frame_resets_streak(self):
        detector = self._detector()
        detector.feed(900, True, now=100.0)
        detector.feed(900, True, now=100.02)
        self.assertFalse(detector.feed(10, True, now=100.04))
        self.assertFalse(detector.feed(900, True, now=100.06))
        self.assertFalse(detector.feed(900, True, now=100.08))
        self.assertTrue(detector.feed(900, True, now=100.10))

    def test_cooldown_prevents_repeat_interrupt(self):
        detector = self._detector()
        detector.feed(900, True, now=100.0)
        detector.feed(900, True, now=100.02)
        self.assertTrue(detector.feed(900, True, now=100.04))
        for i in range(1, 5):
            self.assertFalse(detector.feed(900, True, now=100.0 + i * 0.05))
        # 冷却结束后仍需重新攒满连续三帧。
        self.assertFalse(detector.feed(900, True, now=102.0))
        self.assertFalse(detector.feed(900, True, now=102.02))
        self.assertTrue(detector.feed(900, True, now=102.04))

    def test_below_threshold_never_interrupts(self):
        detector = self._detector()
        for i in range(10):
            self.assertFalse(detector.feed(300, True, now=100.0 + i * 0.02))

    def test_bad_rms_value_is_treated_as_silence(self):
        detector = self._detector()
        self.assertFalse(detector.feed(None, True, now=100.0))


if __name__ == "__main__":
    unittest.main()
