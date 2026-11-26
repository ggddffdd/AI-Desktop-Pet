"""v0.43.0: user-installed role packs persist across repackaging.

An imported pack used to land in the read-only resource root (``_MEIPASS``
when frozen), which PyInstaller regenerates and build.ps1 archives on every
build — so the pack vanished.  The fix writes imports to the persistent user
root (``APP_DATA_DIR/pets``) and merges both roots on read.

These tests patch both roots into temp dirs (build/frozen layout simulated)
and use real zip archives plus real files — no mocks for the pack machinery.
"""
import os
import tempfile
import unittest
import zipfile

from app import config as cfg
from app import skins


def _gif():
    return b"GIF89a" + b"\x00" * 32


class _DualRoot(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.builtin = os.path.join(self._tmp.name, "builtin_pets")
        self.appdata = os.path.join(self._tmp.name, "appdata")
        self.user = os.path.join(self.appdata, "pets")
        os.makedirs(self.builtin, exist_ok=True)
        os.makedirs(self.user, exist_ok=True)
        self._orig_resource = cfg.resource
        self._orig_app_data = cfg.APP_DATA_DIR
        cfg.resource = lambda rel: (
            self.builtin if rel == "pets" else os.path.join(self.builtin, rel)
        )
        cfg.APP_DATA_DIR = self.appdata

    def tearDown(self):
        cfg.resource = self._orig_resource
        cfg.APP_DATA_DIR = self._orig_app_data
        self._tmp.cleanup()

    def _make_skin(self, root, name, states=("idle",), base=True):
        folder = os.path.join(root, name)
        os.makedirs(os.path.join(folder, "gif"), exist_ok=True)
        if base:
            with open(os.path.join(folder, "pet.png"), "wb") as f:
                f.write(b"PNG" + name.encode())
        for state in states:
            with open(os.path.join(folder, "gif", state + ".gif"), "wb") as f:
                f.write(_gif())
        return folder

    def _zip(self, arc, entries):
        with zipfile.ZipFile(arc, "w") as z:
            for name, data in entries:
                z.writestr(name, data)
        return arc


class RootLayoutTests(_DualRoot):
    def test_user_root_is_appdata_pets_not_resource_root(self):
        self.assertEqual(skins.user_pets_root(), self.user)
        self.assertEqual(skins.pets_root(), self.builtin)
        self.assertNotEqual(skins.user_pets_root(), skins.pets_root())

    def test_root_list_puts_user_first(self):
        self.assertEqual(skins._root_list(), [self.user, self.builtin])


class MergeReadTests(_DualRoot):
    def test_list_skins_merges_both_roots(self):
        self._make_skin(self.builtin, "boss")
        self._make_skin(self.user, "my_import")
        names = skins.list_skins()
        self.assertEqual(names, ["my_import", "boss"])  # user first

    def test_duplicate_name_collapses_once(self):
        self._make_skin(self.builtin, "boss")
        self._make_skin(self.user, "boss")
        self.assertEqual(skins.list_skins().count("boss"), 1)

    def test_skin_info_finds_user_pack(self):
        self._make_skin(self.user, "my_import", states=("idle", "wave"))
        info = skins.skin_info("my_import")
        self.assertEqual(info["states"], ["idle", "wave"])
        self.assertTrue(info["base"])

    def test_resolve_asset_prefers_user_then_falls_back_to_builtin(self):
        self._make_skin(self.builtin, "boss")
        self.assertTrue(skins.resolve_pet_asset("boss", "gif").startswith(self.builtin))
        self._make_skin(self.user, "boss")
        self.assertTrue(skins.resolve_pet_asset("boss", "gif").startswith(self.user))

    def test_resolve_missing_asset_falls_back_to_builtin_path(self):
        path = skins.resolve_pet_asset("ghost", "pet.png")
        self.assertTrue(path.startswith(self.builtin))


class InstallPersistenceTests(_DualRoot):
    def test_install_lands_in_user_root(self):
        arc = self._zip(
            os.path.join(self._tmp.name, "pack.zip"),
            [("pack/mypack/pet.png", b"PNG"),
             ("pack/mypack/gif/idle.gif", _gif())],
        )
        name = skins.install_skin_zip(arc)
        self.assertEqual(name, "mypack")
        self.assertTrue(os.path.isfile(os.path.join(self.user, "mypack", "pet.png")))
        self.assertFalse(os.path.exists(os.path.join(self.builtin, "mypack")))

    def test_install_uniqueness_checks_builtin_names(self):
        self._make_skin(self.builtin, "boss")
        arc = self._zip(
            os.path.join(self._tmp.name, "boss.zip"),
            [("pack/boss/pet.png", b"PNG"), ("pack/boss/gif/idle.gif", _gif())],
        )
        self.assertEqual(skins.install_skin_zip(arc), "boss-2")
        self.assertTrue(os.path.isdir(os.path.join(self.user, "boss-2")))

    def test_pack_survives_builtin_root_rebuild(self):
        """Simulate repackaging: built-in root wiped/recreated, user pack stays."""
        arc = self._zip(
            os.path.join(self._tmp.name, "kept.zip"),
            [("pack/kept/pet.png", b"PNG"), ("pack/kept/gif/idle.gif", _gif())],
        )
        skins.install_skin_zip(arc)
        # build.ps1 archives dist and PyInstaller regenerates _MEIPASS:
        self._make_skin(self.builtin, "boss")
        self.assertIn("kept", skins.list_skins())
        self.assertIsNotNone(skins.skin_info("kept"))


class ArtworkTests(_DualRoot):
    def test_artwork_loads_pack_from_user_root(self):
        """PetArtwork must resolve gif/png through the dual-root helper."""
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 不可用")
        QApplication.instance() or QApplication([])
        import shutil

        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src = os.path.join(project_root, "pets", "boss")
        if not os.path.isdir(os.path.join(src, "gif")):
            self.skipTest("pets/boss 素材未安装")
        # Put a real pack in the user root under a fresh name absent from built-in.
        dst = os.path.join(self.user, "kept", "gif")
        os.makedirs(dst, exist_ok=True)
        for f in os.listdir(os.path.join(src, "gif")):
            if f.endswith(".gif"):
                shutil.copyfile(os.path.join(src, "gif", f), os.path.join(dst, f))
        shutil.copyfile(os.path.join(src, "pet.png"),
                        os.path.join(self.user, "kept", "pet.png"))

        from app.pet_sprite import PetArtwork
        art = PetArtwork("kept")
        self.assertTrue(art.raster, "用户根角色包应被渲染器识别")
        self.assertFalse(art.static_pixmap.isNull(), "应从用户根加载到底图")
        self.assertTrue(art.has_animation("idle"), "应从用户根加载到 idle 动画")


class SwitchTests(_DualRoot):
    def test_switch_accepts_user_pack(self):
        self._make_skin(self.user, "my_import")
        data = {"pet": {"current": "boss", "size": 136}}
        saved = {}
        orig_load, orig_save = cfg.load, cfg.save
        cfg.load = lambda: dict(data)
        cfg.save = lambda d: saved.update(d)
        try:
            self.assertTrue(skins.switch_skin("my_import"))
            self.assertEqual(saved["pet"]["current"], "my_import")
        finally:
            cfg.load, cfg.save = orig_load, orig_save


if __name__ == "__main__":
    unittest.main()
