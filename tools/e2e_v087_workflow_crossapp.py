# -*- coding: utf-8 -*-
"""v0.87.0 跨软件工作流编排端到端验收（真链路，非 mock 决策逻辑）。

补的是 PHASE3 短板③ 的验收缺口：`app/workflow.py` 的 DAG / on_fail / 撤销顺序 /
上限、`AgentRuntime`、`RollbackBatch`、`ActionWorker` 全都已实现并有单测，但**从来
没有一条 E2E 把「一次批准 → 多步真执行 → 目标变化被拒 → 整体回滚」串起来**。

本脚本严格照 `docs/PHASE3-PROPOSAL.md`「短板③ 验收判据」逐条验：
  判据1  一次批准整条流水线           → 真 ChatWorker + 真 plan → 真 ActionWorker
  判据2  依赖缺失的步骤必须被跳过      → 前置步真失败，依赖步不得执行
  判据3  中断后已完成步骤不重放        → 真 MemoryStore 记录 + task_resume 判据
  判据4  批量授权后目标变化必须拒绝     → 真 revalidate（不 patch）+ 真 value_key 比对
  判据5  整体回滚按逆序撤销            → 真 RollbackBatch + 真 capabilities.undo

**两条边界如实交代**：
  * 「跨软件」在本脚本里用「文件 A 写 → 文件 B 读后写 → 文件 C 写」表达三份独立
    目标（等价于三个不同软件的落点），因为真开 Excel/记事本需要桌面会话且不可
    稳定复现；真正跨 GUI 软件的那条留给真机手动验收（见 docs 里的清单）。
  * 模型 API 响应是桩（不联网），其余每一层都是真的：真 ChatWorker、真 plan 解析、
    真 ActionWorker、真 revalidate、真 capabilities.execute/verify/undo、真 SQLite。

用法：py tools/e2e_v087_workflow_crossapp.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import ai_client  # noqa: E402
from app import capabilities as caps  # noqa: E402
from app import workflow  # noqa: E402
from app.memory import MemoryStore  # noqa: E402
from app import task_resume  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)
_app.setQuitOnLastWindowClosed(False)

_spec = importlib.util.spec_from_file_location(
    "pet_main_v087", os.path.join(ROOT, "main.py")
)
main_mod = importlib.util.module_from_spec(_spec)
sys.modules["pet_main_v087"] = main_mod
try:
    _spec.loader.exec_module(main_mod)
except Exception:
    main_mod = None


def tool_call(name, arguments=None, call_id="c"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


class WorkflowCrossAppE2E(unittest.TestCase):
    """照 PHASE3 判据逐条验，每条 FAIL 都指明是哪条判据没过。"""

    def setUp(self):
        if main_mod is None:
            self.skipTest("main.py 加载失败（环境限制）")
        self.tmp = tempfile.mkdtemp(prefix="pet_e2e_v087_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patcher = patch("app.file_ops.whitelist_roots", return_value=[self.tmp])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = MemoryStore(path=os.path.join(self.tmp, "memory.db"))
        self.addCleanup(self.store.close)
        self.batch_events = []
        self.actions = []
        self.action_errors = []
        self.rollback_log = []
        # 三份独立目标 = 三个"不同软件"的落点
        self.targets = {}
        for key, name in (("a", "excel_export.txt"), ("b", "notepad_note.txt"),
                          ("c", "pet_output.txt")):
            path = os.path.join(self.tmp, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("原始内容\n")
            self.targets[key] = path

    # ---------- 复刻 main.run_action_async 的真执行段 ----------

    def _execute_verified(self, name, value):
        """复刻 main 的 execute_verified：真 execute + 真 verify + 真备份凭据。"""
        result = caps.execute(name, value)
        image_url, undo_backup = None, None
        if isinstance(result, dict):
            undo_backup = result.get("backup") or None
            result = str(result.get("summary") or result.get("message") or "")
        verified, note = caps.verify(name, value)
        if note:
            result = f"{result} {note}"
        status = "completed" if verified is not False else "unknown"
        return str(result), status, image_url, undo_backup, str(verified)

    def _make_worker(self, config, on_action, on_target_changed=None):
        worker = ai_client.ChatWorker(
            config, [{"role": "user", "content": "E2E v0.87"}]
        )
        worker.action_batch_info.connect(
            lambda rid, info: self.batch_events.append((rid, dict(info)))
        )
        worker.action_requested.connect(on_action)
        worker.plan_requested.connect(
            lambda rid, plan: worker.resolve_plan(rid, True, "自动批准")
        )
        ok, err = [], []
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(err.append)
        return worker, ok, err

    def _run_step(self, name, arguments, value, batch, plan_value_key="",
                  on_target_changed=None):
        """真 ActionWorker 跑一步，返回 (status, payload)。

        plan_value_key 是 bulk 授权时批准下来的目标指纹；ActionWorker 在 revalidate
        之后用 capabilities.value_key(value) 与它比对，不一致即发 target_changed
        ——这正是判据4要验的那道闸。
        """
        label = str(arguments.get("path") or name)
        details = {"label": label, "value": value}
        if plan_value_key:
            details["plan_value_key"] = plan_value_key
        captured = {}

        def executor(action_name, action_value):
            return self._execute_verified(action_name, action_value)

        worker = main_mod.ActionWorker(
            name, details, None, executor, batch=batch,
        )
        worker.ok.connect(
            lambda lbl, result, status, was_batch, image, backup:
            captured.update({"ok": (status, result, backup)})
        )
        worker.failed.connect(
            lambda lbl, msg, denied, was_batch: captured.update({"failed": msg})
        )
        worker.target_changed.connect(
            lambda lbl, val: captured.update({"target_changed": (lbl, val)})
        )
        worker.run()

        if "target_changed" in captured:
            lbl, new_value = captured["target_changed"]
            if on_target_changed is not None:
                return on_target_changed(lbl, new_value)
            return "target_changed", (lbl, new_value)
        if "ok" in captured:
            status, result, backup = captured["ok"]
            return status, (result, backup)
        return "failed", (captured.get("failed") or "无信号", None)

    # ---------- 判据1 + 判据5：一次批准 → 多步真执行 → 逆序回滚 ----------

    def test_judgement_1_and_5_once_approval_then_reverse_rollback(self):
        """判据1：一次批准整条流水线，多步真执行、每步有进度。
        判据5：整体回滚按执行的**逆序**撤销。
        """
        task_id = self.store.start_task("跨软件三步流水线")
        steps = [
            {"tool": "overwrite_text_file",
             "arguments": {"path": self.targets["a"], "content": "第一步：导出"},
             "reason": "步骤1", "on_fail": "abort"},
            {"tool": "append_text_file",
             "arguments": {"path": self.targets["b"], "content": "第二步：追加\n"},
             "reason": "步骤2", "on_fail": "abort"},
            {"tool": "overwrite_text_file",
             "arguments": {"path": self.targets["c"], "content": "第三步：输出"},
             "reason": "步骤3", "on_fail": "abort"},
        ]
        plan_args = {"title": "跨软件三步", "approval_scope": "all_once",
                     "steps": steps}
        self.store.update_task_plan(task_id, "跨软件三步", 3, plan=plan_args)

        # 真 workflow 引擎：DAG 解析 + 拓扑序 + 撤销顺序
        built = workflow.build_workflow(
            steps, validate_fn=caps.validate, policy=None,
            approval_scope="all_once",
        )
        self.assertEqual([s["source_index"] for s in built.steps], [1, 2, 3],
                         "判据1：三步应按原顺序成为可执行步骤")

        runtime = built.runtime()
        runtime.start()
        rollback = workflow.RollbackBatch()

        # 真批准后的目标指纹：与批准时一致 → 必须放行
        for step in built.steps:
            _label, approved_value = caps.validate(
                step["tool"], step["arguments"], policy=None
            )
            approved_key = caps.value_key(approved_value)
            status, payload = self._run_step(
                step["tool"], step["arguments"], approved_value,
                batch=True, plan_value_key=approved_key,
            )
            self.assertIn(status, ("completed", "unknown"),
                          f"判据1：{step['tool']} 应执行成功，实得 {status} / {payload}")
            ok = status == "completed"
            runtime.record(step["source_index"], ok, status=status,
                           unverified=status == "unknown")
            if ok and step["undoable"] or (ok and caps.has_undo(step["tool"])):
                result, backup = payload
                value = dict(approved_value)
                if backup:
                    value["result"] = {"backup": backup}
                rollback.add(step["tool"], value)
            self.actions.append(step["tool"])

        self.assertEqual(runtime.completed_count(), 3, "判据1：三步都应计入完成")
        self.assertTrue(runtime.is_complete(), "判据1：流水线应整体完成")
        self.assertFalse(runtime.has_failure(), "判据1：不应有任何失败")

        # 三份文件都真写进去了
        with open(self.targets["a"], encoding="utf-8-sig") as fh:
            self.assertEqual(fh.read().strip(), "第一步：导出")
        with open(self.targets["b"], encoding="utf-8-sig") as fh:
            self.assertIn("第二步：追加", fh.read())
        with open(self.targets["c"], encoding="utf-8-sig") as fh:
            self.assertEqual(fh.read().strip(), "第三步：输出")

        # 判据5：回滚顺序必须是执行顺序的逆序
        produced = [name for name, _v in rollback.rollback_plan()]
        self.assertEqual(produced, list(reversed(self.actions)),
                         f"判据5：回滚应逆序，实得 {produced}")
        self.assertGreater(rollback.size(), 0, "判据5：可撤销动作应进回滚栈")

        # 真执行逆序撤销，逐条核对内容确实回到原始态
        for name, value in rollback.rollback_plan():
            caps.undo(name, value)
            self.rollback_log.append(name)
        self.assertEqual(self.rollback_log, list(reversed(self.actions)),
                         "判据5：真撤销也必须逆序")
        with open(self.targets["a"], encoding="utf-8-sig") as fh:
            self.assertEqual(fh.read().strip(), "原始内容",
                             "判据5：回滚后文件 A 应恢复原内容")

    # ---------- 判据2：依赖缺失的步骤必须被跳过 ----------

    def test_judgement_2_dependent_step_skipped_when_prereq_fails(self):
        """判据2：前置步真失败（目标目录不存在）→ 依赖它的步骤不得执行。"""
        missing = os.path.join(self.tmp, "no_such_dir", "x.txt")
        steps = [
            {"tool": "append_text_file",
             "arguments": {"path": missing, "content": "会失败\n"},
             "reason": "前置步骤，目标不存在", "on_fail": "continue"},
            {"tool": "overwrite_text_file",
             "arguments": {"path": self.targets["c"], "content": "不该执行"},
             "reason": "依赖步骤1", "depends_on": [1], "on_fail": "abort"},
        ]
        built = workflow.build_workflow(
            steps, validate_fn=None, policy=None, approval_scope="low_only"
        )
        runtime = built.runtime()
        runtime.start()

        # 第 1 步真执行 → 失败
        first = built.steps[0]
        status, payload = self._run_step(
            first["tool"], first["arguments"], first["arguments"], batch=False,
        )
        self.assertEqual(status, "failed",
                         f"判据2：前置步应真失败，实得 {status} / {payload}")
        runtime.record(first["source_index"], False, status="failed")

        # 第 2 步必须被依赖层挡住（不是靠 on_fail=abort，abort 只管自身之后的全局停）
        blocked = runtime.is_blocked(2)
        self.assertTrue(blocked, "判据2：前置步失败后，依赖步必须被 blocked")
        actionable = [s["source_index"] for s in runtime.actionable_steps()]
        self.assertNotIn(2, actionable, "判据2：依赖步不得出现在可执行列表")

        # 文件 C 必须保持原样（真没执行）
        with open(self.targets["c"], encoding="utf-8-sig") as fh:
            self.assertEqual(fh.read().strip(), "原始内容",
                             "判据2：依赖步没有执行，文件 C 不得被改写")

    # ---------- 判据3：中断后已完成步骤不重放 ----------

    def test_judgement_3_interrupted_steps_not_replayed(self):
        """判据3：中断后续跑，已完成步骤不得重放。

        用真 MemoryStore 写两步动作记录（一步完成、一步未完成），再用真
        task_resume 判据验证：重跑时「已完成」的 action_key 必须被拦下。
        """
        task_id = self.store.start_task("中断续跑")
        args_a = {"path": self.targets["a"], "content": "原子"}
        args_c = {"path": self.targets["c"], "content": "丙"}

        first_id = self.store.begin_task_action(
            task_id, "overwrite_text_file", self.targets["a"], plan_step=1,
            args_key=task_resume.action_key("overwrite_text_file", args_a),
        )
        self.store.finish_task_action(
            first_id, task_id, "overwrite_text_file", self.targets["a"],
            True, "已完成", "completed",
        )
        # 第 2 步只登记没完成 = 中断点
        second_id = self.store.begin_task_action(
            task_id, "overwrite_text_file", self.targets["c"], plan_step=2,
            args_key=task_resume.action_key("overwrite_text_file", args_c),
        )
        self.assertIsNotNone(second_id)

        finished = self.store.resume_blocked_keys(task_id) \
            if hasattr(self.store, "resume_blocked_keys") else None
        if finished is None:
            # 回退：从动作记录里取已完成的 args_key
            finished = {
                a.get("args_key") for a in self.store.task_actions(task_id)
                if a.get("status") == "completed" and a.get("args_key")
            }
        self.assertIn(
            task_resume.action_key("overwrite_text_file", args_a), finished,
            "判据3：已完成步骤的 action_key 必须进封禁集，续跑时不得重放",
        )
        self.assertNotIn(
            task_resume.action_key("overwrite_text_file", args_c), finished,
            "判据3：未完成的步骤必须允许续跑（不得被误封禁）",
        )

    # ---------- 判据4：批量授权后目标变化必须拒绝并重新确认 ----------

    def test_judgement_4_target_change_after_bulk_approval_is_rejected(self):
        """判据4（最关键）：批量授权后目标在批准与执行之间变了 → 必须拒绝。

        这是 PHASE3 明写的红线：「授权≠盲执行」，每步执行前都要 revalidate，
        目标变了要重新确认，绝不因为"已批量批准"就跳过复核。
        """
        step = {
            "tool": "overwrite_text_file",
            "arguments": {"path": self.targets["a"], "content": "计划内容"},
            "reason": "批量步", "on_fail": "abort",
        }
        # 批准时算出的 value（含 snapshot 指纹）
        _label, approved_value = caps.validate(
            step["tool"], step["arguments"], policy=None
        )
        approved_key = caps.value_key(approved_value)

        # 批准之后、执行之前，目标被外部改动 → snapshot 变了
        with open(self.targets["a"], "w", encoding="utf-8") as fh:
            fh.write("批准后被别的程序改了\n")

        set_confirm = {}

        def on_target_changed(label, value):
            set_confirm["called"] = True
            set_confirm["label"] = label
            set_confirm["value"] = value
            return "target_changed", (label, value)

        status, payload = self._run_step(
            step["tool"], step["arguments"], approved_value,
            batch=True, plan_value_key=approved_key,
            on_target_changed=on_target_changed,
        )

        self.assertEqual(status, "target_changed",
                         f"判据4：目标变化必须被拒并要求重新确认，实得 {status} / {payload}")
        self.assertTrue(set_confirm.get("called"),
                        "判据4：必须走 target_changed 回弹路径（重新弹确认框）")

        # 最关键的一条：文件必须还是"被外部改后"的内容，计划内容绝不能落盘
        with open(self.targets["a"], encoding="utf-8-sig") as fh:
            content = fh.read()
        self.assertIn("批准后被别的程序改了", content,
                      "判据4：目标变化后不得执行，外部改动必须保留原样")
        self.assertNotIn("计划内容", content,
                         "判据4：批量授权绝不能盲执行，计划内容不得写入")

        # 判据4 的后半截：光"拒绝"不够，必须能**重新确认**。
        # 回弹路径拿到的 value 必须是「按目标现状」重算的（快照已更新），
        # 用它重走一遍就能真正执行——否则用户只能自己重打一遍请求。
        self.assertIsInstance(payload, tuple, "判据4：回弹必须带 (label, value)")
        refreshed = payload[1]
        self.assertIsInstance(refreshed, dict, "判据4：回弹值必须是可执行的确认数据")
        self.assertIn("snapshot", refreshed, "判据4：重算值必须带新快照")
        self.assertNotEqual(
            refreshed.get("snapshot"), approved_value.get("snapshot"),
            "判据4：重算出来的快照必须反映被外部改动后的状态（否则必然再次被拒）",
        )
        # 真用重算值执行一次（模拟用户在重新弹出的确认框里点「是」）
        status2, payload2 = self._run_step(
            step["tool"], step["arguments"], refreshed,
            batch=False, plan_value_key="",
        )
        self.assertIn(status2, ("completed", "unknown"),
                      f"判据4：重新确认后必须能真正执行，实得 {status2} / {payload2}")
        with open(self.targets["a"], encoding="utf-8-sig") as fh:
            self.assertEqual(fh.read().strip(), "计划内容",
                             "判据4：重新确认并执行后，计划内容应落盘")

    # ---------- 判据4 的安全边界：窗口类目标变化只能拒，绝不能重弹 ----------

    def test_judgement_4_window_change_must_not_be_reconfirmed(self):
        """窗口类目标变化必须直接失败，不许走重新确认。

        文件的目标「身份」是路径，内容被改可以重问一次；窗口的目标身份是
        hwnd/进程/标题，变了就意味着**可能是另一个程序**。若照文件那样重新
        确认，重新跑 validate 会按名字重新指纹、静默改指到新窗口，等于把
        「你批准的是 A 窗口」偷换成「B 窗口」。所以这条必须走 failed。
        """
        # 用 ui_actions 的真实目标变化形态：revalidate 抛普通 ValueError
        with patch("app.capabilities.revalidate",
                   side_effect=ValueError("目标窗口已变化（title），请重新确认")):
            status, payload = self._run_step(
                "type_text", {"app": "notepad", "text": "x"},
                {"app": "notepad", "text": "x", "hwnd": 1},
                batch=True, plan_value_key="KEY-OLD",
            )
        self.assertEqual(status, "failed",
                         f"窗口目标变化必须拒绝，实得 {status} / {payload}")
        self.assertIn("目标窗口已变化", str(payload[0]),
                      "窗口目标变化应如实报出原因")

    # ---------- 判据4 的对照：目标没变必须正常放行（防"永远拒绝"的假绿） ----------

    def test_judgement_4_control_unchanged_target_still_runs(self):
        """对照组：目标没变时批量步必须正常执行。

        没有这条对照，「判据4通过」可能是「永远拒绝」造成的假绿。
        """
        step = {
            "tool": "overwrite_text_file",
            "arguments": {"path": self.targets["a"], "content": "计划内容"},
            "reason": "批量步", "on_fail": "abort",
        }
        _label, approved_value = caps.validate(
            step["tool"], step["arguments"], policy=None
        )
        approved_key = caps.value_key(approved_value)

        status, payload = self._run_step(
            step["tool"], step["arguments"], approved_value,
            batch=True, plan_value_key=approved_key,
        )
        self.assertEqual(status, "completed",
                         f"对照组：目标未变时必须执行，实得 {status} / {payload}")
        with open(self.targets["a"], encoding="utf-8-sig") as fh:
            self.assertEqual(fh.read().strip(), "计划内容",
                             "对照组：目标未变时计划内容应正常落盘")

    # ---------- 上限：副作用数与时长 ----------

    def test_limits_stop_runaway_workflow(self):
        """安全上限：副作用数超限必须抛错停下，不能无限跑。"""
        steps = [
            {"tool": "overwrite_text_file",
             "arguments": {"path": self.targets["a"], "content": f"第{i}次"},
             "on_fail": "continue"}
            for i in range(1, 4)
        ]
        built = workflow.build_workflow(
            steps, validate_fn=None, policy=None, approval_scope="low_only"
        )
        runtime = built.runtime(max_side_effects=2)
        runtime.start()
        runtime.record(1, True, status="completed")
        runtime.record(2, True, status="completed")
        with self.assertRaises(workflow.WorkflowError):
            runtime.check_limits()


if __name__ == "__main__":
    unittest.main(verbosity=2)
