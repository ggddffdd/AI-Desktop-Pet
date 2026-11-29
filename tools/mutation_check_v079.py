"""v0.79.0 变异必红检查（精确音量 set_volume）。

每个变异点：备份 → 改坏源码 → 跑对应判据测试必须返回非 0 → 还原 → 跑测试必须绿。
脚本自行还原，绝不用 git restore（避免误伤其它改动）。
注意：不要与本版全量测试并发运行（变异会临时改源码）。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# (文件, 备份后缀, 原串, 改坏串, 判据测试模块, 说明)
MUTATIONS = [
    # 上界校验：去掉 100 上限，越界值应被拒绝的判据必须变红
    ("app/system_volume.py", ".bak-v079a1",
     '    if not 0 <= level <= 100:\n'
     '        raise ValueError("音量必须在 0 到 100 之间")',
     '    if False:\n'
     '        raise ValueError("音量必须在 0 到 100 之间")',
     "tests.test_set_volume",
     "A1 level 上界校验失效"),
    # 布尔排除：True 应被拒绝
    ("app/system_volume.py", ".bak-v079a2",
     '    if isinstance(value, bool):\n'
     '        raise ValueError("音量必须是 0 到 100 的整数")',
     '    if False:\n'
     '        raise ValueError("音量必须是 0 到 100 的整数")',
     "tests.test_set_volume",
     "A2 布尔值未被拒绝"),
    # execute 必须把旧音量写进 backup（撤销凭据）
    ("app/actions.py", ".bak-v079b1",
     '            "backup": str(old),  # 撤销凭据：旧音量百分比',
     '            "backup": None,  # MUTATED: 撤销凭据丢失',
     "tests.test_set_volume",
     "B1 execute 不写旧值凭据"),
    # revalidate 不能把 result 混进 level
    ("app/actions.py", ".bak-v079b2",
     '        return validate(name, {"level": value.get("level") if isinstance(value, dict) else value})',
     '        return validate(name, {"level": value})',
     "tests.test_set_volume",
     "B2 revalidate 把撤销凭据当参数比对"),
    # undo 缺凭据必须拒绝
    ("app/actions.py", ".bak-v079b3",
     '        except ValueError:\n'
     '            raise ValueError("撤销音量所需的旧值不完整")',
     '        except ValueError:\n'
     '            old = 50  # MUTATED: 猜测旧值',
     "tests.test_set_volume",
     "B3 撤销缺凭据时猜旧值"),
    # verify 回读不一致必须报失败
    ("app/actions.py", ".bak-v079b4",
     '        return False, f"音量回读为 {actual}%，与目标的 {target}% 不一致，请目视核对。"',
     '        return True, f"音量回读为 {actual}%，与目标的 {target}% 不一致，请目视核对。"',
     "tests.test_set_volume",
     "B4 回读不一致仍报成功"),
    # 风险分级必须是 normal（可批量免逐项确认的前提），翻成 high 应撞红
    ("app/capabilities.py", ".bak-v079c1",
     '    "set_volume": ("normal", "system", True),  # v0.79.0：精确音量，旧值可撤销',
     '    "set_volume": ("high", "system", True),  # MUTATED: 风险分级错误',
     "tests.test_set_volume",
     "C1 精确音量风险分级错误"),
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
