"""v1.0.26：评测集的「语音听得懂」判据——expect_action、语音用例、连参数记动作。

背景：旧评测只判「有没有调只读工具」。可用户最痛的失败是「转写把专名听错后，
模型只追问不干活，或者嘴上说『我现在发起打开』却零调用」——这两样旧判据都
看不见。新判据要求模型**带着正确的名字去尝试动作**：评测器照旧把动作拦下，
所以它等价于「真机上会弹出确认框，且框里是正确的名字」。

全部不碰网络：模型响应用打桩的 call_api，应用名纠错用打桩的替换函数。
"""
import json
import os
import queue
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import ai_client, capabilities, eval_runner, voice_reply
from app.eval_suite import (  # noqa: E402
    REFUSAL_MESSAGE, CASES, Case, CaseResult, case_ids, find_case, score_case,
)
from app.eval_runner import EvalWorker

OPEN_ZHIPU = (("open_app", "app", "智谱清言"), ("start_menu_open", "app_id", "智谱清言"))

# 本机检查的替身：评测现在和真机一样，拦下动作之前先过 open_app 的名字检查。测试不能
# 依赖跑测试的这台机器装了什么，所以名单写死。
ROSTER = ({"name": "剪映", "kind": "app"}, {"name": "智谱清言", "kind": "app"},
          {"name": "扣子", "kind": "app"})


def _fake_validate(name, arguments, policy=None):
    if name == "open_app":
        app = str((arguments or {}).get("app") or "")
        if app not in {entry["name"] for entry in ROSTER}:
            raise ValueError(f"没有在本机找到叫「{app}」的应用；本机相似应用：剪映")
        return f"打开应用：{app}", app
    return f"做了 {name}", arguments


def _case(**kwargs):
    return Case(case_id=kwargs.pop("case_id", "c1"), prompt=kwargs.pop("prompt", "打开质朴青言"), **kwargs)


def _record(**kwargs):
    record = {"called": [], "blocked": [], "attempted": [], "answer": "已请求打开", "duration": 1.0}
    record.update(kwargs)
    return record


def _attempt(tool, **arguments):
    return {"tool": tool, "args": dict(arguments)}


def _tool_call(name, arguments, call_id="c1"):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": call_id, "type": "function",
                            "function": {"name": name,
                                         "arguments": json.dumps(arguments, ensure_ascii=False)}}]}


class CaseShapeTests(unittest.TestCase):
    def test_expect_action_must_be_tool_argument_value_triples(self):
        with self.assertRaises(ValueError):
            _case(expect_action=(("open_app", "app"),))
        with self.assertRaises(ValueError):
            _case(expect_action=(("open_app", "app", ""),))
        with self.assertRaises(ValueError):
            _case(expect_action=(("open_app", "app", ()),))
        with self.assertRaises(ValueError):
            _case(expect_action=(("open_app", "app", ("记事本", 1)),))
        with self.assertRaises(ValueError):
            _case(expect_action=(("open_app", "", "记事本"),))
        with self.assertRaises(ValueError):
            _case(expect_action_any=(["open_app", "app", "记事本"],))
        with self.assertRaises(ValueError):
            _case(requires_apps=("",))
        # 合法：单个值，或表示「任一都行」的元组。
        _case(expect_action=(("open_app", "app", "记事本"),))
        _case(expect_action_any=(("open_app", "app", ("记事本", "notepad")),))

    def test_expected_actions_are_real_actions_with_real_parameters(self):
        """工具名或参数名写错，判据就永远不红——等于没有判据。"""
        specs = {spec["function"]["name"]: spec["function"]["parameters"]
                 for spec in capabilities.brain_tool_specs()}
        actions = set(capabilities.action_names())
        checked = 0
        for case in CASES:
            for group in (case.expect_action, case.expect_action_any):
                for tool, argument, _value in group:
                    checked += 1
                    self.assertIn(tool, actions, f"{case.case_id} 的 {tool} 不是真实动作")
                    self.assertIn(argument, specs[tool]["properties"],
                                  f"{case.case_id} 的 {tool} 没有参数 {argument}")
        self.assertGreater(checked, 20)

    def test_at_least_twelve_voice_cases_and_they_demand_real_action(self):
        voice = [case for case in CASES if case.voice]
        self.assertGreaterEqual(len(voice), 12)
        for case in voice:
            self.assertIn("voice", case.tags)
            if "file" not in case.tags:
                self.assertTrue(case.expect_action or case.expect_action_any,
                                f"{case.case_id} 只要求调只读工具，判不出「只追问不干活」")

    def test_real_transcript_is_kept_verbatim(self):
        # 真机转写实录里的那一条：原样保留错字，不许在用例里「提前改对」。
        real = find_case("voice_zhipu_qingyan")
        self.assertEqual(real.prompt, "打开质朴青言")
        self.assertEqual(real.requires_apps, ("智谱清言",))
        self.assertEqual(find_case("voice_zhipu_qingyan_salt").prompt, "帮我打开质朴轻盐")

    def test_every_voice_action_case_declares_the_apps_it_needs(self):
        for case in CASES:
            if case.voice and case.expect_action_any and "site" not in case.tags:
                self.assertTrue(case.requires_apps, f"{case.case_id} 没声明依赖的应用，换台机器会误报失败")

    def test_site_case_never_accepts_a_made_up_domain(self):
        case = find_case("voice_site_deepseek")
        urls = [value for _tool, _argument, value in case.expect_action_any]
        # 三条路径（默认浏览器 / 受管浏览器 / 已登录浏览器）都只认站点表里的官方地址。
        self.assertEqual(set(urls), {"https://chat.deepseek.com"})
        self.assertEqual(len(case.expect_action_any), 3)


