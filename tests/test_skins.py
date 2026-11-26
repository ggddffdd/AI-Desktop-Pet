"""Tests for app/skins.py: discovery, zip install, switching.

Follows the test_file_ops pattern: isolate the pets root into a temp dir by
patching cfg.resource, then exercise real zip archives (no mocks for the
zip machinery itself).
"""
import os
import unittest
import zipfile

from app import skins


def _gif_bytes(color=b"GIF89a-fake"):
    """A tiny fake payload; validation does not decode GIFs, size does."""
    return b"GIF89a" + b"\x00" * 32


class _TempPetsRoot(unittest.TestCase):
    """Redirect skins.pets_root() into a temp directory.

    ``cfg.resource`` prepends the pets root itself (``resource("pets/x")``),
    so the fake maps onto the temp root and skins live under
    ``<tmp>/pets/<name>``.
    """

    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self._tmp.name, "pets")
        os.makedirs(self.root, exist_ok=True)
        self._orig_resource = skins.cfg.resource
        skins.cfg.resource = lambda rel: os.path.join(self._tmp.name, rel)
        # v0.43.0: installs now land in the persistent user root; patch it too
        # so tests never write fake packs into the real LOCALAPPDATA folder.
        self._orig_app_data = skins.cfg.APP_DATA_DIR
        skins.cfg.APP_DATA_DIR = self._tmp.name

    def tearDown(self):
        skins.cfg.resource = self._orig_resource
        skins.cfg.APP_DATA_DIR = self._orig_app_data
        self._tmp.cleanup()

    def _make_skin(self, name, states=("idle",), base=True):
        folder = os.path.join(self.root, name)
        os.makedirs(os.path.join(folder, "gif"), exist_ok=True)
        if base:
            with open(os.path.join(folder, "pet.png"), "wb") as f:
                f.write(b"png")
        for state in states:
            with open(os.path.join(folder, "gif", state + ".gif"), "wb") as f:
                f.write(_gif_bytes())
        return folder

    def _make_zip(self, path, entries):
        with zipfile.ZipFile(path, "w") as z:
            for arcname, data in entries:
                z.writestr(arcname, data)
        return path


class DiscoveryTests(_TempPetsRoot):
    def test_list_skins_includes_valid_folders(self):
        self._make_skin("boss", states=("idle", "wave"))
        self._make_skin("shuaige", states=("idle",), base=False)
        names = skins.list_skins()
        self.assertIn("boss", names)
        self.assertIn("shuaige", names)

    def test_list_skins_skips_non_skin_folders(self):
        os.makedirs(os.path.join(self.root, "models"))
        os.makedirs(os.path.join(self.root, "empty"))
        self._make_skin("boss")
        self.assertEqual(skins.list_skins(), ["boss"])

    def test_list_skins_empty_root(self):
        self.assertEqual(skins.list_skins(), [])

    def test_skin_info_reports_states_and_base(self):
        self._make_skin("boss", states=("idle", "happy"))
        info = skins.skin_info("boss")
        self.assertEqual(info["states"], ["idle", "happy"])
        self.assertTrue(info["base"])

    def test_skin_info_none_for_missing(self):
        self.assertIsNone(skins.skin_info("nope"))

    def test_display_name_fallback(self):
        self.assertEqual(skins.display_name("unknown-pack"), "unknown-pack")


class ValidateTests(_TempPetsRoot):
    def test_validate_ok_with_idle_gif(self):
        folder = self._make_skin("a", states=("idle",), base=True)
        self.assertIsNone(skins.validate_skin_folder(folder))

    def test_validate_ok_without_base_image(self):
        folder = self._make_skin("b", states=("idle",), base=False)
        self.assertIsNone(skins.validate_skin_folder(folder))

    def test_validate_rejects_base_only_without_idle(self):
        folder = self._make_skin("d", states=(), base=True)
        err = skins.validate_skin_folder(folder)
        self.assertIn("idle", err)

    def test_validate_rejects_empty_folder(self):
        folder = os.path.join(self.root, "c")
        os.makedirs(folder)
        err = skins.validate_skin_folder(folder)
        self.assertIn("idle", err)

    def test_validate_rejects_missing_dir(self):
        err = skins.validate_skin_folder(os.path.join(self.root, "ghost"))
        self.assertIn("不存在", err)


