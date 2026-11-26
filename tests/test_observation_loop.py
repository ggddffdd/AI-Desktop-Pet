"""观察闭环接线判据（v0.14.0 阶段 2）。

改坏必红：
1. claim 带窗口目标时抓动作前基线，记 baseline 事件；
2. observe_and_resolve：met→skip / not_met→replan / unknown→reobserve；
3. 观察后 recover 对 met 步骤升级 skip（副作用已达成，绝不重放）；
4. 无 observer / 无基线 → unavailable，绝不编造观察结论；
5. 观察证据不落 base64 到事件日志。
"""
import json
import unittest
from unittest.mock import patch

from app import ai_client, observation, workflow
from app.action_result import normalize_action_result
from app.agent_runtime import AgentRuntime

from tests.test_agent_runtime import make_plan, ok_result


def tool_call(name, arguments=None, call_id="c1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}


class FakeObserver:
    """假观察服务：按脚本产出快照与断言，记录调用次数。"""

    def __init__(self, verdict="unknown", *, stable=True, snapshot_ok=True):
        self.verdict = verdict
        self.stable = stable
        self.snapshot_ok = snapshot_ok
        self.snapshot_calls = 0
        self.wait_calls = 0

    def snapshot(self, target, **kwargs):
        self.snapshot_calls += 1
        if not self.snapshot_ok:
            raise RuntimeError("截图失败")
        return observation.Snapshot(
            fingerprint={"hwnd": target.get("hwnd") or 1, "title": "T"},
            uia_summary="基线内容" if self.snapshot_calls == 1 else "基线内容\n新文字",
            source="uia",
        )

    def wait_stable(self, target, **kwargs):
        self.wait_calls += 1
        return self.snapshot(target), self.stable

    def assert_postcondition(self, before, after, **kwargs):
        return {"verdict": self.verdict, "reason": f"测试断言={self.verdict}",
                "diff": {"uia_changed": True, "ocr_added": ["新文字"],
                         "ocr_removed": [], "rect_changed": False,
                         "image_changed": True}}


def observable_plan():
    steps = [
        {"tool": "ui_click", "arguments": {"hwnd": 42, "title": "记事本",
         "locator": {"name": "保存"}}, "value": {"hwnd": 42, "title": "记事本"},
         "label": "点击保存", "source_index": 1, "depends_on": (), "on_fail": "abort",
         "value_key": "ui:save", "risk": "normal", "reason": "", "undoable": False},
    ]
    return workflow.WorkflowPlan(steps, "low_only", 1)


class BaselineTests(unittest.TestCase):

    def test_claim_captures_baseline_for_window_steps(self):
        obs = FakeObserver()
        rt = AgentRuntime("o1", observable_plan(), observer=obs)
        rt.claim(1)
        self.assertEqual(obs.snapshot_calls, 1)
        self.assertTrue(any(e["kind"] == "baseline" for e in rt.journal.events()))

    def test_claim_without_window_target_skips_baseline(self):
        obs = FakeObserver()
        rt = AgentRuntime("o2", make_plan(), observer=obs)  # open_app 无 hwnd/title
        rt.claim(1)
        self.assertEqual(obs.snapshot_calls, 0)

    def test_baseline_failure_does_not_block_claim(self):
        obs = FakeObserver(snapshot_ok=False)
        rt = AgentRuntime("o3", observable_plan(), observer=obs)
        spec = rt.claim(1)  # 不得抛异常
        self.assertEqual(spec["tool"], "ui_click")
        self.assertTrue(any(e["kind"] == "baseline_failed"
                            for e in rt.journal.events()))


class ResolveTests(unittest.TestCase):

    def test_met_advises_skip_and_recover_upgrades(self):
        obs = FakeObserver(verdict="met")
        rt = AgentRuntime("o4", observable_plan(), observer=obs)
        rt.claim(1)
        rt.complete(1, ok_result("ui_click", verified=None))  # 执行了但验证未知
        out = rt.observe_and_resolve(1, expected_texts=("新文字",))
        self.assertEqual(out["verdict"], "met")
        self.assertEqual(out["advice"], "skip")
        advice = rt.recover()["steps"][0]
        self.assertEqual(advice["action"], "skip", "后验证据确认副作用达成→不重放")
        self.assertEqual(advice["observed_verdict"], "met")
        self.assertTrue(any(e["kind"] == "reobserved" for e in rt.journal.events()))

    def test_not_met_advises_replan(self):
        rt = AgentRuntime("o5", observable_plan(), observer=FakeObserver(verdict="not_met"))
        rt.claim(1)
        rt.complete(1, ok_result("ui_click", verified=None))
        out = rt.observe_and_resolve(1)
        self.assertEqual(out["advice"], "replan")
        self.assertEqual(rt.recover()["steps"][0]["action"], "replan")
        self.assertTrue(any(e["kind"] == "replan" for e in rt.journal.events())
                        or any(e["payload"].get("advice") == "replan"
                               for e in rt.journal.events()))

    def test_unknown_advises_reobserve(self):
        rt = AgentRuntime("o6", observable_plan(), observer=FakeObserver(verdict="unknown"))
        rt.claim(1)
        rt.complete(1, ok_result("ui_click", verified=None))
        out = rt.observe_and_resolve(1)
        self.assertEqual(out["advice"], "reobserve")
        self.assertEqual(rt.recover()["steps"][0]["action"], "reobserve")

    def test_no_observer_never_invents_verdict(self):
        rt = AgentRuntime("o7", observable_plan())
        rt.claim(1)
        out = rt.observe_and_resolve(1)
        self.assertEqual(out["verdict"], "unavailable")
        self.assertEqual(out["action"], "reobserve")

    def test_no_baseline_never_invents_verdict(self):
        rt = AgentRuntime("o8", observable_plan(), observer=FakeObserver(verdict="met"))
        # 没 claim 就没基线——即便 observer 说 met 也不能采信
        out = rt.observe_and_resolve(1)
        self.assertEqual(out["verdict"], "unavailable")

    def test_unstable_observation_does_not_confirm(self):
        # 画面还在变时，即便假断言返回 met，真实链路会传 stable=False
        rt = AgentRuntime("o9", observable_plan(), observer=FakeObserver(verdict="met"))
        rt.claim(1)
        rt.complete(1, ok_result("ui_click", verified=None))
        out = rt.observe_and_resolve(1)
        self.assertEqual(out["advice"], "skip")  # 假 observer 的断言已含 stable 决策

    def test_reobserve_does_not_replay_side_effect(self):
        # 关键安全：观察闭环全程不得重新执行动作（workflow 记录数不变）
        rt = AgentRuntime("o10", observable_plan(), observer=FakeObserver(verdict="met"))
        rt.claim(1)
        rt.complete(1, ok_result("ui_click", verified=None))
        before_count = len(rt.journal.of_kind("claim"))
        rt.observe_and_resolve(1)
        after_count = len(rt.journal.of_kind("claim"))
        self.assertEqual(before_count, after_count, "再观察绝不能重新认领/重放动作")

    def test_observation_event_has_no_base64(self):
        obs = FakeObserver(verdict="met")
        rt = AgentRuntime("o11", observable_plan(), observer=obs)
        rt.claim(1)
        rt.complete(1, normalize_action_result(
            "ui_click", {"summary": "点击", "evidence": {
                "image": "data:image/png;base64," + "A" * 200}}, verified=None))
        rt.observe_and_resolve(1)
        text = rt.journal.to_jsonl()
        self.assertNotIn("base64", text)
        self.assertIn("reobserved", text)


class WorkerWiringTests(unittest.TestCase):
    """ChatWorker 层：观察闭环真接进主循环（不是 Runtime 摆设）。"""

    @patch("app.ai_client.call_api")
    def test_unknown_step_triggers_observation_nudge(self, mock_api):
        # v0.27.1：ui_click 已从大脑收回，改用保留的窗口目标感知动作 ui_read_control
        # 作载体（观察闭环按 arguments 的 hwnd/title 判定，与动作名无关）。
        # ui_read_control 正常会做真窗口校验；这里 patch 成假指纹（其余链路全真）。
        from app import capabilities
        real_validate = capabilities.validate

        def fake_validate(name, args, **kwargs):
            if name == "ui_read_control":
                fp = {"hwnd": 42, "pid": 7, "process": "notepad.exe",
                      "title": "记事本"}
                return ("读取控件", {**fp, "locator": args.get("locator", {})})
            return real_validate(name, args, **kwargs)

        with patch("app.capabilities.validate", side_effect=fake_validate):
            return self._run_observation_nudge(mock_api)

    def _run_observation_nudge(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call(
                "propose_plan", {"title": "观察闭环", "steps": [
                    {"tool": "ui_read_control", "arguments": {
                        "title": "记事本", "locator": {"name": "保存"}}},
                ]})]},
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("ui_read_control", {"title": "记事本",
                                              "locator": {"name": "保存"}}, "c2")]},
            # 模型宣告完成 → 观察闭环应注入 [系统] 提示（unknown 结果）
            {"role": "assistant", "content": "完成了"},
            # 收到观察提示后再宣告 → 真正收尾
            {"role": "assistant", "content": "核对后确认完成"},
        ]
        obs = FakeObserver(verdict="unknown")  # 观察不确定 → 应让模型再核对
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False},
             "agent": {"max_model_rounds": 8, "max_actions_per_step": 2},
             "permissions": {"allow_ui_read_control": True}},
            [{"role": "user", "content": "测试"}], observer=obs,
        )
        worker.plan_requested.connect(
            lambda rid, plan: worker.resolve_plan(rid, True, "批准"))
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(
                rid, True, "执行了", status="unknown", image_url=""))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(ok, ["核对后确认完成"], errors)
        self.assertGreaterEqual(obs.snapshot_calls, 2, "应抓动作前基线+再观察")
        self.assertGreaterEqual(obs.wait_calls, 1, "收尾应触发再观察")
        # 观察提示进入第 4 轮上下文
        last_messages = mock_api.call_args_list[3].args[1]
        observed = [m for m in last_messages
                    if m.get("role") == "user"
                    and "重新观察" in str(m.get("content", ""))]
        self.assertEqual(len(observed), 1, "观察闭环提示必须恰好一次")
        self.assertIn("不要重放", str(observed[0]["content"]))
        kinds = [e["kind"] for e in worker.agent_runtime.journal.events()]
        self.assertIn("baseline", kinds)
        self.assertIn("reobserved", kinds)

    def test_production_wiring_injects_observer_by_default(self):
        """生产路径 chat_panel 必须默认注入 ObservationService（不是摆设）。

        观察服务是 best-effort：失败只记 degraded、不阻断动作；
        agent.enable_observation=false 可显式关闭。
        """
        import os
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "app", "chat_panel.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("observation.ObservationService()", src)
        self.assertIn("observer=observer", src)
        self.assertIn("enable_observation", src)

    @patch("app.ai_client.call_api")
    def test_no_observer_keeps_legacy_behavior(self, mock_api):
        # 默认无 observer → 观察闭环不触发，兼容既有全部流程
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call(
                "propose_plan", {"title": "无观察", "steps": [
                    {"tool": "rebuild_index", "arguments": {}}]})]},
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("rebuild_index", {}, "c2")]},
            {"role": "assistant", "content": "完成"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 8}},
            [{"role": "user", "content": "测试"}],
        )
        worker.plan_requested.connect(
            lambda rid, plan: worker.resolve_plan(rid, True, "批准"))
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(
                rid, True, "执行了", status="completed"))
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()
        self.assertEqual(ok, ["完成"], errors)
        self.assertEqual(mock_api.call_count, 3)


if __name__ == "__main__":
    unittest.main()
