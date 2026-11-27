"""v0.55.0 变异必红检查（B8 动作超时 + B5 多屏坐标 + B7 进程别名）。

每个变异点：备份 → 改坏源码 → 跑对应判据测试必须返回非 0 → 还原 → 跑测试必须绿。
脚本自行还原，绝不用 git restore（避免误伤其它改动）。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# (文件, 备份后缀, 原串, 改坏串, 判据测试模块, 说明)
MUTATIONS = [
    # ---- B8 动作超时 ----
    ("app/action_timeout.py", ".bak-v055a1",
     '        self._fired = True\n',
     '        self._fired = False\n',
     "tests.test_action_timeout",
     "A1 Watchdog 到期不置 fired（重复触发）"),
    ("app/action_timeout.py", ".bak-v055a2",
     '    return elapsed >= limit\n',
     '    return not (elapsed >= limit)\n',
     "tests.test_action_timeout",
     "A2 is_expired 判定反转"),
    ("app/action_timeout.py", ".bak-v055a3",
     '                if float(cfg["action_timeout_seconds"]) == 0:\n'
     '                    return 0',
     '                if False:\n'
     '                    return 0',
     "tests.test_action_timeout",
     "A3 显式 0 关闭护栏失效（退回默认）"),
    # ---- B5 多屏坐标 ----
    ("app/coord_guard.py", ".bak-v055b1",
     '        if not (vl <= x < vl + vw and vt <= y < vt + vh):\n'
     '            return "坐标落在所有显示器之外"',
     '        if False:\n'
     '            return "坐标落在所有显示器之外"',
     "tests.test_coord_guard",
     "B1 虚拟桌面屏幕外判定失效"),
    ("app/coord_guard.py", ".bak-v055b2",
     '    if len(work) == 4 and on_primary:',
     '    if len(work) == 4:',
     "tests.test_coord_guard",
     "B2 副屏任务栏误杀（多屏放宽失效）"),
    # ---- B7 进程别名 ----
    ("app/actions.py", ".bak-v055c1",
     '        if low == alias or stem == alias:\n'
     '            wanted.update(names)\n',
     '        if False:\n'
     '            wanted.update(names)\n',
     "tests.test_no_duplicate_open",
     "C1 品牌别名映射失效（Edge 漏判）"),
    ("app/actions.py", ".bak-v055c2",
     '    if stem and not stem_has_alias:\n'
     '        wanted.add(stem + ".exe")',
     '    if False:\n'
     '        wanted.add(stem + ".exe")',
     "tests.test_no_duplicate_open",
     "C2 启动文件名兜底失效"),
    ("app/actions.py", ".bak-v055c3",
     '    "钉钉": {"dingtalk.exe"},\n',
     '    "钉钉": {"never_match.exe"},\n',
     "tests.test_no_duplicate_open",
     "C3 中文别名映射失效（钉钉）"),
]


def run_test(module):
    return subprocess.run(
        [PY, "-m", "unittest", module], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode


def main():
    results = []
    for rel, bak, old, new, test_module, desc in MUTATIONS:
        path = os.path.join(ROOT, rel)
        backup = path + bak
        if os.path.exists(backup):
            print(f"FAIL {desc}: 备份已存在 {backup}")
            return 1
        with open(path, "r", encoding="utf-8") as f:
            original = f.read()
        if old not in original:
            print(f"FAIL {desc}: 注入点未找到")
            return 1
        shutil.copy2(path, backup)
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(original.replace(old, new, 1))
            red = run_test(test_module)
            with open(path, "w", encoding="utf-8") as f:
                f.write(original)
            green = run_test(test_module)
            ok = red != 0 and green == 0
            results.append(ok)
            print(f"{'OK  ' if ok else 'FAIL'} {desc}: red={red} green={green}")
        finally:
            if os.path.exists(backup):
                if not os.path.exists(path):
                    shutil.copy2(backup, path)
                os.remove(backup)
    passed = sum(results)
    print(f"\n{passed}/{len(results)} mutations detected")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
