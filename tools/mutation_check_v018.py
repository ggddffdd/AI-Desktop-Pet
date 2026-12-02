# -*- coding: utf-8 -*-
"""v0.18.0 变异验证：改坏 L3 坐标几何护栏 → 必须变红 → 字节级还原。

铁律：绝不用 git restore；每轮按字节替换并在 finally 还原原文。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

MUTATIONS = [
    {
        "name": "A. still_valid 不再比对几何字段（分辨率/DPI/窗口漂移全放过）",
        "file": "app/coord_guard.py",
        # v0.55.0 起字段名收进 _GEOMETRY_FIELDS 常量，且多了一段"虚拟桌面边界"
        # 比对。锚必须覆盖到真正的 `return True`（两个循环之间的 return False
        # 只是提前退，全放过要连可选字段一起绕掉）。
        "old": (
            '    for field in _GEOMETRY_FIELDS:\n'
            '        if _norm(baseline.get(field)) != _norm(current.get(field)):\n'
            '            return False\n'
            '    # v0.55.0：虚拟桌面边界也参与比对；任一侧有该字段就必须一致。\n'
            '    for field in _OPTIONAL_FIELDS:\n'
            '        if field in baseline or field in current:\n'
            '            if _norm(baseline.get(field)) != _norm(current.get(field)):\n'
            '                return False\n'
            '    return True'
        ),
        "new": '    return True  # MUTATION',
        "tests": [
            "tests.test_coord_guard.StillValidTests.test_any_field_change_is_rejected",
            "tests.test_mouse_click_geometry.MouseClickGeometryTests.test_revalidate_rejects_resolution_change",
        ],
    },
    {
        "name": "B. guard_point 不再检测窗口外坐标",
        "file": "app/coord_guard.py",
        "old": '    if not point_inside(x, y, geometry):\n        return "坐标不在目标窗口矩形内，可能点到其它软件"',
        "new": '    if False and not point_inside(x, y, geometry):\n        return "坐标不在目标窗口矩形内，可能点到其它软件"',
        "tests": [
            "tests.test_coord_guard.GuardPointTests.test_point_outside_window_rejected",
            "tests.test_mouse_click_geometry.MouseClickGeometryTests.test_validate_rejects_point_outside_window",
        ],
    },
    {
        "name": "C. guard_point 不再检测任务栏红区",
        "file": "app/coord_guard.py",
        "old": '        if not (wl <= x < wr and wt <= y < wb):\n            return "坐标落在任务栏或工作区之外"',
        "new": '        if False and not (wl <= x < wr and wt <= y < wb):\n            return "坐标落在任务栏或工作区之外"',
        "tests": [
            "tests.test_coord_guard.GuardPointTests.test_point_in_taskbar_rejected",
            "tests.test_mouse_click_geometry.MouseClickGeometryTests.test_validate_rejects_taskbar_point",
        ],
    },
    {
        "name": "D. validate 不再记录几何基线（revalidate 拿不到基线）",
        "file": "app/ui_actions.py",
        # `if geometry is not None: value["geometry"] = geometry` 在 ui_actions.py
        # 里出现两处：`_validate_mouse_click`（mouse_click）与 `_coord_validate_common`
        # （v0.82 的滚轮/拖拽/双击/右键共用）。本变异的测试走的是 mouse_click，
        # 必须锚在前面那处的 value 初始化行上，否则改到共用函数、目标测试未必红。
        "old": '    value = {"x": x, "y": y, **fp}\n    if geometry is not None:\n        value["geometry"] = geometry',
        "new": '    value = {"x": x, "y": y, **fp}\n    if False:  # MUTATION\n        value["geometry"] = geometry',
        "tests": [
            "tests.test_mouse_click_geometry.MouseClickGeometryTests.test_validate_records_geometry_baseline",
        ],
    },
    {
        "name": "E. revalidate 几何变化不再拒绝（核心闸门失效）",
        "file": "app/ui_actions.py",
        # 同一段 raise 在 ui_actions.py 里出现两处：`_revalidate_mouse_click`（本条目标）
        # 与 v0.82 的 `_coord_revalidate_common`（滚轮/拖拽/双击/右键共用）。
        # 尾随的 guard_point 那一行是 mouse_click 独有，用它把锚钉死在这一处。
        "old": (
            '    if not coord_guard.still_valid(baseline, now):\n'
            '        changed = coord_guard.changed_fields(baseline, now)\n'
            '        raise ValueError("屏幕几何已变化（" + "、".join(changed) + "），坐标可能点错，请重新确认")\n'
            '    reason = coord_guard.guard_point(current.get("x"), current.get("y"), now)'
        ),
        "new": (
            '    if False:  # MUTATION\n'
            '        changed = coord_guard.changed_fields(baseline, now)\n'
            '        raise ValueError("屏幕几何已变化（" + "、".join(changed) + "），坐标可能点错，请重新确认")\n'
            '    reason = coord_guard.guard_point(current.get("x"), current.get("y"), now)'
        ),
        "tests": [
            "tests.test_mouse_click_geometry.MouseClickGeometryTests.test_revalidate_rejects_window_move",
            "tests.test_mouse_click_geometry.MouseClickGeometryTests.test_revalidate_rejects_dpi_change",
        ],
    },
    {
        "name": "F. execute 不再做执行前几何复核",
        "file": "app/ui_actions.py",
        "old": '        if now is None or not coord_guard.still_valid(baseline, now):\n            raise ValueError("执行前几何复核失败，坐标点击已取消")',
        "new": '        if False and (now is None or not coord_guard.still_valid(baseline, now)):\n            raise ValueError("执行前几何复核失败，坐标点击已取消")',
        "tests": [
            "tests.test_mouse_click_geometry.MouseClickGeometryTests.test_execute_rejects_geometry_drift",
        ],
    },
    {
        "name": "G. stability_check 不再统计 DPI 变化（漂移被漏报）",
        "file": "app/coord_guard.py",
        "old": "        if _norm(sample.get(\"dpi\")) != _norm(base.get(\"dpi\")):\n            dpi_changes += 1",
        "new": "        if False and _norm(sample.get(\"dpi\")) != _norm(base.get(\"dpi\")):\n            dpi_changes += 1",
        "tests": [
            "tests.test_coord_guard.StabilityTests.test_dpi_change_rejects_default",
        ],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, timeout=180,
    )
    return result.returncode, (result.stderr or result.stdout)[-1500:]


def main():
    failed = []
    for mutation in MUTATIONS:
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
        with open(path, "r", encoding="utf-8") as fh:
            original = fh.read()
        count = original.count(mutation["old"])
        if count != 1:
            failed.append((mutation["name"], f"变异点不唯一：{count} 处"))
            continue
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original.replace(mutation["old"], mutation["new"], 1))
            for target in mutation["tests"]:
                code, output = run_test(target)
                if code == 0:
                    failed.append((mutation["name"], f"判据没变红：{target}"))
                    print(f"  [FAIL] {target}\n{output}")
                else:
                    print(f"  [RED OK] {target}")
        finally:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
        code, output = run_test(mutation["tests"][0])
        if code != 0:
            failed.append((mutation["name"], "还原后判据仍红"))
            print(f"  [RESTORE FAIL]\n{output}")
        else:
            print(f"  [RESTORED GREEN] {mutation['name']}")

    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(MUTATIONS)}/{len(MUTATIONS)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
