# -*- coding: utf-8 -*-
"""v1.0.24：桌面/开始菜单快捷方式全纳入 GUI 候选（ASR 与仅打开共用）。

关键护栏（改坏必红）：
- 非 AI 关键词软件（Chrome / 飞书 / 剪映）必须进候选；
- 危险宿主（cmd / PowerShell / Python / WSL）必须被显式排除，不能靠旧白名单；
- 噪声（卸载器）仍排除；
- GUI 上限独立于 CLI 的 60，中文名不会被截断；
- 端到端：候选齐了以后「打开质朴青言」能纠成真实存在的「智谱清言」。
"""
import os
import tempfile
import unittest
from unittest import mock

from app import agent_scanner as sc
from app import voice


def _lnk_paths(tmp, names):
    return [os.path.join(tmp, n + ".lnk") for n in names]


class DesktopCandidatesTests(unittest.TestCase):
    def _collect(self, tmp, names, known=frozenset()):
        paths = _lnk_paths(tmp, names)
        with mock.patch("app.app_discovery._candidate_dirs", return_value=[tmp]), \
             mock.patch("app.app_discovery._iter_lnk_files", return_value=iter(paths)):
            return sc.collect_gui_candidates(known)

    def test_non_ai_apps_included(self):
        """Chrome/飞书/剪映/WPS 不是 AI 关键词，但必须进候选。"""
        with tempfile.TemporaryDirectory() as tmp:
            names = ["Google Chrome", "Obsidian", "飞书", "剪映专业版",
                     "WPS Office", "微信", "智谱清言", "Cursor"]
            hits = self._collect(tmp, names)
        got = {c["name"] for c in hits}
        for name in names:
            self.assertIn(name, got, name)

    def test_asr_correction_with_desktop_candidates(self):
        """候选来自桌面全量时，同音误听能纠到真实软件名。"""
        candidates = ["智谱清言", "Google Chrome", "飞书", "剪映专业版"]
        self.assertEqual(
            voice.correct_asr_app_names("打开质朴青言", candidates=candidates),
            "打开智谱清言",
        )

    def test_dangerous_hosts_excluded(self):
        """放开白名单后必须显式挡住命令/脚本宿主。"""
        with tempfile.TemporaryDirectory() as tmp:
            names = ["Google Chrome", "Windows PowerShell", "Command Prompt",
                     "Python 3.12", "WSL", "Git Bash", "Node.js"]
            hits = self._collect(tmp, names)
        got = {c["name"] for c in hits}
        self.assertEqual(got, {"Google Chrome"})

    def test_noise_still_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            names = ["Google Chrome", "Uninstall Cursor", "claude-updater"]
            hits = self._collect(tmp, names)
        self.assertEqual({c["name"] for c in hits}, {"Google Chrome"})

    def test_chinese_names_survive_gui_cap(self):
        """GUI 上限独立于 CLI 60；100+ 候选时中文名不能被整批截断。"""
        self.assertGreater(sc.MAX_GUI_CANDIDATES, sc.MAX_CANDIDATES)
        names = [f"Tool-{i:03d}" for i in range(120)] + ["智谱清言", "飞书", "千问"]
        with tempfile.TemporaryDirectory() as tmp:
            hits = self._collect(tmp, names)
        got = {c["name"] for c in hits}
        self.assertIn("智谱清言", got)
        self.assertIn("飞书", got)
        self.assertIn("千问", got)

    def test_known_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            hits = self._collect(tmp, ["Google Chrome", "飞书"], known={"googlechrome"})
        self.assertEqual({c["name"] for c in hits}, {"飞书"})

    def test_gui_cap_still_bounded(self):
        """全纳入也要有硬上限，防异常目录拖垮扫描。"""
        names = [f"App{i:04d}" for i in range(sc.MAX_GUI_CANDIDATES + 20)]
        with tempfile.TemporaryDirectory() as tmp:
            hits = self._collect(tmp, names)
        self.assertEqual(len(hits), sc.MAX_GUI_CANDIDATES)

    def test_launcher_opt_in_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = _lnk_paths(tmp, ["Google Chrome"])
            with mock.patch("app.app_discovery._candidate_dirs", return_value=[tmp]), \
                 mock.patch("app.app_discovery._iter_lnk_files",
                            side_effect=lambda _dirs: iter(paths)):
                plain = sc.collect_gui_candidates()
                with_launcher = sc.collect_gui_candidates(include_launcher=True)
        self.assertNotIn("launcher", plain[0])
        self.assertEqual(with_launcher[0]["launcher"], paths[0])


class RealMachineTests(unittest.TestCase):
    def test_real_desktop_candidates_cover_common_apps(self):
        """真机桌面实测：非 AI 主流软件应出现在候选里（缺库则跳过不假红）。"""
        try:
            hits = sc.collect_gui_candidates()
        except Exception:
            self.skipTest("本机快捷方式枚举不可用")
        if len(hits) < 10:
            self.skipTest("本机无足够快捷方式（非 Windows 或裁剪环境）")
        got = {c["name"].lower() for c in hits}
        # 用户桌面/公共桌面实测存在的软件；至少命中一个即证明白名单已放开。
        probes = ("google chrome", "obsidian", "飞书", "微信", "剪映专业版",
                  "wps office", "notion", "夸克")
        self.assertTrue(any(p in got for p in probes),
                        f"候选里没有常见非 AI 软件：{sorted(got)[:30]}")

    def test_real_candidates_no_dangerous_host(self):
        hits = sc.collect_gui_candidates()
        if len(hits) < 10:
            self.skipTest("本机无足够快捷方式")
        from app import app_discovery
        for c in hits:
            self.assertFalse(app_discovery.is_dangerous_app(c["name"]), c["name"])


if __name__ == "__main__":
    unittest.main()
