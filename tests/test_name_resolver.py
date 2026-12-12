"""v1.0.26：同音找候选（app.name_resolver）——转写把专名听错时对回本机真实名字。

判据重点：匹配阶梯每一级各有正例和反例（真用 pypinyin 算，不打桩）；两字名只认
同音不认近音；短英文名不做包含匹配（co 不能再命中 AgnesCode）；候选接进应用、
站点、文件三处「找不到」提示；无 Qt 环境可导入；resolve_name 是只读工具。
"""
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import ai_client, app_catalog, config as cfg, name_resolver, site_registry
from app import agent_scanner, file_index, system_actions, text_utils

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

ROSTER = [
    {"name": "扣子", "kind": "app", "aliases": ("coze", "co")},
    {"name": "智谱清言", "kind": "app"},
    {"name": "微信", "kind": "app"},
    {"name": "微信开发者工具", "kind": "app"},
    {"name": "腾讯会议", "kind": "app"},
    {"name": "AgnesCode", "kind": "app"},
    {"name": "Visual Studio Code", "kind": "app"},
    {"name": "chrome.exe", "kind": "window", "title": "某网页"},
    {"name": "dsh", "kind": "agent", "aliases": ("dsh",)},
    {"name": "AI-Desktop-Pet", "kind": "project", "note": "桌宠"},
    {"name": "季度总结", "kind": "file", "file": "季度总结.docx",
     "path": "C:\\Users\\u\\Documents\\季度总结.docx", "extension": ".docx"},
]


def _names(items):
    return [item["name"] for item in items]


def _no_roster():
    """把会扫真机开始菜单/窗口/名册的来源全部换成空，测试不碰真实环境。"""
    return (
        patch.object(name_resolver, "_cached_app_entries", return_value=[]),
        patch.object(name_resolver, "window_entries", return_value=[]),
        patch.object(name_resolver, "file_entries", return_value=[]),
        patch.object(ai_client, "_agent_records", return_value=[]),
    )


class ScoreLadderTests(unittest.TestCase):
    """匹配阶梯：每一级的正例落在该级分数上，反例必须是 None。"""

    def test_exact_ignores_case_space_and_exe_suffix(self):
        self.assertEqual(name_resolver.score_name("扣子", "扣子"), (100, "完全一致"))
        self.assertEqual(name_resolver.score_name("Coze.EXE", "coze"), (100, "完全一致"))
        self.assertEqual(name_resolver.score_name(" D:\\应用\\扣子.exe ", "扣子"),
                         (100, "完全一致"))

    def test_punctuation_or_space_only_difference_is_near_exact(self):
        score, reason = name_resolver.score_name("AI Desktop Pet", "AI-Desktop-Pet")
        self.assertEqual((score, reason), (99, "仅空格或标点不同"))

    def test_homophone_whole_word(self):
        # 真机转写实录里的整词同音错字。
        for heard, real in (("维信", "微信"), ("腾迅会议", "腾讯会议"),
                            ("原宝", "元宝"), ("剪影", "剪映")):
            with self.subTest(heard=heard):
                score, reason = name_resolver.score_name(heard, real)
                self.assertEqual((score, reason), (name_resolver.SCORE_HOMOPHONE, "同音"))

    def test_polyphone_reading_sets(self):
        # 「朴」整词消歧读 piao，逐字全读音才含 pu——这是 v1.0.22 没覆盖到的老问题。
        score, reason = name_resolver.score_name("质朴青言", "智谱清言")
        self.assertEqual((score, reason), (name_resolver.SCORE_POLYPHONE, "同音（多音字）"))

    def test_near_pinyin_one_syllable_off(self):
        # 平翘舌不分：zhi → zi。
        score, reason = name_resolver.score_name("字谱清言", "智谱清言")
        self.assertEqual((score, reason), (name_resolver.SCORE_NEAR, "一字近音"))

    def test_one_char_differs_but_sound_far(self):
        score, reason = name_resolver.score_name("扣子时间", "扣子空间")
        self.assertEqual((score, reason), (name_resolver.SCORE_CHAR_DIFF, "一字之差"))

    def test_contains_covers_missing_or_extra_char(self):
        for heard, real in (("云音乐", "网易云音乐"), ("扣子空间", "扣子"),
                            ("code", "AgnesCode")):
            with self.subTest(heard=heard):
                self.assertEqual(name_resolver.score_name(heard, real),
                                 (name_resolver.SCORE_CONTAINS, "包含"))

    def test_longer_name_matching_the_heard_prefix_by_sound(self):
        # 本机只装了「腾讯会议」，用户只说了开头两个字。
        self.assertEqual(name_resolver.score_name("腾迅", "腾讯会议"),
                         (name_resolver.SCORE_CONTAINS, "开头读音相同"))
        # 开头读音都不同就不算；听到的比名字长也不走这一级。
        self.assertIsNone(name_resolver.score_name("微信", "腾讯会议"))
        self.assertIsNone(name_resolver.score_name("腾迅会议桌面版", "腾讯会议"))

    def test_two_char_names_reject_near_pinyin(self):
        # 两字词拼音信息量低，只认同音；距离 1 的近似一律不认。
        self.assertIsNone(name_resolver.score_name("微信", "威醒"))
        self.assertIsNone(name_resolver.score_name("日程", "日常"))

    def test_short_ascii_never_containment(self):
        # 「co」曾靠包含匹配误命中 AgnesCode（v1.0.11 修过一次），这里不能再犯。
        self.assertIsNone(name_resolver.score_name("co", "AgnesCode"))
        self.assertIsNone(name_resolver.score_name("co", "扣子"))  # 没有别名信息时不猜
        self.assertIsNone(name_resolver.score_name("a", "扣子"))

    def test_unrelated_or_empty_is_none(self):
        self.assertIsNone(name_resolver.score_name("微信", "腾讯会议"))
        self.assertIsNone(name_resolver.score_name("", "微信"))
        self.assertIsNone(name_resolver.score_name(None, "微信"))
        self.assertIsNone(name_resolver.score_name("微信", None))

    def test_spoken_phrase_is_stripped_around_the_name(self):
        self.assertEqual(name_resolver.score_name("帮我打开扣子", "扣子"), (100, "完全一致"))
        self.assertEqual(name_resolver.score_name("扣子这个软件", "扣子"), (100, "完全一致"))
        self.assertEqual(name_resolver.score_name("打开维信", "微信")[1], "同音")

    def test_ladder_order(self):
        ladder = [
            name_resolver.score_name("微信", "微信")[0],
            name_resolver.score_name("维信", "微信")[0],
            name_resolver.score_name("质朴青言", "智谱清言")[0],
            name_resolver.score_name("云音乐", "网易云音乐")[0],
            name_resolver.score_name("扣子时间", "扣子空间")[0],
        ]
        self.assertEqual(ladder, sorted(ladder, reverse=True))
        self.assertGreaterEqual(ladder[2], name_resolver.STRONG_SCORE)
        self.assertLess(ladder[3], name_resolver.STRONG_SCORE)


