"""v0.23.0 第 3 组 P2 护栏判据（改坏必红）。

P2-6 预算闸对所有副作用动作生效（计划外不再绕过）；
P2-7 模型轮数预算闸接线（note_model_call 生产真调用）；
P2-8 all_once 透传到 main 层（整条授权对高危生效）；
P2-9 会话信任按 name+value_key 复合记账（换目标不共享免确认）；
P2-10 delegate_stop 免确认直通（刹车不被确认框延迟）；
P2-11 PATH 自动发现拒绝危险 shell/脚本宿主；
P2-16 ActionWorker 协作取消（execute 前拦下尚未开始的动作）。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client, capabilities, delegate_cli as dc, workflow
from app.agent_runtime import AgentRuntime
from app.agent_registry import AgentRegistry
from app.trust import TrustStore


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id, "type": "function",
        "function": {"name": name,
                     "arguments": json.dumps(arguments or {}, ensure_ascii=False)},
    }


def _load_main():
    import importlib.util
    if "pet_main_mod" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "pet_main_mod",
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["pet_main_mod"] = mod
    return sys.modules["pet_main_mod"]


def _runtime(max_model_calls=32, max_actions=16):
    plan = workflow.build_workflow(
        [{"tool": "open_app", "arguments": {"app": "notepad"}}],
        lambda t, a, policy=None: (t, dict(a)),
    )
    return AgentRuntime("t", plan, max_model_calls=max_model_calls, max_actions=max_actions)


class TrustCompositeKeyTests(unittest.TestCase):
    """P2-9：信任按 name+value_key 记账，换目标不共享免确认。"""

    def test_trust_is_per_target(self):
        store = TrustStore(threshold=3, high_risk=("type_text",))
        for _ in range(3):
            store.record("open_app", True, "KA")
        self.assertTrue(store.is_trusted("open_app", "KA"))
        self.assertFalse(store.is_trusted("open_app", "KB"), "换目标不得共享免确认")
        self.assertEqual(store.count("open_app", "KA"), 3)
        self.assertEqual(store.count("open_app", "KB"), 0)
        for _ in range(3):
            store.record("open_app", True, "KB")
        self.assertTrue(store.is_trusted("open_app", "KB"))

    def test_high_risk_never_trusted_any_target(self):
        store = TrustStore(threshold=2, high_risk=("type_text",))
        for _ in range(5):
            store.record("type_text", True, "K")
        self.assertFalse(store.is_trusted("type_text", "K"))
        self.assertIsNone(store.remaining("type_text", "K"))

    def test_default_value_key_backward_compatible(self):
        store = TrustStore(threshold=2)
        store.record("focus_app", True)
        store.record("focus_app", True)
        self.assertTrue(store.is_trusted("focus_app"))
        self.assertEqual(store.count("focus_app"), 2)


class AutoDiscoveryBlocklistTests(unittest.TestCase):
    """P2-11：危险 shell/脚本宿主不允许自动发现入册。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="blk-")
        self.reg = AgentRegistry(os.path.join(self.tmp, "agents.json"))
        self.client = dc.DelegateClient(self.reg, runner=lambda *a: (0, "", "", 0, 1),
                                        clock=lambda: 1000.0)

    def test_powershell_auto_discovery_rejected(self):
        fake = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        with patch("app.delegate_cli.shutil.which", return_value=fake):
            with self.assertRaises(KeyError):
                self.client.plan("powershell", "做点事")
        self.assertNotIn("powershell", self.reg.names(), "危险解释器不得被自动登记")

    def test_cmd_auto_discovery_rejected(self):
        with patch("app.delegate_cli.shutil.which", return_value=r"C:\Windows\System32\cmd.exe"):
            with self.assertRaises(KeyError):
                self.client.plan("cmd", "做点事")
        self.assertNotIn("cmd", self.reg.names())

    def test_legit_agent_still_discovered(self):
        fake = os.path.join(self.tmp, "fake-agent.exe")
        open(fake, "w").close()
        with patch("app.delegate_cli.shutil.which", return_value=fake):
            label, _value = self.client.plan("fake-agent", "做点事")
        self.assertIn("fake-agent", label)
        self.assertTrue(self.reg.get("fake-agent")["enabled"])


class ActionWorkerCancelTests(unittest.TestCase):
    """P2-16：协作取消——execute 前拦下，副作用不执行。"""

    def setUp(self):
        self.main = _load_main()
        from PySide6.QtCore import QCoreApplication
        self._app = QCoreApplication.instance() or QCoreApplication([])

    def test_cancel_before_execute_blocks_side_effect(self):
        calls = []
        worker = self.main.ActionWorker(
            "open_app", {"label": "打开", "value": {"app": "notepad"}},
            policy=None, executor=lambda n, v: calls.append(1) or ("ok", "completed", None, None),
        )
        failed = []
        worker.failed.connect(lambda *a: failed.append(a))
        worker.cancel()
        with patch("app.capabilities.revalidate", return_value=("打开", {"app": "notepad"})):
            worker.run()
        self.assertEqual(calls, [], "被叫停的动作不得执行副作用")
        self.assertTrue(failed)
        self.assertIn("叫停", failed[0][1])

    def test_not_cancelled_executes_normally(self):
        calls = []
        worker = self.main.ActionWorker(
            "open_app", {"label": "打开", "value": {"app": "notepad"}},
            policy=None, executor=lambda n, v: calls.append(1) or ("ok", "completed", None, None),
        )
        ok = []
        worker.ok.connect(lambda *a: ok.append(a))
        with patch("app.capabilities.revalidate", return_value=("打开", {"app": "notepad"})):
            worker.run()
        self.assertEqual(calls, [1])
        self.assertTrue(ok)


