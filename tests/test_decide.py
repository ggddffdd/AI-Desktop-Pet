# -*- coding: utf-8 -*-
"""v1.0.34 S5：有界 structured 决策（试点，默认关闭）。

判据：
1. provider 正常返回 yes/no；非法 JSON / 非预期值 / 异常 / 超时 / 无 key /
   未配置模型 / 未知 kind 一律 unknown（宁可问，不猜）；
2. refine_step_advice 只把明确 yes 的 reobserve 改成 skip，其余原样保留。
"""
import json
import time
import unittest

from app import decide


def _provider(answer_payload=None, raw=None, raise_exc=None, delay=0.0):
    calls = []

    def provide(cfg, messages, model):
        calls.append((cfg, messages, model))
        if delay:
            time.sleep(delay)
        if raise_exc is not None:
            raise raise_exc
        if raw is not None:
            return {"choices": [{"message": {"content": raw}}]}
        return {"choices": [{"message": {
            "content": json.dumps(answer_payload, ensure_ascii=False)
        }}]}

    provide.calls = calls
    return provide


class DecideTests(unittest.TestCase):
    def test_yes_and_no(self):
        provider = _provider({"answer": "yes", "reason": "目标还在"})
        out = decide.decide("target_present", {"title": "记事本"}, provider=provider)
        self.assertEqual(out, {"answer": "yes", "reason": "目标还在"})
        provider = _provider({"answer": "NO", "reason": "已完成"})
        out = decide.decide("step_done", {}, provider=provider)
        self.assertEqual(out["answer"], "no")
        # 传给 provider 的 messages 带上了判断任务说明
        self.assertEqual(provider.calls[0][1][0]["role"], "system")

    def test_fenced_json_is_accepted(self):
        raw = "```json\n{\"answer\": \"yes\", \"reason\": \"ok\"}\n```"
        out = decide.decide("plan_stale", {}, provider=_provider(raw=raw))
        self.assertEqual(out["answer"], "yes")

    def test_content_list_parts_are_joined(self):
        provider = lambda cfg, messages, model: {"choices": [{"message": {
            "content": [{"type": "text", "text": "{\"answer\": \"no\", \"reason\": \"还在\"}"}]
        }}]}
        out = decide.decide("step_done", {}, provider=provider)
        self.assertEqual(out["answer"], "no")

    def test_invalid_json_falls_back_to_unknown(self):
        out = decide.decide("plan_stale", {}, provider=_provider(raw="我觉得可以"))
        self.assertEqual(out["answer"], "unknown")
        self.assertIn("JSON", out["reason"])

    def test_unexpected_answer_value_is_unknown(self):
        out = decide.decide("plan_stale", {}, provider=_provider({"answer": "maybe"}))
        self.assertEqual(out["answer"], "unknown")
        out = decide.decide("plan_stale", {}, provider=_provider(raw=""))
        self.assertEqual(out["answer"], "unknown")

    def test_provider_exception_is_unknown(self):
        out = decide.decide("plan_stale", {}, provider=_provider(raise_exc=RuntimeError("boom")))
        self.assertEqual(out["answer"], "unknown")
        self.assertIn("boom", out["reason"])

    def test_timeout_is_unknown(self):
        start = time.monotonic()
        out = decide.decide("plan_stale", {}, provider=_provider(
            {"answer": "yes"}, delay=0.5), timeout_ms=100)
        elapsed = time.monotonic() - start
        self.assertEqual(out["answer"], "unknown")
        self.assertIn("超时", out["reason"])
        self.assertLess(elapsed, 0.45, "超时必须由硬超时掐断，不能被慢 provider 拖住")

    def test_disabled_when_no_model_or_no_key(self):
        out = decide.decide("plan_stale", {}, config={"ai": {}})
        self.assertEqual(out["answer"], "unknown")
        leftover = decide.decide("plan_stale", {}, config={"ai": {"decider_model": "deepseek-chat"}})
        self.assertEqual(leftover["answer"], "unknown")
        self.assertIn("API Key", leftover["reason"])

    def test_default_timeout_covers_slow_decider(self):
        # v1.0.40：默认超时 1500 → 4500ms（实测 agnes 2.5–2.8s，1.6s 的慢 provider
        # 在旧默认 1500ms 下必超时成 unknown）。
        from app import config as cfg
        self.assertEqual(decide.DEFAULT_TIMEOUT_MS, 4500)
        self.assertEqual(cfg.DEFAULTS["ai"]["decider_timeout_ms"], 4500)
        out = decide.decide(
            "plan_stale", {},
            config={"ai": {"decider_model": "m"}},
            provider=_provider({"answer": "yes", "reason": "ok"}, delay=1.6),
        )
        self.assertEqual(out["answer"], "yes")

    def test_unknown_kind(self):
        out = decide.decide("free_form", {}, provider=_provider({"answer": "yes"}))
        self.assertEqual(out["answer"], "unknown")

    def test_refine_step_advice_only_yes_changes(self):
        steps = [
            {"source_index": 1, "tool": "open_website", "action": "reobserve",
             "observed_verdict": ""},
            {"source_index": 2, "tool": "mouse_click", "action": "skip"},
        ]
        refined = decide.refine_step_advice(steps, provider=_provider({"answer": "yes"}))
        self.assertEqual(refined[0]["action"], "skip")
        self.assertEqual(refined[0]["decider"], "yes")
        self.assertEqual(refined[1]["action"], "skip")
        self.assertEqual(steps[0]["action"], "reobserve", "不修改入参")
        unchanged = decide.refine_step_advice(steps, provider=_provider({"answer": "unknown"}))
        self.assertEqual(unchanged[0]["action"], "reobserve")
        self.assertNotIn("decider", unchanged[0])


if __name__ == "__main__":
    unittest.main()