class RankAndResolveTests(unittest.TestCase):
    def test_rank_sorts_by_score_and_carries_extra_fields(self):
        ranked = name_resolver.rank("维信", ROSTER)
        # 精确同音的「微信」排第一，开头读音相同的「微信开发者工具」排在其后。
        self.assertEqual(_names(ranked), ["微信", "微信开发者工具"])
        self.assertNotIn("aliases", ranked[0])          # 别名表不外泄
        self.assertEqual(ranked[0]["kind_label"], "应用")

    def test_rank_prefers_exact_app_over_window_of_same_stem(self):
        ranked = name_resolver.rank("chrome", [
            {"name": "chrome.exe", "kind": "window", "title": "t"},
            {"name": "Chrome", "kind": "app"},
        ])
        self.assertEqual([(item["kind"], item["score"]) for item in ranked],
                         [("app", 100), ("window", 100)])

    def test_rank_keeps_file_path_for_later_use(self):
        ranked = name_resolver.rank("季度总杰", ROSTER)
        self.assertEqual(ranked[0]["path"], "C:\\Users\\u\\Documents\\季度总结.docx")

    def test_rank_dedupes_same_kind_and_name_keeping_best_score(self):
        entries = [
            {"name": "微信", "kind": "app"}, {"name": "微信.exe", "kind": "app"},
            {"name": "C:\\x\\微信", "kind": "app"},
        ]
        self.assertEqual(len(name_resolver.rank("维信", entries)), 1)

    def test_rank_skips_malformed_entries_and_unknown_kinds(self):
        entries = [None, "微信", {"name": "", "kind": "app"},
                   {"name": "微信", "kind": "plugin"}, {"name": "微信", "kind": "app"}]
        self.assertEqual(_names(name_resolver.rank("维信", entries)), ["微信"])

    def test_rank_respects_limit(self):
        ranked = name_resolver.rank("code", ROSTER, limit=1)
        self.assertEqual(len(ranked), 1)

    def test_alias_exact_beats_homophone_of_another_name(self):
        ranked = name_resolver.rank("co", ROSTER)
        self.assertEqual(_names(ranked), ["扣子"])
        self.assertEqual((ranked[0]["score"], ranked[0]["reason"]),
                         (name_resolver.SCORE_ALIAS, "别名"))

    def test_suggest_returns_names_only(self):
        self.assertEqual(name_resolver.suggest("维信", ["微信", "腾讯会议"]), ["微信"])
        self.assertEqual(name_resolver.suggest("维信", []), [])

    def test_resolve_unique_strong_candidate(self):
        result = name_resolver.resolve("质朴青言", entries=ROSTER)
        self.assertTrue(result["found"])
        self.assertTrue(result["unique"])
        self.assertEqual(_names(result["candidates"]), ["智谱清言"])
        self.assertEqual(result["query"], "质朴青言")
        self.assertEqual(result["count"], 1)
        self.assertIn("确认框", result["hint"])

    def test_resolve_strong_plus_weak_is_still_unique(self):
        result = name_resolver.resolve("维信", entries=ROSTER)
        self.assertTrue(result["unique"])
        self.assertEqual(_names(result["candidates"]), ["微信", "微信开发者工具"])

    def test_resolve_two_strong_candidates_is_not_unique(self):
        result = name_resolver.resolve("维信", entries=[
            {"name": "微信", "kind": "app"}, {"name": "威信", "kind": "app"}])
        self.assertTrue(result["found"])
        self.assertFalse(result["unique"])
        self.assertIn("多个候选", result["hint"])

    def test_resolve_single_weak_candidate_is_not_unique(self):
        result = name_resolver.resolve("code", entries=[{"name": "AgnesCode", "kind": "app"}])
        self.assertFalse(result["unique"])
        self.assertIn("不太确定", result["hint"])

    def test_resolve_no_candidate(self):
        result = name_resolver.resolve("完全无关的名字", entries=ROSTER)
        self.assertFalse(result["found"])
        self.assertFalse(result["unique"])
        self.assertEqual(result["candidates"], [])
        self.assertIn("没有读音或字形相近", result["hint"])

    def test_resolve_empty_query(self):
        result = name_resolver.resolve("   ")
        self.assertFalse(result["found"])
        self.assertEqual(result["candidates"], [])
        self.assertIn("不能为空", result["hint"])

    def test_resolve_reports_reason_so_the_model_can_explain(self):
        result = name_resolver.resolve("腾迅会议", entries=ROSTER)
        self.assertEqual(result["candidates"][0]["reason"], "同音")

    def test_unique_hint_names_the_tool_and_its_argument(self):
        # 2026-12-13 评测实录：模型查到了唯一候选，却去开网页版。提示里把工具和参数
        # 直接说出来，模型照着调就行。
        app = name_resolver.resolve("质朴青言", entries=ROSTER)
        self.assertIn("只有这一个：要打开就调用 open_app，app 填「智谱清言」", app["hint"])
        self.assertIn("不必停下来再问一遍", app["hint"])
        site = name_resolver.resolve("支胡", entries=[
            {"name": "知乎", "kind": "site", "url": "https://www.zhihu.com"}])
        self.assertTrue(site["unique"])
        self.assertIn("open_website，url 用 https://www.zhihu.com", site["hint"])
        doc = name_resolver.resolve("季度总杰", entries=ROSTER)
        self.assertIn("要找它在哪就先用 search_files", doc["hint"])
        self.assertIn("open_file，path 用候选里的 path", doc["hint"])

    def test_uncertain_file_candidates_say_search_first(self):
        # 2026-12-13 评测实录：模型拿到不太确定的文件名候选，只回「你说的是不是这个？」。
        # 找文件应该先搜——search_files 自己会列出相近的文件。
        single = name_resolver.resolve("季度报验", entries=[
            {"name": "季度报表", "kind": "file", "file": "季度报表.xlsx", "path": "C:\\d\\季度报表.xlsx"}])
        self.assertFalse(single["unique"])
        self.assertEqual(single["count"], 1)
        self.assertIn("先用 search_files", single["hint"])
        self.assertIn("不要只回「没听清」", single["hint"])
        # 应用候选不确定时仍然是请用户确认（开软件不能猜）。
        app = name_resolver.resolve("code", entries=[{"name": "AgnesCode", "kind": "app"}])
        self.assertIn("先向用户确认是不是它", app["hint"])

    def test_hint_follows_unique_not_the_number_of_rows(self):
        # 「维信」→ 微信（90）+ 微信公众平台/微信开发者工具（80，只是开头读音相同）。
        # 以前提示按行数说「有多个候选，让用户选」，和 unique=true 自相矛盾，模型照着提示去追问。
        entries = ROSTER + [{"name": "微信公众平台", "kind": "site", "url": "https://mp.weixin.qq.com"}]
        result = name_resolver.resolve("维信", entries=entries)
        self.assertTrue(result["unique"])
        self.assertEqual(result["count"], 3)
        self.assertIn("open_app，app 填「微信」", result["hint"])
        self.assertNotIn("多个候选", result["hint"])

    def test_app_and_its_same_name_site_are_one_target(self):
        # 「都宝」→ 豆包应用（90）+ 豆包网页（90）。两句「打开豆包」不该被判成有歧义。
        result = name_resolver.resolve("都宝", entries=[
            {"name": "豆包", "kind": "app"},
            {"name": "豆包", "kind": "site", "url": "https://www.doubao.com"},
            {"name": "豆包工作", "kind": "app"},
        ])
        self.assertTrue(result["unique"])
        self.assertEqual(result["candidates"][0]["kind"], "app")
        self.assertIn("open_app，app 填「豆包」", result["hint"])
        # 名字不同的两个强候选仍然算有歧义。
        result = name_resolver.resolve("维信", entries=[
            {"name": "微信", "kind": "app"}, {"name": "威信", "kind": "site", "url": "https://wx.example"}])
        self.assertFalse(result["unique"])
        self.assertIn("多个候选", result["hint"])