class InstallZipTests(_TempPetsRoot):
    def test_install_nested_pack_zip(self):
        zip_path = self._make_zip(
            os.path.join(self.root, "pack.zip"),
            [
                ("pet-pack/pack/boss/pet.png", b"png"),
                ("pet-pack/pack/boss/gif/idle.gif", _gif_bytes()),
                ("pet-pack/pack/boss/gif/wave.gif", _gif_bytes()),
                ("pet-pack/pack/boss/README.md", b"readme"),
            ],
        )
        name = skins.install_skin_zip(zip_path)
        self.assertEqual(name, "boss")
        self.assertTrue(
            os.path.isfile(os.path.join(self.root, "boss", "pet.png")))
        self.assertTrue(
            os.path.isfile(os.path.join(self.root, "boss", "gif", "wave.gif")))
        self.assertFalse(
            os.path.exists(os.path.join(self.root, "pet-pack")))

    def test_install_flat_zip_uses_zip_filename(self):
        zip_path = self._make_zip(
            os.path.join(self.root, "corgi.zip"),
            [
                ("pet.png", b"png"),
                ("gif/idle.gif", _gif_bytes()),
            ],
        )
        name = skins.install_skin_zip(zip_path)
        self.assertEqual(name, "corgi")

    def test_install_never_overwrites_existing_skin(self):
        self._make_skin("boss")
        zip_path = self._make_zip(
            os.path.join(self.root, "p.zip"),
            [("pack/boss/pet.png", b"NEW"), ("pack/boss/gif/idle.gif", _gif_bytes())],
        )
        name = skins.install_skin_zip(zip_path)
        self.assertEqual(name, "boss-2")
        # Old skin untouched
        with open(os.path.join(self.root, "boss", "pet.png"), "rb") as f:
            self.assertEqual(f.read(), b"png")

    def test_install_rejects_non_zip(self):
        bad = os.path.join(self.root, "bad.zip")
        with open(bad, "wb") as f:
            f.write(b"not a zip at all")
        with self.assertRaises(ValueError):
            skins.install_skin_zip(bad)

    def test_install_rejects_zip_without_idle(self):
        zip_path = self._make_zip(
            os.path.join(self.root, "noidle.zip"),
            [("pack/x/pet.png", b"png"), ("pack/x/gif/wave.gif", _gif_bytes())],
        )
        with self.assertRaises(ValueError) as ctx:
            skins.install_skin_zip(zip_path)
        self.assertIn("idle", str(ctx.exception))
        # fail closed: half-written skin removed
        self.assertFalse(os.path.exists(os.path.join(self.root, "x")))

    def test_install_rejects_zip_slip(self):
        zip_path = self._make_zip(
            os.path.join(self.root, "evil.zip"),
            [("pack/x/../../evil.png", b"x")],
        )
        with self.assertRaises(ValueError):
            skins.install_skin_zip(zip_path)
        self.assertFalse(
            os.path.exists(os.path.join(self.root, "evil.png")))

    def test_install_rejects_bad_suffix(self):
        zip_path = self._make_zip(
            os.path.join(self.root, "exe.zip"),
            [("pack/x/pet.png", b"png"), ("pack/x/gif/idle.gif", _gif_bytes()),
             ("pack/x/run.exe", b"MZ")],
        )
        with self.assertRaises(ValueError) as ctx:
            skins.install_skin_zip(zip_path)
        self.assertIn("不支持的文件类型", str(ctx.exception))
        self.assertFalse(os.path.exists(os.path.join(self.root, "x")))

    def test_install_rejects_missing_file(self):
        with self.assertRaises(ValueError):
            skins.install_skin_zip(os.path.join(self.root, "ghost.zip"))

    def test_install_name_sanitized(self):
        zip_path = self._make_zip(
            os.path.join(self.root, "weird.zip"),
            [("my:pack<>?/pet.png", b"png"), ("my:pack<>?/gif/idle.gif", _gif_bytes())],
        )
        name = skins.install_skin_zip(zip_path)
        self.assertEqual(name, "mypack")


class SwitchTests(_TempPetsRoot):
    def test_switch_persists_config(self):
        self._make_skin("boss")
        data = {"pet": {"current": "xuegao", "size": 136}}
        skins.cfg.load = lambda: dict(data)
        saved = {}
        skins.cfg.save = lambda d: saved.update(d)
        self.assertTrue(skins.switch_skin("boss"))
        self.assertEqual(saved["pet"]["current"], "boss")
        self.assertEqual(saved["pet"]["size"], 136)

    def test_switch_rejects_unknown_skin(self):
        skins.cfg.load = lambda: {"pet": {}}
        self.assertFalse(skins.switch_skin("ghost"))

    def test_switch_same_skin_is_noop(self):
        self._make_skin("boss")
        calls = []
        skins.cfg.load = lambda: {"pet": {"current": "boss"}}
        skins.cfg.save = lambda d: calls.append(d)
        self.assertTrue(skins.switch_skin("boss"))
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