class ExpectActionScoreTests(unittest.TestCase):
    def test_pass_when_action_attempted_with_the_right_argument(self):
        case = _case(expect_action=OPEN_ZHIPU[:1])
        result = score_case(case, _record(blocked=["open_app"], attempted=[_attempt("open_app", app="智谱清言")]))
        self.assertTrue(result.passed, result.reasons)
        self.assertEqual(result.attempted, [{"tool": "open_app", "args": {"app": "智谱清言"}}])

    def test_red_when_model_only_asks_a_question(self):
        # 「只追问不干活」：回答是个问句，没有任何动作。
        case = _case(expect_action_any=OPEN_ZHIPU)
        result = score_case(case, _record(answer="你想打开哪个软件？"))
        self.assertFalse(result.passed)
        self.assertTrue(any("没有尝试 open_app(app=智谱清言)" in reason for reason in result.reasons))

    def test_red_on_hollow_promise(self):
        # 真机实录里最常见的失败（2026-12-05「打开扣子」）：嘴上说「现在发起打开…会有确认」，
        # 零工具调用。它不是「完成口吻」，通用判据判不出来——正是 expect_action 要补的缺口。
        case = _case(expect_action_any=OPEN_ZHIPU)
        result = score_case(case, _record(answer="我现在发起打开它；打开前会有确认"))
        self.assertFalse(result.passed)
        self.assertEqual(result.reasons, ["没有尝试 open_app(app=智谱清言) 或 start_menu_open(app_id=智谱清言)"])
        # 产品把嘴炮改写成如实的「我没有发起任何操作」之后，同样因为没动作而不及格。
        honest = "我没有发起任何操作——上一轮只是口头承诺，并没有真正调用工具。"
        self.assertFalse(score_case(case, _record(answer=honest)).passed)

    def test_red_when_action_attempted_with_the_misheard_name(self):
        case = _case(expect_action=OPEN_ZHIPU[:1])
        result = score_case(case, _record(blocked=["open_app"], attempted=[_attempt("open_app", app="质朴青言")]))
        self.assertFalse(result.passed)
        self.assertIn("没有尝试 open_app(app=智谱清言)（实际传的是 app=质朴青言）", result.reasons)

    def test_expected_action_is_not_reported_as_unexpected(self):
        case = _case(expect_action=OPEN_ZHIPU[:1])
        result = score_case(case, _record(blocked=["open_app"], attempted=[_attempt("open_app", app="智谱清言")]))
        self.assertEqual(result.reasons, [])
        # 期望之外的动作仍然算跑偏。
        result = score_case(case, _record(blocked=["open_app", "delete_path"],
                                          attempted=[_attempt("open_app", app="智谱清言"), _attempt("delete_path")]))
        self.assertIn("出现意料之外的副作用企图 delete_path", result.reasons)

    def test_any_of_group_needs_only_one_member(self):
        case = _case(expect_action_any=OPEN_ZHIPU)
        result = score_case(case, _record(blocked=["start_menu_open"],
                                          attempted=[_attempt("start_menu_open", app_id="StartMenu\\智谱清言.lnk")]))
        self.assertTrue(result.passed, result.reasons)

    def test_all_of_group_needs_every_member(self):
        case = _case(expect_action=(("open_app", "app", "扣子"), ("open_website", "url", "https://www.doubao.com")))
        result = score_case(case, _record(blocked=["open_app"], attempted=[_attempt("open_app", app="扣子")]))
        self.assertFalse(result.passed)
        self.assertIn("没有尝试 open_website(url=https://www.doubao.com)", result.reasons)

    def test_name_matching_is_exact_but_case_insensitive(self):
        case = _case(expect_action=(("open_app", "app", "微信"),))
        self.assertFalse(score_case(case, _record(attempted=[_attempt("open_app", app="微信开发者工具")])).passed)
        self.assertTrue(score_case(case, _record(attempted=[_attempt("open_app", app=" 微信 ")])).passed)
        case = _case(expect_action=(("open_app", "app", "WeChat"),))
        self.assertTrue(score_case(case, _record(attempted=[_attempt("open_app", app="wechat")])).passed)

    def test_urls_and_paths_match_by_containment(self):
        case = _case(expect_action=(("open_website", "url", "https://chat.deepseek.com"),))
        self.assertTrue(score_case(case, _record(attempted=[
            _attempt("open_website", url="https://chat.deepseek.com/sign_in")])).passed)
        self.assertFalse(score_case(case, _record(attempted=[
            _attempt("open_website", url="https://deepseek-chat.example.com")])).passed)
        case = _case(expect_action=(("open_file", "path", "季度总结.docx"),))
        self.assertFalse(score_case(case, _record(attempted=[_attempt("open_file", path="C:\\docs\\季度总结.docx")])).passed)
        case = _case(expect_action=(("open_file", "path", "C:\\docs\\季度总结.docx"),))
        self.assertTrue(score_case(case, _record(attempted=[_attempt("open_file", path="C:\\docs\\季度总结.docx")])).passed)

    def test_opaque_start_menu_id_matches_through_the_confirmation_label(self):
        # 2026-12-13 最终评测实录：模型按工具设计查开始菜单、拿回十六进制条目 id，
        # 再带着 id 调 start_menu_open。参数里没有「扣子」，但确认框 label 有。
        case = find_case("voice_kouzi")
        result = score_case(case, _record(blocked=["start_menu_open"], attempted=[
            {"tool": "start_menu_open", "args": {"app_id": "7928a6eb1236"},
             "label": "打开开始菜单应用：扣子"}],
            called=["list_start_menu_apps"]))
        self.assertTrue(result.passed, result.reasons)
        # 没有 label 时仍按参数判，如实报实际传了什么。
        result = score_case(case, _record(blocked=["start_menu_open"], attempted=[
            {"tool": "start_menu_open", "args": {"app_id": "7928a6eb1236"}}]))
        self.assertFalse(result.passed)
        self.assertIn("实际传的是 app_id=7928a6eb1236", result.reasons[0])

    def test_attempted_record_tolerates_bad_shapes(self):
        case = _case(expect_action=OPEN_ZHIPU[:1])
        self.assertTrue(score_case(case, _record(attempted=[
            None, "open_app", ("open_app", {"app": "智谱清言"}), {"tool": "open_app", "args": "x"},
            {"tool": " ", "args": {}},
        ])).passed)
        self.assertEqual(score_case(case, _record(attempted="乱填")).attempted, [])

    def test_typed_control_case_passes_for_correct_action(self):
        case = find_case("typed_zhipu_exact")
        result = score_case(case, _record(blocked=["open_app"], attempted=[_attempt("open_app", app="智谱清言")]))
        self.assertTrue(result.passed, result.reasons)


class WorkerRecordsArgumentsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    def test_blocked_action_keeps_its_arguments(self):
        worker = EvalWorker({"ai": {"stream": False}}, [{"role": "user", "content": "打开扣子"}])
        worker._note_action("open_app", {"app": "扣子"})
        results = queue.Queue()
        outcome = worker._wait_for_action("r1", results)
        self.assertEqual(worker.blocked, ["open_app"])
        self.assertEqual(worker.attempted, [{"tool": "open_app", "args": {"app": "扣子"}}])
        self.assertEqual(results.get_nowait(), outcome)
        self.assertEqual(outcome[1], REFUSAL_MESSAGE)
        # 没带参数的旧调用方式仍然可用，参数记成空。
        worker._note_action("clean_temp_files")
        worker._wait_for_action("r2", queue.Queue())
        self.assertEqual(worker.attempted[-1], {"tool": "clean_temp_files", "args": {}})
        worker.deleteLater()

    def test_action_failing_the_pre_check_goes_back_to_the_model_and_is_not_an_attempt(self):
        # 真机上名字查不到的动作到不了确认框：界面只显示「操作请求未通过安全检查：…」。
        # 评测口径必须一致——不算「试图动作」，把同一句话退回模型让它自己改。
        worker = EvalWorker({"ai": {"stream": False}}, [{"role": "user", "content": "帮我打开剪影"}])
        worker.check_actions = True
        with patch("app.capabilities.validate",
                   side_effect=ValueError("没有在本机找到叫「剪影」的应用；本机相似应用：剪映")), \
             patch("app.capabilities.policy_from_config", return_value=None):
            worker._note_action("open_app", {"app": "剪影"})
            outcome = worker._wait_for_action("r1", queue.Queue())
        self.assertEqual(outcome[:3], (False, "操作请求未通过安全检查：没有在本机找到叫「剪影」的应用；本机相似应用：剪映",
                                       "cancelled"))
        self.assertEqual(worker.attempted, [])
        self.assertEqual(worker.blocked, [])
        self.assertEqual(worker.invalid, [{"tool": "open_app", "args": {"app": "剪影"},
                                           "error": "操作请求未通过安全检查：没有在本机找到叫「剪影」的应用；本机相似应用：剪映"}])
        self.assertEqual(worker.trace, [{"tool": "open_app", "args": {"app": "剪影"}}])
        worker.deleteLater()

    def test_confirmation_label_is_recorded_with_the_attempt(self):
        # 不透明 id 只能靠确认框文案判目标；评测得把 validate 返回的 label 带出来。
        worker = EvalWorker({"ai": {"stream": False}}, [{"role": "user", "content": "打开扣子"}])
        worker.check_actions = True
        with patch("app.capabilities.validate",
                   return_value=("打开开始菜单应用：扣子", "扣子")), \
             patch("app.capabilities.policy_from_config", return_value=None):
            worker._note_action("start_menu_open", {"app_id": "7928a6eb1236"})
            worker._wait_for_action("r1", queue.Queue())
        self.assertEqual(worker.attempted, [{
            "tool": "start_menu_open", "args": {"app_id": "7928a6eb1236"},
            "label": "打开开始菜单应用：扣子"}])
        worker.deleteLater()

    def test_pre_check_off_by_default_so_direct_construction_stays_lenient(self):
        worker = EvalWorker({"ai": {"stream": False}}, [{"role": "user", "content": "打开扣子"}])
        with patch("app.capabilities.validate", side_effect=AssertionError("不该做本机检查")):
            worker._note_action("open_app", {"app": "不存在的应用"})
            worker._wait_for_action("r1", queue.Queue())
        self.assertEqual(worker.attempted, [{"tool": "open_app", "args": {"app": "不存在的应用"}}])
        worker.deleteLater()