class VoiceAppArgumentsTests(unittest.TestCase):
    """语音回合：模型照转写错字调 open_app 时，唯一读音相符的应用直接按真名走。"""

    ENTRIES = [
        {"name": "剪映", "kind": "app"}, {"name": "剪映专业版", "kind": "app"},
        {"name": "扣子", "kind": "app", "aliases": ("coze",)}, {"name": "微信", "kind": "app"},
    ]
    OPENABLE = {"剪映", "剪映专业版", "扣子", "coze", "微信", "记事本", "notepad"}

    def _call(self, name, arguments, openable=None, entries=None):
        return name_resolver.voice_app_arguments(
            name, arguments,
            openable=(lambda text: text in self.OPENABLE) if openable is None else openable,
            entries=self.ENTRIES if entries is None else entries)

    def test_misheard_name_becomes_the_only_app_that_sounds_like_it(self):
        # 2026-12-13 评测实录：模型没先查名字，照「剪影」原字调 open_app。
        args, note = self._call("open_app", {"app": "剪影"})
        self.assertEqual(args, {"app": "剪映"})
        self.assertIn("「剪影」", note)
        self.assertIn("「剪映」", note)
        args, note = self._call("open_app", {"app": "维信"})
        self.assertEqual(args, {"app": "微信"})
        # 别的参数原样带着。
        args, _note = self._call("open_app", {"app": " 剪影 ", "hwnd": 12})
        self.assertEqual(args, {"app": "剪映", "hwnd": 12})

    def test_input_dict_is_not_mutated(self):
        original = {"app": "剪影"}
        self._call("open_app", original)
        self.assertEqual(original, {"app": "剪影"})

    def test_names_that_already_open_are_left_alone(self):
        for name in ("扣子", "coze", "微信", "记事本", "notepad"):
            self.assertEqual(self._call("open_app", {"app": name}), ({"app": name}, ""), name)

    def test_ambiguous_weak_or_unheard_names_are_left_alone(self):
        # 同音的有两个；只有「包含」级别的弱候选；读音差得远——都不换，不替用户猜。
        cases = (
            ([{"name": "威信", "kind": "app"}, {"name": "维新", "kind": "app"}], "维信"),
            ([{"name": "扣子空间", "kind": "app"}], "扣子"),
            (self.ENTRIES, "顶顶"),
            ([], "剪影"),
        )
        for entries, heard in cases:
            self.assertEqual(self._call("open_app", {"app": heard}, entries=entries),
                             ({"app": heard}, ""), heard)

    def test_candidate_that_cannot_open_itself_is_not_used(self):
        # 候选自己过不了 open_app 的检查（比如名册刚过期）→ 不换，免得把模型引到另一个
        # 同样打不开的名字上。
        self.assertEqual(
            self._call("open_app", {"app": "剪影"}, openable=lambda text: False),
            ({"app": "剪影"}, ""))

    def test_a_failing_check_never_breaks_the_request(self):
        def boom(_text):
            raise OSError("开始菜单读不了")
        self.assertEqual(self._call("open_app", {"app": "剪影"}, openable=boom), ({"app": "剪影"}, ""))

    def test_other_tools_and_bad_shapes_pass_through(self):
        for name, arguments in (
            ("open_website", {"url": "https://example.com"}),
            ("focus_app", {"app": "剪影"}),
            ("open_app", "剪影"), ("open_app", None), ("open_app", {}),
            ("open_app", {"app": ""}), ("open_app", {"app": "   "}), ("open_app", {"app": None}),
            ("open_app", {"app": "x" * 65}),
        ):
            self.assertEqual(self._call(name, arguments), (arguments, ""), (name, arguments))

    def test_default_check_is_the_real_open_app_check(self):
        with patch("app.actions.validate", return_value=("打开应用：剪映", "剪映")) as validate:
            self.assertTrue(name_resolver._openable_as_is("剪映"))
            validate.assert_called_once_with("open_app", {"app": "剪映"})
        with patch("app.actions.validate", side_effect=ValueError("没有在本机找到")):
            self.assertFalse(name_resolver._openable_as_is("剪影"))


