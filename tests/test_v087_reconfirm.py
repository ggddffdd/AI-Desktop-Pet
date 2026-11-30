# -*- coding: utf-8 -*-
"""v0.87.0「目标变化 → 重新确认」这条链的单元判据。

E2E（tools/e2e_v087_workflow_crossapp.py）验的是端到端能走通；这里锁的是
最小可判定单元，供变异测试精确命中：

  * ``apply_reconfirm_target`` 三个约束必须同时生效（value / batch_approved /
    plan_value_key），漏掉 plan_value_key 就会让重新确认必然被保险丝杀掉；
  * ``TargetChanged`` 与普通 ``ValueError`` 的区分语义。
"""
import importlib.util
import json
import os
import sys
import unittest
from unittest.mock import patch

from app import target_changed

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_main():
    if "pet_main_mod" in sys.modules:
        return sys.modules["pet_main_mod"]
    spec = importlib.util.spec_from_file_location(
        "pet_main_mod",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules["pet_main_mod"] = mod
    return mod


class ActionWorkerTargetChangedRoutingTests(unittest.TestCase):
    """``ActionWorker.run`` 必须把 ``TargetChanged`` 路由成「重新确认」。

    这是 v0.87.0 的关键修复：在此之前 ``revalidate`` 抛的是裸 ``ValueError``，
    被泛化 ``except Exception`` 兜住后统一发 ``failed``，于是 main 里写好的
    ``on_target_changed``（重弹确认框）永远走不到，用户只看到一句「失败」。

    这里直接验 worker 的分流，不经过 E2E，改坏必红。
    """

    def _run(self, side_effect):
        main = _load_main()
        changed, failed = [], []

        def executor(action_name, action_value):
            raise AssertionError("目标变化时绝不能执行 executor")

        worker = main.ActionWorker(
            "overwrite_text_file",
            {"label": "写文件", "value": {"path": "a.txt"},
             "plan_value_key": "KEY-OLD"},
            None, executor, batch=True,
        )
        worker.target_changed.connect(lambda lbl, val: changed.append((lbl, val)))
        worker.failed.connect(lambda lbl, msg, denied, was_batch: failed.append(msg))
        worker.ok.connect(lambda *a: None)
        with patch("app.capabilities.revalidate", side_effect=side_effect):
            worker.run()
        return changed, failed

    def test_target_changed_routed_to_reconfirm_with_fresh_value(self):
        """目标变化 → 发 target_changed，且带的是**按现状重算**的新值。"""
        exc = target_changed.TargetChanged(
            "文件在确认后发生了变化；请重新确认后再执行",
            {"path": "a.txt", "content": "计划内容"},
        )
        fresh = {"path": "a.txt", "content": "计划内容", "snapshot": {"size": 2}}
        with patch("app.capabilities.validate", return_value=("新标签", fresh)) as v:
            changed, failed = self._run(exc)
        self.assertEqual(failed, [], "目标变化不得报 failed（那会让用户重打请求）")
        self.assertEqual(len(changed), 1, "必须发 target_changed 回主线程重弹确认")
        self.assertIs(changed[0][1], fresh, "回弹值必须是重算出来的新值")
        v.assert_called_once()
        # 重算必须带原始参数出去（path/content），否则重算不出可执行的值
        args = v.call_args[0][1]
        self.assertEqual(args.get("content"), "计划内容")

    def test_deleted_target_falls_back_to_failed(self):
        """重算失败（目标已被删）→ 必须老实发 failed，绝不拿旧值硬执行。"""
        exc = target_changed.TargetChanged(
            "文件在确认后发生了变化；请重新确认后再执行",
            {"path": "gone.txt", "content": "x"},
        )
        with patch("app.capabilities.validate", side_effect=ValueError("文件不存在")):
            changed, failed = self._run(exc)
        self.assertEqual(changed, [], "重算不出新值时不得走重新确认")
        self.assertTrue(failed, "重算失败必须发 failed")

    def test_plain_value_error_still_fails(self):
        """普通 ValueError（白名单越界这类）仍走 failed，不得被误当成可重新确认。"""
        changed, failed = self._run(ValueError("只允许在四个根目录内操作"))
        self.assertEqual(changed, [], "参数/白名单问题不是目标变化，不得重弹确认")
        self.assertTrue(failed)


class ReconfirmAfterTargetChangeTests(unittest.TestCase):
    """重新确认写回 details 的三个约束。"""

    def _details(self):
        return {
            "label": "旧标签",
            "value": {"path": "a.txt", "content": "x", "snapshot": {"size": 1}},
            "batch_approved": True,
            "plan_value_key": "KEY-OLD",
            "plan_step": 2,
            "risk": "low",
        }

    def test_cleared_key_allows_second_run(self):
        """最关键：必须清掉 plan_value_key。

        不清的话，重新确认后的 worker 仍拿旧指纹比对新 value——两者必然不等
        （新 value 是按现状重算的），于是立刻再发 target_changed，被
        ``_target_changed_once`` 当成「目标二次变化」终止。用户看到的是
        「目标再次变化，已终止」，重新确认这条路从未走通。
        """
        details = self._details()
        new_value = {"path": "a.txt", "content": "x", "snapshot": {"size": 2}}
        target_changed.apply_reconfirm_target(details, "新标签", new_value)
        self.assertEqual(details["plan_value_key"], "",
                         "重新确认必须清掉旧批准指纹，否则二次回弹必被保险丝终止")

    def test_value_and_label_replaced(self):
        """新值/新标签必须替换——旧值带着过期快照，拿它重试必然再次被拒。"""
        details = self._details()
        new_value = {"path": "a.txt", "content": "x", "snapshot": {"size": 2}}
        target_changed.apply_reconfirm_target(details, "新标签", new_value)
        self.assertIs(details["value"], new_value)
        self.assertEqual(details["label"], "新标签")

    def test_batch_approval_dropped(self):
        """批量授权必须撤销——目标变了就不能继续沿用那条"一次批准"。"""
        details = self._details()
        target_changed.apply_reconfirm_target(details, "新标签", {"snapshot": {}})
        self.assertFalse(details["batch_approved"],
                         "目标变化后必须降级为逐项确认，不得沿用批量授权")

    def test_other_fields_untouched(self):
        """只动这三项：plan_step / risk 等不得被顺手改掉。"""
        details = self._details()
        target_changed.apply_reconfirm_target(details, "新标签", {"snapshot": {}})
        self.assertEqual(details["plan_step"], 2)
        self.assertEqual(details["risk"], "low")

    def test_fuse_flag_not_set_here(self):
        """保险丝标志不归本函数管——它由调用方在更外层置位，避免职责混淆。"""
        details = self._details()
        target_changed.apply_reconfirm_target(details, "新标签", {"snapshot": {}})
        self.assertNotIn("_target_changed_once", details,
                         "保险丝标志由 on_target_changed 置位，工具函数不该顺手设")


class TargetChangedTypeTests(unittest.TestCase):
    """异常类型的兼容性边界。"""

    def test_is_value_error_subclass(self):
        """必须是 ValueError 子类：既有按 ValueError 捕获的调用方不受影响。"""
        self.assertTrue(issubclass(target_changed.TargetChanged, ValueError))

    def test_carries_arguments(self):
        """必须带得回重建确认值的原始参数。"""
        exc = target_changed.TargetChanged("变了", {"path": "a.txt"})
        self.assertEqual(exc.arguments, {"path": "a.txt"})
        self.assertTrue(exc.target_changed)

    def test_arguments_optional(self):
        """取不到参数时允许为 None（执行层据此按失败处理，不硬执行）。"""
        exc = target_changed.TargetChanged("变了")
        self.assertIsNone(exc.arguments)


if __name__ == "__main__":
    unittest.main()
