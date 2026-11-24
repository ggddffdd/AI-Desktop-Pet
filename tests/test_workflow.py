"""Workflow orchestration tests — behavioral, mutation-resistant guards."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import workflow


def _validate(tool, arguments, policy=None):
    """Stand-in for capabilities.validate: label = tool, value = arguments."""
    return tool, dict(arguments)


def _step(tool, **extra):
    item = {"tool": tool, "arguments": {}}
    item.update(extra)
    return item


class DagValidationTests(unittest.TestCase):
    def test_cycle_is_rejected(self):
        # 1 depends on 2, 2 depends on 1 -> cycle
        steps = [_step("open_app", depends_on=[2]), _step("focus_app", depends_on=[1])]
        with self.assertRaises(workflow.WorkflowError):
            workflow.build_workflow(steps, _validate)

    def test_self_dependency_rejected(self):
        with self.assertRaises(workflow.WorkflowError):
            workflow.build_workflow([_step("open_app", depends_on=[1])], _validate)

    def test_dangling_dependency_rejected(self):
        with self.assertRaises(workflow.WorkflowError):
            workflow.build_workflow([_step("open_app", depends_on=[9])], _validate)

    def test_out_of_range_step_count_rejected(self):
        with self.assertRaises(workflow.WorkflowError):
            workflow.build_workflow([], _validate)
        # v0.12.0 上限从 6 提到 32：判据改为动态跟随 MAX_STEPS，
        # 上限内必须放行、上限+1 必须拒绝（两个方向都守住）。
        with self.assertRaises(workflow.WorkflowError):
            workflow.build_workflow(
                [_step("open_app")] * (workflow.MAX_STEPS + 1), _validate
            )
        plan = workflow.build_workflow(
            [_step("open_app")] * workflow.MAX_STEPS, _validate
        )
        self.assertEqual(len(plan.steps), workflow.MAX_STEPS)

    def test_topological_order_respects_dependencies(self):
        # submit order: A(dep on C), B(dep on A), C(no dep) -> executed C,A,B
        steps = [
            _step("open_app", depends_on=[3]),
            _step("focus_app", depends_on=[1]),
            _step("adjust_volume"),
        ]
        plan = workflow.build_workflow(steps, _validate)
        order = [s["source_index"] for s in plan.steps]
        self.assertEqual(order, [3, 1, 2])
        self.assertEqual(order.index(3), 0)

    def test_non_integer_depends_on_rejected(self):
        with self.assertRaises(workflow.WorkflowError):
            workflow.build_workflow([_step("open_app", depends_on=["1"])], _validate)

    def test_string_depends_on_rejected(self):
        with self.assertRaises(workflow.WorkflowError):
            workflow.build_workflow([_step("open_app", depends_on="1")], _validate)


class FailurePolicyTests(unittest.TestCase):
    def _plan(self):
        # 1 no dep, 2 depends on 1, 3 depends on 2
        steps = [
            _step("open_app", undoable=True),
            _step("focus_app", depends_on=[1], undoable=True),
            _step("adjust_volume", depends_on=[2], undoable=True),
        ]
        return workflow.build_workflow(steps, _validate)

    def test_abort_blocks_all_downstream(self):
        rt = self._plan().runtime()
        rt.start()
        rt.record(1, False, "failed")
        self.assertTrue(rt.is_blocked(2))
        self.assertTrue(rt.is_blocked(3))
        self.assertEqual(rt.actionable_steps(), [])

    def test_continue_keeps_independent_steps_actionable(self):
        # step1 fails (continue); step2 has NO dependency so it can still run;
        # step3 depends on failed step1 so it stays blocked.
        steps = [
            _step("open_app", on_fail="continue"),
            _step("focus_app"),
            _step("adjust_volume", depends_on=[1]),
        ]
        rt = workflow.build_workflow(steps, _validate).runtime()
        rt.record(1, False, "failed")
        self.assertEqual([s["source_index"] for s in rt.actionable_steps()], [2])
        self.assertTrue(rt.is_blocked(3))

    def test_ask_keeps_independent_steps_actionable(self):
        steps = [
            _step("open_app", on_fail="ask"),
            _step("focus_app"),
        ]
        rt = workflow.build_workflow(steps, _validate).runtime()
        rt.record(1, False, "failed")
        self.assertEqual([s["source_index"] for s in rt.actionable_steps()], [2])

    def test_unknown_on_fail_defaults_to_abort(self):
        steps = [_step("open_app", on_fail="banana"), _step("focus_app", depends_on=[1])]
        rt = workflow.build_workflow(steps, _validate).runtime()
        rt.record(1, False)
        self.assertTrue(rt.is_blocked(2))

    def test_success_dependency_unblocks(self):
        rt = self._plan().runtime()
        rt.record(1, True, "completed")
        self.assertFalse(rt.is_blocked(2))
        # 3 still blocked because 2 has not run
        self.assertTrue(rt.is_blocked(3))


class RollbackTests(unittest.TestCase):
    def test_undo_order_is_reverse_of_success(self):
        steps = [
            _step("open_app", undoable=True),
            _step("focus_app", undoable=True),
            _step("adjust_volume", undoable=False),
        ]
        rt = workflow.build_workflow(steps, _validate).runtime()
        rt.record(1, True)
        rt.record(2, True)
        rt.record(3, True)
        self.assertEqual(rt.undo_order(), [2, 1])

    def test_failed_step_not_in_undo_order(self):
        steps = [
            _step("open_app", undoable=True),
            _step("focus_app", undoable=True),
        ]
        rt = workflow.build_workflow(steps, _validate).runtime()
        rt.record(1, True)
        rt.record(2, False)
        self.assertEqual(rt.undo_order(), [1])

    def test_non_undoable_never_in_rollback(self):
        steps = [_step("open_app", undoable=False), _step("focus_app", undoable=False)]
        rt = workflow.build_workflow(steps, _validate).runtime()
        rt.record(1, True)
        rt.record(2, True)
        self.assertEqual(rt.undo_order(), [])


class LimitTests(unittest.TestCase):
    def test_side_effect_ceiling(self):
        steps = [_step("open_app"), _step("focus_app")]
        rt = workflow.build_workflow(steps, _validate).runtime(max_side_effects=1)
        rt.record(1, True)
        with self.assertRaises(workflow.WorkflowError):
            rt.check_limits()  # len(_executed)=1 >= ceiling 1

    def test_within_ceiling_ok(self):
        rt = workflow.build_workflow([_step("open_app")], _validate).runtime(max_side_effects=2)
        rt.record(1, True)
        rt.check_limits()  # no raise

    def test_time_ceiling(self):
        rt = workflow.build_workflow([_step("open_app")], _validate).runtime(max_seconds=1)
        rt.start()
        rt.started_at -= 3600  # simulate elapsed
        with self.assertRaises(workflow.WorkflowError):
            rt.check_limits()


class ApprovalScopeTests(unittest.TestCase):
    def test_default_is_low_only(self):
        plan = workflow.build_workflow([_step("open_app")], _validate)
        self.assertEqual(plan.approval_scope, "low_only")

    def test_all_once_opt_in(self):
        plan = workflow.build_workflow(
            [_step("open_app")], _validate, approval_scope="all_once"
        )
        self.assertEqual(plan.approval_scope, "all_once")

    def test_unknown_scope_fails_closed_to_low_only(self):
        plan = workflow.build_workflow(
            [_step("open_app")], _validate, approval_scope="bananas"
        )
        self.assertEqual(plan.approval_scope, "low_only")

    def test_preview_excludes_arguments_but_keeps_dag_metadata(self):
        plan = workflow.build_workflow(
            [_step("open_app", depends_on=[], on_fail="abort", undoable=True)],
            _validate,
        )
        preview = plan.preview()[0]
        self.assertNotIn("arguments", preview)
        self.assertNotIn("value", preview)
        self.assertEqual(preview["depends_on"], [])
        self.assertEqual(preview["on_fail"], "abort")
        self.assertTrue(preview["undoable"])


class RollbackBatchTests(unittest.TestCase):
    def test_rollback_is_reverse_of_add_order(self):
        batch = workflow.RollbackBatch()
        batch.add("toggle_startup", {"name": "a"})
        batch.add("create_text_file", {"path": "b"})
        self.assertEqual(
            batch.rollback_plan(),
            [("create_text_file", {"path": "b"}), ("toggle_startup", {"name": "a"})],
        )

    def test_value_is_copied_not_aliased(self):
        batch = workflow.RollbackBatch()
        value = {"path": "original"}
        batch.add("create_text_file", value)
        value["path"] = "mutated"
        self.assertEqual(batch.rollback_plan()[0][1]["path"], "original")

    def test_clear_empties_batch(self):
        batch = workflow.RollbackBatch()
        batch.add("toggle_startup", {"name": "a"})
        self.assertEqual(batch.size(), 1)
        batch.clear()
        self.assertEqual(batch.rollback_plan(), [])


class HelperGuardTests(unittest.TestCase):
    """Direct tests of the small pure guards — mutation targets."""

    def test_has_cycle_detects_simple_cycle(self):
        self.assertTrue(workflow.has_cycle({1: (2,), 2: (1,)}))

    def test_has_cycle_false_on_dag(self):
        self.assertFalse(workflow.has_cycle({1: (), 2: (1,), 3: (1,)}))

    def test_topological_order_deterministic(self):
        order = workflow.topological_order({1: (), 2: (), 3: (1, 2)})
        self.assertEqual(order, [1, 2, 3])

    def test_parse_depends_on_sorted_dedup(self):
        result = workflow.parse_depends_on([3, 1, 3], 2, {1, 2, 3})
        self.assertEqual(result, (1, 3))


if __name__ == "__main__":
    unittest.main()