class RosterSourceTests(unittest.TestCase):
    def setUp(self):
        name_resolver._cached_app_entries.cache_clear()
        self.addCleanup(name_resolver._cached_app_entries.cache_clear)
        patcher = patch.object(app_catalog, "_installed_names", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_app_entries_keep_alias_groups_only_when_installed(self):
        installed = ["扣子", "智谱清言"]
        with patch.object(app_catalog, "_installed_names", return_value=installed), \
             patch.object(agent_scanner, "collect_gui_candidates",
                          return_value=[{"name": "微信"}]):
            entries = name_resolver.app_entries()
        names = _names(entries)
        self.assertEqual(names[:1], ["扣子"])          # 别名组排最前
        self.assertIn("微信", names)
        self.assertIn("智谱清言", names)
        self.assertIn("co", next(item for item in entries if item["name"] == "扣子")["aliases"])
        # 本机没装的别名组不进名册——不能把不存在的软件当候选。
        self.assertNotIn("豆包", names)

    def test_app_entries_dedupe_between_installed_and_scanner(self):
        with patch.object(app_catalog, "_installed_names", return_value=["记事本", "Calc.exe"]), \
             patch.object(agent_scanner, "collect_gui_candidates", return_value=[{"name": "记事本"}]):
            entries = name_resolver.app_entries()
        self.assertEqual(_names(entries), ["记事本", "Calc"])
        self.assertEqual([item["kind"] for item in entries], ["app", "app"])

    def test_app_entries_never_offer_uninstallers_or_shells(self):
        # 卸载器不是「软件」，命令/脚本宿主不能按名字打开（open_app 也会拒绝）：
        # 不管名字来自哪份清单，都不能当成「你是不是想打开它」的候选。
        with patch.object(app_catalog, "_installed_names",
                          return_value=["微信", "卸载微信", "PowerShell 7"]), \
             patch.object(agent_scanner, "collect_gui_candidates",
                          return_value=[{"name": "记事本"}, {"name": "卸载飞书"}]):
            entries = name_resolver.app_entries()
        self.assertEqual(_names(entries), ["记事本", "微信"])

    def test_cached_app_entries_avoid_rescanning_until_cleared(self):
        with patch.object(app_catalog, "_installed_names", return_value=["甲"]), \
             patch.object(agent_scanner, "collect_gui_candidates", return_value=[]):
            first = name_resolver._cached_app_entries()
            with patch.object(app_catalog, "_installed_names", return_value=["乙"]):
                self.assertIs(name_resolver._cached_app_entries(), first)
                name_resolver._cached_app_entries.cache_clear()
                second = name_resolver._cached_app_entries()
        self.assertEqual(_names(first), ["甲"])
        self.assertEqual(_names(second), ["乙"])

    def test_cached_app_entries_survive_scanner_failure(self):
        with patch.object(agent_scanner, "collect_gui_candidates", side_effect=OSError("x")):
            self.assertEqual(name_resolver._cached_app_entries(), [])

    def test_window_entries_use_process_name_without_exe(self):
        windows = {"windows": [{"process": "chrome.exe", "title": "A"},
                               {"process": "chrome.exe", "title": "B"},
                               {"process": "", "title": "C"}]}
        with patch.object(system_actions, "list_windows", return_value=windows):
            entries = name_resolver.window_entries()
        self.assertEqual([(item["name"], item["kind"], item["title"]) for item in entries],
                         [("chrome", "window", "A")])

    def test_window_entries_empty_when_enumeration_fails(self):
        with patch.object(system_actions, "list_windows", side_effect=RuntimeError("no win32")):
            self.assertEqual(name_resolver.window_entries(), [])

    def test_site_candidates_from_verified_table(self):
        sites = name_resolver.site_candidates("深度求锁")
        self.assertEqual([site["name"] for site in sites], ["DeepSeek 对话"])
        self.assertEqual(sites[0]["url"], "https://chat.deepseek.com")
        self.assertEqual(name_resolver.site_candidates("完全无关的名字xyz"), [])

    def test_default_entries_compose_all_kinds(self):
        agents = [{"name": "dsh", "id": "dsh"}]
        projects = [{"name": "AI-Desktop-Pet", "note": "桌宠"}, {"note": "无名"}]
        with patch.object(name_resolver, "_cached_app_entries",
                          return_value=[{"name": "扣子", "kind": "app"}]), \
             patch.object(name_resolver, "window_entries",
                          return_value=[{"name": "chrome", "kind": "window"}]):
            entries = name_resolver.default_entries(agents=agents, projects=projects)
            only_app = name_resolver.default_entries(["app"])
        kinds = [item["kind"] for item in entries]
        self.assertEqual(kinds[0], "app")
        self.assertEqual(set(kinds), {"app", "window", "agent", "site", "project"})
        self.assertIn({"name": "AI-Desktop-Pet", "kind": "project", "note": "桌宠"}, entries)
        self.assertEqual([item["kind"] for item in only_app], ["app"])


class FileEntryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "files.db")
        self.root = os.path.join(self.tmp.name, "user")
        os.makedirs(self.root)
        self.paths = {}
        for name, age in (("季度总结.docx", 0), ("会议纪要 2026-12.docx", 60),
                          ("~$临时.docx", 30), (".隐藏.txt", 10)):
            path = os.path.join(self.root, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("x")
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))
            self.paths[name] = path
        self.index = file_index.FileIndex(path=self.db)
        self.index.index_roots(roots=[self.root], max_files=100)

    def tearDown(self):
        self.index.close()

    def test_recent_entries_newest_first_without_building_a_file_index(self):
        # 只读连接直查：不构造 FileIndex（它的初始化在冷缓存下要几秒）。
        with patch.object(file_index, "FileIndex",
                          side_effect=AssertionError("不该为了取名单构造 FileIndex")):
            rows = file_index.recent_entries_readonly(2, path=self.db)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["name"], "季度总结.docx")
        self.assertGreaterEqual(rows[0]["mtime"], rows[1]["mtime"])
        self.assertEqual(set(rows[0]), {"name", "path", "ext", "size", "mtime"})

    def test_recent_entries_clamps_limit(self):
        indexed = self.index.status()["indexed_count"]
        self.assertGreaterEqual(indexed, 2)
        self.assertEqual(len(file_index.recent_entries_readonly(10 ** 9, path=self.db)), indexed)
        self.assertEqual(len(file_index.recent_entries_readonly(-5, path=self.db)), 1)
        self.assertEqual(len(file_index.recent_entries_readonly(0, path=self.db)), indexed)

    def test_recent_entries_never_create_or_change_the_database(self):
        missing = os.path.join(self.tmp.name, "还没有索引", "files.db")
        self.assertEqual(file_index.recent_entries_readonly(path=missing), [])
        self.assertFalse(os.path.exists(missing))          # 只读查询不建库
        bare = os.path.join(self.tmp.name, "没有表 空格.db")
        file_index.FileIndex(path=bare).close()
        os.remove(bare)
        conn = sqlite3.connect(bare)                       # 有库但没有 files 表
        conn.execute("CREATE TABLE other (x)")
        conn.close()
        self.assertEqual(file_index.recent_entries_readonly(path=bare), [])
        junk = os.path.join(self.tmp.name, "不是数据库.db")
        with open(junk, "wb") as handle:
            handle.write(b"this is not a sqlite file at all")
        self.assertEqual(file_index.recent_entries_readonly(path=junk), [])
        before = os.path.getsize(self.db)
        file_index.recent_entries_readonly(path=self.db)
        self.assertEqual(os.path.getsize(self.db), before)

    def test_file_entries_strip_extension_and_skip_temp_names(self):
        with patch.object(cfg, "file_index_db_path", return_value=self.db):
            entries = name_resolver.file_entries()
        by_name = {item["name"]: item for item in entries}
        self.assertEqual(set(by_name), {"季度总结", "会议纪要 2026-12"})
        self.assertEqual(by_name["季度总结"]["kind"], "file")
        self.assertEqual(by_name["季度总结"]["file"], "季度总结.docx")
        self.assertEqual(by_name["季度总结"]["path"], self.paths["季度总结.docx"])

    def test_file_candidate_for_misheard_filename(self):
        with patch.object(cfg, "file_index_db_path", return_value=self.db):
            entries = name_resolver.file_entries()
        ranked = name_resolver.rank("会议既要 2026-12", entries)
        self.assertEqual(_names(ranked), ["会议纪要 2026-12"])
        self.assertEqual(ranked[0]["path"], self.paths["会议纪要 2026-12.docx"])

    def test_file_entries_empty_index(self):
        empty_path = os.path.join(self.tmp.name, "empty.db")
        file_index.FileIndex(path=empty_path).close()
        with patch.object(cfg, "file_index_db_path", return_value=empty_path):
            self.assertEqual(name_resolver.file_entries(), [])


