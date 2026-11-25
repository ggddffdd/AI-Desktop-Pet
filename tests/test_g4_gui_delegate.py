"""G4 GUI 半自动派单判据（v0.25.0，改坏必红）。

方向 A（大哥拍板）：薄编排 + GUI 名册；UIA 优先 + OCR 兜底（读回由大脑编排）。
红线：
1. 名册扩 channel=gui，校验 app_name/输入框 locator；CLI 校验分支不变；
2. delegate_gui 只「打开 + 填词」，停下等人工发送，**绝不自动点发送**；
3. 复用 open_app/ui_fill 护栏；UIA 残缺/填不了如实标 needs_manual_fill，不降级坐标；
4. 权限闸门：allow_delegate_gui 默认关，且必须同时持有 allow_ui_fill 且 ui_mode!=off，
   绝不借 delegate_gui 绕过填词权限；
5. 回执落 G3 账本（channel=gui，无退出码，needs_manual_send），dispatcher 恒「用户点名」；
6. 大脑侧 acceptance_note 给「人工发送 + 读回」指引，绝不声称任务已完成。
"""
import inspect
import os
import tempfile
import unittest

from app import actions, agent_registry, batch_presentation as bp, capabilities
from app import delegate_gui as dg


def _gui_agent(**over):
    rec = {
        "id": "notepadgui",
        "name": "记事本GUI",
        "channel": "gui",
        "app_name": "notepad",
        "window_title": "记事本",
        "input_locator": {"auto_id": "TextEditor", "control_type": "Edit"},
        "response_locator": {"auto_id": "TextEditor"},
        "category": "GUI · 文本",
        "capabilities": "填提示词",
        "enabled": True,
    }
    rec.update(over)
    return rec


def _registry(tmp, agents=None):
    reg = agent_registry.AgentRegistry(os.path.join(tmp, "agents.json"))
    for a in (agents if agents is not None else [_gui_agent()]):
        reg.register(a)
    return reg


