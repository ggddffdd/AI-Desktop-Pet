"""TTS 音色配置测试：默认男声，可切回女声，非法值回退。"""
import unittest

from app.voice import TTS_VOICE_ID, TtsWorker, tts_payload, tts_voice_id


class TtsVoiceConfigTests(unittest.TestCase):
    def test_default_voice_is_male(self):
        self.assertEqual(TTS_VOICE_ID, "tide")
        self.assertEqual(tts_voice_id({}), "tide")
        self.assertEqual(tts_voice_id({"system": {}}), "tide")

    def test_configured_female_voice_is_respected(self):
        self.assertEqual(
            tts_voice_id({"system": {"tts_voice": "stella"}}), "stella"
        )

    def test_invalid_voice_falls_back_to_male(self):
        for value in ("unknown", "", None, 123):
            self.assertEqual(
                tts_voice_id({"system": {"tts_voice": value}}), "tide"
            )

    def test_payload_uses_selected_voice(self):
        payload = tts_payload("你好", {"system": {"tts_voice": "tide"}})
        self.assertEqual(payload["voice_id"], "tide")
        self.assertEqual(payload["text"], "你好")
        self.assertEqual(payload["format"], "wav")
        self.assertTrue(payload["filter_markdown"])

    def test_worker_keeps_configured_voice(self):
        worker = TtsWorker(
            "你好", "test-key", {"system": {"tts_voice": "stella"}}
        )
        self.assertEqual(tts_voice_id(worker.config), "stella")


if __name__ == "__main__":
    unittest.main()