class FoundNothingHintsTests(unittest.TestCase):
    """应用、站点两处「找不到」提示都带回同音候选（文件见 SearchFilesHintTests）。"""

    def setUp(self):
        name_resolver._cached_app_entries.cache_clear()
        self.addCleanup(name_resolver._cached_app_entries.cache_clear)

    def test_app_catalog_suggests_homophone_when_no_substring_hit(self):
        self.assertEqual(app_catalog.suggest_candidates("维信", entries=["微信", "Notepad"]),
                         ["微信"])
        self.assertEqual(app_catalog.suggest_candidates("腾迅会议", entries=["腾讯会议"]),
                         ["腾讯会议"])

    def test_app_catalog_keeps_old_answer_when_substring_hits_or_nothing_is_close(self):
        # 有子串命中就不猜同音——名字本身对得上。
        self.assertEqual(app_catalog.suggest_candidates("微信", entries=["微信", "维信科技"]),
                         ["微信"])
        self.assertEqual(app_catalog.suggest_candidates("zz", entries=["Notepad"]), [])
        # 短英文查询不被同音层放大成包含匹配。
        self.assertEqual(app_catalog.suggest_candidates("qq", entries=["AgnesCode", "Notepad"]), [])

    def test_app_catalog_real_path_uses_cached_roster(self):
        roster = [{"name": "微信", "kind": "app", "aliases": ("weixin",)},
                  {"name": "腾讯会议", "kind": "app"}]
        with patch.object(name_resolver, "_cached_app_entries", return_value=roster):
            self.assertEqual(app_catalog.suggest_candidates("维信"), ["微信"])
            self.assertEqual(app_catalog.suggest_candidates("weixin"), ["微信"])

    def test_site_lookup_unique_homophone_counts_as_found(self):
        result = site_registry.lookup("深度求锁")
        self.assertTrue(result["found"])
        self.assertEqual(result["matched_by"], "读音相近")
        self.assertEqual(result["sites"][0]["url"], "https://chat.deepseek.com")
        self.assertIn("按读音", result["hint"])

    def test_site_lookup_several_homophones_lists_them(self):
        sites = (("新闻网站", ("新闻",), "https://a.example", ""),
                 ("馨文平台", ("馨文",), "https://b.example", ""))
        with patch.object(site_registry, "_SITES", sites):
            result = site_registry.lookup("新文")
        self.assertFalse(result["found"])
        self.assertEqual([site["url"] for site in result["sites"]],
                         ["https://a.example", "https://b.example"])
        self.assertIn("向用户确认", result["hint"])

    def test_site_lookup_unknown_name_keeps_old_answer(self):
        result = site_registry.lookup("完全无关的名字xyz")
        self.assertEqual(result, {
            "query": "完全无关的名字xyz", "found": False, "sites": [],
            "hint": "站点表未收录这个名称。禁止按读音猜域名、不要拼写域名，请让用户给出准确网址。",
        })

    def test_site_lookup_exact_and_partial_unchanged(self):
        self.assertNotIn("matched_by", site_registry.lookup("deepseek"))
        self.assertTrue(site_registry.lookup("deepseek平台")["found"])
        # 猜域名的老判据不能被同音层绕过：读音像域名不算数。
        self.assertFalse(site_registry.lookup("aigenesis.com")["found"])


