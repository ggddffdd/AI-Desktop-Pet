import base64
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication

from app import region_capture


class FakeScreen:
    def __init__(self, geometry, dpr=1.0):
        self._geometry = geometry
        self._dpr = dpr
        image = QImage(geometry.width(), geometry.height(), QImage.Format.Format_RGB32)
        image.fill(QColor("#445566"))
        self._pixmap = QPixmap.fromImage(image)

    def grabWindow(self, _window_id):
        return self._pixmap

    def geometry(self):
        return self._geometry

    def devicePixelRatio(self):
        return self._dpr


class RegionCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_image_data_url_is_bounded_jpeg(self):
        image = QImage(300, 200, QImage.Format.Format_RGB32)
        image.fill(QColor("#336699"))
        data_url = region_capture.image_to_data_url(image)
        self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))
        raw = base64.b64decode(data_url.split(",", 1)[1])
        self.assertTrue(raw.startswith(b"\xff\xd8"))
        self.assertLessEqual(len(raw), 300 * 200)

    def test_crop_uses_logical_rectangle(self):
        image = QImage(80, 60, QImage.Format.Format_RGB32)
        image.fill(QColor("#CC3333"))
        pixmap = QPixmap.fromImage(image)
        data_url = region_capture.crop_data_url(pixmap, (10, 10, 30, 20))
        self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))

    def test_empty_image_rejected(self):
        with self.assertRaises(ValueError):
            region_capture.image_to_data_url(QImage())

    def test_selector_uses_screen_under_cursor(self):
        screen = FakeScreen(QRect(-800, 0, 800, 600))
        with patch.object(
            region_capture.QGuiApplication, "screenAt", return_value=screen
        ), patch.object(
            region_capture.QGuiApplication,
            "primaryScreen",
            side_effect=AssertionError("should not fall back to primary"),
        ):
            selector = region_capture.RegionSelector()
            try:
                self.assertIs(selector._screen, screen)
                self.assertEqual(selector._pixmap.size().width(), 800)
                self.assertEqual(selector._pixmap.size().height(), 600)
            finally:
                selector.close()

    def test_selector_falls_back_to_primary_when_cursor_is_off_screen(self):
        screen = FakeScreen(QRect(0, 0, 640, 480))
        with patch.object(
            region_capture.QGuiApplication, "screenAt", return_value=None
        ), patch.object(
            region_capture.QGuiApplication, "primaryScreen", return_value=screen
        ):
            selector = region_capture.RegionSelector()
            try:
                self.assertIs(selector._screen, screen)
            finally:
                selector.close()

    def test_crop_uses_selected_screen_dpr(self):
        image = QImage(300, 300, QImage.Format.Format_RGB32)
        image.fill(QColor("#CC3333"))
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(1.5)
        data_url = region_capture.crop_data_url(pixmap, (0, 0, 100, 100), 1.5)
        self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))


class ChatImageAttachmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_attach_and_clear_image(self):
        from app import config as cfg
        from app.chat_panel import ChatPanel

        image = QImage(40, 30, QImage.Format.Format_RGB32)
        image.fill(QColor("#00AA88"))
        data_url = region_capture.image_to_data_url(image)
        tmp = tempfile.TemporaryDirectory()
        old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(tmp.name, "memory.db")
        chat = ChatPanel({
            "ai": {},
            "agent": {},
            "system": {"enable_env_awareness": False},
        })
        try:
            chat.attach_image(data_url, "测试选区")
            self.assertEqual(chat.pending_image, data_url)
            self.assertIn("测试选区", chat.image_note.text())
            self.assertFalse(chat.image_bar.isHidden())
            self.assertIn("屏幕截图", chat.input.text())
            chat.clear_image()
            self.assertIsNone(chat.pending_image)
            self.assertTrue(chat.image_bar.isHidden())
        finally:
            chat.shutdown()
            self.app.processEvents()
            cfg.MEMORY_DB = old_db
            tmp.cleanup()

    def test_attach_ocr_text_and_send_text_only(self):
        from app import ai_client, screen_ocr
        from app import config as cfg
        from app.chat_panel import ChatPanel

        tmp = tempfile.TemporaryDirectory()
        old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(tmp.name, "memory.db")
        chat = ChatPanel({
            "ai": {},
            "agent": {},
            "system": {"enable_env_awareness": False},
        })
        captured = {}

        def fake_build(config, user_text, history=None, env_text=None, image_url=None, **_kwargs):
            captured["image_url"] = image_url
            captured["user_text"] = user_text
            return [{"role": "user", "content": user_text}]

        try:
            chat.attach_ocr_text("巡检记录\n温度 65℃", "测试选区")
            self.assertIsNone(chat.pending_image)
            self.assertTrue(chat.image_bar.isHidden())
            self.assertFalse(chat.ocr_bar.isHidden())
            self.assertIn("巡检记录", chat.ocr_preview.toPlainText())
            self.assertIn("测试选区", chat.ocr_note.text())
            self.assertIn("OCR", chat.input.text())
            chat.input.setText("请总结")
            worker = None
            with patch("app.ai_client.build_messages", side_effect=fake_build):
                with patch.object(ai_client.ChatWorker, "start", lambda self: None):
                    chat.send()
                    worker = chat.worker
            self.assertEqual(captured["image_url"], None)
            self.assertIn("请总结", captured["user_text"])
            self.assertIn(screen_ocr.format_ocr_block("巡检记录\n温度 65℃", "测试选区"), captured["user_text"])
            self.assertIsNone(chat.pending_ocr)
            self.assertTrue(chat.ocr_bar.isHidden())
            self.assertIsNotNone(worker)
        finally:
            chat.shutdown()
            self.app.processEvents()
            cfg.MEMORY_DB = old_db
            tmp.cleanup()

    def test_empty_ocr_text_is_rejected(self):
        from app import config as cfg
        from app.chat_panel import ChatPanel

        tmp = tempfile.TemporaryDirectory()
        old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(tmp.name, "memory.db")
        chat = ChatPanel({
            "ai": {},
            "agent": {},
            "system": {"enable_env_awareness": False},
        })
        try:
            with self.assertRaises(ValueError):
                chat.attach_ocr_text("   ", "测试选区")
            self.assertIsNone(chat.pending_ocr)
            self.assertTrue(chat.ocr_bar.isHidden())
        finally:
            chat.shutdown()
            self.app.processEvents()
            cfg.MEMORY_DB = old_db
            tmp.cleanup()

    def test_send_attaches_image_and_uses_vision_model(self):
        from app import ai_client
        from app import config as cfg
        from app.chat_panel import ChatPanel

        image = QImage(40, 30, QImage.Format.Format_RGB32)
        image.fill(QColor("#00AA88"))
        data_url = region_capture.image_to_data_url(image)
        captured = {}
        tmp = tempfile.TemporaryDirectory()
        old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(tmp.name, "memory.db")
        chat = ChatPanel({
            "ai": {},
            "agent": {},
            "system": {"enable_env_awareness": False},
        })

        def fake_build(config, user_text, history=None, env_text=None, image_url=None, **_kwargs):
            captured["image_url"] = image_url
            captured["user_text"] = user_text
            return [{"role": "user", "content": user_text}]

        try:
            chat.attach_image(data_url, "测试选区")
            chat.input.setText("这张图里有什么？")
            with patch("app.ai_client.build_messages", side_effect=fake_build):
                with patch.object(ai_client.ChatWorker, "start", lambda self: None):
                    chat.send()
            self.assertEqual(captured["image_url"], data_url)
            self.assertIn("这张图里有什么", captured["user_text"])
            self.assertIsNotNone(chat.worker)
            # v0.32.0：视觉模型按当前配置解析（ProviderAdapter），不再硬编码
            # deepseek-flash——换供应商后仍发旧名字会 404。
            from app.provider_adapter import ProviderAdapter
            self.assertEqual(chat.worker.model_override,
                             ProviderAdapter(chat.config).vision_model())
            self.assertIsNone(chat.pending_image)
        finally:
            chat.shutdown()
            self.app.processEvents()
            cfg.MEMORY_DB = old_db
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
