# -*- coding: utf-8 -*-
"""v0.64.0 变异必红：服务管理（只读状态 + 白名单重启）。

用完即删。每条变异：改源码 → 目标测试必须红 → 还原 → 断言还原后全绿。
覆盖：服务白名单、命令模板、风险档、停止/启动失败告警、权限闸、字符白名单。
注意：系统核心黑名单(_CRITICAL_SERVICES)是白名单的纵深冗余层——删掉它后白名单
仍挡住 rpcss 等，安全不变量不破，故不作为变异点（v0.54 教训：变异点选无 fallback 的）。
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
    # B1: 风险档 high→normal → 判据红
    ("app/capabilities.py", ".bak-v064b1",
     '    "restart_service": ("high", "system", False),',
     '    "restart_service": ("normal", "system", False),',
     "tests.test_v064_service", "B1 风险档从 high 降到 normal"),
    # G2: 服务白名单放行任意合法字符名 → 判据红
    ("app/elevation.py", ".bak-v064g2",
     '    return normalized in _RESTARTABLE_SERVICES',
     '    return True',
     "tests.test_v064_service", "G2 服务白名单被去掉（任意服务放行）"),
    # T1: 命令模板少一步（不启动）→ 判据红
    ("app/elevation.py", ".bak-v064t1",
     '    "restart_service": (\n        ("sc", "stop", PARAM_TOKEN),\n        ("sc", "start", PARAM_TOKEN),\n    ),',
     '    "restart_service": (\n        ("sc", "stop", PARAM_TOKEN),\n    ),',
     "tests.test_v064_service", "T1 命令模板丢掉启动步骤"),
    # V1: 启动失败不再告警（含糊带过）→ 判据红
    ("app/maintenance.py", ".bak-v064v1",
     '            f"服务已停止但启动失败（退出码 {start_code}），服务当前可能处于停止状态，"\n            f"请立即人工处理：{start_out[:200]}"',
     '            f"服务重启完成：{start_out[:200]}"',
     "tests.test_v064_service", "V1 启动失败被伪装成完成"),
    # V2: 回读核对恒报通过 → 判据红
    ("app/maintenance.py", ".bak-v064v2",
     '    if state.lower() == "running":',
     '    if True:',
     "tests.test_v064_service", "V2 回读核对恒报通过"),
    # P1: 权限闸被绕过 → 判据红
    ("app/capabilities.py", ".bak-v064p1",
     '        if name == "restart_service" and not self.allow_restart_service:',
     '        if False:',
     "tests.test_v064_service", "P1 权限闸被绕过"),
    # R1: 服务名字符白名单失效（注入字符放行）→ 判据红
    ("app/environment.py", ".bak-v064r1",
     '    return bool(isinstance(value, str) and _SERVICE_NAME_RE.match(value))',
     '    return isinstance(value, str)',
     "tests.test_v064_service", "R1 服务名字符白名单失效"),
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
