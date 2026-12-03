import json
import unittest
from unittest.mock import patch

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


class AgentLoopTests(unittest.TestCase):
    def _worker(self, max_steps=4, memory_store=None, permissions=None):
        config = {
            "ai": {"stream": False},
            "agent": {"max_model_rounds": max_steps, "max_actions_per_step": 2},
        }
        if permissions:
            config["permissions"] = permissions
        return ai_client.ChatWorker(
            config,
            [{"role": "user", "content": "测试"}],
            memory_store=memory_store,
        )

    @patch("app.ai_client.run_readonly_tool", return_value={"cpu_percent": 10})
    @patch("app.ai_client.call_api")
    def test_readonly_tool_result_is_fed_back(self, mock_api, _mock_tool):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("get_system_status")]},
            {"role": "assistant", "content": "状态正常"},
        ]
        worker = self._worker()
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(ok, ["状态正常"])
        self.assertEqual(errors, [])
        self.assertEqual(mock_api.call_count, 2)
        second_messages = mock_api.call_args_list[1].args[1]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertIn("cpu_percent", tool_messages[0]["content"])

    @patch("app.ai_client.call_api")
    def test_action_result_continues_loop(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("rebuild_index", {})],
            },
            {"role": "assistant", "content": "已经重建索引"},
        ]
        worker = self._worker()
        seen = []

        def on_action(request_id, name, arguments):
            seen.append((name, arguments))
            worker.resolve_action(request_id, True, "已重建文件索引。")

        worker.action_requested.connect(on_action)
        ok, errors = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(errors.append)
        worker.run()

        self.assertEqual(ok, ["已经重建索引"])
        self.assertEqual(errors, [])
        self.assertEqual(seen[0][0], "rebuild_index")
        second_messages = mock_api.call_args_list[1].args[1]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        payload = json.loads(tool_messages[0]["content"])
        self.assertTrue(payload["ok"])
        self.assertIn("重建", payload["result"])

    @patch("app.ai_client.call_api")
    def test_approved_plan_batches_low_risk_action(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call(
                    "propose_plan",
                    {
                        "title": "重建索引并打开设置页",
                        "steps": [
                            {"tool": "rebuild_index", "arguments": {}},
                            {"tool": "open_settings", "arguments": {"page": "display"}},
                        ],
                    },
                )],
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("rebuild_index", {})],
            },
            # v0.12.0：计划还有未执行步骤时收尾会先收到一次催办提示，
            # 模型第二次宣告完成才真正结束（催办每轮循环只发一次）。
            {"role": "assistant", "content": "已经按计划打开"},
            {"role": "assistant", "content": "已经按计划打开"},
        ]
        worker = self._worker()
        plans, batches, actions = [], [], []

        def on_plan(request_id, plan):
            plans.append(plan)
            worker.resolve_plan(request_id, True, "批准")

        def on_batch(_request_id, info):
            batches.append(info)

        def on_action(request_id, name, arguments):
            actions.append((name, arguments))
            worker.resolve_action(request_id, True, "已重建索引。")

        worker.plan_requested.connect(on_plan)
        worker.action_batch_info.connect(on_batch)
        worker.action_requested.connect(on_action)
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()

        self.assertEqual(ok, ["已经按计划打开"])
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["title"], "重建索引并打开设置页")
        self.assertEqual(len(plans[0]["steps"]), 2)
        self.assertNotIn("arguments", plans[0]["steps"][0])
        self.assertEqual(actions, [("rebuild_index", {})])
        # v0.12.0：模型漏发计划步骤时收到一次催办（messages 里出现 [系统] 提示），
        # 第二次宣告完成才收尾——验证催办真实进入了模型上下文。
        last_messages = mock_api.call_args_list[-1].args[1]
        nudge = [
            m for m in last_messages
            if m.get("role") == "user" and str(m.get("content", "")).startswith("[系统]")
        ]
        self.assertEqual(len(nudge), 1, "漏发计划步骤时必须收到一次催办")
        self.assertEqual(mock_api.call_count, 4)
        self.assertEqual(batches[0]["batch_approved"], True)
        self.assertEqual(batches[0]["risk"], "normal")
        self.assertEqual(batches[0]["plan_step"], 1)
        self.assertTrue(batches[0]["value_key"])
        plan_tool_messages = [
            m for m in mock_api.call_args_list[1].args[1]
            if m.get("role") == "tool"
        ]
        self.assertGreaterEqual(len(plan_tool_messages), 1)

    @patch("app.ai_client.call_api")
    def test_high_risk_plan_step_is_not_batch_approved(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call(
                    "propose_plan",
                    {
                        "title": "网络修复",
                        "steps": [
                            {"tool": "network_repair", "arguments": {"action": "flush_dns"}},
                        ],
                    },
                )],
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("network_repair", {"action": "flush_dns"})],
            },
            {"role": "assistant", "content": "等待确认"},
        ]
        worker = self._worker(permissions={"allow_network_repair": True})
        batches = []
        worker.plan_requested.connect(
            lambda request_id, _plan: worker.resolve_plan(request_id, True, "批准")
        )
        worker.action_batch_info.connect(lambda _request_id, info: batches.append(info))
        worker.action_requested.connect(
            lambda request_id, _name, _arguments: worker.resolve_action(request_id, False, "取消")
        )
        worker.run()

        self.assertEqual(len(batches), 1)
        self.assertFalse(batches[0]["batch_approved"])
        self.assertEqual(batches[0]["risk"], "high")

    @patch("app.ai_client.call_api")
    def test_rejected_plan_reports_back_without_authorizing_action(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call(
                    "propose_plan",
                    {
                        "title": "重建索引",
                        "steps": [
                            {"tool": "rebuild_index", "arguments": {}},
                        ],
                    },
                )],
            },
            {"role": "assistant", "content": "好的，不执行"},
        ]
        worker = self._worker()
        plans = []
        actions = []
        worker.plan_requested.connect(
            lambda request_id, plan: (plans.append(plan), worker.resolve_plan(request_id, False, "取消"))
        )
        worker.action_requested.connect(lambda *args: actions.append(args))
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()

        self.assertEqual(ok, ["好的，不执行"])
        self.assertEqual(len(plans), 1)
        self.assertEqual(actions, [])
        tool_messages = [
            m for m in mock_api.call_args_list[1].args[1]
            if m.get("role") == "tool"
        ]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["approved"])

    @patch("app.ai_client.call_api")
    def test_invalid_plan_is_reported_without_preview(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call(
                    "propose_plan",
                    {
                        "title": "非法步骤",
                        "steps": [{"tool": "get_system_status", "arguments": {}}],
                    },
                )],
            },
            {"role": "assistant", "content": "计划无效"},
        ]
        worker = self._worker()
        plans = []
        worker.plan_requested.connect(lambda request_id, plan: plans.append(plan))
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()

        self.assertEqual(ok, ["计划无效"])
        self.assertEqual(plans, [])
        tool_messages = [
            m for m in mock_api.call_args_list[1].args[1]
            if m.get("role") == "tool"
        ]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertIn("计划", payload["error"])

    @patch("app.ai_client.call_api")
    def test_cancel_while_waiting_for_confirmation(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("rebuild_index", {})],
            },
        ]
        worker = self._worker()
        cancelled = []
        worker.cancelled.connect(lambda: cancelled.append(True))
        worker.action_requested.connect(lambda request_id, name, arguments: worker.cancel())
        worker.run()

        self.assertEqual(cancelled, [True])
        self.assertEqual(mock_api.call_count, 1)

    @patch("app.ai_client.call_api")
    def test_unknown_tool_is_reported_back_instead_of_crashing(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [tool_call("not_a_tool")]},
            {"role": "assistant", "content": "我换一种方式"},
        ]
        worker = self._worker()
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()

        self.assertEqual(ok, ["我换一种方式"])
        second_messages = mock_api.call_args_list[1].args[1]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertIn("未授权", payload["error"])

    @patch("app.ai_client.call_api")
    def test_remember_fact_writes_local_memory(self, mock_api):
        class FakeMemory:
            def __init__(self):
                self.facts = {}

            def set_fact(self, key, value, confidence="confirmed"):
                self.facts[key] = value
                return len(self.facts)  # v0.70.0：真实实现返回总条数

        store = FakeMemory()
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("remember_fact", {"key": "称呼", "value": "叫我老张"})
            ]},
            {"role": "assistant", "content": "记住了"},
        ]
        worker = self._worker(memory_store=store)
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()

        self.assertEqual(ok, ["记住了"])
        self.assertEqual(store.facts, {"称呼": "叫我老张"})

    def test_remember_fact_defaults_to_candidate(self):
        """v1.0.7：模型没传 confirmed 时必须存成候选，不能当既定事实。

        这条是整个置信度机制的地基——默认值方向反了，模型随口猜的东西
        就会变成永久注入的「事实」。宁可多一条待确认，不可多一条假事实。
        """
        captured = {}

        class FakeMemory:
            def set_fact(self, key, value, confidence="confirmed"):
                captured["confidence"] = confidence
                return 1

        worker = self._worker(memory_store=FakeMemory())
        result = worker._remember_fact({"key": "偏好", "value": "喜欢简短"})
        self.assertTrue(result["ok"])
        self.assertEqual(captured["confidence"], "candidate")
        self.assertEqual(result["confidence"], "candidate")
        self.assertIn("候选", result["note"])

    def test_remember_fact_confirmed_true_writes_confirmed(self):
        captured = {}

        class FakeMemory:
            def set_fact(self, key, value, confidence="confirmed"):
                captured["confidence"] = confidence
                return 1

        worker = self._worker(memory_store=FakeMemory())
        result = worker._remember_fact(
            {"key": "称呼", "value": "叫我老张", "confirmed": True}
        )
        self.assertTrue(result["ok"])
        self.assertEqual(captured["confidence"], "confirmed")
        self.assertEqual(result["confidence"], "confirmed")
        self.assertNotIn("候选", result["note"])

    def test_confirm_fact_promotes_and_reports(self):
        class FakeMemory:
            def confirm_fact(self, key):
                return key == "偏好"

        worker = self._worker(memory_store=FakeMemory())
        ok_result = worker._confirm_fact({"key": "偏好"})
        self.assertTrue(ok_result["ok"])

        miss = worker._confirm_fact({"key": "不存在"})
        self.assertFalse(miss["ok"], "确认不到必须如实报错，不能假装成功")
        self.assertIn("候选记忆", miss["error"])

    def test_confirm_fact_rejects_empty_key(self):
        class FakeMemory:
            def confirm_fact(self, key):
                raise AssertionError("空 key 不该走到存储层")

        worker = self._worker(memory_store=FakeMemory())
        result = worker._confirm_fact({"key": "   "})
        self.assertFalse(result["ok"])

    def test_remember_fact_warns_when_approaching_limit(self):
        # v0.70.0：接近 100 条上限时（这里 set_fact 返回值模拟 80）提醒用户。
        class FakeMemoryNearLimit:
            def set_fact(self, key, value, confidence="confirmed"):
                return 80

        worker = self._worker(memory_store=FakeMemoryNearLimit())
        result = worker._remember_fact({"key": "称呼", "value": "叫我老张"})
        self.assertTrue(result["ok"])
        self.assertIn("80", result["note"])
        self.assertIn("只显示主题", result["note"])

    def test_remember_fact_no_warning_below_threshold(self):
        class FakeMemoryFarFromLimit:
            def set_fact(self, key, value, confidence="confirmed"):
                return 5

        worker = self._worker(memory_store=FakeMemoryFarFromLimit())
        result = worker._remember_fact({"key": "称呼", "value": "叫我老张"})
        self.assertTrue(result["ok"])
        self.assertNotIn("只显示主题", result["note"])

    def test_recall_fact_returns_full_value(self):
        class FakeMemoryWithFact:
            def get_fact(self, key):
                return "叫我老张" if key == "称呼" else None

        worker = self._worker(memory_store=FakeMemoryWithFact())
        result = worker._recall_fact({"key": "称呼"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["found"])
        self.assertEqual(result["value"], "叫我老张")

    def test_recall_fact_not_found_is_honest(self):
        class FakeMemoryEmpty:
            def get_fact(self, key):
                return None

        worker = self._worker(memory_store=FakeMemoryEmpty())
        result = worker._recall_fact({"key": "不存在"})
        self.assertFalse(result["ok"])
        self.assertFalse(result["found"])

    @patch("app.ai_client.call_api")
    def test_recall_fact_tool_call_dispatches(self, mock_api):
        class FakeMemoryWithFact:
            def get_fact(self, key):
                return "叫我老张" if key == "称呼" else None

        store = FakeMemoryWithFact()
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("recall_fact", {"key": "称呼"})
            ]},
            {"role": "assistant", "content": "你让我叫你老张"},
        ]
        worker = self._worker(memory_store=store)
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()
        self.assertEqual(ok, ["你让我叫你老张"])

    @patch("app.ai_client.call_api")
    def test_remember_fact_rejects_sensitive_values_without_writing(self, mock_api):
        class FakeMemory:
            def __init__(self):
                self.facts = {}

            def set_fact(self, key, value, confidence="confirmed"):
                self.facts[key] = value
                return len(self.facts)  # v0.70.0：真实实现返回总条数

        store = FakeMemory()
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": [
                tool_call("remember_fact", {"key": "密码", "value": "hunter2"})
            ]},
            {"role": "assistant", "content": "不能保存"},
        ]
        worker = self._worker(memory_store=store)
        worker.run()

        self.assertEqual(store.facts, {})
        second_messages = mock_api.call_args_list[1].args[1]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertIn("敏感", payload["error"])

    @patch("app.ai_client.run_readonly_tool", return_value={"cpu_percent": 12})
    @patch("app.ai_client.call_api")
    def test_usage_is_aggregated_across_tool_steps(self, mock_api, _mock_tool):
        mock_api.side_effect = [
            {
                "role": "assistant", "content": "",
                "tool_calls": [tool_call("get_system_status")],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 50},
            },
            {
                "role": "assistant", "content": "状态正常",
                "usage": {"prompt_tokens": 1100, "completion_tokens": 100},
            },
        ]
        worker = ai_client.ChatWorker(
            {
                "ai": {
                    "stream": False,
                    "model": "deepseek-chat",
                    "pricing": {
                        "currency": "CNY",
                        "input_cache_hit": 0.02,
                        "input_cache_miss": 1.0,
                        "output": 2.0,
                    },
                },
                "agent": {"max_model_rounds": 2, "max_actions_per_step": 2},
            },
            [{"role": "user", "content": "状态"}],
        )
        reports = []
        worker.usage_ready.connect(reports.append)
        worker.run()

        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["requests"], 2)
        self.assertEqual(report["prompt_tokens"], 2100)
        self.assertEqual(report["completion_tokens"], 150)
        self.assertAlmostEqual(report["cost"], 0.0024)

    @patch("app.ai_client.run_readonly_tool", return_value={"ok": True})
    @patch("app.ai_client.call_api")
    def test_step_limit_stops_runaway_tool_loop(self, mock_api, _mock_tool):
        mock_api.side_effect = lambda *args, **kwargs: {
            "role": "assistant",
            "content": "",
            "tool_calls": [tool_call("get_system_status")],
        }
        worker = self._worker(max_steps=2)
        errors = []
        oks = []
        worker.finished_err.connect(errors.append)
        worker.finished_ok.connect(oks.append)
        worker.run()

        # v0.47.0（自检 A5）：轮数用尽不再报错丢结论，而是追加一轮只许文字的收尾。
        self.assertEqual(errors, [])
        self.assertEqual(len(oks), 1)
        self.assertIn("任务已中断", oks[0])
        self.assertIn("模型轮数达到上限", oks[0])
        self.assertEqual(mock_api.call_count, 3)
        self.assertFalse(mock_api.call_args.kwargs.get("include_tools", True),
                         "收尾那一轮不能带工具定义")
        self.assertEqual(worker.last_run_status, "interrupted")

    @patch("app.ai_client.call_api")
    def test_invalid_tool_json_is_reported_back(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call-bad",
                    "type": "function",
                    "function": {"name": "get_system_status", "arguments": "not json"},
                }],
            },
            {"role": "assistant", "content": "参数有问题，我重试"},
        ]
        worker = self._worker()
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()

        self.assertEqual(ok, ["参数有问题，我重试"])
        second_messages = mock_api.call_args_list[1].args[1]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        payload = json.loads(tool_messages[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertIn("JSON", payload["error"])


if __name__ == "__main__":
    unittest.main()
