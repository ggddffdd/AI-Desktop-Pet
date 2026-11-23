"""Tests for the manual, no-replay task resume path."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import ai_client, config as cfg, task_resume
from app.chat_panel import ChatPanel
from app.memory import MemoryStore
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


class ResumePromptTests(unittest.TestCase):
    def test_only_completed_actions_are_blocked(self):
        actions = [
            {"action": "open_app", "approved": True, "status": "completed"},
            {"action": "type_text", "approved": True, "status": "unknown"},
            {"action": "create_text_file", "approved": True, "status": "failed"},
            {"action": "open_website", "approved": False, "status": "completed"},
        ]
        self.assertEqual(
            task_resume.completed_action_names(actions),
            {"open_app"},
        )

    def test_replay_guard_includes_started_and_unknown(self):
        actions = [
            {"action": "open_app", "approved": True, "status": "completed"},
            {"action": "type_text", "approved": True, "status": "started"},
            {"action": "create_text_file", "approved": True, "status": "unknown"},
            {"action": "clean_temp_files", "approved": False, "status": "failed"},
        ]
        self.assertEqual(
            task_resume.replay_blocked_action_names(actions),
            {"open_app", "type_text", "create_text_file"},
        )

    def test_prompt_contains_goal_plan_completed_and_rules(self):
        task = {
            "id": 7,
            "goal": "打开记事本并写一句介绍",
            "plan_title": "写介绍",
            "plan_json": json.dumps({
                "title": "写介绍",
                "steps": [
                    {"tool": "open_app", "label": "打开记事本", "risk": "normal"},
                    {"tool": "type_text", "label": "输入文字", "risk": "high"},
                ],
            }, ensure_ascii=False),
            "progress_step": 1,
            "progress_total": 2,
            "progress_label": "打开记事本",
            "resume_count": 0,
            "resume_choice": "continue",
        }
        actions = [
            {
                "action": "open_app",
                "detail": "打开记事本",
                "approved": True,
                "result": "已启动记事本",
                "status": "completed",
                "plan_step": 1,
            },
            {
                "action": "type_text",
                "detail": "输入 10 个字",
                "approved": False,
                "result": "用户取消",
                "status": "cancelled",
                "plan_step": 2,
            },
        ]
        prompt = task_resume.build_resume_prompt(task, actions)
        self.assertIn("打开记事本并写一句介绍", prompt)
        self.assertIn("打开记事本", prompt)
        self.assertIn("已成功完成的动作", prompt)
        self.assertIn("不要重复执行", prompt)
        self.assertIn("输入文字", prompt)
        self.assertIn("结果不确定", prompt)
        self.assertIn("状态：已成功完成，不要重放", prompt)
        self.assertIn("状态：用户取消", prompt)
        self.assertIn("上次处理选择：继续任务", prompt)
        self.assertIn("任何电脑操作仍需正常确认", prompt)
        self.assertLessEqual(len(prompt), task_resume.MAX_RESUME_PROMPT_CHARS)

    def test_malformed_plan_json_falls_back_to_empty(self):
        self.assertEqual(task_resume.parse_plan("{not json"), {})
        self.assertEqual(task_resume.parse_plan("[]"), {})
        self.assertEqual(task_resume.parse_plan(None), {})


class ResumeJournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_plan_and_action_status_are_persisted(self):
        task_id = self.store.start_task("继续任务")
        plan = {
            "title": "打开并输入",
            "steps": [
                {"tool": "open_app", "label": "打开记事本", "risk": "normal"},
            ],
        }
        self.store.update_task_plan(task_id, "打开并输入", 1, plan=plan)
        self.store.log_task_action(
            task_id, "open_app", "打开记事本", True, "已启动", status="completed",
            plan_step=1,
        )
        row = self.store.task_row(task_id)
        self.assertEqual(json.loads(row["plan_json"])["title"], "打开并输入")
        actions = self.store.task_actions(task_id)
        self.assertEqual(actions[0]["status"], "completed")
        self.assertEqual(actions[0]["plan_step"], 1)

    def test_begin_and_finish_keeps_one_action_row(self):
        task_id = self.store.start_task("执行前检查点")
        action_id = self.store.begin_task_action(task_id, "open_app", "打开记事本", plan_step=2)
        self.assertGreater(action_id, 0)
        actions = self.store.task_actions(task_id)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["status"], "started")
        self.assertEqual(actions[0]["plan_step"], 2)
        self.assertTrue(self.store.finish_task_action(
            action_id, task_id, "open_app", "打开记事本", True, "已启动", "completed"
        ))
        actions = self.store.task_actions(task_id)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["status"], "completed")

    def test_mark_task_resumed_only_accepts_interrupted(self):
        task_id = self.store.start_task("中断后继续")
        self.assertFalse(self.store.mark_task_resumed(task_id))
        self.assertTrue(self.store.finish_task(task_id, "interrupted"))
        self.assertTrue(self.store.mark_task_resumed(task_id))
        row = self.store.task_row(task_id)
        self.assertEqual(row["status"], "running")
        self.assertEqual(row["resume_count"], 1)
        self.assertEqual(row["resume_choice"], "continue")
        self.assertTrue(self.store.record_resume_choice(task_id, "restart"))
        self.assertEqual(self.store.task_row(task_id)["resume_choice"], "restart")
        self.assertFalse(self.store.record_resume_choice(task_id, "other"))
        self.assertFalse(self.store.mark_task_resumed(task_id))


class TaskPanelResumeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(path=os.path.join(self.tmp.name, "memory.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_continue_button_emits_interrupted_task_id(self):
        task_id = self.store.start_task("打开记事本")
        self.store.finish_task(task_id, "interrupted")

        class FakeChat:
            memory = self.store

        panel = TaskPanel(FakeChat())
        try:
            panel.table.selectRow(0)
            self.app.processEvents()
            self.assertTrue(panel.continue_btn.isEnabled())
            seen = []
            panel.continue_requested.connect(seen.append)
            panel._continue()
            self.assertEqual(seen, [task_id])
        finally:
            panel.close()
            panel.deleteLater()

    def test_continue_button_disabled_for_completed_task(self):
        task_id = self.store.start_task("已完成")
        self.store.finish_task(task_id, "completed")

        class FakeChat:
            memory = self.store

        panel = TaskPanel(FakeChat())
        try:
            panel.table.selectRow(0)
            self.app.processEvents()
            self.assertFalse(panel.continue_btn.isEnabled())
        finally:
            panel.close()
            panel.deleteLater()

    def test_restart_choice_is_recorded_for_interrupted_task(self):
        task_id = self.store.start_task("带回对话")
        self.store.finish_task(task_id, "interrupted")

        class FakeChat:
            memory = self.store

        panel = TaskPanel(FakeChat())
        try:
            panel.table.selectRow(0)
            self.app.processEvents()
            seen = []
            panel.resume_requested.connect(seen.append)
            panel._resume()
            self.assertEqual(seen, ["带回对话"])
            self.assertEqual(self.store.task_row(task_id)["resume_choice"], "restart")
        finally:
            panel.close()
            panel.deleteLater()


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
            "agent": {"max_steps": 2},
            "system": {"enable_env_awareness": False},
        })

    def tearDown(self):
        self.chat.shutdown()
        self.app.processEvents()
        cfg.MEMORY_DB = self.old_db
        self.tmp.cleanup()

    def test_resume_builds_context_and_blocks_completed_action(self):
        task_id = self.chat.memory.start_task("打开记事本并写介绍")
        self.chat.memory.update_task_plan(
            task_id, "写介绍", 2,
            plan={
                "title": "写介绍",
                "steps": [
                    {"tool": "open_app", "label": "打开记事本", "risk": "normal"},
                    {"tool": "type_text", "label": "输入文字", "risk": "high"},
                ],
            },
        )
        self.chat.memory.log_task_action(
            task_id, "open_app", "打开记事本", True, "已启动", status="completed"
        )
        self.chat.memory.finish_task(task_id, "interrupted")
        calls = []
        self.chat._start_worker = lambda messages, **kwargs: calls.append(
            (messages, kwargs)
        )

        self.assertTrue(self.chat.resume_task(task_id))
        self.assertEqual(self.chat.current_task_id, task_id)
        self.assertEqual(len(calls), 1)
        messages, kwargs = calls[0]
        self.assertEqual(kwargs["resume_blocked"], {"open_app"})
        self.assertIn("打开记事本并写介绍", messages[-1]["content"])
        self.assertIn("已成功完成的动作", messages[-1]["content"])
        task = self.chat.memory.task_row(task_id)
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["resume_count"], 1)

    def test_chat_finishes_started_action_in_place(self):
        task_id = self.chat.memory.start_task("执行动作")
        self.chat.current_task_id = task_id
        action_id = self.chat.begin_action("open_app", "打开记事本", plan_step=2)
        self.assertGreater(action_id, 0)
        self.assertEqual(self.chat.memory.task_actions(task_id)[0]["status"], "started")
        self.assertEqual(self.chat.memory.task_actions(task_id)[0]["plan_step"], 2)
        self.chat.log_action(
            "open_app", "打开记事本", True, "已启动",
            status="completed", action_id=action_id,
        )
        actions = self.chat.memory.task_actions(task_id)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["status"], "completed")

    def test_resume_rejects_completed_task(self):
        task_id = self.chat.memory.start_task("已完成")
        self.chat.memory.finish_task(task_id, "completed")
        calls = []
        self.chat._start_worker = lambda *args, **kwargs: calls.append(1)
        self.assertFalse(self.chat.resume_task(task_id))
        self.assertEqual(calls, [])


class ResumeWorkerGuardTests(unittest.TestCase):
    @patch("app.ai_client.call_api")
    def test_completed_action_is_not_requested_again(self, mock_api):
        mock_api.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call("open_website", {"url": "https://example.com"})],
            },
            {"role": "assistant", "content": "已完成动作已跳过"},
        ]
        worker = ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_steps": 3}},
            [{"role": "user", "content": "继续"}],
            resume_blocked={"open_website"},
        )
        actions = []
        worker.action_requested.connect(lambda *args: actions.append(args))
        ok = []
        worker.finished_ok.connect(ok.append)
        worker.run()

        self.assertEqual(actions, [])
        self.assertEqual(ok, ["已完成动作已跳过"])
        tool_messages = [
            item for item in mock_api.call_args_list[1].args[1]
            if item.get("role") == "tool"
        ]
        payload = json.loads(tool_messages[0]["content"])
        self.assertEqual(payload["status"], "blocked_replay")
        self.assertFalse(payload["side_effect"])
        self.assertFalse(payload["retryable"])


if __name__ == "__main__":
    unittest.main()
