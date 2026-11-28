# -*- coding: utf-8 -*-
"""v0.67.0 变异必红：hosts 文件管理（只读查看 + 受控编辑）。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
写系统文件是风险最高的一项，变异重点守住：目标路径写死（调用方传不进）、
内容校验（注入拒绝）、指纹绑定（防盲写/过期）、备份 fail-closed、可撤销走提权。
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
    # H1: hosts_write 任务名被改 → 路径写死被突破 / 白名单兜底失效 → 判据红
    ("app/elevation.py", ".bak-v067h1",
     '    "hosts_write": os.path.join(',
     '    "hosts_writ": os.path.join(',
     "tests.test_v067_hosts", "H1 hosts_write 任务名被改动"),
    # H2: 内容校验的注入闸被绕过（_HOSTS_LINE_RE 检查失效）→ 判据红
    ("app/elevation.py", ".bak-v067h2",
     '        if not _HOSTS_LINE_RE.match(line):\n            return False',
     '        if False and not _HOSTS_LINE_RE.match(line):\n            return False',
     "tests.test_v067_hosts", "H2 注入闸被绕过"),
    # H3: 指纹绑定被去掉（不再比对当前 hosts）→ 防盲写失效 → 判据红
    ("app/maintenance.py", ".bak-v067h3",
     '    if current.get("fingerprint") != observed:\n        raise ValueError("hosts 内容在你查看之后发生了变化，已拒绝覆盖；请重新查看后再编辑")',
     '    if False and current.get("fingerprint") != observed:\n        raise ValueError("hosts 内容在你查看之后发生了变化，已拒绝覆盖；请重新查看后再编辑")',
     "tests.test_v067_hosts", "H3 指纹绑定被去掉"),
    # H4: 备份 fail-closed 被绕过（写入不带回备份也放行）→ 判据红
    ("app/maintenance.py", ".bak-v067h4",
     '    backup = result.get("backup")\n    if not backup:\n        raise RuntimeError("hosts 已写入但没带回备份路径，无法撤销；请立即手动检查")',
     '    backup = result.get("backup")\n    if False and not backup:\n        raise RuntimeError("hosts 已写入但没带回备份路径，无法撤销；请立即手动检查")',
     "tests.test_v067_hosts", "H4 备份 fail-closed 被绕过"),
    # H5: edit_hosts 风险档 high→normal → 判据红
    ("app/capabilities.py", ".bak-v067h5",
     '    "edit_hosts": ("high", "system", True),',
     '    "edit_hosts": ("normal", "system", True),',
     "tests.test_v049_elevation", "H5 风险档从 high 降到 normal"),
    # H6: 撤销不再走提权写入（改错任务名 → run_elevated 拒）→ 判据红
    ("app/maintenance.py", ".bak-v067h6",
     '        result = elevation.run_elevated("hosts_write", param=original, timeout=90.0)',
     '        result = elevation.run_elevated("hosts_writ", param=original, timeout=90.0)',
     "tests.test_v067_hosts", "H6 撤销不走提权写入"),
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
