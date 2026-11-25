"""all_once 教学与批量可视化数据层判据（纯逻辑，不依赖 Qt）。"""
import json
import unittest

from app import batch_presentation as bp


def _plan(steps, scope="low_only", title="测试计划"):
    return json.dumps({"title": title, "approval_scope": scope, "steps": steps}, ensure_ascii=False)


def _step(label, risk="normal"):
    return {"label": label, "tool": "open_app", "risk": risk}


def _action(name, result, step=0, status="completed", detail=""):
    return {
        "action": name,
        "detail": detail or name,
        "result": result,
        "status": status,
        "plan_step": step,
    }


class AllOnceLessonTests(unittest.TestCase):
    def test_lesson_has_open_use_verify_and_guard_paths(self):
        lesson = bp.all_once_lesson()
        self.assertIn("设置 → 权限 → 工作流", lesson["open"])
        self.assertIn("默认关闭", lesson["open"])
        self.assertIn("整条授权，执行前仍复核目标", lesson["use"])
        self.assertIn("任务记录", lesson["verify"])
        self.assertIn("执行方式", lesson["verify"])
        self.assertIn("T3", lesson["verify"])
        self.assertIn("low_only", lesson["compare_low"])
        self.assertIn("高风险", lesson["compare_low"])
        self.assertIn("仍重新核对目标", lesson["compare_all"])
        self.assertIn("紧急刹车", lesson["guards"])
        self.assertIn("low_only", lesson["warn"])

    def test_lesson_text_is_plain_and_complete(self):
        text = bp.lesson_text()
        self.assertNotIn("<", text)
        for key in ("title", "open", "use", "verify", "compare_low",
                    "compare_all", "guards", "other_modes", "warn"):
            self.assertIn(bp.all_once_lesson()[key], text)


class BatchSummaryTests(unittest.TestCase):
    def test_all_once_batch_marks_high_risk_steps(self):
        plan = _plan([_step("打开记事本"), _step("写入说明", "high")], scope="all_once")
        actions = [
            _action("open_app", "计划内批量执行：已启动", step=1),
            _action("type_text", "计划内批量执行：已输入", step=2),
        ]
        view = bp.batch_summary(plan, actions, status="completed")
        self.assertEqual(view["scope"], "all_once")
        self.assertEqual(view["counts"]["all_once_batch"], 2)
        self.assertEqual(view["counts"]["individual"], 0)
        self.assertIn("整条授权 2", view["label"])
        self.assertEqual(view["chunk"], "all_once_batch")
        self.assertTrue(any("执行前仍复核目标" in line for line in view["detail_lines"]))

    def test_low_only_high_risk_step_stays_individual(self):
        plan = _plan([_step("打开记事本"), _step("写入说明", "high")])
        actions = [
            _action("open_app", "计划内批量执行：已启动", step=1),
            _action("type_text", "已输入", step=2),
        ]
        view = bp.batch_summary(plan, actions, status="completed")
        self.assertEqual(view["counts"]["batch"], 1)
        self.assertEqual(view["counts"]["individual"], 1)
        self.assertIn("批量 1", view["label"])
        self.assertIn("单项 1", view["label"])
        self.assertEqual(view["chunk"], "batch")

    def test_target_change_marker_wins_over_batch_prefix(self):
        plan = _plan([_step("打开记事本")], scope="all_once")
        for result in ("目标已变化，需重新确认", "计划内批量执行：目标已变化，已重新确认"):
            with self.subTest(result=result):
                view = bp.batch_summary(
                    plan, [_action("open_app", result, step=1)], status="completed"
                )
                self.assertEqual(view["counts"]["recheck"], 1)
                self.assertEqual(view["counts"]["all_once_batch"], 0)
                self.assertEqual(view["counts"]["batch"], 0)
                self.assertEqual(view["chunk"], "recheck")
                self.assertTrue(any("重新确认" in line for line in view["detail_lines"]))

    def test_failed_action_is_not_counted_as_batch_success(self):
        plan = _plan([_step("写文件")], scope="all_once")
        actions = [_action("create_text_file", "计划内操作失败：写入被拒绝", step=1, status="failed")]
        view = bp.batch_summary(plan, actions, status="completed")
        self.assertEqual(view["counts"]["failed"], 1)
        self.assertEqual(view["counts"]["all_once_batch"], 0)
        self.assertEqual(view["chunk"], "failed")
        self.assertIn("失败 1", view["label"])

    def test_unfinished_step_is_skipped_when_task_ends(self):
        plan = _plan([_step("打开记事本"), _step("下一步")])
        actions = [_action("open_app", "计划内批量执行：已启动", step=1)]
        view = bp.batch_summary(plan, actions, status="completed")
        self.assertEqual(view["counts"]["batch"], 1)
        self.assertEqual(view["counts"]["skipped"], 1)
        self.assertTrue(any("无执行记录" in line for line in view["detail_lines"]))

    def test_started_action_is_pending_while_running(self):
        plan = _plan([_step("打开文件")])
        actions = [_action("open_local_file", bp.UNRECORDED_RESULT, step=1, status="started")]
        view = bp.batch_summary(plan, actions, status="running")
        self.assertEqual(view["counts"]["pending"], 1)
        self.assertEqual(view["chunk"], "pending")
        self.assertTrue(any("待执行" in line for line in view["detail_lines"]))

    def test_t3_three_files_without_plan_show_three_individual(self):
        actions = [
            _action("create_text_file", "已创建 fangliang-a.md", detail="新建 fangliang-a.md"),
            _action("create_text_file", "已创建 fangliang-b.md", detail="新建 fangliang-b.md"),
            _action("create_text_file", "已创建 fangliang-c.md", detail="新建 fangliang-c.md"),
        ]
        view = bp.batch_summary("", actions, status="completed")
        self.assertEqual(view["scope"], "")
        self.assertEqual(view["counts"]["individual"], 3)
        self.assertEqual(view["counts"]["batch"], 0)
        self.assertEqual(view["label"], "单项 3")
        self.assertEqual(view["progress_format"], "单项 3/3")
        self.assertEqual(view["chunk"], "individual")
        self.assertEqual(sum("计划外单步请求" in line for line in view["detail_lines"]), 3)

    def test_plan_approval_event_is_not_an_action(self):
        actions = [_action("plan", "用户批准计划", detail="测试计划")]
        view = bp.batch_summary(_plan([_step("打开记事本")]), actions)
        self.assertEqual(view["label"], "跳过 1")

    def test_malformed_plan_json_does_not_raise(self):
        view = bp.batch_summary("{oops", [_action("open_app", "已启动")])
        self.assertEqual(view["counts"]["individual"], 1)
        self.assertNotIn("<", view["label"])

    def test_chunk_colors_cover_every_mode(self):
        for key in list(bp.MODE_LABELS) + ["none"]:
            self.assertIn(key, bp.CHUNK_COLORS)
            self.assertTrue(bp.CHUNK_COLORS[key].startswith("#"))


if __name__ == "__main__":
    unittest.main()
