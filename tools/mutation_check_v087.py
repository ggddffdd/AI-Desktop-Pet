# -*- coding: utf-8 -*-
"""v0.87.0 目标变化重新确认链的变异测试：改坏必红，验证判据真有效。

背景：v0.87.0 的 E2E 发现「重新确认」这条路在真实链路上从来没走通过——
``file_ops.revalidate`` 抛裸 ``ValueError`` → ``ActionWorker`` 泛化 except → 发
``failed``，main.py 里写好的 ``on_target_changed`` 永远到不了。修法是拆出
``TargetChanged`` 并在执行层转到重新确认。

本脚本把这次修复的每条判据逐一改坏，确认对应测试确实变红——否则那些
「通过」只是永远为真的空谓词：

  点1  revalidate 不区分目标变化（退回裸 ValueError）→ 回弹路径断链
  点2  执行层不 catch TargetChanged（退回泛化 except）→ 回弹路径断链
  点3  回弹时不重算当前值（直接拿旧值发信号）→ 重算值不带新快照
  点4  重算失败时仍发 target_changed（拿旧值硬执行）→ 目标被删必须老实失败
  点5  重弹确认时不清 plan_value_key → 必然二次 target_changed，被保险丝杀掉

用法：py tools/mutation_check_v087.py
"""
import io
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PY = sys.executable
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

E2E = "tools/e2e_v087_workflow_crossapp.py"
RECONFIRM = "tests/test_v087_reconfirm.py"

# (文件, 原文, 改坏, 判据测试节点)
# E2E 脚本用 python 直接跑，测试节点写成 "E2E::测试名" 由 run_test 分流。
MUTATIONS = [
    # 点1：revalidate 不再抛 TargetChanged（退回 v0.87.0 之前的裸 ValueError）
    ("app/file_ops.py",
     '            raise TargetChanged(\n                "文件在确认后发生了变化；请重新确认后再执行",\n                {"path": path, "content": value.get("content")},\n            )',
     '            raise ValueError(  # MUTATION 退回裸 ValueError，回弹断链\n                "文件在确认后发生了变化；请重新确认后再执行"\n            )',
     "tests/test_file_ops.py::TargetChangedSemanticsTests::test_modified_target_raises_target_changed"),
    # 点2：执行层不再单独 catch TargetChanged（退回泛化 except → 只发 failed）
    ("main.py",
     '        except target_changed.TargetChanged as exc:',
     '        except ZeroDivisionError as exc:  # MUTATION 不认 TargetChanged，退回泛化失败',
     RECONFIRM + "::ActionWorkerTargetChangedRoutingTests::test_target_changed_routed_to_reconfirm_with_fresh_value"),
    # 点3：回弹时不重算当前值（直接拿旧 value 发信号 → 快照仍是过期的）
    ("main.py",
     '                    _new_label, current = capabilities.validate(\n                        self.name, arguments, policy=self.policy\n                    )',
     '                    _new_label, current = label, self.details.get("value")  # MUTATION 重算成旧值',
     RECONFIRM + "::ActionWorkerTargetChangedRoutingTests::test_target_changed_routed_to_reconfirm_with_fresh_value"),
    # 点4：重算失败也发 target_changed（拿旧值硬执行 → 目标被删场景会误重弹）
    ("main.py",
     '            if current is None:\n                self.failed.emit(',
     '            if False:  # MUTATION 重算失败也发 target_changed\n                self.failed.emit(',
     RECONFIRM + "::ActionWorkerTargetChangedRoutingTests::test_deleted_target_falls_back_to_failed"),
    # 点5：重弹确认时不清 plan_value_key（必然被保险丝当成二次变化杀掉）
    ("app/target_changed.py",
     '    details["plan_value_key"] = ""',
     '    pass  # MUTATION 不清旧指纹',
     RECONFIRM + "::ReconfirmAfterTargetChangeTests::test_cleared_key_allows_second_run"),
]


def run_test(node):
    if "::WorkflowCrossAppE2E::" in node:
        proc = subprocess.run(
            [PY, "-u", node.split("::")[0]],
            cwd=ROOT, capture_output=True, text=True, timeout=180,
        )
        # E2E 脚本全跑，只有全绿才算通过；改坏后期望 rc != 0
        return proc.returncode
    proc = subprocess.run(
        [PY, "-m", "pytest", node, "-q", "--no-header"],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
    )
    return proc.returncode


def main():
    passed = 0
    for index, (relpath, original, mutated, test_node) in enumerate(MUTATIONS, 1):
        path = os.path.join(ROOT, relpath)
        with io.open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        if original not in source:
            print(f"[SKIP] 变异点 {index}：原文未找到（可能已移位）— {relpath}")
            continue
        with io.open(path, "w", encoding="utf-8") as handle:
            handle.write(source.replace(original, mutated, 1))
        try:
            rc = run_test(test_node)
            if rc != 0:
                print(f"[OK] 变异点 {index}：改坏必红 ✓ — {test_node}")
                passed += 1
            else:
                print(f"[FAIL] 变异点 {index}：改坏仍绿 ✗ — {test_node}")
        finally:
            with io.open(path, "w", encoding="utf-8") as handle:
                handle.write(source)
    print(f"\n结果：{passed}/{len(MUTATIONS)} 变异点改坏必红")
    return 0 if passed == len(MUTATIONS) else 1


if __name__ == "__main__":
    sys.exit(main())