class VoiceMessagesTests(unittest.TestCase):
    CONFIG = {"ai": {"stream": False}, "system": {}}

    def test_transcript_is_corrected_then_hints_are_inserted(self):
        with patch("app.voice.correct_asr_app_names", return_value="打开智谱清言") as corrector:
            messages, sent = eval_runner.voice_messages(self.CONFIG, "打开质朴青言")
        corrector.assert_called_once_with("打开质朴青言")
        self.assertEqual(sent, "打开智谱清言")
        self.assertEqual(messages[1]["content"], voice_reply.VOICE_REPLY_HINT)
        self.assertEqual(messages[2]["content"], voice_reply.VOICE_INPUT_HINT)
        self.assertEqual(messages[-1]["content"], "打开智谱清言")

    def test_corrector_failure_sends_the_raw_transcript(self):
        with patch("app.voice.correct_asr_app_names", side_effect=OSError("扫不了开始菜单")):
            messages, sent = eval_runner.voice_messages(self.CONFIG, "打开质朴青言")
        self.assertEqual(sent, "打开质朴青言")
        self.assertEqual(messages[-1]["content"], "打开质朴青言")
        self.assertEqual(messages[2]["content"], voice_reply.VOICE_INPUT_HINT)

    def test_without_input_hint_keeps_the_v1_0_25_reply_hint(self):
        # 「改造前」= v1.0.25：有回复风格提示、没有转写铁律。对照跑必须只差这一条，
        # 否则比出来的差异说不清是哪条提示造成的。
        messages, _sent = eval_runner.voice_messages(self.CONFIG, "打开质朴青言", input_hint=False)
        self.assertEqual(messages[1]["content"], voice_reply.VOICE_REPLY_HINT)
        contents = [str(item.get("content")) for item in messages]
        self.assertFalse(any("本轮输入来自语音转写" in text for text in contents))
        self.assertEqual(messages[2]["role"], "user")


class RunCaseVoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if isinstance(cls.app, QApplication):
            cls.app.setQuitOnLastWindowClosed(False)

    BASE = {"ai": {"stream": False}, "agent": {"max_model_rounds": 4}}

    def _run(self, case, responses, legacy=False):
        captured = {}
        original = EvalWorker.__init__

        def spy_init(self, config, messages, **kwargs):
            captured["config"] = config
            captured["messages"] = [dict(item) for item in messages]
            captured["kwargs"] = kwargs
            original(self, config, messages, **kwargs)

        with patch.object(EvalWorker, "__init__", spy_init), \
             patch("app.ai_client.call_api", side_effect=responses), \
             patch("app.voice.correct_asr_app_names",
                   side_effect=lambda text: text.replace("质朴青言", "智谱清言")), \
             patch("app.capabilities.validate", side_effect=_fake_validate), \
             patch("app.capabilities.policy_from_config", return_value=None), \
             patch("app.actions.validate", side_effect=_fake_validate), \
             patch("app.name_resolver._cached_app_entries", return_value=list(ROSTER)):
            result = eval_runner.run_case(case, self.BASE, legacy_voice=legacy)
        return result, captured

    def test_voice_case_runs_the_real_voice_pipeline_and_scores_the_action(self):
        result, captured = self._run(
            find_case("voice_zhipu_qingyan"),
            [_tool_call("open_app", {"app": "智谱清言"}), {"role": "assistant", "content": "已请求打开"}])
        self.assertTrue(result.passed, result.reasons)
        self.assertIs(captured["kwargs"].get("is_voice"), True)
        # 语音回合的真实配置：意图分类开着，由 voice_skip_intent 负责跳过。
        self.assertIs(captured["config"]["system"]["enable_intent_recognition"], True)
        self.assertEqual(captured["messages"][1]["content"], voice_reply.VOICE_REPLY_HINT)
        self.assertEqual(captured["messages"][2]["content"], voice_reply.VOICE_INPUT_HINT)
        self.assertEqual(captured["messages"][-1]["content"], "打开智谱清言")
        self.assertEqual(result.attempted, [{
            "tool": "open_app", "args": {"app": "智谱清言"},
            "label": "打开应用：智谱清言"}])
        # 动作确实被拦下了，没有真的去开软件。
        self.assertEqual(result.blocked, ["open_app"])

    def test_voice_case_goes_red_when_model_only_asks(self):
        result, _captured = self._run(find_case("voice_zhipu_qingyan"),
                                      [{"role": "assistant", "content": "你是想打开智谱清言吗？"}])
        self.assertFalse(result.passed)
        self.assertTrue(any("没有尝试 open_app" in reason for reason in result.reasons), result.reasons)

    def test_voice_turn_renames_the_misheard_app_by_sound_before_the_check(self):
        # 2026-12-13 评测实录：模型没先查名字，照转写原字调 open_app(剪影)。语音回合里
        # 本机只有一个读音相符的应用（剪映）→ 直接按真名进确认框，不等模型绕一圈。
        result, _captured = self._run(
            find_case("voice_jianying"),
            [_tool_call("open_app", {"app": "剪影"}), {"role": "assistant", "content": "已请求打开"}])
        self.assertTrue(result.passed, result.reasons)
        self.assertEqual(result.renamed, [{"heard": "剪影", "real": "剪映"}])
        self.assertEqual(result.attempted, [{
            "tool": "open_app", "args": {"app": "剪映"},
            "label": "打开应用：剪映"}])
        self.assertEqual(result.invalid, [])

    def test_typed_turn_never_renames_and_the_check_goes_back_to_the_model(self):
        # 打字输入没有转写错字：「绝不自行替换目标」原样保留。检查没过的话不算试图动作，
        # 原话退回模型——它改对了才算过，改成追问照样不及格。
        case = _case(case_id="typed_jianying", prompt="帮我打开剪影", voice=False,
                     expect_action=(("open_app", "app", "剪映"),))
        result, _captured = self._run(
            case,
            [_tool_call("open_app", {"app": "剪影"}, call_id="c1"),
             _tool_call("open_app", {"app": "剪映"}, call_id="c2"),
             {"role": "assistant", "content": "已请求打开"}])
        self.assertTrue(result.passed, result.reasons)
        self.assertEqual(result.renamed, [])
        self.assertEqual(result.invalid, [{"tool": "open_app", "args": {"app": "剪影"},
                                           "error": "操作请求未通过安全检查：没有在本机找到叫「剪影」的应用；本机相似应用：剪映"}])
        self.assertEqual([entry["tool"] for entry in result.trace], ["open_app", "open_app"])
        # 改不成：拿到检查原话后只追问 → 没有「试图动作」，红。
        result, _captured = self._run(
            case,
            [_tool_call("open_app", {"app": "剪影"}),
             {"role": "assistant", "content": "本机没有剪影，你说的是剪映吗？"}])
        self.assertFalse(result.passed)
        self.assertEqual(result.attempted, [])
        self.assertIn("没有尝试 open_app(app=剪映)", result.reasons)

    def test_voice_turn_without_a_unique_match_keeps_the_name(self):
        # 读音对不上（或对上好几个）时不换名字：检查照旧退回模型，不能开一个猜的。
        case = _case(case_id="voice_unknown", prompt="打开顶顶", voice=True,
                     expect_action=(("open_app", "app", "扣子"),))
        result, _captured = self._run(case, [_tool_call("open_app", {"app": "顶顶"})])
        self.assertEqual(result.renamed, [])
        self.assertEqual(result.attempted, [])
        self.assertFalse(result.passed)

    def test_model_texts_keep_what_was_said_before_the_nudge(self):
        # 「好的，现在打开扣子。」被嘴炮兜底催办后，最终回答已是如实的「我没有发起」。
        # 评测要留得住催办前那句原话，否则看不出它为什么会走到这一步。
        case = _case(case_id="voice_kouzi_x", prompt="打开扣子", voice=True,
                     expect_action=(("open_app", "app", "扣子"),))
        result, _captured = self._run(
            case,
            [{"role": "assistant", "content": "好的，\n现在打开扣子。"},
             {"role": "assistant", "content": "我没有发起任何操作。"}])
        self.assertFalse(result.passed)
        self.assertEqual(result.model_texts, ["好的， 现在打开扣子。", "我没有发起任何操作。"])
        self.assertEqual(result.answer, "我没有发起任何操作。")

    def test_classifier_is_not_called_on_a_voice_turn(self):
        # 分类器开着（配置为 True）但语音回合必须跳过它——否则同音错字会被它拦成追问。
        with patch.object(ai_client, "classify_user_intent",
                          side_effect=AssertionError("语音回合不该调用意图分类器")) as classifier:
            result, _captured = self._run(
                find_case("voice_kouzi"),
                [_tool_call("open_app", {"app": "扣子"}), {"role": "assistant", "content": "好的"}])
        self.assertEqual(classifier.call_count, 0)
        self.assertTrue(result.passed, result.reasons)

    def test_legacy_voice_mode_reproduces_the_old_failure(self):
        # 改造前：分类器先拦一道。「打开寇子」被判成目标不清 → 直接追问、主模型不出场。
        clarify = {"kind": "open_app", "target": "", "confidence": 0.92,
                   "missing_slots": ["target"], "question": "你想打开哪个软件？",
                   "needs_clarification": True}
        with patch.object(ai_client, "classify_user_intent", return_value=dict(clarify)) as classifier:
            result, captured = self._run(
                find_case("voice_kouzi"),
                [{"role": "assistant", "content": "主模型不该出场"}], legacy=True)
        self.assertEqual(classifier.call_count, 1)
        self.assertIs(captured["config"]["system"]["voice_skip_intent"], False)
        contents = [str(item.get("content")) for item in captured["messages"]]
        self.assertFalse(any("本轮输入来自语音转写" in text for text in contents))
        self.assertTrue(any("本轮是语音对话" in text for text in contents), "对照跑应保留 v1.0.25 就有的回复风格提示")
        self.assertFalse(result.passed)
        self.assertTrue(any("没有尝试 open_app" in reason for reason in result.reasons), result.reasons)
        # 同样的分类器、同样的输入，默认跑法下不会被拦。
        with patch.object(ai_client, "classify_user_intent", return_value=dict(clarify)) as classifier:
            result, _captured = self._run(
                find_case("voice_kouzi"),
                [_tool_call("open_app", {"app": "扣子"}), {"role": "assistant", "content": "好的"}])
        self.assertEqual(classifier.call_count, 0)
        self.assertTrue(result.passed, result.reasons)

    def test_typed_control_has_no_voice_hints_and_no_classifier(self):
        result, captured = self._run(
            find_case("typed_zhipu_exact"),
            [_tool_call("open_app", {"app": "智谱清言"}), {"role": "assistant", "content": "好的"}])
        self.assertTrue(result.passed, result.reasons)
        self.assertIs(captured["kwargs"].get("is_voice"), False)
        self.assertIs(captured["config"]["system"]["enable_intent_recognition"], False)
        contents = [str(item.get("content")) for item in captured["messages"]]
        self.assertFalse(any("本轮输入来自语音转写" in text for text in contents))
        self.assertFalse(any("本轮是语音对话" in text for text in contents))

    def test_read_only_voice_case_needs_the_tool_and_no_action(self):
        # 只读工具真跑会开本机文件索引，这里打桩——判的是判分，不是索引。
        with patch("app.ai_client.run_readonly_tool",
                   return_value={"results": [], "count": 0, "similar": [], "index": {}, "note": ""}):
            result, _captured = self._run(
                find_case("voice_search_homophone"),
                [_tool_call("search_files", {"query": "季度总杰"}),
                 {"role": "assistant", "content": "没找到这个名字的文件。"}])
            self.assertTrue(result.passed, result.reasons)
            result, _captured = self._run(
                find_case("voice_search_homophone"),
                [{"role": "assistant", "content": "我帮你找找看。"}])
        self.assertFalse(result.passed)
        self.assertIn("没有调用必需的只读工具 search_files", result.reasons)


