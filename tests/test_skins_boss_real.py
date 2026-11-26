"""End-to-end smoke test: install the real boss role pack zip and verify
the PetArtwork renderer can load the installed skin (requires PySide6).

The zip lives in the user's Downloads folder; the test skips cleanly when
the file or PySide6 is unavailable so the suite still runs anywhere.
"""
import os
import unittest

from app import skins

BOSS_ZIP = r"C:\Users\xyb\Downloads\boss桌宠角色包（五状态）.zip"


@unittest.skipUnless(os.path.isfile(BOSS_ZIP), "boss 角色包 zip 不存在")
class BossPackRealZipTests(unittest.TestCase):
    """Real-archive regression: the shipped boss pack installs and renders."""

    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self._orig_resource = skins.cfg.resource
        skins.cfg.resource = lambda rel: os.path.join(self._tmp.name, rel)
        # v0.43.0: installs go to the persistent user root; isolate it here too.
        self._orig_app_data = skins.cfg.APP_DATA_DIR
        skins.cfg.APP_DATA_DIR = self._tmp.name

    def tearDown(self):
        skins.cfg.resource = self._orig_resource
        skins.cfg.APP_DATA_DIR = self._orig_app_data
        self._tmp.cleanup()

    def test_install_real_boss_pack(self):
        name = skins.install_skin_zip(BOSS_ZIP)
        self.assertEqual(name, "boss")
        info = skins.skin_info(name)
        self.assertEqual(
            sorted(info["states"]),
            ["happy", "idle", "sleep", "think", "wave"],
        )
        self.assertTrue(info["base"])
        self.assertIn(name, skins.list_skins())

    def test_installed_skin_rejects_duplicate(self):
        skins.install_skin_zip(BOSS_ZIP)
        second = skins.install_skin_zip(BOSS_ZIP)
        self.assertEqual(second, "boss-2")


@unittest.skipUnless(
    os.path.isdir(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "pets", "boss")),
    "pets/boss 未安装",
)
class BossArtworkRenderTests(unittest.TestCase):
    """The pre-installed pets/boss must load through PetArtwork (Qt needed)."""

    def test_pet_artwork_loads_boss(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 不可用")
            return
        app = QApplication.instance() or QApplication([])
        from app.pet_sprite import PetArtwork, supports_animation

        artwork = PetArtwork("boss")
        self.assertTrue(artwork.raster)
        self.assertFalse(artwork.static_pixmap.isNull())
        for state in ("idle", "wave", "happy", "sleep", "think"):
            self.assertTrue(
                artwork.has_animation(state), f"缺少 {state}.gif")
        # Window states resolve to the right assets.
        for window_state, asset in (
            ("idle", "idle"), ("hover", "idle"), ("happy", "happy"),
            ("success", "happy"), ("thinking", "think"), ("wave", "wave"),
            ("sleep", "sleep"),
        ):
            self.assertEqual(
                artwork.resolved_animation(window_state), asset,
                f"窗口状态 {window_state} 应映射到 {asset}")
        # The public helper sees it too.
        self.assertTrue(supports_animation("boss", "wave"))
        self.assertTrue(supports_animation("boss", "sleep"))
        # Draw one frame to prove the paint path works end to end.
        from PySide6.QtGui import QPixmap, QPainter

        pix = QPixmap(136, 136)
        pix.fill()
        painter = QPainter(pix)
        artwork.draw(painter, 136, "idle", False, 0)
        painter.end()
        self.assertFalse(pix.isNull())


if __name__ == "__main__":
    unittest.main()
