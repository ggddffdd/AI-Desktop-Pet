# -*- coding: utf-8 -*-
"""v0.12.0 端到端真实链路冒烟（#68 实测演示）。

真链路：真 ChatWorker.run（只 mock API 响应）→ 真 _request_plan →
真 WorkflowPlan.runtime → UI 层真 ActionWorker（真 revalidate/execute/verify，
复刻 main.run_action_async 接线）→ 真 capabilities 执行真实文件写入 →
凭据回灌 worker.resolve_action。

只 mock 两处：
1. app.ai_client.call_api（模型响应序列）
2. app.file_ops.whitelist_roots（把写入白名单指向临时目录，标准测试手法）

验证点（对应本轮 7 项修复）：
A. 计划批准 → ActionWorker 真执行 → 真实文件写入 → undo 凭据（.bak）落地
B. 6 参数 ok Signal：undo_backup 真实提取（凭据链修复的核心验证）
C. 收尾催办：模型漏步时被催一次，补完 → 任务 completed
D. 收尾失败判定：步骤被拒时 last_workflow_has_failure=True
E. 上限/vision_model 默认与配置路由
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import ai_client  # noqa: E402

_app = QCoreApplication.instance() or QCoreApplication(sys.argv)

_spec = importlib.util.spec_from_file_location(
    "pet_main", os.path.join(ROOT, "main.py")
)
main_mod = importlib.util.module_from_spec(_spec)
sys.modules["pet_main"] = main_mod
try:
    _spec.loader.exec_module(main_mod)
except Exception:
    main_mod = None


def tool_call(name, arguments=None, call_id="call-e2e"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


class E2ESmoke(unittest.TestCase):
    def setUp(self):
        if main_mod is None:
            self.skipTest("main.py 加载失败（环境限制）")
        self.tmp = tempfile.mkdtemp(prefix="pet_e2e_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.target = os.path.join(self.tmp, "e2e_target.txt")
        with open(self.target, "w", encoding="utf-8") as fh:
            fh.write("原始内容\n")
        patcher = patch("app.file_ops.whitelist_roots", return_value=[self.tmp])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.events = {"actions": [], "plans": []}

    # ------------------------------------------------------------------
    def _make_worker(self, config, on_action):
        worker = ai_client.ChatWorker(
            config,
            [{"role": "user", "content": "端到端测试"}],
        )
        ok, err = [], []

        def on_plan(request_id, preview):
            self.events["plans"].append((request_id, preview))
            worker.resolve_plan(request_id, True, "自动批准（E2E）")

        worker.action_requested.connect(on_action)
        worker.plan_requested.connect(on_plan)
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(err.append)
        return worker, ok, err

    # ------------------------------------------------------------------
    def _ui_execute(self, name, arguments):
        """复刻 main.run_action_async：真 ActionWorker + 等价 execute_verified。

        execute_verified 是 main.main() 的嵌套函数无法直接引用；这里按
        main.py L672-723 的语义等价重建（一致性由
        test_long_task.ExecuteVerifiedCredentialTests 的源码判据守住）。
        """
        from app import capabilities as caps

        label, value = caps.validate(name, arguments, policy=None)
        outcome = {"backup": None, "result": "", "status": "failed"}

        def executor(n, v):
            result = caps.execute(n, v)
            image_url = None
            undo_backup = None
            if isinstance(result, dict):
                undo_backup = result.get("backup") or None
                if "summary" in result:
                    summary = str(result.get("summary") or "")
                    evidence = result.get("evidence")
                    if isinstance(evidence, dict):
                        image_url = evidence.get("image") or None
                    fv = result.get("fill_verified")
                    if fv is False:
                        summary = "⚠ 读回验证不一致，写入内容可能未生效。" + summary
                    elif fv is None and "fill_verified" in result:
                        summary = summary + "（读回验证无法自动完成，请目视核对）"
                    result = summary
                elif "message" in result:
                    result = str(result.get("message") or "")
            if caps.has_undo(n):
                undo_value = dict(v) if isinstance(v, dict) else v
                if undo_backup and isinstance(undo_value, dict):
                    undo_value["result"] = {"backup": undo_backup}
            try:
                verified, note = caps.verify(n, v)
            except Exception as exc:
                verified, note = False, f"验证异常：{exc}"
            if note:
                result = f"{result} {note}"
            outcome["backup"] = undo_backup
            outcome["result"] = str(result)
            outcome["status"] = "completed" if verified is not False else "unknown"
            return (result, outcome["status"], image_url, undo_backup)

        w = main_mod.ActionWorker(name, {"label": label, "value": value},
                                  None, executor, batch=True)
        signals = {}

        def on_ok(lbl, result, status, batch, image_url, undo_backup):
            signals["ok"] = (lbl, result, status, batch, image_url, undo_backup)

        def on_failed(lbl, message, denied, batch):
            signals["failed"] = (lbl, message, denied, batch)

        w.ok.connect(on_ok)
        w.failed.connect(on_failed)
        w.run()  # 同步执行 QThread.run
        return outcome, signals

    # ------------------------------------------------------------------
    def test_full_chain_file_write_undo_credential_and_nudge(self):
        """A+B+C：计划 → 真执行 → undo 凭据 → 催办补完 → completed。"""
        cfg = {
            "ai": {"stream": False, "vision_model": "agnes-vision-test"},
            "agent": {"max_steps": 8},
            "permissions": {"allow_all_once": True},
        }
        plan_args = {
            "title": "E2E 文件写入",
            "steps": [
                {"tool": "overwrite_text_file",
                 "arguments": {"path": self.target, "content": "覆盖后内容"},
                 "reason": "覆盖目标文件", "depends_on": [], "on_fail": "abort"},
                {"tool": "append_text_file",
                 "arguments": {"path": self.target, "content": "追加行"},
                 "reason": "追加一行", "depends_on": [], "on_fail": "abort"},
            ],
            "approval_scope": "all_once",
        }
        api_side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("propose_plan", plan_args, "c1")]},
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("overwrite_text_file",
                                      {"path": self.target, "content": "覆盖后内容"},
                                      "c2")]},
            # 宣告完成 → 应触发催办（append 步骤还没做）
            {"role": "assistant", "content": "任务完成了"},
            # 催办后补执行 append
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("append_text_file",
                                      {"path": self.target, "content": "追加行"},
                                      "c4")]},
            {"role": "assistant", "content": "现在真的完成了"},
        ]

        def on_action(request_id, name, arguments):
            # UI 层真链路：ActionWorker 真执行 → 凭据回灌
            outcome, signals = self._ui_execute(name, arguments)
            self.events["actions"].append((name, outcome, signals))
            self.assertNotIn("failed", signals, f"执行失败：{signals}")
            worker.resolve_action(
                request_id, True, outcome["result"], status=outcome["status"],
                image_url="",
            )

        worker, ok, err = self._make_worker(cfg, on_action)
        with patch("app.ai_client.call_api", side_effect=api_side_effect):
            worker.run()

        # A1: 计划提出且批准
        self.assertEqual(len(self.events["plans"]), 1, "应恰好一次计划请求")
        self.assertEqual(self.events["plans"][0][1]["title"], "E2E 文件写入")

        # A2: 两个动作都真实执行（真 ActionWorker + 真 capabilities）
        self.assertEqual(
            [a[0] for a in self.events["actions"]],
            ["overwrite_text_file", "append_text_file"],
        )

        # A3: 真实文件内容验证（真写入）
        with open(self.target, encoding="utf-8-sig") as fh:
            # file_ops 用 utf-8-sig 写入（Windows 记事本兼容，带 BOM）；
            # append 在已有 BOM 文件上不再重复产生 BOM。
            self.assertEqual(fh.read(), "覆盖后内容追加行")

        # B: undo 凭据真实传递（凭据链修复核心）
        for name, outcome, signals in self.events["actions"]:
            self.assertIsNotNone(outcome["backup"], f"{name} 应产出备份凭据")
            self.assertTrue(
                os.path.isfile(outcome["backup"]),
                f"备份文件应真实存在：{outcome['backup']}",
            )
            ok_sig = signals.get("ok")
            self.assertIsNotNone(ok_sig, "ok Signal 应触发")
            self.assertTrue(
                ok_sig[5], "ok Signal 第 6 参数（undo_backup）应为非空"
            )

        # C: 收尾成功（催办后补完）
        self.assertEqual(ok, ["现在真的完成了"])
        self.assertEqual(err, [])
        self.assertFalse(worker.last_workflow_has_failure)
        self.assertEqual(worker.max_steps, 8)
        self.assertEqual(worker._vision_model_override(), "agnes-vision-test")

        # v0.13.0：AgentRuntime 真链接线——事件日志、统一契约、恢复对账。
        runtime = worker.agent_runtime
        self.assertIsNotNone(runtime, "真执行链路必须建立 AgentRuntime")
        kinds = [e["kind"] for e in runtime.journal.events()]
        for expected in ("plan", "claim", "verified", "replan", "task_end"):
            self.assertIn(expected, kinds, f"事件日志缺 {expected}: {kinds}")
        recovery = runtime.recover()
        self.assertTrue(
            all(s["action"] in ("skip", "reobserve", "pending")
                for s in recovery["steps"])
        )
        self.assertTrue(
            all(s["idempotency_key"] for s in recovery["steps"]),
            "恢复建议必须带幂等键"
        )

    # ------------------------------------------------------------------
    def test_workflow_failure_marks_has_failure(self):
        """D：步骤被拒 → last_workflow_has_failure=True（不执行任何动作）。"""
        cfg = {
            "ai": {"stream": False},
            "agent": {"max_steps": 6},
            "permissions": {"allow_all_once": True},
        }
        plan_args = {
            "title": "E2E 失败链路",
            "steps": [
                {"tool": "overwrite_text_file",
                 "arguments": {"path": self.target, "content": "不应写入"},
                 "reason": "会被拒绝", "depends_on": [], "on_fail": "abort"},
            ],
            "approval_scope": "all_once",
        }
        api_side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("propose_plan", plan_args, "c1")]},
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("overwrite_text_file",
                                      {"path": self.target, "content": "不应写入"},
                                      "c2")]},
            {"role": "assistant", "content": "收到，不做了"},
        ]

        def on_action(request_id, name, arguments):
            worker.resolve_action(request_id, False, "用户拒绝", status="cancelled")

        worker, ok, err = self._make_worker(cfg, on_action)
        with patch("app.ai_client.call_api", side_effect=api_side_effect):
            worker.run()

        with open(self.target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "原始内容\n")
        self.assertTrue(worker.last_workflow_has_failure)

    def test_limits_and_vision_default(self):
        """E：max_steps 上限钳制 32 / 默认 12 / vision 默认 deepseek-flash。"""
        big = ai_client.ChatWorker(
            {"ai": {}, "agent": {"max_steps": 99}},
            [{"role": "user", "content": "x"}],
        )
        self.assertEqual(big.max_steps, 32)
        default = ai_client.ChatWorker(
            {"ai": {}}, [{"role": "user", "content": "x"}],
        )
        self.assertEqual(default.max_steps, 12)
        self.assertEqual(default._vision_model_override(), "deepseek-flash")


if __name__ == "__main__":
    unittest.main(verbosity=2)