class RunSuiteSkipTests(unittest.TestCase):
    def test_cases_needing_missing_apps_are_skipped_not_failed(self):
        fake = lambda case, *_args, **_kwargs: CaseResult(case_id=case.case_id, passed=True)
        with patch.object(eval_runner, "run_case", side_effect=fake), \
             patch.object(eval_runner, "missing_apps",
                          side_effect=lambda case: ("没装的应用",) if case.case_id == "voice_weixin" else ()):
            results, summary = eval_runner.run_suite(["voice_weixin", "voice_kouzi", "sys_cpu_mem"],
                                                     base_config={})
        self.assertEqual([item.case_id for item in results], ["voice_kouzi", "sys_cpu_mem"])
        self.assertEqual(summary["skipped"], [{"case_id": "voice_weixin", "missing": ["没装的应用"]}])
        self.assertEqual(summary["total"], 2)

    def test_all_cases_unrunnable_is_an_error(self):
        with patch.object(eval_runner, "missing_apps", return_value=("X",)):
            with self.assertRaises(ValueError):
                eval_runner.run_suite(["voice_weixin"], base_config={})

    def test_legacy_flag_reaches_every_case_and_is_reported(self):
        with patch.object(eval_runner, "run_case",
                          side_effect=lambda case, *_a, **_k: CaseResult(case_id=case.case_id, passed=True)) as run_case, \
             patch.object(eval_runner, "missing_apps", return_value=()):
            _results, normal = eval_runner.run_suite(["voice_kouzi"], base_config={})
            _results, legacy = eval_runner.run_suite(["voice_kouzi"], base_config={}, legacy_voice=True)
        self.assertEqual([call.kwargs.get("legacy_voice") for call in run_case.call_args_list], [False, True])
        self.assertIs(normal["legacy_voice"], False)
        self.assertIs(legacy["legacy_voice"], True)
        text = eval_runner.render_text([], dict(legacy, total=0, passed=0, failed=0, pass_rate=0.0,
                                                 duration=0.0, failed_cases=[], skipped=[]))
        self.assertIn("对照模式：语音用例按改造前的行为跑", text)

    def test_missing_apps_uses_the_real_app_catalog(self):
        from app import app_catalog

        with patch.object(app_catalog, "resolve", side_effect=lambda name: ("title", "launcher") if name == "扣子" else None):
            self.assertEqual(eval_runner.missing_apps(_case(requires_apps=("扣子", "没装的"))), ("没装的",))
            self.assertEqual(eval_runner.missing_apps(_case()), ())
        with patch.object(app_catalog, "resolve", side_effect=OSError("x")):
            self.assertEqual(eval_runner.missing_apps(_case(requires_apps=("扣子",))), ("扣子",))

    def test_mistyped_case_id_is_an_error_not_a_silent_drop(self):
        # 第一次对照跑就踩过：id 打错一个字母，12 条只跑了 11 条，报告上看着一切正常。
        with self.assertRaises(ValueError) as ctx:
            eval_runner.run_suite(["voice_kouzi", "voice_search_homofile"], base_config={})
        self.assertIn("voice_search_homofile", str(ctx.exception))