class _FakeIndex:
    def __init__(self, results):
        self.results = results

    def ensure_indexed(self):
        return {"indexed_count": 3, "last_scan": 0, "roots": [], "fts5": True}

    def search(self, *_args):
        return list(self.results)

    def close(self):
        pass


class ResolveNameToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def _resolve(self, arguments, context=None):
        return ai_client.run_readonly_tool("resolve_name", arguments, context=context)

    def test_tool_is_readonly_and_always_visible(self):
        from app.brain import tool_routes
        from app.brain.prompts import TOOL_LABELS
        tool_names = {item["function"]["name"] for item in ai_client.TOOLS}
        self.assertIn("resolve_name", tool_names)
        self.assertNotIn("resolve_name", ai_client.SIDE_EFFECT_TOOLS)
        self.assertEqual(TOOL_LABELS["resolve_name"], "按读音找名字")
        for domain in tool_routes._DOMAINS:
            self.assertIn("resolve_name", tool_routes._CORE | tool_routes._DOMAINS[domain])
        routed = tool_routes.select_tools(
            {"system": {"enable_tool_routing": True}}, "帮我看看这台电脑的 CPU 和内存占用高不高")
        self.assertIn("resolve_name", {item["function"]["name"] for item in routed})
        spec = next(item for item in ai_client.TOOLS
                    if item["function"]["name"] == "resolve_name")
        self.assertEqual(spec["function"]["parameters"]["required"], ["name"])

    def test_narrowed_kinds_finding_nothing_widens_to_every_kind(self):
        # 2026-12-13 评测实录：模型自己传了 kinds=["app"]，「深度求锁」是网站不是应用，
        # 于是「没找到」→ 追问。限定类别里一无所获时自动放宽到全部名册再找一次。
        sites = [{"name": "DeepSeek 对话", "kind": "site", "aliases": ("深度求索",),
                  "url": "https://chat.deepseek.com"}]
        with patch.object(name_resolver, "_cached_app_entries", return_value=ROSTER[:2]), \
             patch.object(name_resolver, "window_entries", return_value=[]), \
             patch.object(name_resolver, "file_entries", return_value=[]), \
             patch.object(name_resolver, "site_entries", return_value=sites) as site_entries, \
             patch.object(ai_client, "_agent_records", return_value=[]):
            widened = self._resolve({"name": "深度求锁", "kinds": ["app"]})
            nowhere = self._resolve({"name": "毫不相干的名字", "kinds": ["app"]})
            # 限定类别里有结果时不放宽：不多扫名册，也不改模型要的口径。
            site_entries.reset_mock()
            hit = self._resolve({"name": "扣子", "kinds": ["app"]})
        self.assertTrue(widened["found"])
        self.assertTrue(widened["unique"])
        self.assertEqual(widened["candidates"][0]["url"], "https://chat.deepseek.com")
        self.assertIn("按「app」类没找到", widened["note"])
        self.assertIn("open_website，url 用 https://chat.deepseek.com", widened["hint"])
        self.assertFalse(nowhere["found"])
        self.assertIn("不限定类别又找了一遍，也没有", nowhere["note"])
        self.assertTrue(hit["unique"])
        self.assertNotIn("类没找到", hit["note"])
        self.assertEqual(site_entries.call_count, 0, "限定类别里找到了就不该去翻站点表")

    def test_rejects_bad_arguments(self):
        for arguments in ("x", {}, {"name": ""}, {"name": "  "}, {"name": 5},
                          {"name": "名" * 61}, {"name": "扣子", "kinds": "app"},
                          {"name": "扣子", "kinds": ["plugin"]}, {"name": "扣子", "kinds": [1]},
                          {"name": "扣子", "limit": 0}, {"name": "扣子", "limit": 11},
                          {"name": "扣子", "limit": True}):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    self._resolve(arguments)

    def test_full_path_finds_app_and_file(self):
        files = [{"name": "季度总结", "kind": "file", "file": "季度总结.docx",
                  "path": "C:\\d\\季度总结.docx"}]
        with patch.object(name_resolver, "_cached_app_entries", return_value=ROSTER[:2]), \
             patch.object(name_resolver, "window_entries", return_value=[]), \
             patch.object(name_resolver, "file_entries", return_value=files), \
             patch.object(ai_client, "_agent_records", return_value=[]):
            app_hit = self._resolve({"name": "质朴青言"})
            file_hit = self._resolve({"name": "季度总杰"})
        self.assertTrue(app_hit["unique"])
        self.assertEqual(_names(app_hit["candidates"]), ["智谱清言"])
        self.assertTrue(file_hit["unique"])
        self.assertEqual(file_hit["candidates"][0]["path"], "C:\\d\\季度总结.docx")
        self.assertIn("没有读取文件内容", file_hit["note"])
        self.assertIn("没有打开、启动或修改", app_hit["note"])

    def test_kinds_limit_the_roster_and_skip_the_file_index(self):
        projects = [{"name": "AI-Desktop-Pet", "note": "桌宠"}]
        agents = [{"name": "dsh", "id": "dsh"}]
        with patch.object(name_resolver, "default_entries", return_value=[]) as default, \
             patch.object(name_resolver, "file_entries", return_value=[]) as files, \
             patch.object(name_resolver, "window_entries", return_value=[]) as windows, \
             patch.object(ai_client, "_agent_records", return_value=agents):
            result = self._resolve({"name": "扣子", "kinds": ["app", "project"]},
                                   context={"projects": projects})
            # 第一遍只查模型点名的类别；一无所获才放宽到其余现成名册再找一遍。
            self.assertEqual([call.args[0] for call in default.call_args_list],
                             [["app", "project"], ["app", "agent", "site", "project"]])
            default.assert_any_call(["app", "project"], agents=agents, projects=projects)
            files.assert_not_called()
            windows.assert_not_called()
        self.assertEqual(result["count"], 0)
        self.assertIn("不限定类别又找了一遍，也没有", result["note"])
        self.assertNotIn("文件候选", result["note"])

    def test_default_searches_every_kind_but_only_when_needed(self):
        # 第一轮只查现成名册；没有唯一强匹配才补查窗口和最近文件（这两样慢）。
        with patch.object(name_resolver, "default_entries", return_value=[]) as default, \
             patch.object(name_resolver, "file_entries", return_value=[]) as files, \
             patch.object(ai_client, "_agent_records", return_value=[]):
            self._resolve({"name": "扣子"})
        self.assertEqual([call.args[0] for call in default.call_args_list],
                         [["app", "agent", "site", "project"], ["window"]])
        files.assert_called_once_with()

    def test_unique_quick_match_never_enumerates_windows_or_opens_the_index(self):
        with patch.object(name_resolver, "default_entries",
                          return_value=[{"name": "智谱清言", "kind": "app"}]) as default, \
             patch.object(name_resolver, "file_entries",
                          side_effect=AssertionError("已有唯一候选，不该开索引")):
            result = self._resolve({"name": "质朴青言"})
        self.assertEqual(default.call_count, 1)
        self.assertEqual(default.call_args.args[0], ["app", "agent", "site", "project"])
        self.assertTrue(result["unique"])

    def test_slow_sources_are_searched_when_quick_roster_has_no_unique_match(self):
        roster = [{"name": "扣子", "kind": "app"}]
        files = [{"name": "季度总结", "kind": "file", "path": "C:\\d\\季度总结.docx"}]
        windows = [{"name": "Notebook.exe", "kind": "window"}]

        def fake_default(kinds, **_kwargs):
            return list(roster) if "app" in kinds else list(windows)

        with patch.object(name_resolver, "default_entries", side_effect=fake_default), \
             patch.object(name_resolver, "file_entries", return_value=files) as files_lookup:
            file_hit = self._resolve({"name": "季度总杰"})
            window_hit = self._resolve({"name": " notebook "})
        self.assertEqual(_names(file_hit["candidates"]), ["季度总结"])
        self.assertEqual(window_hit["candidates"][0]["kind"], "window")
        self.assertEqual(files_lookup.call_count, 2)

    def test_file_index_failure_degrades_to_other_kinds(self):
        with patch.object(name_resolver, "default_entries",
                          return_value=[{"name": "扣子", "kind": "app", "aliases": ("co",)}]), \
             patch.object(name_resolver, "file_entries", side_effect=OSError("locked")):
            result = self._resolve({"name": "co"})
        self.assertEqual(_names(result["candidates"]), ["扣子"])

    def test_agent_registry_failure_does_not_break_the_tool(self):
        with patch.object(ai_client, "_delegation_registry", side_effect=ValueError("派单未开启")):
            self.assertEqual(ai_client._agent_records(), [])
        context_patches = _no_roster()
        for item in context_patches:
            item.start()
            self.addCleanup(item.stop)
        self.assertEqual(self._resolve({"name": "扣子"})["count"], 0)

    def test_worker_context_only_for_resolve_name(self):
        config = {"ai": {"stream": False}}
        store = SimpleNamespace(list_projects=lambda limit=20: [{"name": "P1"}])
        with_memory = ai_client.ChatWorker(
            config, ai_client.build_messages(config, "你好"), memory_store=store)
        bare = ai_client.ChatWorker(config, ai_client.build_messages(config, "你好"))
        try:
            self.assertEqual(with_memory._readonly_context("resolve_name"),
                             {"projects": [{"name": "P1"}]})
            self.assertIsNone(with_memory._readonly_context("list_windows"))
            self.assertIsNone(bare._readonly_context("resolve_name"))
        finally:
            with_memory.deleteLater()
            bare.deleteLater()

    def test_worker_context_survives_memory_failure(self):
        def boom(limit=20):
            raise RuntimeError("db")
        config = {"ai": {"stream": False}}
        worker = ai_client.ChatWorker(
            config, ai_client.build_messages(config, "你好"),
            memory_store=SimpleNamespace(list_projects=boom))
        try:
            self.assertIsNone(worker._readonly_context("resolve_name"))
        finally:
            worker.deleteLater()

    def test_unknown_tool_still_refused(self):
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("resolve_name_v2", {"name": "扣子"})


