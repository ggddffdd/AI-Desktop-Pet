"""v1.0.13 UI 动作无感化判据。

核心契约：`ui_click` / `ui_select` 优先走 InvokePattern.Invoke()——它触发控件
默认动作但**不移动真实鼠标光标**（真机实测 click_input 会把光标从 (873,1173)
拉到 (406,601)，Invoke 光标不动）。控件不支持 Invoke、或 Invoke 调用失败时，
回退 click_input() 并如实上报 activate_method。

护栏不得因无感化而放松：类型白名单、密码控件拒绝、点后留证都要继续生效。
"""
import types
import unittest

from app import ui_actions, uia_guidance


def _fake_control(mode="invoke", control_type="Button", name="确定",
                  auto_id="btn_ok", is_password=False):
    """mode: 'invoke' | 'no_invoke' | 'invoke_raises' | 'method_iface'"""
    calls = []

    element = types.SimpleNamespace(
        control_type=control_type, name=name, automation_id=auto_id,
        enabled=True, visible=True, is_password=is_password,
        rectangle=types.SimpleNamespace(left=0, top=0, right=10, bottom=10),
    )

    class FakePattern:
        def Invoke(self):
            if mode == "invoke_raises":
                raise RuntimeError("simulated Invoke failure")
            calls.append("invoke")

    class FakeControl:
        def __init__(self):
            self.element_info = element

        def click_input(self):
            calls.append("click_input")

        @property
        def iface_invoke(self):
            if mode == "no_invoke":
                return None
            if mode == "no_pattern_interface":
                # 真机实测：pywinauto 对不支持 Invoke 的控件抛这个，不是 AttributeError
                raise RuntimeError("NoPatternInterfaceError")
            return FakePattern()

    ctrl = FakeControl()
    ctrl._calls = calls
    return ctrl


class _MethodStyleControl:
    """pywinauto 两代接口之一：iface_invoke 是方法而不是属性。"""

    element_info = types.SimpleNamespace(
        control_type="Button", name="确定", automation_id="btn_ok",
        enabled=True, visible=True, is_password=False,
    )

    def __init__(self):
        self._calls = []

    def click_input(self):
        self._calls.append("click_input")

    def iface_invoke(self):
        calls = self._calls

        class P:
            def Invoke(self):
                calls.append("invoke")
        return P()


class InvokePatternHelperTests(unittest.TestCase):
    def test_control_with_invoke_returns_pattern(self):
        ctrl = _fake_control("invoke")
        pattern = ui_actions._invoke_pattern(ctrl)
        self.assertIsNotNone(pattern)
        self.assertTrue(hasattr(pattern, "Invoke"))

    def test_control_without_invoke_returns_none(self):
        self.assertIsNone(ui_actions._invoke_pattern(_fake_control("no_invoke")))

    def test_method_style_iface_invoke_supported(self):
        """两代接口：iface_invoke 是方法时也要能拿到 pattern。"""
        pattern = ui_actions._invoke_pattern(_MethodStyleControl())
        self.assertIsNotNone(pattern)

    def test_pattern_without_invoke_attr_returns_none(self):
        ctrl = types.SimpleNamespace(
            element_info=types.SimpleNamespace(control_type="Button"),
            iface_invoke=types.SimpleNamespace(),
        )
        self.assertIsNone(ui_actions._invoke_pattern(ctrl))

    def test_iface_getter_raising_returns_none(self):
        """真机实测：不支持 Invoke 的控件抛 NoPatternInterfaceError，
        getattr 的默认值吸收不了，必须显式吞掉并回退，否则直接崩溃。"""
        self.assertIsNone(
            ui_actions._invoke_pattern(_fake_control("no_pattern_interface")))

    def test_method_style_iface_raising_returns_none(self):
        class Exploding:
            element_info = types.SimpleNamespace(control_type="Button")

            def iface_invoke(self):
                raise RuntimeError("NoPatternInterfaceError")

        self.assertIsNone(ui_actions._invoke_pattern(Exploding()))

    def test_no_pattern_interface_falls_back_to_click_input(self):
        """回归真机 bug：不支持 Invoke 的控件必须回退点击，不能崩。"""
        ctrl = _fake_control("no_pattern_interface")
        method = ui_actions._activate_control(ctrl, "点击")
        self.assertEqual(method, "click_input")
        self.assertEqual(ctrl._calls, ["click_input"])


