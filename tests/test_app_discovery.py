"""本机应用发现层（v0.22.0）：open_app 点名任意已安装应用的解析基础。

判据：
1. 快捷方式精确匹配优先（含大小写/空格归一）；
2. 包含匹配取最短名字（「微信」不输给「微信开发者工具」）；
3. 卸载器/清理类快捷方式一律跳过；
4. 注册表 App Paths 与 PATH 兜底；
5. 结果按名字缓存，refresh() 清空后重新搜索。
全部打桩文件系统来源，测试不依赖真实机器安装清单。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from app import app_discovery


def _make_dir(files):
    root = tempfile.mkdtemp(prefix="appdisc-")
    for name in files:
        with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
            handle.write("")
    return root


class ShortcutMatchTests(unittest.TestCase):
    def setUp(self):
        app_discovery.refresh()  # 模块级缓存跨测试隔离

    def tearDown(self):
        app_discovery.refresh()

    def _patch_dirs(self, files):
        root = _make_dir(files)
        return patch.object(
            app_discovery, "_candidate_dirs", return_value=[root]
        ), root

    def test_exact_match_returns_shortcut_path(self):
        patcher, root = self._patch_dirs(["微信.lnk", "网易云音乐.lnk"])
        with patcher:
            hit = app_discovery.find_app("微信")
        self.assertEqual(hit, ("微信", os.path.join(root, "微信.lnk")))

    def test_match_is_case_and_space_insensitive(self):
        patcher, root = self._patch_dirs(["WeChat For Windows.lnk"])
        with patcher:
            hit = app_discovery.find_app("wechatforwindows")
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], "WeChat For Windows")

    def test_containment_prefers_shortest_stem(self):
        patcher, root = self._patch_dirs(["微信开发者工具.lnk", "微信.lnk"])
        with patcher:
            hit = app_discovery.find_app("微信")
        self.assertEqual(os.path.basename(hit[1]), "微信.lnk")

    def test_uninstall_shortcuts_are_skipped(self):
        patcher, _root = self._patch_dirs(["某游戏卸载.lnk", "某游戏 Uninstall.lnk"])
        with patcher:
            self.assertIsNone(app_discovery.find_app("某游戏卸载"))
            self.assertIsNone(app_discovery.find_app("某游戏 uninstall"))

    def test_no_match_returns_none(self):
        patcher, _root = self._patch_dirs(["计算器.lnk"])
        with patcher:
            self.assertIsNone(app_discovery.find_app("不存在的软件xyz"))

    def test_empty_name_returns_none(self):
        self.assertIsNone(app_discovery.find_app(""))
        self.assertIsNone(app_discovery.find_app(None))


class FallbackSourceTests(unittest.TestCase):
    def setUp(self):
        app_discovery.refresh()

    def tearDown(self):
        app_discovery.refresh()

    def test_app_paths_registry_fallback(self):
        entries = {"wechat": ("WeChat", r"C:\Program Files\Tencent\WeChat.exe")}
        with patch.object(app_discovery, "_candidate_dirs", return_value=[]), \
             patch.object(app_discovery, "_app_paths_entries", return_value=entries):
            hit = app_discovery.find_app("wechat")
        self.assertEqual(hit, ("WeChat", r"C:\Program Files\Tencent\WeChat.exe"))

    def test_app_paths_containment_match(self):
        entries = {"微信": ("微信", r"D:\Apps\WeChat\WeChat.exe")}
        with patch.object(app_discovery, "_candidate_dirs", return_value=[]), \
             patch.object(app_discovery, "_app_paths_entries", return_value=entries):
            self.assertEqual(app_discovery.find_app("微信")[1], r"D:\Apps\WeChat\WeChat.exe")

    def test_path_lookup_fallback(self):
        with patch.object(app_discovery, "_candidate_dirs", return_value=[]), \
             patch.object(app_discovery, "_app_paths_entries", return_value={}), \
             patch.object(app_discovery, "_which", return_value=r"C:\Tools\dsh.cmd"):
            hit = app_discovery.find_app("dsh")
        self.assertEqual(hit, ("dsh", r"C:\Tools\dsh.cmd"))


class CacheTests(unittest.TestCase):
    def setUp(self):
        app_discovery.refresh()

    def tearDown(self):
        app_discovery.refresh()

    def test_result_cached_until_refresh(self):
        root = _make_dir(["缓存测试.lnk"])
        with patch.object(app_discovery, "_candidate_dirs", return_value=[root]):
            first = app_discovery.find_app("缓存测试")
            # 缓存生效：连目录都拆掉，命中仍在。
            os.remove(os.path.join(root, "缓存测试.lnk"))
            second = app_discovery.find_app("缓存测试")
            app_discovery.refresh()
            third = app_discovery.find_app("缓存测试")
        self.assertEqual(first, second)
        self.assertIsNone(third)


if __name__ == "__main__":
    unittest.main()