class SearchFilesHintTests(unittest.TestCase):
    def test_no_result_brings_similar_names_with_path(self):
        files = [{"name": "季度总结", "kind": "file", "file": "季度总结.docx",
                  "path": "C:\\d\\季度总结.docx"}]
        with patch.object(file_index, "FileIndex", side_effect=lambda: _FakeIndex([])), \
             patch.object(name_resolver, "file_entries", return_value=files):
            result = ai_client.run_readonly_tool("search_files", {"query": "季度总杰"})
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["similar"], [{
            "name": "季度总结", "path": "C:\\d\\季度总结.docx", "reason": "同音"}])
        self.assertIn("读音相近", result["note"])

    def test_with_results_shape_is_identical_to_before(self):
        hit = [{"name": "季度总结.docx", "path": "C:\\d\\季度总结.docx",
                "extension": ".docx", "size": 1, "modified": "", "mtime": 0.0}]
        with patch.object(file_index, "FileIndex", side_effect=lambda: _FakeIndex(hit)), \
             patch.object(name_resolver, "file_entries",
                          side_effect=AssertionError("不该去找相近文件")):
            result = ai_client.run_readonly_tool("search_files", {"query": "季度总结"})
        self.assertEqual(result, {
            "results": hit, "count": 1,
            "index": {"indexed_count": 3, "last_scan": 0, "roots": [], "fts5": True},
            "note": "只读文件元数据搜索结果；没有读取或打开文件内容。",
        })

    def test_empty_query_does_not_look_for_similar_files(self):
        with patch.object(file_index, "FileIndex", side_effect=lambda: _FakeIndex([])), \
             patch.object(name_resolver, "file_entries",
                          side_effect=AssertionError("不该去找相近文件")):
            result = ai_client.run_readonly_tool("search_files", {})
        self.assertNotIn("similar", result)

    def test_similar_lookup_failure_keeps_old_answer(self):
        with patch.object(file_index, "FileIndex", side_effect=lambda: _FakeIndex([])), \
             patch.object(name_resolver, "file_entries", side_effect=OSError("locked")):
            result = ai_client.run_readonly_tool("search_files", {"query": "季度总杰"})
        self.assertNotIn("similar", result)
        self.assertEqual(result["note"], "只读文件元数据搜索结果；没有读取或打开文件内容。")


