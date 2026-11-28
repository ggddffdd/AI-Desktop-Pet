# -*- coding: utf-8 -*-
"""v0.66.0 变异必红：DISM 组件存储只读扫描。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
覆盖：命令写死绝不 RestoreHealth、任务名映射、风险档、权限闸、不解读退出码。
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

MUTATIONS = [
    # C1: 只读 ScanHealth 换成修复 RestoreHealth（红区被突破）→ 判据红
    ("app/elevation.py", ".bak-v066c1",
     '    "dism_scanhealth": (("dism", "/Online", "/Cleanup-Image", "/ScanHealth"),),',
     '    "dism_scanhealth": (("dism", "/Online", "/Cleanup-Image", "/RestoreHealth"),),',
     "tests.test_v066_dism", "C1 只读扫描被换成 RestoreHealth 修复"),
    # M1: validate 映射到错误任务名 → 判据红
    ("app/maintenance.py", ".bak-v066m1",
     '    return "DISM 组件存储只读扫描（不改任何文件，可能需要几分钟）", "dism_scanhealth"',
     '    return "DISM 组件存储只读扫描（不改任何文件，可能需要几分钟）", "sfc_verify"',
     "tests.test_v066_dism", "M1 任务名错映射成 sfc_verify"),
    # B1: 风险档 high→normal → 判据红
    ("app/capabilities.py", ".bak-v066b1",
     '    "dism_scan": ("high", "system", False),',
     '    "dism_scan": ("normal", "system", False),',
     "tests.test_v066_dism", "B1 风险档从 high 降到 normal"),
    # P1: 权限闸被绕过 → 判据红
    ("app/capabilities.py", ".bak-v066p1",
     '        if name == "dism_scan" and not self.allow_dism_scan:',
     '        if False:',
     "tests.test_v066_dism", "P1 权限闸被绕过"),
    # V1: verify 改成自动判定成功（违背不解读退出码）→ 判据红
    ("app/maintenance.py", ".bak-v066v1",
     '    return None, "DISM /ScanHealth 只读扫描已运行，但退出码与文案在不同 Windows 版本上并不总是可靠，不做自动判断；请参考原始输出自行决定。组件存储损坏的修复（/RestoreHealth）会改写系统、不可逆，小伴不代做，只提供手动步骤指引。"',
     '    return True, "DISM 扫描通过，组件存储正常，无需处理。"',
     "tests.test_v066_dism", "V1 verify 擅自自动判定成功"),
    # N1: 提示词不再声明不代做 RestoreHealth → 判据红
    ("app/brain/prompts.py", ".bak-v066n1",
     '绝不执行 /RestoreHealth**',
     '可以执行 /RestoreHealth**',
     "tests.test_v066_dism", "N1 提示词不再禁止 RestoreHealth"),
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
