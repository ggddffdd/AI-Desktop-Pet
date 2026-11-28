"""v0.57.0 阶段 1：完成证据闸 + 失败换路线 + 信息齐了就动手（改坏必红）。"""
import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client
from app.brain import route_fallback


def tool_call(name, arguments=None, call_id="c1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}


def worker():
    return ai_client.ChatWorker(
        {"ai": {"stream": False}, "agent": {"max_model_rounds": 8}},
        [{"role": "user", "content": "打开网页"}],
    )


def run(w, responses, outcome):
    ok, errors = [], []
    w.finished_ok.connect(ok.append)
    w.finished_err.connect(errors.append)
    w.action_requested.connect(lambda rid, name, args: w.resolve_action(rid, *outcome[0], **outcome[1]))
    with patch("app.ai_client.call_api", side_effect=responses) as api:
        w.run()
    return ok, errors, api


def system_nudges(api, index):
    return [m for m in api.call_args_list[index].args[1]
            if m.get("role") == "user" and str(m.get("content", "")).startswith("[系统]")]


UNVERIFIED = ((True, "已执行"), {"status": "unknown", "verification": "unverifiable"})
FAILED = ((True, "执行失败：找不到控件"), {"status": "failed"})
DONE = ((True, "已执行"), {"status": "completed"})


class EvidenceGateTests(unittest.TestCase):
    def test_unverified_then_claim_done_is_nudged(self):
        responses = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("open_website", {"url": "https://example.com"})]},
            {"role": "assistant", "content": "搞定 ✅ 网页已打开。"},
            {"role": "assistant", "content": "网页已执行打开，未确认是否加载成功。"},
        ]
        ok, errors, api = run(worker(), responses, UNVERIFIED)
        self.assertEqual(errors, [])
        self.assertEqual(api.call_count, 3)
        nudges = system_nudges(api, 2)
        self.assertEqual(len(nudges), 1)
        self.assertIn("还没有核对结果", nudges[0]["content"])
        self.assertEqual(ok, ["网页已执行打开，未确认是否加载成功。"])

    def test_hedged_report_not_nudged(self):
        responses = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("open_website", {"url": "https://example.com"})]},
            {"role": "assistant", "content": "已打开网页，但未确认页面是否加载成功，请你看一下。"},
        ]
        ok, _errors, api = run(worker(), responses, UNVERIFIED)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(len(ok), 1)

    def test_verified_action_not_nudged(self):
        responses = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("open_website", {"url": "https://example.com"})]},
            {"role": "assistant", "content": "搞定 ✅ 已打开。"},
        ]
        ok, _errors, api = run(worker(), responses, DONE)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(ok, ["搞定 ✅ 已打开。"])

    def test_readonly_check_clears_pending(self):
        responses = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("open_website", {"url": "https://example.com"})]},
            {"role": "assistant", "content": "", "tool_calls": [tool_call("get_system_status", {}, "c2")]},
            {"role": "assistant", "content": "搞定 ✅ 已打开并核对过。"},
        ]
        with patch("app.ai_client.run_readonly_tool", return_value={"ok": True}):
            ok, _errors, api = run(worker(), responses, UNVERIFIED)
        self.assertEqual(api.call_count, 3, "只读核对过就不再催")
        self.assertEqual(ok, ["搞定 ✅ 已打开并核对过。"])

    def test_nudge_only_once(self):
        responses = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("open_website", {"url": "https://example.com"})]},
            {"role": "assistant", "content": "已打开。"},
            {"role": "assistant", "content": "已打开。"},
        ]
        ok, _errors, api = run(worker(), responses, UNVERIFIED)
        self.assertEqual(api.call_count, 3)
        self.assertEqual(ok, ["已打开。"], "只催一次，不硬改、不死循环")

    def test_wired(self):
        import inspect
        src = inspect.getsource(ai_client.ChatWorker.run)
        self.assertIn("_claims_done_without_hedge(content)", src)
        self.assertIn("self._pending_check", src)


class RouteHintTests(unittest.TestCase):
    def test_failed_action_gets_route_hint(self):
        responses = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("ui_click", {"title": "记事本", "locator": {"name": "保存"}})]},
            {"role": "assistant", "content": "控件没找到，我改用看屏幕的方式。"},
        ]
        _ok, _errors, api = run(worker(), responses, FAILED)
        tool_msgs = [m for m in api.call_args_list[1].args[1] if m.get("role") == "tool"]
        content = tool_msgs[0]["content"]
        text = content if isinstance(content, str) else content[0]["text"]
        payload = json.loads(text)
        self.assertIn("route_hint", payload)
        self.assertIn("observe_screen", payload["route_hint"])

    def test_rejected_action_has_no_route_hint(self):
        responses = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("ui_click", {"title": "记事本", "locator": {"name": "保存"}})]},
            {"role": "assistant", "content": "好的，不点了。"},
        ]
        _ok, _errors, api = run(worker(), responses, ((False, "用户取消"), {}))
        tool_msgs = [m for m in api.call_args_list[1].args[1] if m.get("role") == "tool"]
        content = tool_msgs[0]["content"]
        payload = json.loads(content if isinstance(content, str) else content[0]["text"])
        self.assertNotIn("route_hint", payload, "用户拒绝不是失败，不该引导换路线")

    def test_route_kinds(self):
        self.assertEqual(route_fallback.route_kind("ui_click"), "ui")
        self.assertEqual(route_fallback.route_kind("mouse_click"), "screen")
        self.assertEqual(route_fallback.route_kind("copy_file"), "file")
        self.assertEqual(route_fallback.route_kind("browser_click"), "web")
        self.assertEqual(route_fallback.route_kind("open_app"), "app")
        self.assertEqual(route_fallback.route_kind("whatever"), "default")
        for hint in route_fallback.HINTS.values():
            self.assertIn("不要", hint)


class PromptLawTests(unittest.TestCase):
    def test_laws_present(self):
        for law in ("完成证据铁律", "换路线铁律", "信息齐了就动手"):
            self.assertIn(law, ai_client.SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