class ActivateControlTests(unittest.TestCase):
    def test_invoke_preferred_and_click_input_not_called(self):
        """核心契约：有 Invoke 就绝不能调 click_input（那会动真实光标）。"""
        ctrl = _fake_control("invoke")
        method = ui_actions._activate_control(ctrl, "点击")
        self.assertEqual(method, "invoke")
        self.assertEqual(ctrl._calls, ["invoke"])
        self.assertNotIn("click_input", ctrl._calls)

    def test_falls_back_to_click_input_when_no_invoke(self):
        ctrl = _fake_control("no_invoke")
        method = ui_actions._activate_control(ctrl, "点击")
        self.assertEqual(method, "click_input")
        self.assertEqual(ctrl._calls, ["click_input"])

    def test_falls_back_when_invoke_raises(self):
        """Invoke 调用失败不能吞掉动作，回退真实点击并如实上报方式。"""
        ctrl = _fake_control("invoke_raises")
        method = ui_actions._activate_control(ctrl, "点击")
        self.assertEqual(method, "click_input")
        self.assertEqual(ctrl._calls, ["click_input"])

    def test_click_input_failure_raises_with_action_label(self):
        class Broken:
            element_info = types.SimpleNamespace(control_type="Button")

            def click_input(self):
                raise RuntimeError("click boom")

        with self.assertRaises(RuntimeError) as ctx:
            ui_actions._activate_control(Broken(), "选择")
        self.assertIn("选择控件失败", str(ctx.exception))

    def test_method_style_iface_also_uses_invoke(self):
        ctrl = _MethodStyleControl()
        method = ui_actions._activate_control(ctrl, "点击")
        self.assertEqual(method, "invoke")
        self.assertNotIn("click_input", ctrl._calls)


class SourceWiringTests(unittest.TestCase):
    """防「函数写了但执行路径没用上」这类半接线。"""

    def test_both_execute_functions_use_activate_control(self):
        import inspect
        for func_name in ("_execute_ui_click", "_execute_ui_select"):
            src = inspect.getsource(getattr(ui_actions, func_name))
            self.assertIn("_activate_control(", src, f"{func_name} 必须走无感激活")
            self.assertNotIn("control.click_input()", src,
                             f"{func_name} 不得直接调 click_input（会动真实光标）")

    def test_results_report_activate_method(self):
        import inspect
        for func_name in ("_execute_ui_click", "_execute_ui_select"):
            src = inspect.getsource(getattr(ui_actions, func_name))
            self.assertIn('"activate_method": method', src,
                          f"{func_name} 必须如实上报实际使用的激活方式")

    def test_guardrails_still_present_in_select(self):
        """无感化不得放松密码控件拒绝。"""
        import inspect
        src = inspect.getsource(ui_actions._execute_ui_select)
        self.assertIn("_is_password_control(control)", src)
        self.assertIn("拒绝选择密码", src)

    def test_evidence_still_captured(self):
        import inspect
        for func_name in ("_execute_ui_click", "_execute_ui_select"):
            src = inspect.getsource(getattr(ui_actions, func_name))
            self.assertIn("_capture_evidence(", src)


class GuardrailUnchangedTests(unittest.TestCase):
    """类型白名单是纯函数，本轮不得改动其行为。"""

    def test_ui_click_type_whitelist_unchanged(self):
        self.assertTrue(uia_guidance.type_allowed("ui_click", "Button"))
        self.assertFalse(uia_guidance.type_allowed("ui_click", "Edit"))

    def test_ui_select_rejects_button(self):
        self.assertFalse(uia_guidance.type_allowed("ui_select", "Button"))
        self.assertTrue(uia_guidance.type_allowed("ui_select", "MenuItem"))

    def test_unknown_action_fails_closed(self):
        self.assertFalse(uia_guidance.type_allowed("ui_invoke", "Button"))


if __name__ == "__main__":
    unittest.main()
