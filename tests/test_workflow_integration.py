"""Integration tests: workflow engine wired into ChatWorker plan flow."""

import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import ai_client


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


class WorkflowPlanFlowTests(unittest.TestCase):
    def _worker(self, allow_all_once=False):
        permissions = {
            "allow_all_once": allow_all_once,
            "allow_open_app": True,
            "allow_browser": True,
        }
        return ai_client.ChatWorker(
            {
                "ai": {"stream": False},
                "agent": {"max_steps": 5, "max_actions_per_step": 3},
                "permissions": permissions,
            },
            [{"role": "user", "content": "测试"}],
        )

    @patch("app.ai_client.call_api")
    def test_all_once_refused_when_not_enabled(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant", "content": "",
                "tool_calls": [tool_call("propose_plan", {
                    "title": "整条流水线",
                    "approval_scope": "all_once",
                    "steps": [
                        {"tool": "open_app", "arguments": {"app": "notepad"}},
                        {"tool": "open_website", "arguments": {"url": "https://example.com"}},
                    ],
                })],
            },
            {"role": "assistant", "content": "好的，按默认处理"},
        ]
        worker = self._worker(allow_all_once=False)
        plans = []
        worker.plan_requested.connect(
            lambda rid, plan: (plans.append(plan), worker.resolve_plan(rid, True, "批准"))
        )
        worker.run()
        self.assertEqual(len(plans), 1)
        # The plan is approved with low_only semantics when all_once is gated.
        self.assertEqual(plans[0].get("approval_scope"), "low_only")

    @patch("app.ai_client.call_api")
    def test_all_once_approved_when_enabled(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant", "content": "",
                "tool_calls": [tool_call("propose_plan", {
                    "title": "整条流水线",
                    "approval_scope": "all_once",
                    "steps": [
                        {"tool": "type_text", "arguments": {"text": "你好"}},
                    ],
                })],
            },
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("type_text", {"text": "你好"}),
            ]},
            {"role": "assistant", "content": "完成"},
        ]
        worker = self._worker(allow_all_once=True)
        plans, batches = [], []
        worker.plan_requested.connect(
            lambda rid, plan: (plans.append(plan), worker.resolve_plan(rid, True, "批准"))
        )
        worker.action_batch_info.connect(lambda rid, info: batches.append(info))
        worker.action_requested.connect(
            lambda rid, _n, _a: worker.resolve_action(rid, True, "输入完成")
        )
        worker.run()
        self.assertEqual(plans[0]["approval_scope"], "all_once")
        # High-risk type_text is batch-approved under all_once...
        self.assertTrue(batches[0]["batch_approved"])
        self.assertTrue(batches[0]["all_once"])
        self.assertEqual(batches[0]["risk"], "high")

    @patch("app.ai_client.call_api")
    def test_dag_metadata_in_public_plan(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant", "content": "",
                "tool_calls": [tool_call("propose_plan", {
                    "title": "有依赖的计划",
                    "steps": [
                        {"tool": "open_app", "arguments": {"app": "notepad"}},
                        {"tool": "open_website", "arguments": {"url": "https://example.com"},
                         "depends_on": [1], "on_fail": "abort"},
                    ],
                })],
            },
            {"role": "assistant", "content": "好的"},
        ]
        worker = self._worker()
        plans = []
        worker.plan_requested.connect(
            lambda rid, plan: (plans.append(plan), worker.resolve_plan(rid, True, "批准"))
        )
        worker.run()
        steps = plans[0]["steps"]
        # public preview keeps DAG metadata but not arguments
        self.assertIn("depends_on", steps[0])
        self.assertIn("on_fail", steps[0])
        self.assertIn("undoable", steps[0])
        self.assertNotIn("arguments", steps[0])
        self.assertIn("approval_scope", plans[0])

    @patch("app.ai_client.call_api")
    def test_dependency_block_with_continue_policy(self, mock_api):
        # on_fail=continue does NOT globally abort, so the only thing that can
        # skip step2 is the dependency check itself.  This isolates the
        # dependency guard for mutation testing (abort path is a separate gate).
        mock_api.side_effect = [
            {
                "role": "assistant", "content": "",
                "tool_calls": [tool_call("propose_plan", {
                    "title": "依赖链-continue",
                    "steps": [
                        {"tool": "open_app", "arguments": {"app": "notepad"},
                         "on_fail": "continue"},
                        {"tool": "open_website", "arguments": {"url": "https://example.com"},
                         "depends_on": [1], "on_fail": "continue"},
                        {"tool": "open_website", "arguments": {"url": "https://example.org"}},
                    ],
                })],
            },
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("open_app", {"app": "notepad"}),
            ]},
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("open_website", {"url": "https://example.com"}),
            ]},
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("open_website", {"url": "https://example.org"}),
            ]},
            {"role": "assistant", "content": "结束"},
        ]
        worker = self._worker()
        actions = []

        def on_plan(rid, _plan):
            worker.resolve_plan(rid, True, "批准")

        def on_action(rid, name, _arguments):
            actions.append(name)
            worker.resolve_action(rid, name != "open_app", "结果")

        worker.plan_requested.connect(on_plan)
        worker.action_requested.connect(on_action)
        worker.run()
        # step1 (fails) + step3 (independent) run; step2 (depends on failed
        # step1) must be skipped -> only one open_app and one open_website.
        self.assertEqual(actions.count("open_app"), 1)
        self.assertEqual(actions, ["open_app", "open_website"])
        third = mock_api.call_args_list[2].args[1]
        tool_msgs = [m for m in third if m.get("role") == "tool"]
        blocked = [json.loads(m["content"]) for m in tool_msgs
                   if _is_json_with_status(m["content"], "blocked_dependency")]
        self.assertTrue(blocked, "continue 策略下依赖未满足也必须跳过")

    @patch("app.ai_client.call_api")
    def test_dependency_block_skips_action_when_prereq_failed(self, mock_api):
        # Step1 fails; step2 depends on step1 -> step2 must be skipped with
        # blocked_dependency and never reach action_requested.
        mock_api.side_effect = [
            {
                "role": "assistant", "content": "",
                "tool_calls": [tool_call("propose_plan", {
                    "title": "依赖链",
                    "steps": [
                        {"tool": "open_app", "arguments": {"app": "notepad"}},
                        {"tool": "open_website", "arguments": {"url": "https://example.com"},
                         "depends_on": [1], "on_fail": "abort"},
                    ],
                })],
            },
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("open_app", {"app": "notepad"}),
            ]},
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("open_website", {"url": "https://example.com"}),
            ]},
            {"role": "assistant", "content": "结束"},
        ]
        worker = self._worker()
        actions = []
        blocked_payloads = []

        def on_plan(rid, _plan):
            worker.resolve_plan(rid, True, "批准")

        def on_action(rid, name, _arguments):
            actions.append(name)
            if name == "open_app":
                worker.resolve_action(rid, False, "前置步骤失败")
            else:
                worker.resolve_action(rid, True, "不该执行")

        worker.plan_requested.connect(on_plan)
        worker.action_requested.connect(on_action)
        # capture blocking payloads from tool messages
        original = worker._emit_progress
        worker.run()
        # step2 should NOT have reached confirmation (only step1 did)
        self.assertEqual(actions, ["open_app"])
        # Inspect the tool result fed back for the skipped step
        call_args = mock_api.call_args_list
        self.assertGreaterEqual(len(call_args), 3)
        third_messages = call_args[2].args[1]
        tool_msgs = [m for m in third_messages if m.get("role") == "tool"]
        blocked = [json.loads(m["content"]) for m in tool_msgs
                   if _is_json_with_status(m["content"], "blocked_dependency")]
        self.assertTrue(blocked, "依赖失败后第二步应返回 blocked_dependency")


def _is_json_with_status(content, status):
    try:
        return json.loads(content).get("status") == status
    except Exception:
        return False


if __name__ == "__main__":
    unittest.main()
