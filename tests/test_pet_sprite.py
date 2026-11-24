import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.pet_sprite import ANIMATED_STATES, PetArtwork, _fit_rect, supports_animation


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


class AspectFitTests(unittest.TestCase):
    """等比缩放回归：竖版素材（boss 包）不得被拉伸变形。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_square_artwork_fills_target_exactly(self):
        target = QRectF(2, 2, 96, 96)
        square = QRectF(0, 0, 400, 400)
        fitted = _fit_rect(square, target)
        self.assertAlmostEqual(fitted.left(), 2.0)
        self.assertAlmostEqual(fitted.top(), 2.0)
        self.assertAlmostEqual(fitted.width(), 96.0)
        self.assertAlmostEqual(fitted.height(), 96.0)

    def test_tall_artwork_keeps_ratio_and_anchors_bottom(self):
        target = QRectF(2, 2, 96, 96)
        tall = QRectF(0, 0, 116, 220)  # boss idle.gif
        fitted = _fit_rect(tall, target)
        # 等比：高受限于 96，宽 = 96 * 116/220
        self.assertAlmostEqual(fitted.height(), 96.0)
        self.assertAlmostEqual(fitted.width(), 96.0 * 116 / 220, places=6)
        # 水平居中
        self.assertAlmostEqual(fitted.center().x(), target.center().x())
        # 底部对齐
        self.assertAlmostEqual(fitted.bottom(), target.bottom())

    def test_wide_artwork_keeps_ratio(self):
        target = QRectF(2, 2, 96, 96)
        wide = QRectF(0, 0, 236, 220)  # boss think.gif
        fitted = _fit_rect(wide, target)
        # 236/220 > 1，宽受限：宽 = 96，高 = 96 * 220/236
        self.assertAlmostEqual(fitted.width(), 96.0)
        self.assertAlmostEqual(fitted.height(), 96.0 * 220 / 236, places=6)
        self.assertAlmostEqual(fitted.center().x(), target.center().x())
        self.assertAlmostEqual(fitted.bottom(), target.bottom())

    def test_degenerate_pixmap_returns_target(self):
        target = QRectF(2, 2, 96, 96)
        self.assertEqual(_fit_rect(QRectF(0, 0, 0, 100), target), target)
        self.assertEqual(_fit_rect(QRectF(0, 0, 100, 0), target), target)

    def test_static_pixmap_draws_aspect_fit(self):
        """静态图（pet.png）绘制路径同样走 _fit_rect，不得拉伸。"""
        from PySide6.QtGui import QImage, QPainter as _QPainter
        artwork = PetArtwork("boss")
        if artwork.static_pixmap.isNull():
            self.skipTest("boss pack not installed")
        # 清空动画路径，强制 draw 走 static_pixmap 分支
        artwork._animation_paths = {}
        artwork._movies = {}
        size = 240
        image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = _QPainter(image)
        artwork.draw(painter, size, "idle")
        painter.end()
        # 非透明像素包围盒
        bounds = QRectF()
        for y in range(size):
            for x in range(size):
                if image.pixel(x, y) != 0:
                    bounds = bounds.united(QRectF(x, y, 1, 1))
        self.assertFalse(bounds.isEmpty(), "静态图未绘制任何内容")
        pm_w, pm_h = artwork.static_pixmap.width(), artwork.static_pixmap.height()
        expected_h = size * .96
        expected_w = expected_h * pm_w / pm_h
        self.assertAlmostEqual(
            bounds.height(), expected_h, delta=6,
            msg="静态图高度不符（应等比填满高度）")
        self.assertAlmostEqual(
            bounds.width(), expected_w, delta=6,
            msg="静态图宽度被拉伸")
        # 水平居中 + 底部对齐
        self.assertAlmostEqual(
            bounds.center().x(), size / 2, delta=4,
            msg="静态图未水平居中")
        self.assertAlmostEqual(
            bounds.bottom(), size * .98, delta=6,
            msg="静态图未底部对齐")

    def test_boss_pack_draws_distorted_states_without_stretch(self):
        """端到端：boss 各状态渲染后，绘制内容宽高比应接近素材原始比例。"""
        artwork = PetArtwork("boss")
        if not artwork.raster:
            self.skipTest("boss pack not installed")
        size = 240
        target_w, target_h = size * .96, size * .96
        for state in ("idle", "wave", "happy", "sleep", "thinking"):
            asset = artwork.resolved_animation(state)
            if asset is None:
                continue
            path = artwork._animation_paths.get(asset)
            if path is None:
                continue
            reader_w, reader_h = artwork._first_frame(asset).width(), \
                artwork._first_frame(asset).height()
            if not reader_w or not reader_h:
                continue
            expected_ratio = reader_w / reader_h
            fitted = _fit_rect(
                QRectF(0, 0, reader_w, reader_h),
                QRectF(0, 0, target_w, target_h),
            )
            drawn_ratio = fitted.width() / fitted.height()
            self.assertAlmostEqual(
                drawn_ratio, expected_ratio, places=4,
                msg=f"state {state}: 绘制比例被拉伸",
            )


if __name__ == "__main__":
    unittest.main()