class RegistryGuiTests(unittest.TestCase):
    def test_gui_record_validates_and_normalizes(self):
        rec = agent_registry.validate_agent(_gui_agent())
        self.assertEqual(rec["channel"], "gui")
        self.assertEqual(rec["command"], "")
        self.assertEqual(rec["args_template"], "")
        self.assertEqual(rec["app_name"], "notepad")
        self.assertEqual(rec["input_locator"]["auto_id"], "TextEditor")

    def test_gui_requires_app_name(self):
        with self.assertRaises(ValueError):
            agent_registry.validate_agent(_gui_agent(app_name=""))

    def test_gui_app_name_rejects_path_chars(self):
        for bad in ("C:\\x\\notepad.exe", "a/b", "notepad|evil"):
            with self.assertRaises(ValueError):
                agent_registry.validate_agent(_gui_agent(app_name=bad))

    def test_gui_requires_input_locator(self):
        with self.assertRaises(ValueError):
            agent_registry.validate_agent(_gui_agent(input_locator={}))

    def test_gui_input_locator_index_only_ok(self):
        rec = agent_registry.validate_agent(_gui_agent(input_locator={"index": 2}))
        self.assertEqual(rec["input_locator"]["index"], 2)

    def test_clean_locator_strips_unknown_and_truncates(self):
        loc = agent_registry._clean_locator(
            {"auto_id": "x" * 500, "name": "n", "evil": "drop", "index": True}
        )
        self.assertNotIn("evil", loc)
        self.assertNotIn("index", loc)  # bool 不是合法 index
        self.assertEqual(len(loc["auto_id"]), 200)

    def test_cli_branch_unchanged(self):
        cli = {
            "id": "dsh", "name": "dsh", "channel": "cli",
            "command": "dsh.cmd",
            "args_template": "--profile headless " + agent_registry.TASK_PLACEHOLDER,
        }
        rec = agent_registry.validate_agent(cli)
        self.assertEqual(rec["channel"], "cli")
        self.assertEqual(rec["command"], "dsh.cmd")
        with self.assertRaises(ValueError):
            agent_registry.validate_agent(dict(cli, args_template="no placeholder"))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.reg = _registry(self.tmp)
        self.client = dg.DelegateGuiClient(self.reg)

    def test_plan_resolves_gui_and_labels_manual_send(self):
        label, value = self.client.plan("notepadgui", "写一首诗")
        self.assertIn("人工发送", label)
        self.assertIn("绝不自动", label)
        self.assertEqual(value["app_name"], "notepad")
        self.assertEqual(value["task"], "写一首诗")

    def test_plan_rejects_cli_agent(self):
        self.reg.register({
            "id": "dsh", "name": "dsh", "channel": "cli", "command": "dsh.cmd",
            "args_template": agent_registry.TASK_PLACEHOLDER,
        })
        with self.assertRaises(dg.DelegateGuiError):
            self.client.plan("dsh", "task")

    def test_plan_rejects_disabled(self):
        self.reg.set_enabled("notepadgui", False)
        with self.assertRaises(PermissionError):
            self.client.plan("notepadgui", "task")

    def test_plan_rejects_empty_and_long_and_control(self):
        with self.assertRaises(dg.DelegateGuiError):
            self.client.plan("notepadgui", "   ")
        with self.assertRaises(dg.DelegateGuiError):
            self.client.plan("notepadgui", "x" * (dg.MAX_TASK_CHARS + 1))
        with self.assertRaises(dg.DelegateGuiError):
            self.client.plan("notepadgui", "bad\x00task")


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.reg = _registry(self.tmp)
        self.calls = []

    def _client(self, opener=None, filler=None, finder=None):
        def default_opener(app):
            self.calls.append(("open", app))
            return "已启动 notepad"

        def default_finder(title):
            self.calls.append(("find", title))
            return 12345

        def default_filler(task, loc, title):
            self.calls.append(("fill", task, loc, title))
            return {"filled": True, "note": "已填入"}

        return dg.DelegateGuiClient(
            self.reg,
            opener=opener or default_opener,
            filler=filler or default_filler,
            window_finder=finder or default_finder,
            sleep=lambda s: None,
            window_wait=0.0,
        )

    def _value(self, client):
        _label, value = client.plan("notepadgui", "写一首诗")
        return value

    def test_happy_path_open_fill_stop_never_send(self):
        client = self._client()
        value = self._value(client)
        receipt = client.execute(value)
        self.assertTrue(receipt["opened"])
        self.assertTrue(receipt["filled"])
        self.assertTrue(receipt["needs_manual_send"])  # 红线：永远等人工发送
        self.assertFalse(receipt["needs_manual_fill"])
        self.assertTrue(receipt["ok"])
        self.assertIs(value["_delegate_receipt"], receipt)
        # 只发生 打开/找窗/填词，绝无任何「发送」调用。
        kinds = [c[0] for c in self.calls]
        self.assertEqual(kinds, ["open", "find", "fill"])
        self.assertNotIn("send", kinds)
        ok, note = client.verify(value, receipt)
        self.assertTrue(ok)
        self.assertIn("尚未发送", note)

    def test_uia_incomplete_filler_raises_honest_manual(self):
        def broken_filler(task, loc, title):
            raise RuntimeError("找不到控件（UIA 残缺）")

        client = self._client(filler=broken_filler)
        value = self._value(client)
        receipt = client.execute(value)
        self.assertTrue(receipt["opened"])
        self.assertFalse(receipt["filled"])
        self.assertTrue(receipt["needs_manual_fill"])
        self.assertTrue(receipt["needs_manual_send"])
        self.assertIn("需人工", receipt["fill_note"])
        self.assertFalse(receipt["ok"])
        ok, note = client.verify(value, receipt)
        self.assertFalse(ok)
        self.assertIn("需人工填写", note)

    def test_open_failure_honest(self):
        def bad_opener(app):
            raise RuntimeError("找不到应用")

        client = self._client(opener=bad_opener)
        value = self._value(client)
        receipt = client.execute(value)
        self.assertFalse(receipt["opened"])
        self.assertFalse(receipt["filled"])
        self.assertFalse(receipt["ok"])
        ok, _note = client.verify(value, receipt)
        self.assertFalse(ok)

    def test_no_window_honest_manual(self):
        client = self._client(finder=lambda title: None)
        value = self._value(client)
        receipt = client.execute(value)
        self.assertTrue(receipt["opened"])
        self.assertFalse(receipt["filled"])
        self.assertIn("找不到", receipt["fill_note"])
        # 没窗口就不填词（绝不硬试坐标）。
        self.assertNotIn("fill", [c[0] for c in self.calls])

    def test_target_change_cancels(self):
        client = self._client()
        value = self._value(client)
        value["app_name"] = "calc"  # 偷换目标
        with self.assertRaises(dg.DelegateGuiError):
            client.execute(value)

    def test_filler_false_outcome_honest(self):
        client = self._client(filler=lambda t, l, ti: {"filled": False, "note": "类型不符"})
        value = self._value(client)
        receipt = client.execute(value)
        self.assertFalse(receipt["filled"])
        self.assertTrue(receipt["needs_manual_fill"])


class ModuleDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.reg = _registry(self.tmp)
        self.client = dg.DelegateGuiClient(
            self.reg, opener=lambda a: "ok",
            window_finder=lambda t: 1, filler=lambda t, l, ti: {"filled": True},
            sleep=lambda s: None, window_wait=0.0,
        )
        dg.configure(self.client)

    def tearDown(self):
        dg.configure(None)

    def test_unconfigured_refuses(self):
        dg.configure(None)
        with self.assertRaises(dg.DelegateGuiError):
            dg.validate("delegate_gui", {"agent": "notepadgui", "task": "x"})

    def test_validate_execute_verify_roundtrip(self):
        _label, value = dg.validate("delegate_gui", {"agent": "notepadgui", "task": "写诗"})
        result = dg.execute("delegate_gui", value)
        self.assertTrue(result["needs_manual_send"])
        ok, _note = dg.verify("delegate_gui", value)
        self.assertTrue(ok)

    def test_revalidate_rebuilds(self):
        _label, value = dg.validate("delegate_gui", {"agent": "notepadgui", "task": "写诗"})
        _label2, value2 = dg.revalidate("delegate_gui", value)
        self.assertEqual(value2["app_name"], "notepad")


class PermissionTests(unittest.TestCase):
    def _policy(self, **perm):
        base = {"allow_delegate_gui": True, "allow_ui_fill": True, "ui_mode": "confirmed"}
        base.update(perm)
        return capabilities.policy_from_config({"permissions": base})

    def test_default_off(self):
        pol = capabilities.policy_from_config({"permissions": {}})
        self.assertFalse(pol.allow_delegate_gui)
        with self.assertRaises(capabilities.PermissionDenied):
            pol.check_toggle("delegate_gui")

    def test_needs_ui_fill_no_bypass(self):
        pol = self._policy(allow_ui_fill=False)
        with self.assertRaises(capabilities.PermissionDenied):
            pol.check_toggle("delegate_gui")
        with self.assertRaises(capabilities.PermissionDenied):
            pol.check("delegate_gui", {})

    def test_ui_mode_off_denies(self):
        pol = self._policy(ui_mode="off")
        with self.assertRaises(capabilities.PermissionDenied):
            pol.check_toggle("delegate_gui")

    def test_all_gates_open_passes(self):
        pol = self._policy()
        pol.check_toggle("delegate_gui")  # 不抛即通过
        pol.check("delegate_gui", {})

    def test_gui_switch_off_denies_even_with_fill(self):
        pol = self._policy(allow_delegate_gui=False)
        with self.assertRaises(capabilities.PermissionDenied):
            pol.check_toggle("delegate_gui")


