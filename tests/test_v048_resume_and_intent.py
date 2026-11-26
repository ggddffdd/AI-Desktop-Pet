"""v0.48.0 回归判据（改坏必红）：续跑按「工具 + 参数」封禁、可续跑范围、B11、B12。

对应自检报告 docs/SELF-AUDIT-20261126.md 的 B14 / B11 / B12 与阶段 2 验收
「中途打断能续跑且不重复已执行动作」。
"""
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import ai_client, config as cfg, intent, task_resume
from app.chat_panel import ChatPanel
from app.memory import MemoryStore, RESUMABLE_STATUSES
from app.task_panel import TaskPanel


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


# ---------------------------------------------------------------- B14 参数指纹
class ActionKeyTests(unittest.TestCase):
    def test_same_tool_and_params_give_same_key_regardless_of_key_order(self):
        a = task_resume.action_key("ui_click", {"title": "记事本", "auto_id": "15"})
        b = task_resume.action_key("ui_click", {"auto_id": "15", "title": "记事本"})
        self.assertEqual(a, b)
        self.assertTrue(a.startswith("ui_click#"))
        self.assertEqual(len(a.split("#", 1)[1]), 16)

    def test_different_param_value_or_tool_gives_different_key(self):
        base = task_resume.action_key("ui_click", {"auto_id": "15"})
        self.assertNotEqual(base, task_resume.action_key("ui_click", {"auto_id": "16"}))
        self.assertNotEqual(base, task_resume.action_key("ui_select", {"auto_id": "15"}))
        self.assertNotEqual(base, task_resume.action_key("ui_click", {}))

    def test_unserialisable_arguments_still_produce_a_stable_key(self):
        first = task_resume.action_key("type_text", {"items": {"a"}})
        second = task_resume.action_key("type_text", {"items": ["{'a'}"]})
        self.assertTrue(first and second)
        self.assertEqual(task_resume.action_key("type_text", {"items": ["{'a'}"]}), second)


class ReplayKeyTests(unittest.TestCase):
    def _actions(self):
        return [
            {"action": "ui_click", "approved": True, "status": "completed",
             "args_key": task_resume.action_key("ui_click", {"auto_id": "15"})},
            {"action": "type_text", "approved": True, "status": "started",
             "args_key": task_resume.action_key("type_text", {"text": "你好"})},
            {"action": "open_app", "approved": True, "status": "unknown"},
            # 失败 / 取消 / 未确认的行不封禁。
            {"action": "end_process", "approved": True, "status": "failed",
             "args_key": task_resume.action_key("end_process", {"pid": 10})},
            {"action": "delete_path", "approved": False, "status": "cancelled",
             "args_key": task_resume.action_key("delete_path", {"path": "x"})},
            # 没经用户确认却带了「已完成」状态的行：一律不封禁。
            {"action": "end_process", "approved": False, "status": "completed",
             "args_key": task_resume.action_key("end_process", {"pid": 11})},
        ]

    def test_rows_with_fingerprint_are_blocked_by_key_not_by_name(self):
        actions = self._actions()
        self.assertEqual(
            task_resume.replay_blocked_keys(actions),
            {task_resume.action_key("ui_click", {"auto_id": "15"}),
             task_resume.action_key("type_text", {"text": "你好"})},
        )
        self.assertEqual(task_resume.replay_blocked_action_names(actions), {"open_app"})

    def test_legacy_rows_without_fingerprint_fall_back_to_tool_name(self):
        actions = [{"action": "open_app", "approved": True, "status": "completed"}]
        self.assertEqual(task_resume.replay_blocked_keys(actions), set())
        self.assertEqual(task_resume.replay_blocked_action_names(actions), {"open_app"})


class JournalArgsKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "memory.db")
        self.store = MemoryStore(path=self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_fingerprint_survives_begin_and_finish(self):
        task_id = self.store.start_task("执行前落盘")
        key = task_resume.action_key("ui_click", {"auto_id": "15"})
        action_id = self.store.begin_task_action(
            task_id, "ui_click", "点击文件菜单", plan_step=2, args_key=key
        )
        self.assertTrue(self.store.finish_task_action(
            action_id, task_id, "ui_click", "点击文件菜单", True, "已点击", "completed"
        ))
        rows = self.store.task_actions(task_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["args_key"], key)
        self.assertEqual(rows[0]["status"], "completed")
        self.assertEqual(task_resume.replay_blocked_keys(rows), {key})

    def test_old_database_gets_args_key_column_and_old_rows_stay_legacy(self):
        task_id = self.store.start_task("旧库")
        self.store.log_task_action(task_id, "open_app", "打开记事本", True, "已启动", status="completed")
        self.store.close()
        if sqlite3.sqlite_version_info < (3, 35, 0):
            self.skipTest("本机 SQLite 不支持 DROP COLUMN")
        conn = sqlite3.connect(self.path)
        conn.execute("ALTER TABLE task_actions DROP COLUMN args_key")
        conn.commit()
        conn.close()
        self.store = MemoryStore(path=self.path)
        rows = self.store.task_actions(task_id)
        self.assertEqual(rows[0]["args_key"], "")
        self.assertEqual(task_resume.replay_blocked_action_names(rows), {"open_app"})
        self.assertEqual(task_resume.replay_blocked_keys(rows), set())


# ---------------------------------------------------------------- 可续跑范围
class ResumeStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_unfinished_statuses_are_resumable_and_completed_is_not(self):
        self.assertEqual(
            RESUMABLE_STATUSES, {"interrupted", "cancelled", "failed", "incomplete"}
        )
        for status in sorted(RESUMABLE_STATUSES):
            task_id = self.store.start_task("任务 " + status)
            self.assertTrue(self.store.finish_task(task_id, status, "原因 " + status))
            self.assertTrue(self.store.mark_task_resumed(task_id), status)
            row = self.store.task_row(task_id)
            self.assertEqual(row["status"], "running", status)
            self.assertEqual(row["resume_count"], 1, status)
        done = self.store.start_task("已完成")
        self.store.finish_task(done, "completed")
        self.assertFalse(self.store.mark_task_resumed(done))
        self.assertEqual(self.store.task_row(done)["status"], "completed")

    def test_running_task_cannot_be_resumed(self):
        task_id = self.store.start_task("运行中")
        self.assertFalse(self.store.mark_task_resumed(task_id))

    def test_resume_prompt_carries_last_error(self):
        prompt = task_resume.build_resume_prompt(
            {"id": 3, "goal": "整理文件", "error": "任务中断：模型轮数达到上限（24 轮）"}, []
        )
        self.assertIn("上次任务结束的原因", prompt)
        self.assertIn("模型轮数达到上限", prompt)
        self.assertIn("同一工具、同一参数的调用会被系统直接拦下", prompt)
        self.assertNotIn("上次任务结束的原因", task_resume.build_resume_prompt({"id": 3, "goal": "x"}, []))


class TaskPanelResumeScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _panel(self, status):
        tmp = tempfile.TemporaryDirectory()
        store = MemoryStore(path=os.path.join(tmp.name, "memory.db"))
        task_id = store.start_task("任务")
        store.finish_task(task_id, status, "原因")

        class FakeChat:
            memory = store

        panel = TaskPanel(FakeChat())
        return tmp, store, panel, task_id

    def _close(self, tmp, store, panel):
        panel.close()
        panel.deleteLater()
        store.close()
        tmp.cleanup()

    def test_continue_button_enabled_for_cancelled_and_failed(self):
        for status in ("cancelled", "failed", "incomplete"):
            tmp, store, panel, task_id = self._panel(status)
            try:
                panel.table.selectRow(0)
                self.app.processEvents()
                self.assertTrue(panel.continue_btn.isEnabled(), status)
                seen = []
                panel.continue_requested.connect(seen.append)
                panel._continue()
                self.assertEqual(seen, [task_id], status)
            finally:
                self._close(tmp, store, panel)

    def test_continue_button_disabled_for_completed(self):
        tmp, store, panel, _ = self._panel("completed")
        try:
            panel.table.selectRow(0)
            self.app.processEvents()
            self.assertFalse(panel.continue_btn.isEnabled())
            seen = []
            panel.continue_requested.connect(seen.append)
            panel._continue()
            self.assertEqual(seen, [])
            self.assertIn("不能继续", panel.status.text())
        finally:
            self._close(tmp, store, panel)


class ChatResumeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(self.tmp.name, "chat-memory.db")
        self.chat = ChatPanel({
            "ai": {"stream": False},
            "agent": {"max_model_rounds": 2},
            "system": {"enable_env_awareness": False},
        })

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def _capture(self):
        calls = []
        self.chat._start_worker = lambda messages, **kwargs: calls.append((messages, kwargs))
        return calls

    def test_stopped_task_resumes_with_keys_and_error(self):
        task_id = self.chat.memory.start_task("打开记事本并写介绍")
        key = task_resume.action_key("ui_click", {"auto_id": "15"})
        self.chat.memory.begin_task_action(
            task_id, "ui_click", "点击文件菜单", plan_step=1, args_key=key
        )
        self.chat.memory.finish_task(task_id, "cancelled")
        calls = self._capture()

        self.assertTrue(self.chat.resume_task(task_id))
        self.assertEqual(len(calls), 1)
        _messages, kwargs = calls[0]
        self.assertEqual(kwargs["resume_blocked_keys"], {key})
        self.assertEqual(kwargs["resume_blocked"], set())
        self.assertEqual(self.chat.memory.task_row(task_id)["status"], "running")

    def test_failed_task_prompt_carries_error(self):
        task_id = self.chat.memory.start_task("整理文件")
        self.chat.memory.finish_task(task_id, "failed", "网络连接中断")
        calls = self._capture()

        self.assertTrue(self.chat.resume_task(task_id))
        messages, _kwargs = calls[0]
        self.assertIn("整理文件", messages[-1]["content"])
        self.assertIn("网络连接中断", messages[-1]["content"])

    def test_running_or_completed_task_is_refused(self):
        task_id = self.chat.memory.start_task("还在跑")
        calls = self._capture()
        self.assertFalse(self.chat.resume_task(task_id))
        self.chat.memory.finish_task(task_id, "completed")
        self.assertFalse(self.chat.resume_task(task_id))
        self.assertEqual(calls, [])


class FingerprintPlumbingTests(unittest.TestCase):
    """action_proposed 带出指纹 → begin_action 落盘，全链路用同一套算法。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_proposed_details_carry_key_and_begin_action_stores_it(self):
        tmp = tempfile.TemporaryDirectory()
        old_db = cfg.MEMORY_DB
        cfg.MEMORY_DB = os.path.join(tmp.name, "chat-memory.db")
        chat = ChatPanel({
            "ai": {"stream": False}, "agent": {"max_model_rounds": 2},
            "system": {"enable_env_awareness": False},
        })
        try:
            task_id = chat.memory.start_task("输入文字")
            chat.current_task_id = task_id
            seen = []
            chat.action_proposed.connect(lambda rid, name, details: seen.append((name, details)))
            arguments = {"text": "你好"}
            chat._on_action_requested("r1", "type_text", arguments)
            self.assertEqual(len(seen), 1)
            name, details = seen[0]
            expected = task_resume.action_key("type_text", arguments)
            self.assertEqual(details["args_key"], expected)
            action_id = chat.begin_action(
                name, "输入 2 个字", plan_step=0, args_key=details["args_key"]
            )
            rows = chat.memory.task_actions(task_id)
            self.assertEqual(rows[0]["args_key"], expected)
            chat.log_action(
                name, "输入 2 个字", True, "已输入", status="completed", action_id=action_id
            )
            rows = chat.memory.task_actions(task_id)
            self.assertEqual(task_resume.replay_blocked_keys(rows), {expected})
        finally:
            chat.shutdown()
            self.app.processEvents()
            cfg.MEMORY_DB = old_db
            tmp.cleanup()


class MainPlumbingAnchorTests(unittest.TestCase):
    """main.py 的确认执行链路没有单测能跑到，用源码锚点锁住「指纹随动作行落盘」。"""

    def test_main_passes_args_key_to_begin_action(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "main.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn(
            'args_key=str(details.get("args_key") or ""),\n            )\n',
            source.replace("\r\n", "\n"),
        )
        self.assertEqual(source.count("chat.begin_action("), 1)


class WorkerReplayGuardTests(unittest.TestCase):
    def _worker(self, blocked=None, keys=None):
        return ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 4}},
            [{"role": "user", "content": "继续"}],
            resume_blocked=blocked, resume_blocked_keys=keys,
        )

    def _tool_payloads(self, mock_api, index):
        return [
            json.loads(item["content"])
            for item in mock_api.call_args_list[index].args[1]
            if item.get("role") == "tool"
        ]

    @patch("app.ai_client.call_api")
    def test_same_tool_same_params_blocked(self, mock_api):
        key = task_resume.action_key("type_text", {"text": "你好"})
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("type_text", {"text": "你好"}, "c1")]},
            {"role": "assistant", "content": "那一步已经做过，我继续下一步"},
        ]
        worker = self._worker(keys={key})
        actions = []
        # 接上应答槽：万一被改坏真的发起了动作，测试会明确变红，而不是卡在等确认。
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(rid, True, "已输入") or actions.append(args)
        )
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()
        self.assertEqual(actions, [], "同一工具同一参数不得再次发起")
        self.assertEqual(ok, ["那一步已经做过，我继续下一步"])
        payload = self._tool_payloads(mock_api, 1)[0]
        self.assertEqual(payload["status"], "blocked_replay")
        self.assertFalse(payload["side_effect"])
        self.assertIn("同一工具、同一参数", payload["error"])

    @patch("app.ai_client.call_api")
    def test_same_tool_different_params_allowed(self, mock_api):
        key = task_resume.action_key("type_text", {"text": "你好"})
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("type_text", {"text": "再见"}, "c2")]},
            {"role": "assistant", "content": "已输入"},
        ]
        worker = self._worker(keys={key})
        actions = []
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(rid, True, "已输入") or actions.append((name, args))
        )
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()
        self.assertEqual(actions, [("type_text", {"text": "再见"})], "换参数必须放行")
        self.assertEqual(ok, ["已输入"])

    @patch("app.ai_client.call_api")
    def test_legacy_name_block_still_applies_without_fingerprint(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "",
             "tool_calls": [tool_call("type_text", {"text": "再见"}, "c3")]},
            {"role": "assistant", "content": "已跳过"},
        ]
        worker = self._worker(blocked={"type_text"})
        actions = []
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(rid, True, "已输入") or actions.append(args)
        )
        worker.run()
        self.assertEqual(actions, [], "旧行没有参数指纹，仍按工具名拦")
        self.assertEqual(self._tool_payloads(mock_api, 1)[0]["status"], "blocked_replay")

    @patch("app.ai_client.call_api")
    def test_interrupted_twelve_step_task_resumes_without_replaying_first_five(self, mock_api):
        done = [
            {"action": "type_text", "approved": True, "status": "completed",
             "args_key": task_resume.action_key("type_text", {"text": f"第{n}段"})}
            for n in range(1, 5)
        ] + [
            {"action": "rebuild_index", "approved": True, "status": "completed",
             "args_key": task_resume.action_key("rebuild_index", {})},
        ]
        # 模型把前 5 步又发了一遍，外加真正没做过的第 6 步。
        replay_calls = [tool_call("type_text", {"text": f"第{n}段"}, f"old{n}") for n in range(1, 5)]
        replay_calls.append(tool_call("rebuild_index", {}, "old5"))
        replay_calls.append(tool_call("type_text", {"text": "第6段"}, "new6"))
        mock_api.side_effect = [
            {"role": "assistant", "content": "", "tool_calls": replay_calls},
            {"role": "assistant", "content": "第 6 段已输入"},
        ]
        worker = self._worker(keys=task_resume.replay_blocked_keys(done))
        actions = []
        worker.action_requested.connect(
            lambda rid, name, args: worker.resolve_action(rid, True, "已输入") or actions.append(args)
        )
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()
        self.assertEqual(actions, [{"text": "第6段"}], "前 5 步不重放，只有第 6 步真正发起")
        payloads = self._tool_payloads(mock_api, 1)
        self.assertEqual([p["status"] for p in payloads[:5]], ["blocked_replay"] * 5)
        self.assertEqual(payloads[5]["ok"], True)
        self.assertEqual(ok, ["第 6 段已输入"])


# ---------------------------------------------------------------- B11 嘴炮顺序
class HollowClaimFirstTests(unittest.TestCase):
    def test_claim_with_result_marker_or_path_is_still_hollow(self):
        for text in (
            "已打开记事本，请在确认框确认下一步操作。",
            "已为你发起请求，请在确认框中确认。路径：D:\\notes\\a.txt",
            "文件已创建，等待你在确认框里点允许。",
        ):
            self.assertTrue(ai_client._looks_like_hollow_promise(text), text)

    def test_long_text_with_claim_is_still_hollow(self):
        text = "说明。" * 150 + "已发起请求，请在确认框确认。"
        self.assertGreater(len(text), 400)
        self.assertTrue(ai_client._looks_like_hollow_promise(text))

    def test_normal_delivery_without_claim_still_passes(self):
        for text in (
            "已保存到 D:\\reports\\week.md，结果如下：本周完成巡检 12 次。",
            "已打开 https://example.com 页面。",
            "本周巡检总结。" + "细节补充。" * 100,
            "确认一下：文件传输助手要发哪张图？",
            ai_client._HOLLOW_FALLBACK_TEXT,
            "",
            None,
        ):
            self.assertFalse(ai_client._looks_like_hollow_promise(text), repr(text)[:40])

    @patch("app.ai_client.call_api")
    def test_fake_pending_confirmation_is_nudged_once(self, mock_api):
        mock_api.side_effect = [
            {"role": "assistant", "content": "已打开记事本，请在确认框确认。"},
            {"role": "assistant", "content": "我没有发起任何操作。"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 4}},
            [{"role": "user", "content": "打开记事本"}],
        )
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()
        self.assertEqual(mock_api.call_count, 2, "谎称待确认必须催办一次")
        self.assertTrue(worker._hollow_nudge_used)
        self.assertEqual(ok, ["我没有发起任何操作。"])


# ---------------------------------------------------------------- B12 低置信度
class IntentUncertainTests(unittest.TestCase):
    def test_uncertain_cases(self):
        self.assertTrue(intent.is_uncertain(None))
        self.assertTrue(intent.is_uncertain("垃圾"))
        self.assertTrue(intent.is_uncertain({"kind": "unknown", "confidence": 0.99}))
        self.assertTrue(intent.is_uncertain({"kind": "chat", "confidence": 0.649}))
        self.assertTrue(intent.is_uncertain({"kind": "chat", "confidence": "x"}))
        self.assertTrue(intent.is_uncertain({"kind": "chat", "confidence": float("nan")}))

    def test_confident_cases_are_not_uncertain(self):
        self.assertFalse(intent.is_uncertain({"kind": "chat", "confidence": 0.65}))
        self.assertFalse(intent.is_uncertain({"kind": "chat", "confidence": 0.9}))
        # 分类器异常：没有可信结果，走既有降级路径。
        self.assertFalse(intent.is_uncertain({"kind": "unknown", "confidence": 0, "degraded": True}))

    def test_uncertain_never_short_circuits_to_a_question(self):
        for value in (None, [], {"kind": "unknown", "confidence": 0.1, "question": "做什么？"},
                      {"kind": "delegate", "confidence": 0.3, "needs_clarification": True,
                       "missing_slots": ["target"], "question": "派给谁？"}):
            self.assertFalse(intent.needs_clarification(value), value)

    def test_confident_gap_still_asks(self):
        self.assertTrue(intent.needs_clarification(intent.normalize_intent({
            "kind": "delegate", "confidence": 0.9, "needs_clarification": True,
            "missing_slots": ["file"], "question": "",
        })))

    def test_context_names_the_reason(self):
        self.assertIn("类型未知", intent.intent_context({"kind": "unknown", "confidence": 0.9}))
        self.assertIn("置信度 0.3 低于阈值 0.65", intent.intent_context(
            intent.normalize_intent({"kind": "chat", "confidence": 0.3})
        ))
        self.assertNotIn("分类不确定", intent.intent_context(
            intent.normalize_intent({"kind": "chat", "confidence": 0.9})
        ))


if __name__ == "__main__":
    unittest.main()
