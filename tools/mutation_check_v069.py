# -*- coding: utf-8 -*-
"""v0.69.0 变异必红：清空回收站（原生 Shell API 提权动作）。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
清空回收站是「真实不可逆 + 原生 API + 高风险提权」动作，变异重点守住：
E1 执行后回读核对（ok 由 after 项目数决定，不是调用码）、
E3 确认框带具体数字（不能空泛问「确定要清空吗」）、
E4 执行后未确认成功必须抛（不能谎报成功）、
E5 verify 独立回读复核、E6 权限闸默认关闭、E7 高风险档、
E8 不接入可撤销集合、E9 NATIVE_CALL_JOBS 任务注册、E11 查询失败如实降级。
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# 注意：Python 源码里 f-string 的 "{via}" 等是普通字面量，直接作为纯文本匹配即可。
MUTATIONS = [
    # E1: 执行后回读核对被破坏——ok 只凭调用码，忽略 after 回读 → 判据红
    ("app/elevation.py", ".bak-v069e1",
     'emptied = bool(after.get("ok")) and after.get("items") == 0',
     'emptied = bool(call_ok)',
     "tests.test_v069_recycle_bin", "E1 执行后回读核对被破坏"),
    # E3: 确认框去掉具体数字（空泛问法）→ 判据红
    ("app/maintenance.py", ".bak-v069e3",
     'detail = f"当前回收站里有 {items} 个项目，约 {size_mb:.1f} MB"',
     'detail = "当前回收站里有若干项目"',
     "tests.test_v069_recycle_bin", "E3 确认框去掉具体数字"),
    # E4: 执行后未确认成功不再抛（谎报成功）→ 判据红
    ("app/maintenance.py", ".bak-v069e4",
     '    if not result.get("ok"):\n'
     '        detail = str(steps[0].get("output") or "")\n'
     '        raise RuntimeError(f"已用{via}尝试清空回收站，但没有确认清空成功：{detail}")',
     '    if False:\n'
     '        detail = str(steps[0].get("output") or "")\n'
     '        raise RuntimeError(f"已用{via}尝试清空回收站，但没有确认清空成功：{detail}")',
     "tests.test_v069_recycle_bin", "E4 执行后未确认成功必须抛"),
    # E5: verify 独立回读被破坏（总认为空）→ 判据红
    ("app/maintenance.py", ".bak-v069e5",
     'if info.get("items") == 0:',
     'if True:',
     "tests.test_v069_recycle_bin", "E5 verify 回读核对被破坏"),
    # E6: 权限闸被绕过（默认关闭失效）→ 判据红
    ("app/capabilities.py", ".bak-v069e6",
     'if name == "empty_recycle_bin" and not self.allow_empty_recycle_bin:',
     'if name == "empty_recycle_bin" and False:',
     "tests.test_v069_recycle_bin", "E6 权限闸默认关闭被绕过"),
    # E7: 高风险档被降为 normal → 判据红
    ("app/capabilities.py", ".bak-v069e7",
     '"empty_recycle_bin": ("high", "system", False),',
     '"empty_recycle_bin": ("normal", "system", False),',
     "tests.test_v069_recycle_bin", "E7 高风险档被降"),
    # E8: 接入可撤销集合（不该假装能撤销）→ 判据红
    ("app/actions.py", ".bak-v069e8",
     '    "make_dir", "copy_file", "move_path", "xlsx_write_cells", "docx_write_text",',
     '    "make_dir", "copy_file", "move_path", "xlsx_write_cells", "docx_write_text",\n'
     '    "empty_recycle_bin",',
     "tests.test_v069_recycle_bin", "E8 不该接入可撤销集合"),
    # E9: NATIVE_CALL_JOBS 任务注册被去掉 → 判据红
    ("app/elevation.py", ".bak-v069e9",
     'NATIVE_CALL_JOBS = frozenset({"empty_recycle_bin"})',
     'NATIVE_CALL_JOBS = frozenset()',
     "tests.test_v069_recycle_bin", "E9 NATIVE_CALL_JOBS 注册被去掉"),
    # E11: 查询失败不再如实降级（HRESULT 非零仍声称成功）→ 判据红
    ("app/elevation.py", ".bak-v069e11",
     'if hresult != 0:',
     'if False:',
     "tests.test_v069_recycle_bin", "E11 查询失败降级被破坏"),
]


def run(target):
    test_file = target.replace(".", "/") + ".py"
    r = subprocess.run(
        [PY, "-m", "pytest", test_file, "-q", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )
    return r.returncode


def main():
    failures = []
    for rel, bak, old, new, target, label in MUTATIONS:
        path = Path(resolve_mutation_path(ROOT, rel, old))
        backup = path.with_suffix(path.suffix + bak)
        shutil.copy2(path, backup)
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count != 1:
            backup.unlink(missing_ok=True)
            failures.append(f"{label}: 定位串命中 {count} 次（期望 1），脚本有误")
            continue
        path.write_text(text.replace(old, new), encoding="utf-8")
        try:
            rc = run(target)
            if rc == 0:
                failures.append(f"{label}: 变异后 {target} 仍全绿 → 假绿，判据失效！")
            else:
                print(f"[PASS] {label}: {target} 变红")
        finally:
            shutil.copy2(backup, path)
            backup.unlink(missing_ok=True)
        if run(target) != 0:
            failures.append(f"{label}: 还原后 {target} 仍红 → 还原失败！")
    print()
    if failures:
        print("=== 变异检查失败 ===")
        for f in failures:
            print(" -", f)
        sys.exit(1)
    print(f"=== 变异检查全部通过：{len(MUTATIONS)}/{len(MUTATIONS)} 全红全绿 ===")


if __name__ == "__main__":
    main()