class CapabilityRegistrationTests(unittest.TestCase):
    def test_registered_high_risk_engine(self):
        cap = capabilities.registry().get("delegate_gui")
        self.assertTrue(cap.high_risk)
        self.assertEqual(cap.scope_kind, "delegate")
        self.assertIs(cap.execute, dg.execute)
        self.assertIs(cap.validate, dg.validate)

    def test_in_action_names_and_high_risk(self):
        self.assertIn("delegate_gui", actions.ACTION_NAMES)
        self.assertIn("delegate_gui", actions.HIGH_RISK_ACTIONS)
        self.assertTrue(actions.is_high_risk("delegate_gui"))

    def test_tool_spec_present(self):
        names = {t["function"]["name"] for t in capabilities.tool_specs()}
        self.assertIn("delegate_gui", names)


class LedgerTests(unittest.TestCase):
    def _gui_raw(self, **over):
        raw = {
            "agent_id": "notepadgui", "agent_name": "记事本GUI", "channel": "gui",
            "app_name": "notepad", "opened": True, "filled": True,
            "fill_note": "", "needs_manual_send": True, "needs_manual_fill": False,
            "ok": True, "message": "已打开并填入，请人工点发送",
        }
        raw.update(over)
        return raw

    def test_gui_ledger_no_exit_code_manual_send(self):
        led = bp.delegate_ledger_receipt(self._gui_raw())
        self.assertEqual(led["channel"], "gui")
        self.assertIsNone(led["exit_code"])
        self.assertTrue(led["needs_manual_send"])
        self.assertEqual(led["dispatcher"], "用户点名")
        self.assertTrue(led["ok"])

    def test_gui_display_filled_waits_manual(self):
        led = bp.delegate_ledger_receipt(self._gui_raw())
        line = bp.receipt_display(led)
        self.assertIn("GUI", line)
        self.assertIn("待人工发送", line)
        self.assertNotIn("退出码", line)

    def test_gui_display_not_filled_honest(self):
        led = bp.delegate_ledger_receipt(
            self._gui_raw(filled=False, ok=False, needs_manual_fill=True, fill_note="填不了，需人工填写")
        )
        line = bp.receipt_display(led)
        self.assertIn("需人工", line)

    def test_cli_receipt_unchanged(self):
        cli = {
            "agent_id": "dsh", "agent_name": "dsh", "exit_code": 0,
            "stdout": "done", "ok": True, "timed_out": False, "cancelled": False,
        }
        led = bp.delegate_ledger_receipt(cli)
        self.assertEqual(led["exit_code"], 0)
        self.assertNotIn("channel", led)
        self.assertIn("退出码", bp.receipt_display(led))


class PromptHookTests(unittest.TestCase):
    def test_system_prompt_has_g4_redline(self):
        from app import ai_client
        self.assertIn("GUI 半自动派单铁律（G4", ai_client.SYSTEM_PROMPT)
        self.assertIn("绝不自动点发送", ai_client.SYSTEM_PROMPT)
        self.assertIn("需人工确认", ai_client.SYSTEM_PROMPT)

    def test_tool_label(self):
        from app import ai_client
        self.assertIn("GUI", ai_client.tool_label("delegate_gui"))

    def test_acceptance_note_gui_gate(self):
        # GUI 派单事后钩子必须给「人工发送 + 读回」指引，绝不声称已完成。
        from app import ai_client
        src = inspect.getsource(ai_client.ChatWorker)
        self.assertIn('elif name == "delegate_gui":', src)
        self.assertIn("gui_acceptance_note(arguments)", src)
        prompt_note = ai_client.gui_acceptance_note({"mode": "prompt"})
        self.assertIn("尚未发送", prompt_note)
        self.assertIn("needs_manual_send=true", prompt_note)
        self.assertIn("绝不冒充已拿到结果", prompt_note)
        open_note = ai_client.gui_acceptance_note({"mode": "open"})
        self.assertIn("没有填词", open_note)
        self.assertIn("needs_manual_send=false", open_note)
        self.assertNotIn("needs_manual_send=true", open_note)


if __name__ == "__main__":
    unittest.main()