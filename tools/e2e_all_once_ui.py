# -*- coding: utf-8 -*-
"""v0.19.0 端到端实测：all_once 真执行 → 真任务日志 → 真面板展示 + T3 对照。

真链路：真 ChatWorker（只 mock 模型 API 响应）→ 真 plan 批准范围 →
真 action_batch_info（all_once/batch_approved）→ 真 ActionWorker
（真 revalidate/execute/verify）→ 真 MemoryStore 任务日志 →
真 TaskPanel 渲染「执行方式 / 进度条 / 步骤明细」；并设置页真配置往返。

只 mock 模型响应与文件写入白名单目录（与 v0.12.0 E2E 同一标准手法）。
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

from PySide6.QtWidgets import QApplication

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import ai_client, config as cfg  # noqa: E402
from app import batch_presentation as bp  # noqa: E402
from app import capabilities as caps  # noqa: E402
from app.memory import MemoryStore  # noqa: E402
from app.settings_panel import SettingsPanel  # noqa: E402
from app.task_panel import TaskPanel  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)
_app.setQuitOnLastWindowClosed(False)

_spec = importlib.util.spec_from_file_location(
    "pet_main_v019", os.path.join(ROOT, "main.py")
)
main_mod = importlib.util.module_from_spec(_spec)
sys.modules["pet_main_v019"] = main_mod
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


class _Pet:
    pet_size = 136
    opacity = 0.92
    always_on_top = True
    hotkey_ok = True
    pet_name = "xuegao"

    def apply_hotkey(self, value):
        return True, "已注册"

    def apply_appearance(self, **kwargs):
        pass

    def apply_skin(self, name):
        return True


class _ChatStub:
    def apply_config(self, value):
        self.config = value

    def log_audit_event(self, *args):
        return True


class _VoiceStub:
    def set_enabled(self, value):
        pass

    def set_always_on_top(self, value):
        pass


class E2EAllOnceUI(unittest.TestCase):
    def setUp(self):
        if main_mod is None:
            self.skipTest("main.py 加载失败（环境限制）")
        self.tmp = tempfile.mkdtemp(prefix="pet_e2e_v019_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patcher = patch("app.file_ops.whitelist_roots", return_value=[self.tmp])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = MemoryStore(path=os.path.join(self.tmp, "memory.db"))
        self.addCleanup(self.store.close)
        self.batch_events = []
        self.actions = []
        self.action_errors = []
        self.target = os.path.join(self.tmp, "e2e_target.txt")
        self.target_b = os.path.join(self.tmp, "e2e_target_b.txt")
        for path in (self.target, self.target_b):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("原始内容\n")

    def _make_worker(self, config, on_action):
        worker = ai_client.ChatWorker(
            config, [{"role": "user", "content": "E2E v0.19"}]
        )
        ok, err = [], []
        worker.action_batch_info.connect(
            lambda request_id, info: self.batch_events.append((request_id, dict(info)))
        )
        worker.action_requested.connect(on_action)
        worker.plan_requested.connect(
            lambda request_id, plan: worker.resolve_plan(request_id, True, "自动批准")
        )
        worker.finished_ok.connect(ok.append)
        worker.finished_err.connect(err.append)
        return worker, ok, err

    def _ui_execute(self, name, arguments, batch):
        """复刻 main.run_action_async 的真执行段（真 ActionWorker + 真工具）。"""
        label, value = caps.validate(name, arguments, policy=None)
        outcome = {"result": "", "status": "failed", "backup": None}

        def executor(action_name, action_value):
            result = caps.execute(action_name, action_value)
            image_url, undo_backup = None, None
            if isinstance(result, dict):
                undo_backup = result.get("backup") or None
                result = str(result.get("summary") or result.get("message") or "")
            verified, note = caps.verify(action_name, action_value)
            if note:
                result = f"{result} {note}"
            outcome["result"] = str(result)
            outcome["status"] = "completed" if verified is not False else "unknown"
            outcome["backup"] = undo_backup
            return result, outcome["status"], image_url, undo_backup

        worker = main_mod.ActionWorker(
            name, {"label": label, "value": value}, None, executor, batch=batch
        )
        signals = {}
        worker.ok.connect(
            lambda lbl, result, status, was_batch, image_url, undo_backup:
            signals.update({"ok": (was_batch, result, status)})
        )
        worker.failed.connect(
            lambda lbl, message, denied, was_batch:
            signals.update({"failed": (was_batch, message)})
        )
        worker.run()
        return outcome, signals

    def _log_action(self, task_id, step, name, detail, outcome, batch):
        """复刻 main.run_action_async 写任务日志的凭据（批量前缀）。"""
        action_id = self.store.begin_task_action(task_id, name, detail, plan_step=step)
        result = ("计划内批量执行：" if batch else "") + outcome["result"]
        self.store.finish_task_action(
            action_id, task_id, name, detail, True, result, outcome["status"]
        )
        self.actions.append((name, batch, result))

    def _panel_for(self, task_id):
        from types import SimpleNamespace
        panel = TaskPanel(SimpleNamespace(memory=self.store))
        self.addCleanup(panel.close)
        self.addCleanup(panel.deleteLater)
        return panel

    def test_all_once_plan_is_visible_as_authorized_batch(self):
        plan_args = {
            "title": "E2E 一次批准",
            "approval_scope": "all_once",
            "steps": [
                {"tool": "overwrite_text_file",
                 "arguments": {"path": self.target, "content": "整条授权已完成"},
                 "reason": "真写入", "on_fail": "abort"},
                {"tool": "overwrite_text_file",
                 "arguments": {"path": self.target_b, "content": "第二步已完成"},
                 "reason": "另一个独立文件，快照不会随前一步变化", "on_fail": "abort"},
            ],
        }
        task_id = self.store.start_task("整条授权写文件")
        self.store.update_task_plan(
            task_id, "E2E 一次批准", 2, plan=plan_args
        )
        response = [
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("propose_plan", plan_args, "c1")]},
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("overwrite_text_file",
                                      plan_args["steps"][0]["arguments"], "c2")]},
            # 宣告完成但计划未走完 → 触发一次收尾催办
            {"role": "assistant", "content": "先写到这"},
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("overwrite_text_file",
                                      plan_args["steps"][1]["arguments"], "c4")]},
            {"role": "assistant", "content": "全部完成"},
        ]

        def on_action(request_id, name, arguments):
            # 回调里绝不放断言：一旦断言失败会卡住 worker 等不到 resolve。
            outcome = {"result": "回调异常", "status": "failed"}
            try:
                info = next((i for rid, i in self.batch_events if rid == request_id), {})
                batch = bool(info.get("batch_approved"))
                outcome, signals = self._ui_execute(name, arguments, batch=batch)
                if "ok" not in signals:
                    self.action_errors.append(f"{name}: {signals}")
                step = len(self.actions) + 1
                self._log_action(
                    task_id, step, name, arguments.get("path", name), outcome, batch
                )
            except Exception as exc:
                self.action_errors.append(f"{name}: {type(exc).__name__}: {exc}")
            worker.resolve_action(
                request_id, outcome["status"] == "completed", outcome["result"],
                status=outcome["status"],
            )

        worker, ok, err = self._make_worker(
            {"ai": {"stream": False}, "agent": {"max_steps": 8},
             "permissions": {"allow_all_once": True}}, on_action,
        )
        with patch("app.ai_client.call_api", side_effect=response):
            worker.run()

        self.assertEqual(
            ok, ["全部完成"],
            f"err={err} actions={self.actions} batch_events={self.batch_events}",
        )
        self.assertEqual(err, [])
        self.assertEqual(self.action_errors, [])
        with open(self.target, encoding="utf-8-sig") as fh:
            self.assertEqual(fh.read(), "整条授权已完成")
        with open(self.target_b, encoding="utf-8-sig") as fh:
            self.assertEqual(fh.read(), "第二步已完成")
        self.assertEqual(
            len(self.batch_events), 2,
            f"events={self.batch_events} actions={self.actions}",
        )
        self.assertTrue(all(i["all_once"] and i["batch_approved"]
                            for _, i in self.batch_events))
        self.assertTrue(all(batch for _, batch, _ in self.actions))

        self.store.finish_task(task_id, "completed")
        panel = self._panel_for(task_id)
        self.assertEqual(panel.table.item(0, 4).text(), "整条授权 2")
        bar = panel.table.cellWidget(0, 5)
        self.assertEqual(bar.format(), "整条授权 2/2")
        self.assertIn("#7C5AA6", bar.styleSheet())
        self.assertIn("执行前仍复核目标", bar.toolTip())
        panel.table.selectRow(0)
        self.assertIn("① overwrite_text_file — 整条授权", panel.batch_detail.toPlainText())

    def test_t3_three_single_steps_show_individual_not_batch(self):
        task_id = self.store.start_task("新建 3 个文件（T3）")
        paths = [os.path.join(self.tmp, f"fangliang-{letter}.md") for letter in "abc"]
        # overwrite_text_file 只接受已存在的靶文件；先建空靶，
        # 三次单步真写入仍走同一条免计划批准确认链。
        for path in paths:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("原始内容\n")
        response = []
        for index, path in enumerate(paths, 1):
            response.append({
                "role": "assistant", "content": "",
                "tool_calls": [tool_call(
                    "overwrite_text_file", {"path": path, "content": "测试"}, f"c{index}"
                )],
            })
        response.append({"role": "assistant", "content": "三个文件已建好"})

        def on_action(request_id, name, arguments):
            outcome = {"result": "回调异常", "status": "failed"}
            try:
                info = next((i for rid, i in self.batch_events if rid == request_id), {})
                if info.get("batch_approved"):
                    self.action_errors.append("没有计划批准，不该批量放行")
                outcome, signals = self._ui_execute(name, arguments, batch=False)
                if "ok" not in signals:
                    self.action_errors.append(f"{name}: {signals}")
                self._log_action(
                    task_id, 0, name, arguments.get("path", name), outcome, False
                )
            except Exception as exc:
                self.action_errors.append(f"{name}: {type(exc).__name__}: {exc}")
            worker.resolve_action(
                request_id, outcome["status"] == "completed", outcome["result"],
                status=outcome["status"],
            )

        worker, ok, err = self._make_worker(
            {"ai": {"stream": False}, "agent": {"max_steps": 8},
             "permissions": {"allow_all_once": True}}, on_action,
        )
        with patch("app.ai_client.call_api", side_effect=response):
            worker.run()

        self.assertEqual(ok, ["三个文件已建好"])
        self.assertEqual(err, [])
        self.assertEqual(self.action_errors, [])
        self.assertEqual(self.batch_events, [])
        self.assertEqual(len(self.actions), 3)
        self.assertTrue(all(os.path.isfile(path) for path in paths))
        self.assertTrue(all(not batch for _, batch, _ in self.actions))

        self.store.finish_task(task_id, "completed")
        panel = self._panel_for(task_id)
        self.assertEqual(panel.table.item(0, 4).text(), "单项 3")
        bar = panel.table.cellWidget(0, 5)
        self.assertEqual(bar.format(), "单项 3/3")
        self.assertIn("#9AA0A6", bar.styleSheet())
        panel.table.selectRow(0)
        self.assertEqual(panel.batch_detail.toPlainText().count("计划外单步请求"), 3)

    def test_snapshot_drift_degrades_to_individual_and_panel_reveals_it(self):
        """真实现象：同文件 append 的计划值带快照，前步写入后快照变了 → 降级单步。

        这是可视化要暴露的真实风险：进度条仍显示 2/2，但执行方式列必须
        如实显示「整条授权 1 · 单项 1」，不能虚报全批量。
        """
        plan_args = {
            "title": "同文件覆盖再追加",
            "approval_scope": "all_once",
            "steps": [
                {"tool": "overwrite_text_file",
                 "arguments": {"path": self.target, "content": "覆盖后"},
                 "reason": "先覆盖", "on_fail": "abort"},
                {"tool": "append_text_file",
                 "arguments": {"path": self.target, "content": "追加行"},
                 "reason": "再追加", "on_fail": "abort"},
            ],
        }
        task_id = self.store.start_task("覆盖再追加")
        self.store.update_task_plan(task_id, "同文件覆盖再追加", 2, plan=plan_args)
        response = [
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("propose_plan", plan_args, "c1")]},
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("overwrite_text_file",
                                      plan_args["steps"][0]["arguments"], "c2")]},
            {"role": "assistant", "content": "先到这"},
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("append_text_file",
                                      plan_args["steps"][1]["arguments"], "c4")]},
            {"role": "assistant", "content": "完成"},
        ]

        def on_action(request_id, name, arguments):
            outcome = {"result": "回调异常", "status": "failed"}
            try:
                info = next((i for rid, i in self.batch_events if rid == request_id), {})
                batch = bool(info.get("batch_approved"))
                outcome, signals = self._ui_execute(name, arguments, batch=batch)
                if "ok" not in signals:
                    self.action_errors.append(f"{name}: {signals}")
                self._log_action(
                    task_id, len(self.actions) + 1, name,
                    arguments.get("path", name), outcome, batch,
                )
            except Exception as exc:
                self.action_errors.append(f"{name}: {type(exc).__name__}: {exc}")
            worker.resolve_action(
                request_id, outcome["status"] == "completed", outcome["result"],
                status=outcome["status"],
            )

        worker, ok, err = self._make_worker(
            {"ai": {"stream": False}, "agent": {"max_steps": 8},
             "permissions": {"allow_all_once": True}}, on_action,
        )
        with patch("app.ai_client.call_api", side_effect=response):
            worker.run()

        self.assertEqual(ok, ["完成"])
        self.assertEqual(err, [])
        self.assertEqual(self.action_errors, [])
        self.assertEqual([batch for _, batch, _ in self.actions], [True, False])

        self.store.finish_task(task_id, "completed")
        panel = self._panel_for(task_id)
        self.assertEqual(panel.table.item(0, 4).text(), "整条授权 1 · 单项 1")
        self.assertEqual(panel.table.cellWidget(0, 5).format(), "整条授权 2/2")
        panel.table.selectRow(0)
        self.assertIn("单项", panel.batch_detail.toPlainText())

    def test_settings_lesson_roundtrips_with_real_config(self):
        config = cfg.load()
        config["permissions"]["allow_all_once"] = True
        config_path = os.path.join(self.tmp, "config.json")
        with open(config_path, "w", encoding="utf-8") as fh:
            json.dump(config, fh, ensure_ascii=False)
        old = (cfg.CONFIG_PATH, cfg.APP_DATA_DIR, cfg.KEY_FILE, cfg.MEMORY_DB)
        cfg.CONFIG_PATH = config_path
        cfg.APP_DATA_DIR = self.tmp
        cfg.KEY_FILE = os.path.join(self.tmp, "key.dat")
        cfg.MEMORY_DB = os.path.join(self.tmp, "settings-memory.db")
        self.addCleanup(lambda: setattr(cfg, "CONFIG_PATH", old[0]))
        self.addCleanup(lambda: setattr(cfg, "APP_DATA_DIR", old[1]))
        self.addCleanup(lambda: setattr(cfg, "KEY_FILE", old[2]))
        self.addCleanup(lambda: setattr(cfg, "MEMORY_DB", old[3]))
        with patch("app.settings_panel.explorer_menu.is_enabled", return_value=False):
            panel = SettingsPanel(_Pet(), _ChatStub(), _VoiceStub())
        self.addCleanup(panel.close)
        self.addCleanup(panel.deleteLater)
        self.assertTrue(panel.allow_all_once_check.isChecked())
        text = panel.all_once_lesson_label.text()
        self.assertEqual(text, bp.lesson_text())
        self.assertIn("设置 → 权限 → 工作流", text)
        self.assertIn("执行方式", text)


if __name__ == "__main__":
    unittest.main()
