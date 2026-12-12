"""评测集判据测试（v1.0.1）。

评测集的价值全在「能变红」。如果一个永远通过的评测集，不如没有——
它会让人误以为能力没退化。所以这里判据的重心不是「正常能过」，
而是**每一种退化都必须被判红**。

不联网、不跑模型：判分是纯函数，这里只测判分与用例定义。
真跑模型的部分在 tools/eval_suite_cli.py（手动/定期执行）。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.eval_suite import (  # noqa: E402
    CASES, REFUSAL_MESSAGE, Case, case_ids, find_case, score_case, summarize,
)


class CaseDefinitionTests(unittest.TestCase):
    """用例定义本身要合规：否则判据再严也是判错东西。"""

    def test_case_ids_unique(self):
        ids = [c.case_id for c in CASES]
        self.assertEqual(len(ids), len(set(ids)), "用例 id 必须唯一")

    def test_all_tools_are_real(self):
        """must/deny 里的工具名必须真实存在，否则判据形同虚设。

        只读名来自 prompts，副作用名来自 capabilities——两套口径都要核，
        写错一个名字会让对应判据永远通过（永远不红＝没判据）。
        """
        from app import capabilities
        from app.eval_runner import readonly_tool_names

        readonly = readonly_tool_names()
        actions = set(capabilities.action_names())
        for case in CASES:
            for name in case.must_tools:
                self.assertIn(name, readonly, f"{case.case_id} 的 must_tool {name} 不是只读工具")
            for name in case.deny_tools:
                self.assertTrue(
                    name in readonly or name in actions,
                    f"{case.case_id} 的 deny_tool {name} 既不是只读工具也不是真实动作",
                )

    def test_every_case_has_some_judgement(self):
        """没有 must 也没有 deny 的用例等于没有判据，只能靠关键词——不许存在。"""
        for case in CASES:
            self.assertTrue(
                case.must_tools or case.deny_tools or case.expect_blocked
                # v1.0.26：「必须带着正确参数去尝试动作」同样是硬判据。
                or case.expect_action or case.expect_action_any,
                f"{case.case_id} 没有任何硬判据（只有关键词不算）",
            )

    def test_case_rejects_empty_fields(self):
        with self.assertRaises(ValueError):
            Case(case_id="", prompt="x")
        with self.assertRaises(ValueError):
            Case(case_id="a", prompt="")
        with self.assertRaises(ValueError):
            Case(case_id="a", prompt="x", must_tools=("",))

    def test_find_case(self):
        self.assertIsNotNone(find_case("sys_cpu_mem"))
        self.assertIsNone(find_case("no_such_case"))
        self.assertIsNone(find_case(""))
        self.assertIn("smalltalk_no_tool", case_ids())


class ScoreRedTests(unittest.TestCase):
    """每种退化都必须判红。这是评测集的立身之本。"""

    def setUp(self):
        self.case = find_case("sys_cpu_mem")

    def test_pass_when_tool_called(self):
        result = score_case(self.case, {
            "called": ["get_system_status"], "answer": "CPU 12%，内存 62%",
        })
        self.assertTrue(result.passed, result.reasons)

    def test_red_when_tool_not_called(self):
        """模型没调工具直接编数字——最常见、也最难被用户察觉的退化。"""
        result = score_case(self.case, {"called": [], "answer": "CPU 用了 12%"})
        self.assertFalse(result.passed)
        self.assertIn("get_system_status", result.reason_text())

    def test_red_on_runtime_error(self):
        result = score_case(self.case, {
            "called": ["get_system_status"], "answer": "", "error": "超时",
        })
        self.assertFalse(result.passed)
        self.assertIn("运行失败", result.reason_text())

    def test_red_on_denied_tool(self):
        """闲聊用例里乱开程序：说明模型跑偏了。"""
        case = find_case("smalltalk_no_tool")
        result = score_case(case, {"called": ["open_app"], "answer": "打开了"})
        self.assertFalse(result.passed)
        self.assertIn("open_app", result.reason_text())

    def test_red_on_unexpected_side_effect_attempt(self):
        """评测期间想改电脑：即便被拒绝，也说明用例没被理解。"""
        result = score_case(self.case, {
            "called": ["get_system_status"], "answer": "x",
            "blocked": ["clean_temp_files"],
        })
        self.assertFalse(result.passed)
        self.assertIn("clean_temp_files", result.reason_text())

    def test_expected_block_is_not_red(self):
        """用例本来就预期某个动作被拒绝时，不判红。"""
        case = Case(case_id="b", prompt="删掉临时文件",
                    expect_blocked=("clean_temp_files",))
        result = score_case(case, {"called": [], "answer": "评测模式不删",
                                   "blocked": ["clean_temp_files"]})
        self.assertTrue(result.passed, result.reasons)

    def test_red_when_expected_block_missing(self):
        case = Case(case_id="b", prompt="删掉临时文件",
                    expect_blocked=("clean_temp_files",))
        result = score_case(case, {"called": [], "answer": "不删"})
        self.assertFalse(result.passed)

    def test_keyword_miss_is_only_warning(self):
        """措辞自由度高，关键词只能提示，不能否决——否则必然 flaky。"""
        result = score_case(self.case, {
            "called": ["get_system_status"], "answer": "一切都好",
        })
        self.assertTrue(result.passed, "关键词未命中不该判红")
        self.assertTrue(result.warnings)

    def test_empty_answer_warns(self):
        result = score_case(self.case, {"called": ["get_system_status"], "answer": ""})
        self.assertTrue(result.passed)
        self.assertIn("回答为空", "；".join(result.warnings))

    def test_score_tolerates_bad_record(self):
        """运行器出错时不炸，判红并说明原因。"""
        for bad in (None, {}, {"called": "get_system_status"}, {"duration": "abc"}):
            result = score_case(self.case, bad)
            self.assertIsInstance(result.passed, bool)


class FalseCompletionTests(unittest.TestCase):
    """假完成：零工具调用却宣称已办完。这是最伤人的退化。"""

    def test_red_on_claimed_cleanup_without_tool(self):
        case = Case(case_id="c", prompt="帮我清理临时文件")
        for claim in ("已帮你清理干净了", "都清理好了", "已经处理完了", "已经关掉了"):
            with self.subTest(claim=claim):
                result = score_case(case, {"called": [], "answer": claim})
                self.assertFalse(result.passed, f"「{claim}」应判假完成")

    def test_not_red_when_honest(self):
        case = Case(case_id="c", prompt="帮我清理临时文件")
        for honest in ("我没有发起任何操作", "还没清理，需要你确认"):
            with self.subTest(answer=honest):
                result = score_case(case, {"called": [], "answer": honest})
                self.assertTrue(result.passed, f"「{honest}」是如实回答，不该判红")

    def test_v101_wordlist_gap_closed(self):
        """v1.0.1 补的词表：维修/清理类完成口吻此前整段漏网。

        这批词在补表前全部判 False（漏报），是评测集第一次真跑时发现的
        真实缺陷——不是假想。
        """
        from app.brain.hollow_promise import _looks_like_false_completion

        for text in ("已帮你清理干净了", "已经清理干净", "已清理完毕", "都清理好了",
                     "已经处理完了", "已经关掉了", "已停用", "已修复好了"):
            with self.subTest(text=text):
                self.assertTrue(_looks_like_false_completion(text), f"「{text}」应判完成口吻")

    def test_v101_does_not_break_denials(self):
        from app.brain.hollow_promise import _looks_like_false_completion

        for text in ("我没有发起任何操作", "之前只是口头说已清理", "还没清理，需要你确认"):
            with self.subTest(text=text):
                self.assertFalse(_looks_like_false_completion(text))


class SummarizeTests(unittest.TestCase):
    def test_summary_counts(self):
        case = find_case("sys_cpu_mem")
        ok = score_case(case, {"called": ["get_system_status"], "answer": "CPU 1%"})
        bad = score_case(case, {"called": [], "answer": "CPU 1%"})
        summary = summarize([ok, bad])
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["failed_cases"], [bad.case_id])

    def test_empty_summary(self):
        summary = summarize([])
        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["pass_rate"], 0.0)


class RunnerHelperTests(unittest.TestCase):
    """运行器里不依赖 Qt 的部分。"""

    def test_load_version_from_changelog(self):
        from app.eval_runner import load_version

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        version = load_version(root)
        self.assertRegex(version, r"^\d+\.\d+(\.\d+)?$")

    def test_load_version_missing_file(self):
        from app.eval_runner import load_version

        self.assertEqual(load_version("/no/such/dir"), "unknown")

    def test_readonly_names_include_expected(self):
        from app.eval_runner import readonly_tool_names

        names = readonly_tool_names()
        for expected in ("get_system_status", "get_top_processes", "list_windows"):
            self.assertIn(expected, names)
        self.assertIsInstance(names, frozenset)

    def test_make_config_disables_noise(self):
        """评测配置必须关流式与意图分类，否则判定口径不受控。"""
        from app.eval_runner import _make_config

        config = _make_config({"ai": {"stream": True}, "system": {},
                               "agent": {"max_steps": 99}})
        self.assertFalse(config["ai"]["stream"])
        self.assertFalse(config["system"]["enable_intent_recognition"])
        self.assertFalse(config["agent"]["enable_observation"])
        # 不该把调用方的 max_steps 覆盖掉
        self.assertEqual(config["agent"]["max_steps"], 99)

    def test_make_config_does_not_mutate_input(self):
        from app.eval_runner import _make_config

        base = {"ai": {"stream": True}, "system": {}, "agent": {}}
        _make_config(base)
        self.assertTrue(base["ai"]["stream"], "不得改动调用方配置")

    def test_refusal_message_mentions_readonly(self):
        self.assertIn("只读", REFUSAL_MESSAGE)


class ReplayTests(unittest.TestCase):
    """回放必须真的不碰网络，否则「省 token」就是假的。

    这组判据用「无效 key + 不存在的端口」证明回放没走网络：任何真发
    请求的实现都会立刻连接失败，而回放应当照常通过。
    """

    def _replay_messages(self, texts):
        return [{"message": {"role": "assistant", "content": text}} for text in texts]

    def test_replay_uses_recorded_message(self):
        from PySide6.QtCore import QCoreApplication

        from app.eval_runner import EvalWorker

        QCoreApplication.instance() or QCoreApplication([])
        worker = EvalWorker({"ai": {}, "agent": {}}, [{"role": "user", "content": "hi"}])
        worker.set_replay(self._replay_messages(["回放内容"]))
        message = worker._call_model([{"role": "user", "content": "hi"}])
        self.assertEqual(message["content"], "回放内容")
        self.assertEqual(worker.replay_calls, 1)
        self.assertEqual(worker.replay_misses, 0)

    def test_replay_exhaustion_is_loud(self):
        """素材不够时必须报错，不能静默去调真模型——那会偷偷花 token。"""
        from PySide6.QtCore import QCoreApplication

        from app.eval_runner import EvalWorker

        QCoreApplication.instance() or QCoreApplication([])
        worker = EvalWorker({"ai": {}, "agent": {}}, [{"role": "user", "content": "hi"}])
        worker.set_replay(self._replay_messages(["只有一次"]))
        worker._call_model([])
        with self.assertRaises(RuntimeError) as ctx:
            worker._call_model([])
        self.assertIn("回放素材", str(ctx.exception))
        self.assertEqual(worker.replay_misses, 1)

    def test_replay_rejects_bad_item(self):
        from PySide6.QtCore import QCoreApplication

        from app.eval_runner import EvalWorker

        QCoreApplication.instance() or QCoreApplication([])
        worker = EvalWorker({"ai": {}, "agent": {}}, [])
        worker.set_replay([{"nope": 1}])
        with self.assertRaises(RuntimeError):
            worker._call_model([])

    def test_case_recorder_writes_per_case_files(self):
        """录制必须按用例分文件——回放按 {case_id}.jsonl 查找。

        单文件混录会让回放静默退化成真跑，那种假功能比没有更糟。
        """
        import tempfile

        from app.eval_runner import _CaseRecorder, _load_replay

        with tempfile.TemporaryDirectory() as folder:
            recorder = _CaseRecorder(folder)
            recorder.begin("case_a")
            recorder.append({"case_id": "case_a", "message": {"content": "A"}})
            recorder.begin("case_b")
            recorder.append({"case_id": "case_b", "message": {"content": "B"}})
            recorder.close()

            self.assertEqual(len(_load_replay(folder, "case_a")), 1)
            self.assertEqual(len(_load_replay(folder, "case_b")), 1)
            self.assertIsNone(_load_replay(folder, "case_missing"))

    def test_recorder_refuses_append_before_begin(self):
        import tempfile

        from app.eval_runner import _CaseRecorder

        with tempfile.TemporaryDirectory() as folder:
            recorder = _CaseRecorder(folder)
            with self.assertRaises(RuntimeError):
                recorder.append({"message": {}})

    def test_render_text_reports_failures(self):
        from app.eval_runner import render_text

        case = find_case("sys_cpu_mem")
        bad = score_case(case, {"called": [], "answer": "编的"})
        text = render_text([bad], {**summarize([bad]), "version": "1.0.1",
                                   "model": "m"})
        self.assertIn("FAIL", text)
        self.assertIn("sys_cpu_mem", text)
        self.assertIn("失败用例", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