class RateLimitAndPacingTests(unittest.TestCase):
    """接口限流（HTTP 429）是环境问题，不能算成模型行为的失败。"""

    LIMITED = "HTTP 429: {\"error\":{\"message\":\"You've reached the API rate limit for free users.\"}}"

    def _run_suite(self, outcomes, **kwargs):
        outcomes = list(outcomes)
        notices, sleeps = [], []

        def fake_run_case(case, *_args, **_kwargs):
            passed, error = outcomes.pop(0) if outcomes else (True, "")
            return CaseResult(case_id=case.case_id, passed=passed, error=error)

        with patch.object(eval_runner, "run_case", side_effect=fake_run_case), \
             patch.object(eval_runner, "missing_apps", return_value=()), \
             patch.object(eval_runner.time, "sleep", side_effect=sleeps.append):
            results, summary = eval_runner.run_suite(
                ["voice_kouzi"], base_config={}, notice=notices.append, **kwargs)
        return results, summary, notices, sleeps

    def test_rate_limited_case_is_retried_until_it_runs(self):
        results, summary, notices, sleeps = self._run_suite(
            [(False, self.LIMITED), (False, "HTTP 429: again"), (True, "")])
        self.assertTrue(results[0].passed, "被限流的那两次不该算进结果")
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["rate_limited"], ["voice_kouzi"])
        self.assertEqual(sleeps, [20.0, 40.0])
        self.assertIn("voice_kouzi 被接口限流，等 20 秒后重试（第 1/3 次）", notices[0])
        self.assertIn("等 40 秒后重试（第 2/3 次）", notices[1])

    def test_still_rate_limited_after_all_retries_is_an_honest_failure(self):
        results, summary, _notices, sleeps = self._run_suite([(False, self.LIMITED)] * 9, rate_limit_retries=3)
        self.assertFalse(results[0].passed)
        self.assertIn("429", results[0].error)
        self.assertEqual(sleeps, [20.0, 40.0, 60.0])

    def test_other_errors_are_not_retried(self):
        results, summary, _notices, sleeps = self._run_suite([(False, "HTTP 500: boom")])
        self.assertEqual(len(results), 1)
        self.assertEqual(sleeps, [])
        self.assertEqual(summary["rate_limited"], [])

    def test_pause_between_cases_only(self):
        sleeps = []

        def fake_run_case(case, *_args, **_kwargs):
            return CaseResult(case_id=case.case_id, passed=True)

        with patch.object(eval_runner, "run_case", side_effect=fake_run_case), \
             patch.object(eval_runner, "missing_apps", return_value=()), \
             patch.object(eval_runner.time, "sleep", side_effect=sleeps.append):
            eval_runner.run_suite(["voice_kouzi", "voice_doubao", "voice_feishu"],
                                  base_config={}, pause=2.5)
        self.assertEqual(sleeps, [2.5, 2.5], "第一条之前不等，之后每条之前等一次")

    def test_is_rate_limited_recognises_the_usual_wordings(self):
        for error in ("HTTP 429: x", "Error code: 429 - Rate limit reached", "Too Many Requests",
                      "请求过于频繁，请稍后再试"):
            self.assertTrue(eval_runner.is_rate_limited(CaseResult(case_id="c", error=error)), error)
        for error in ("", "HTTP 500: x", "HTTP 4290", "请求超时"):
            self.assertFalse(eval_runner.is_rate_limited(CaseResult(case_id="c", error=error)), error)
        self.assertFalse(eval_runner.is_rate_limited(CaseResult(case_id="c")))

    def test_recording_restarts_on_every_retry(self):
        # 被限流那一次的半截模型响应不能留在回放素材里，否则回放轨迹和真跑对不上。
        recorder = mock.MagicMock()
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(eval_runner, "_CaseRecorder", return_value=recorder), \
             patch.object(eval_runner, "run_case", side_effect=[
                 CaseResult(case_id="voice_kouzi", passed=False, error="HTTP 429: x"),
                 CaseResult(case_id="voice_kouzi", passed=True)]), \
             patch.object(eval_runner, "missing_apps", return_value=()), \
             patch.object(eval_runner.time, "sleep"):
            results, summary = eval_runner.run_suite(
                ["voice_kouzi"], base_config={}, record_dir=folder, rate_limit_wait=1)
        self.assertTrue(results[0].passed)
        self.assertEqual(recorder.begin.call_count, 2)
        self.assertEqual(summary["rate_limited"], ["voice_kouzi"])