class ConfirmationExemptTests(unittest.TestCase):
    """P2-10：delegate_stop 免确认直通。"""

    def test_predicate(self):
        main = _load_main()
        self.assertTrue(main._confirmation_exempt("delegate_stop"))
        self.assertFalse(main._confirmation_exempt("open_app"))
        self.assertFalse(main._confirmation_exempt(""))

    def test_wired_before_dialog(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
        src = open(path, encoding="utf-8").read()
        self.assertIn("if _confirmation_exempt(name):", src, "ask_confirmation 必须接线免确认直通")


class _StubPanel:
    """无 Qt 桩：只承载 _on_action_requested 所需属性，记录 emit。"""

    def __init__(self, batch_info):
        self._action_batch = {"r1": batch_info}
        self._stream_buffer = "x"
        self.config = {}
        self.eval = None
        self.current_task_id = "t"
        self.emitted = []
        self.action_proposed = self

    def _finalize_stream(self):
        pass

    def append_status(self, message):
        pass

    def log_audit_event(self, *a, **k):
        pass

    def resolve_action(self, *a, **k):
        pass

    def emit(self, request_id, name, details):
        self.emitted.append((request_id, name, details))


class AllOncePassthroughTests(unittest.TestCase):
    """P2-8：all_once 透传进 action_proposed details，高危整条授权生效。"""

    def test_all_once_emitted_and_high_risk_batch_approved(self):
        from app.chat_panel import ChatPanel
        args = {"url": "https://example.com"}
        policy = capabilities.policy_from_config({})
        _label, value = capabilities.validate("open_website", args, policy=policy)
        vk = capabilities.value_key(value)
        batch = {"batch_approved": True, "risk": "high", "all_once": True,
                 "value_key": vk, "plan_title": "P", "plan_step": 1}
        stub = _StubPanel(batch)
        ChatPanel._on_action_requested(stub, "r1", "open_website", args)
        self.assertTrue(stub.emitted, "应发出 action_proposed")
        details = stub.emitted[0][2]
        self.assertIs(details.get("all_once"), True, "all_once 必须透传到 main 层")
        self.assertTrue(details["batch_approved"], "整条授权下高危步骤应批量放行")


class BudgetGateTests(unittest.TestCase):
    """P2-6/P2-7：预算闸覆盖计划外动作 + 模型轮数真记账。"""

    @patch("app.ai_client.call_api")
    def test_model_call_noted_in_production(self, mock_api):
        mock_api.side_effect = [{"role": "assistant", "content": "完成"}]
        worker = ai_client.ChatWorker({"ai": {"stream": False}},
                                      [{"role": "user", "content": "x"}])
        rt = _runtime(max_model_calls=8)
        worker.agent_runtime = rt
        worker.finished_ok.connect(lambda *a: None)
        worker.run()
        self.assertEqual(rt.model_calls, 1, "生产路径必须真调用 note_model_call（P2-7）")

    @patch("app.ai_client.call_api")
    def test_unplanned_action_subject_to_budget(self, mock_api):
        # 计划外动作（rebuild_index 不在批准计划里）+ 模型轮数上限 1 → 预算闸必须拦下。
        # v0.27.1：载体用保留的大脑动作（被收回的手脚动作会在硬拒守卫处先被拦，到不了预算闸）。
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("rebuild_index", {})]},
            {"role": "assistant", "content": "完成"},
        ]
        worker = ai_client.ChatWorker({"ai": {"stream": False}},
                                      [{"role": "user", "content": "x"}])
        worker.agent_runtime = _runtime(max_model_calls=1)
        requested = []
        worker.action_requested.connect(
            lambda rid, name, args: requested.append(name) or worker.resolve_action(rid, True, "已执行"))
        errors, ok = [], []
        worker.finished_err.connect(errors.append)
        worker.finished_ok.connect(ok.append)
        worker.run()
        # v0.47.0：预算闸照样拦下动作（一次都没派发），但不再整轮报错丢结论，
        # 而是文字收尾 + 任务记「已中断」。
        self.assertEqual(requested, [], "计划外动作必须受预算闸约束（P2-6）")
        self.assertEqual(errors, [])
        self.assertEqual(len(ok), 1)
        self.assertIn("任务已中断", ok[0])
        self.assertIn("上限", ok[0])
        self.assertEqual(worker.last_run_status, "interrupted")


if __name__ == "__main__":
    unittest.main()