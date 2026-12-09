"""v1.0.20 判据（工具轮编号 v121，避开已占用的 v120）：角色包能删、只删该删的、删进回收站；形象切换不再崩。

真调用 + 临时目录隔离，绝不碰真实 LOCALAPPDATA。send2trash 用 mock 断言
调用实参（不真往系统回收站塞测试垃圾），并验证失败时 fail closed。

背景（实测）：
- `skins.py` 只有 install/switch，没有删除入口 → 导入的角色包删不掉。
- `PetWindow.apply_skin()` 调 `skins.available()`，该函数从来不存在
  （v0.10.0 写错至今），真调一次抛 AttributeError。既有测试全把
  `apply_skin` mock 掉，所以从没抓到。本文件直接测两个真函数。
"""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import skins


def _gif_bytes():
    return b"GIF89a" + b"\x00" * 32


class _IsolatedRoots(unittest.TestCase):
    """把内置根和用户根都重定向到临时目录，两个 root 完全隔离。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.builtin = os.path.join(self.base, "builtin")
        self.user = os.path.join(self.base, "userdata")
        os.makedirs(os.path.join(self.builtin, "pets"), exist_ok=True)
        os.makedirs(os.path.join(self.user, "pets"), exist_ok=True)

        self._orig_resource = skins.cfg.resource
        self._orig_app_data = skins.cfg.APP_DATA_DIR
        skins.cfg.resource = lambda rel: os.path.join(self.builtin, rel)
        skins.cfg.APP_DATA_DIR = self.user

    def tearDown(self):
        skins.cfg.resource = self._orig_resource
        skins.cfg.APP_DATA_DIR = self._orig_app_data
        self._tmp.cleanup()

    def _make_skin(self, root, name):
        folder = os.path.join(root, "pets", name)
        os.makedirs(os.path.join(folder, "gif"), exist_ok=True)
        with open(os.path.join(folder, "gif", "idle.gif"), "wb") as f:
            f.write(_gif_bytes())
        return folder

    def _set_current(self, name):
        data = skins.cfg.load()
        data["pet"] = dict(data.get("pet", {}))
        data["pet"]["current"] = name
        skins.cfg.save(data)

    def _trash_side_effect(self, calls):
        """真把目录移走（模拟回收站），同时记录实参。"""
        def _trash(path):
            calls.append(path)
            os.rename(path, path + ".in-trash")
        return _trash


class AvailableTests(_IsolatedRoots):
    """补上 skins.available：apply_skin 不再 AttributeError。"""

    def test_available_exists_on_skins_module(self):
        self.assertTrue(hasattr(skins, "available"), "skins 模块缺 available")

    def test_available_true_for_user_and_builtin(self):
        self._make_skin(self.user, "pack-a")
        self._make_skin(self.builtin, "builtin-a")
        self.assertTrue(skins.available("pack-a"))
        self.assertTrue(skins.available("builtin-a"))

    def test_available_false_for_missing_and_empty(self):
        self.assertFalse(skins.available("no-such-pack"))
        self.assertFalse(skins.available(""))

    def test_builtin_svg_only_skin_is_listed(self):
        """内置默认雪糕只有 pet.svg，必须能在下拉里出现（否则切不回去）。"""
        xuegao = os.path.join(self.builtin, "pets", "xuegao")
        os.makedirs(xuegao, exist_ok=True)
        with open(os.path.join(xuegao, "pet.svg"), "w", encoding="utf-8") as f:
            f.write("<svg xmlns='http://www.w3.org/2000/svg'/>")
        self.assertIn("xuegao", skins.list_skins())
        self.assertTrue(skins.available("xuegao"))

    def test_available_matches_list_skins(self):
        """语义必须与下拉同源：list_skins 里有的才算可用。"""
        self._make_skin(self.user, "pack-a")
        for name in skins.list_skins():
            self.assertTrue(skins.available(name), name)
        self.assertNotIn("no-such-pack", skins.list_skins())


class UninstallHappyPathTests(_IsolatedRoots):
    def test_uninstall_moves_user_pack_to_trash_and_returns_name(self):
        folder = self._make_skin(self.user, "my-pack")
        calls = []
        with patch("send2trash.send2trash", side_effect=self._trash_side_effect(calls)):
            got = skins.uninstall_skin("my-pack")
        self.assertEqual(got, "my-pack")
        self.assertEqual(calls, [folder], "必须把整个角色包目录送进回收站")
        self.assertFalse(os.path.exists(folder), "角色包目录应已被移走")
        self.assertTrue(os.path.exists(folder + ".in-trash"), "应真进回收站而非直删")

    def test_uninstall_then_not_listed(self):
        self._make_skin(self.user, "my-pack")
        with patch("send2trash.send2trash", side_effect=self._trash_side_effect([])):
            skins.uninstall_skin("my-pack")
        self.assertNotIn("my-pack", skins.list_skins())

    def test_uninstall_does_not_touch_other_packs(self):
        self._make_skin(self.user, "my-pack")
        other = self._make_skin(self.user, "other-pack")
        with patch("send2trash.send2trash", side_effect=self._trash_side_effect([])):
            skins.uninstall_skin("my-pack")
        self.assertTrue(os.path.exists(other), "不能误删别的角色包")


class UninstallRefusalTests(_IsolatedRoots):
    def test_refuses_builtin_pack(self):
        self._make_skin(self.builtin, "boss")
        calls = []
        with patch("send2trash.send2trash", side_effect=self._trash_side_effect(calls)):
            with self.assertRaises(ValueError) as ctx:
                skins.uninstall_skin("boss")
        self.assertIn("内置", str(ctx.exception))
        self.assertEqual(calls, [], "内置形象绝不能进回收站")
        self.assertTrue(os.path.isdir(os.path.join(self.builtin, "pets", "boss")))

    def test_refuses_currently_used_pack(self):
        self._make_skin(self.user, "in-use")
        self._set_current("in-use")
        calls = []
        with patch("send2trash.send2trash", side_effect=self._trash_side_effect(calls)):
            with self.assertRaises(ValueError) as ctx:
                skins.uninstall_skin("in-use")
        self.assertIn("正在使用", str(ctx.exception))
        self.assertEqual(calls, [], "正在用的形象不能删")

    def test_refuses_missing_pack(self):
        with self.assertRaises(ValueError):
            skins.uninstall_skin("not-there")

    def test_refuses_path_traversal(self):
        """带分隔符/.. 的名字必须被挡，不能越界删到别处。"""
        outside = os.path.join(self.base, "victim")
        os.makedirs(outside, exist_ok=True)
        for bad in ("..", "../victim", "sub/pack", "sub\\pack",
                    os.path.join(self.base, "victim")):
            with patch("send2trash.send2trash") as trash:
                with self.assertRaises(ValueError, msg=bad):
                    skins.uninstall_skin(bad)
            trash.assert_not_called()
        self.assertTrue(os.path.isdir(outside), "越界目录不能被删")

    def test_refuses_plain_non_skin_folder(self):
        """用户根下不是角色包的普通目录不能被当包删掉。"""
        plain = os.path.join(self.user, "pets", "notes")
        os.makedirs(plain, exist_ok=True)
        with patch("send2trash.send2trash") as trash:
            with self.assertRaises(ValueError):
                skins.uninstall_skin("notes")
        trash.assert_not_called()
        self.assertTrue(os.path.isdir(plain))

    def test_fail_closed_when_trash_unavailable(self):
        """回收站组件坏了 → 抛错取消，绝不退回 os.remove 硬删。"""
        folder = self._make_skin(self.user, "my-pack")
        with patch("send2trash.send2trash", side_effect=RuntimeError("trash down")):
            with self.assertRaises(RuntimeError):
                skins.uninstall_skin("my-pack")
        self.assertTrue(os.path.isdir(folder), "回收站失败时目录必须还在")


if __name__ == "__main__":
    unittest.main()