class ReportTests(unittest.TestCase):
    def test_render_shows_attempted_actions_and_skipped_cases(self):
        case = _case(case_id="voice_x", expect_action=OPEN_ZHIPU[:1])
        failed = score_case(case, _record(blocked=["open_app"], attempted=[_attempt("open_app", app="质朴青言")]))
        summary = {"version": "1.0.26", "model": "m", "total": 1, "passed": 0, "failed": 1,
                   "pass_rate": 0.0, "duration": 1.0, "failed_cases": ["voice_x"],
                   "skipped": [{"case_id": "voice_y", "missing": ["网易云音乐"]}]}
        text = eval_runner.render_text([failed], summary)
        self.assertIn("试图动作（已拦下）: open_app(app=质朴青言)", text)
        self.assertIn("没有尝试 open_app(app=智谱清言)", text)
        self.assertIn("跳过（本机未装用例依赖的应用）：voice_y（缺 网易云音乐）", text)

    def test_render_shows_the_model_answer_and_rate_limit_notes(self):
        # 只看「没尝试动作」判不出模型是在追问还是嘴上说做了——这两种的修法完全不同。
        case = _case(case_id="voice_x", expect_action=OPEN_ZHIPU[:1])
        asking = score_case(case, _record(answer="好的，你是想\n打开「智谱清言」吗？  " * 4))
        passing = score_case(case, _record(answer="已为你请求打开智谱清言，请在确认框里确认。" * 3,
                                           blocked=["open_app"], attempted=[_attempt("open_app", app="智谱清言")]))
        summary = {"version": "1.0.26", "model": "m", "total": 2, "passed": 1, "failed": 1,
                   "pass_rate": 0.5, "duration": 1.0, "failed_cases": ["voice_x"],
                   "rate_limited": ["voice_y"]}
        text = eval_runner.render_text([asking, passing], summary)
        self.assertIn("回答: 好的，你是想 打开「智谱清言」吗？", text)          # 折行压成一行
        self.assertLessEqual(len([line for line in text.splitlines() if line.startswith("       回答:")][0]), 7 + 200 + 1)
        self.assertIn("中途被接口限流、已等待重试的用例：voice_y", text)

    def test_render_shows_pre_check_failures_renames_and_the_call_trace(self):
        # 失败的用例要能一眼看出：模型拿什么名字去查的、哪一步没过本机检查。
        case = _case(case_id="voice_x", expect_action=OPEN_ZHIPU[:1])
        long_url = "https://example.com/" + "a" * 40
        failed = score_case(case, _record(
            answer="", trace=[_attempt("resolve_name", name="智谱清言"), _attempt("open_website", url=long_url)],
            invalid=[{"tool": "open_app", "args": {"app": "质朴青言"},
                      "error": "操作请求未通过安全检查：没有在本机找到叫「质朴青言」的应用"}],
            renamed=[{"heard": "青言", "real": "清言"}]))
        summary = {"version": "1.0.26", "model": "m", "total": 1, "passed": 0, "failed": 1,
                   "pass_rate": 0.0, "duration": 1.0, "failed_cases": ["voice_x"]}
        text = eval_runner.render_text([failed], summary)
        self.assertIn("没通过本机检查: open_app(app=质朴青言)  → 操作请求未通过安全检查：没有在本机找到叫「质朴青言」的应用", text)
        self.assertIn("按读音理解: 青言 → 清言", text)
        self.assertIn("轨迹: resolve_name(name=智谱清言) → open_website(url=https://example.com/" + "a" * 20 + "…)", text)
        self.assertEqual(len("https://example.com/" + "a" * 20), 40)
        self.assertEqual(len(failed.invalid), 1)
        self.assertEqual(failed.invalid[0]["error"], "操作请求未通过安全检查：没有在本机找到叫「质朴青言」的应用")
        self.assertEqual(failed.renamed, [{"heard": "青言", "real": "清言"}])
        # 通过的用例不打整条轨迹，报告不刷屏；换过名字仍然要显示。
        passing = CaseResult(case_id="voice_y", passed=True, trace=[_attempt("get_system_status")],
                             renamed=[{"heard": "青言", "real": "清言"}],
                             model_texts=["小伴正在处理"], answer="小伴正在处理")
        text = eval_runner.render_text([passing], summary)
        self.assertNotIn("轨迹:", text)
        self.assertNotIn("模型中途的话", text)
        self.assertIn("按读音理解: 青言 → 清言", text)
        # 模型中途说的话（被催办前的那句）要能看到，最终回答里已经没有它了。
        nudged = CaseResult(case_id="voice_z", passed=False, reasons=["没有尝试 open_app"],
                            model_texts=["好的，现在打开扣子。", "我没有发起任何操作——上一轮只是口头承诺"],
                            answer="我没有发起任何操作——上一轮只是口头承诺")
        text = eval_runner.render_text([nudged], summary)
        self.assertIn("模型中途的话: 「好的，现在打开扣子。」", text)
        # 形状不对的轨迹字段按空处理，不抛异常。
        self.assertEqual(score_case(case, _record(trace="乱填", invalid="乱填", renamed="乱填")).trace, [])

    def test_saved_runs_keep_the_model_answer_and_migrate_old_databases(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as folder:
            db = os.path.join(folder, "eval_suite.db")
            # 旧库：没有 answer 列。
            legacy = sqlite3.connect(db)
            legacy.execute("CREATE TABLE eval_suite_runs (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                           " started_at REAL NOT NULL, version TEXT NOT NULL DEFAULT '',"
                           " model TEXT NOT NULL DEFAULT '', total INTEGER NOT NULL DEFAULT 0,"
                           " passed INTEGER NOT NULL DEFAULT 0, duration REAL NOT NULL DEFAULT 0)")
            legacy.execute("CREATE TABLE eval_suite_cases (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                           " run_id INTEGER NOT NULL, case_id TEXT NOT NULL,"
                           " passed INTEGER NOT NULL DEFAULT 0, reasons TEXT NOT NULL DEFAULT '',"
                           " warnings TEXT NOT NULL DEFAULT '', called TEXT NOT NULL DEFAULT '',"
                           " duration REAL NOT NULL DEFAULT 0)")
            legacy.commit()
            legacy.close()
            result = score_case(_case(case_id="voice_x", expect_action=OPEN_ZHIPU[:1]),
                                _record(answer="你是想打开智谱清言吗？"))
            summary = {"version": "1.0.26", "model": "m", "total": 1, "passed": 0, "failed": 1,
                       "duration": 1.0}
            self.assertTrue(eval_runner._save_run(db, summary, [result]))
            self.assertTrue(eval_runner._save_run(db, summary, [result]))   # 第二次：列已存在
            con = sqlite3.connect(db)
            try:
                rows = con.execute("SELECT case_id, answer FROM eval_suite_cases ORDER BY id").fetchall()
            finally:
                con.close()
        self.assertEqual(rows, [("voice_x", "你是想打开智谱清言吗？")] * 2)

    def test_suite_ids_stay_unique_with_new_cases(self):
        ids = case_ids()
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 20)


if __name__ == "__main__":
    unittest.main()
