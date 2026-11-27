"""v0.56.3：唤醒词前缀补「小半/小范」（2026-11-28 真机 ASR 实录，改坏必红）。"""
import re
import unittest

from app import voice, voice_control


class WakePrefixTests(unittest.TestCase):
    def test_strip_new_variants(self):
        for text, want in (("小半，小半", ""), ("小范，小范停下", "停下"), ("小半停下", "停下"),
                           ("小伴，停下", "停下"), ("小胖小班，打开记事本", "打开记事本")):
            self.assertEqual(voice_control.strip_wake_prefix(text), want, text)

    def test_stop_recognized_after_new_prefix(self):
        from app import chat_panel
        self.assertEqual(chat_panel.classify_voice_interrupt("小范，小范停下"), "stop")

    def test_voice_bar_double_prefix_also_updated(self):
        import inspect
        src = inspect.getsource(voice.VoiceBar._on_recognized)
        self.assertIn("小半", src)
        self.assertIn("小范", src)

    def test_no_prefix_untouched(self):
        self.assertEqual(voice_control.strip_wake_prefix("打开记事本"), "打开记事本")


if __name__ == "__main__":
    unittest.main()
