import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.pet_sprite import ANIMATED_STATES, PetArtwork, supports_animation


class PetSpriteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _render(self, artwork, state="idle", size=240):
        image = QImage(size, size, QImage.Format.Format_ARGB32)
        image.fill(0)
        painter = QPainter(image)
        artwork.draw(painter, size, state=state, blink=False, t=10)
        painter.end()
        return image

    def _alpha_count(self, image):
        alpha = image.convertToFormat(QImage.Format.Format_Alpha8)
        return sum(1 for value in bytes(alpha.constBits()) if value)

    def test_gif_pack_is_raster_and_has_all_five_states(self):
        artwork = PetArtwork("shuaige")

        self.assertIsNone(artwork.renderer)
        self.assertTrue(artwork.raster)
        self.assertEqual(artwork.static_pixmap.width(), 1600)
        self.assertEqual(artwork.static_pixmap.height(), 1600)
        for state in ANIMATED_STATES:
            self.assertTrue(artwork.has_animation(state), state)

    def test_existing_svg_pack_still_takes_precedence(self):
        artwork = PetArtwork("xuegao")

        self.assertIsNotNone(artwork.renderer)
        self.assertFalse(artwork.raster)
        self.assertFalse(artwork.has_animation("idle"))

    def test_window_state_mapping(self):
        artwork = PetArtwork("shuaige")

        self.assertEqual(artwork.resolved_animation("idle"), "idle")
        self.assertEqual(artwork.resolved_animation("hover"), "idle")
        self.assertEqual(artwork.resolved_animation("happy"), "happy")
        self.assertEqual(artwork.resolved_animation("success"), "happy")
        self.assertEqual(artwork.resolved_animation("thinking"), "think")
        self.assertEqual(artwork.resolved_animation("wave"), "wave")
        self.assertEqual(artwork.resolved_animation("sleep"), "sleep")

    def test_raster_draw_is_visible_and_keeps_transparent_corners(self):
        artwork = PetArtwork("shuaige")
        for state in ANIMATED_STATES:
            image = self._render(artwork, state)
            self.assertGreater(self._alpha_count(image), 1000, state)
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0, state)

    def test_all_five_gif_movies_are_valid(self):
        artwork = PetArtwork("shuaige")
        for state in ANIMATED_STATES:
            movie = artwork._movie_for(state)
            self.assertIsNotNone(movie, state)
            self.assertTrue(movie.isValid(), state)
            self.assertEqual(movie.frameCount(), 15, state)

    def test_missing_pack_uses_builtin_fallback(self):
        artwork = PetArtwork("__missing_pet__")

        self.assertFalse(artwork.raster)
        self.assertFalse(artwork.has_animation("idle"))
        image = self._render(artwork)
        self.assertGreater(self._alpha_count(image), 1000)

    def test_supports_animation_for_pet_window(self):
        self.assertTrue(supports_animation("shuaige", "wave"))
        self.assertTrue(supports_animation("shuaige", "sleep"))
        self.assertFalse(supports_animation("xuegao", "wave"))


if __name__ == "__main__":
    unittest.main()
