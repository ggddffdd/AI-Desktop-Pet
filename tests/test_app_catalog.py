"""本机应用库（v1.0.11）：别名解析 + 短词防误命中 + 候选提示。

真机背景：本机装了扣子（扣子.lnk / Coze 1.1.50），用户说 co / Coze.exe
却解析不到，co 还误命中 AgnesCode。本组全部打桩，不依赖真机安装清单。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from app import app_catalog, app_discovery


def _make_dir(files):
    root = tempfile.mkdtemp(prefix="appcat-")
    for name in files:
        with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
            handle.write("")
    return root


class _CacheIsolated(unittest.TestCase):
    def setUp(self):
        app_discovery.refresh()

    def tearDown(self):
        app_discovery.refresh()


class AliasResolveTests(_CacheIsolated):
    def test_coze_and_exe_suffix_resolve_to_installed_chinese_name(self):
        root = _make_dir(["扣子.lnk"])
        with patch.object(app_discovery, "_candidate_dirs", return_value=[root]):
            for name in ("coze", "Coze.exe", "co", "扣子", "扣子.exe"):
                hit = app_catalog.resolve(name)
                self.assertIsNotNone(hit, f"{name!r} 应解析到扣子")
                self.assertEqual(hit[0], "扣子")
                self.assertEqual(os.path.basename(hit[1]), "扣子.lnk")

    def test_alias_known_but_app_not_installed_returns_none(self):
        root = _make_dir(["计算器.lnk"])  # 没装豆包
        with patch.object(app_discovery, "_candidate_dirs", return_value=[root]), \
             patch.object(app_discovery, "_app_paths_entries", return_value={}), \
             patch.object(app_discovery, "_which", return_value=None):
            self.assertIsNone(app_catalog.resolve("doubao"))
            self.assertIsNone(app_catalog.resolve("豆包"))

    def test_canonical_is_first_in_every_group(self):
        for canonical, group in app_catalog.APP_ALIASES.items():
            self.assertEqual(group[0], canonical, f"{canonical} 的 canonical 必须是首项")

    def test_doubao_alias_resolves(self):
        root = _make_dir(["豆包.lnk"])
        with patch.object(app_discovery, "_candidate_dirs", return_value=[root]):
            hit = app_catalog.resolve("Doubao")
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], "豆包")

    def test_injected_finder_used_when_given(self):
        calls = []

        def fake_finder(name):
            calls.append(name)
            return ("扣子", r"D:\apps\扣子.lnk") if name == "扣子" else None

        hit = app_catalog.resolve("coze", finder=fake_finder)
        self.assertEqual(hit, ("扣子", r"D:\apps\扣子.lnk"))
        self.assertEqual(calls[0], "扣子")


class ShortAsciiGuardTests(_CacheIsolated):
    def test_co_does_not_match_agnescode(self):
        """真机事故：co 曾按包含匹配误命中 AgnesCode（不该打开的软件）。"""
        root = _make_dir(["AgnesCode.lnk"])
        with patch.object(app_discovery, "_candidate_dirs", return_value=[root]):
            self.assertIsNone(app_catalog.resolve("co"))

    def test_short_ascii_exact_name_still_opens(self):
        """短词不误伤：本机真有叫 qq 的快捷方式时仍能打开。"""
        root = _make_dir(["qq.lnk"])
        with patch.object(app_discovery, "_candidate_dirs", return_value=[root]):
            hit = app_catalog.resolve("qq")
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], "qq")

    def test_short_ascii_detection(self):
        self.assertTrue(app_catalog._is_short_ascii("co"))
        self.assertTrue(app_catalog._is_short_ascii(" q q "))
        self.assertFalse(app_catalog._is_short_ascii("coze"))
        self.assertFalse(app_catalog._is_short_ascii("扣子"))


class CandidateTests(unittest.TestCase):
    def test_alias_candidate_for_coze(self):
        found = app_catalog.suggest_candidates("coze", entries=[])
        self.assertEqual(found, ["扣子"])

    def test_installed_name_candidate(self):
        found = app_catalog.suggest_candidates(
            "剪", entries=["剪映", "剪映专业版", "微信"])
        self.assertEqual(found, ["剪映", "剪映专业版"])

    def test_single_ascii_char_returns_no_candidates(self):
        """1 个 ASCII 字符太泛，不能把半台电脑的应用都列出来。"""
        self.assertEqual(app_catalog.suggest_candidates("x", entries=["微信", "Excel"]), [])

    def test_candidates_never_include_paths(self):
        found = app_catalog.suggest_candidates("扣", entries=[r"D:\apps\扣子.exe"])
        for item in found:
            self.assertNotIn("\\", item)
            self.assertNotIn("/", item)


class IntegrationTests(unittest.TestCase):
    def test_list_start_menu_apps_alias_reverse_lookup(self):
        """list_start_menu_apps('coze') 找到中文名「扣子」，且不牵出 AgnesCode。"""
        from app import system_actions
        records = [
            {"id": "a", "name": "扣子", "target": "coze.exe", "source": "user"},
            {"id": "b", "name": "AgnesCode", "target": "agnescode.exe", "source": "user"},
            {"id": "c", "name": "豆包", "target": "doubao.exe", "source": "user"},
        ]
        with patch.object(system_actions, "_scan_start_menu", return_value=records):
            hit = system_actions.list_start_menu_apps("coze", 10)
        names = [item["name"] for item in hit["apps"]]
        self.assertIn("扣子", names)
        self.assertNotIn("AgnesCode", names)

    def test_open_app_error_lists_candidates(self):
        """open_app 查不到时错误里带候选，模型不必自己嘴炮。"""
        from app import actions
        with patch.object(app_catalog, "resolve", return_value=None), \
             patch.object(app_catalog, "suggest_candidates", return_value=["扣子", "豆包"]):
            with self.assertRaises(ValueError) as ctx:
                actions._validate_open_app("coze")
        self.assertIn("本机相似应用", str(ctx.exception))
        self.assertIn("扣子", str(ctx.exception))

    def test_open_app_resolve_used_at_validation(self):
        from app import actions
        actions._DISCOVERED_APPS.clear()
        hit = ("扣子", r"D:\apps\扣子.lnk")
        with patch.object(app_catalog, "resolve", return_value=hit):
            result = actions._validate_open_app("coze")
        self.assertEqual(result[0], "打开应用：扣子")
        self.assertIn("coze", actions._DISCOVERED_APPS)
        # 执行阶段复核：清掉缓存后仍走同一个别名库。
        actions._DISCOVERED_APPS.clear()
        with patch.object(app_catalog, "resolve", return_value=hit):
            self.assertEqual(actions._resolve_open_app("coze"), hit)
        actions._DISCOVERED_APPS.clear()


if __name__ == "__main__":
    unittest.main()