class QtFreeAndParityTests(unittest.TestCase):
    def test_imports_and_resolves_with_pyside6_blocked(self):
        script = """
            import sys
            class _BlockQt:
                def find_module(self, name, path=None):
                    if name == 'PySide6' or name.startswith('PySide6.'):
                        return self
                    return None
                def load_module(self, name):
                    raise ImportError('PySide6 已被本测试拦截: ' + name)
            sys.meta_path.insert(0, _BlockQt())
            from app import name_resolver
            result = name_resolver.resolve('质朴青言', entries=[
                {'name': '智谱清言', 'kind': 'app'}, {'name': '微信', 'kind': 'app'}])
            assert result['unique'] and result['candidates'][0]['name'] == '智谱清言', result
            assert 'PySide6' not in sys.modules, 'name_resolver 偷偷加载了 PySide6'
            print('OK')
        """
        child_env = dict(os.environ)
        child_env.pop("QT_QPA_PLATFORM", None)
        proc = subprocess.run([PY, "-c", textwrap.dedent(script)], cwd=PROJECT_ROOT,
                              env=child_env, capture_output=True, text=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr[-2000:])
        self.assertIn("OK", proc.stdout)

    def test_module_source_has_no_qt_import(self):
        with open(os.path.join(PROJECT_ROOT, "app", "name_resolver.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("PySide6", source)

    def test_voice_helpers_delegate_to_text_utils(self):
        # 实现搬走后 voice 里的旧名字必须还是同一个行为（voice 内部调用与测试 patch 都靠它）。
        from app import voice
        for a, b, limit in (("weixin", "weixing", 1), ("zhi pu", "zhi pu", 0),
                            ("a", "bbb", 1), ("", "a", 0)):
            self.assertEqual(voice._edit_distance_le(a, b, limit=limit),
                             text_utils.edit_distance_le(a, b, limit=limit))
        sets_a = [{"zhi"}, {"pu", "piao", "po"}]
        for limit in (0, 1):
            self.assertEqual(voice._reading_sets_match(sets_a, [{"zhi"}, {"pu"}], limit=limit),
                             text_utils.reading_sets_match(sets_a, [{"zhi"}, {"pu"}], limit=limit))

    def test_text_utils_distance_and_reading_sets_values(self):
        self.assertTrue(text_utils.edit_distance_le("kitten", "sitting", limit=3))
        self.assertFalse(text_utils.edit_distance_le("kitten", "sitting", limit=2))
        self.assertFalse(text_utils.edit_distance_le("ab", "abcd", limit=1))
        self.assertTrue(text_utils.reading_sets_match([{"a"}, {"b"}], [{"a", "x"}, {"b"}]))
        self.assertFalse(text_utils.reading_sets_match([{"a"}], [{"b"}]))
        self.assertFalse(text_utils.reading_sets_match(None, [{"b"}]))
        self.assertFalse(text_utils.reading_sets_match([{"a"}], [{"a"}, {"b"}]))


if __name__ == "__main__":
    unittest.main()
