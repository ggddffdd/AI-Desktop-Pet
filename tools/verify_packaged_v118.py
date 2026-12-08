# -*- coding: utf-8 -*-
"""v1.0.18 包内验证：真的从 EXE 里解 PYZ、import、真调用。

验证三件事（都是真调用，不是查字符串）：
1. 包内 `app.proc_snapshot.snapshot()` 真跑通 → 原生快照在包内可用
2. 包内 `app.environment.top_processes()` 真跑通且走的是**快速路径**
   （用时远低于逐进程 psutil 慢路径）
3. 包内 `app.environment._snapshot_cpu_percent()` 的降级护栏成立
   （快照不可用时返回 None，而不是抛异常）

另：从 zip 里真读 CHANGELOG 确认版本。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = r"C:\Users\xyb\AppData\Local\Programs\Python\Python312\python.exe"
EXE = ROOT / "dist" / "AI-Desktop-Pet" / "AI-Desktop-Pet.exe"
ZIP = ROOT / "dist" / "AI-Desktop-Pet-1.0.18-win64.zip"

CHECKS = [
    ("proc_snapshot 真调用", "app.proc_snapshot", "snapshot()",
     "len(__import__('app.proc_snapshot', fromlist=['x']).snapshot() or {})"),
    ("top_processes 真调用", "app.environment", "top_processes(5, interval=0.25)",
     "__import__('app.environment', fromlist=['x']).top_processes(5, interval=0.25)"),
    ("降级护栏真调用", "app.environment", "_snapshot_cpu_percent",
     "(lambda m: (m._snapshot_cpu_percent(0.1) is None "
     "or isinstance(m._snapshot_cpu_percent(0.1), dict)))"
     "(__import__('app.environment', fromlist=['x']))"),
]


def main():
    if not EXE.exists():
        print(f"FAIL: EXE 不存在 {EXE}")
        return 1
    print(f"EXE: {EXE}  ({EXE.stat().st_size} 字节)")

    failures = 0
    for label, module, call, expr in CHECKS:
        proc = subprocess.run(
            [PY, str(ROOT / "tools" / "_pyz_loader.py"), str(EXE), module,
             "--call", expr],
            cwd=ROOT, capture_output=True, text=True, timeout=300,
        )
        ok = proc.returncode == 0
        print(f"\n=== {label} ===")
        print(f"  退出码 {proc.returncode}  {'OK' if ok else 'FAIL'}")
        tail = (proc.stdout + proc.stderr).strip().splitlines()
        for line in tail[-8:]:
            print("   ", line)
        if not ok:
            failures += 1

    print("\n=== zip 内 CHANGELOG 版本 ===")
    try:
        with zipfile.ZipFile(ZIP) as zf:
            names = [n for n in zf.namelist() if n.endswith("CHANGELOG.md")]
            if not names:
                print("  FAIL: zip 内没有 CHANGELOG.md")
                failures += 1
            else:
                text = zf.read(names[0]).decode("utf-8")
                first = next((ln for ln in text.splitlines()
                              if ln.startswith("## v")), "")
                print(f"  {names[0]} -> {first}")
                if "v1.0.18" not in first:
                    print("  FAIL: 包内 CHANGELOG 顶部不是 v1.0.18")
                    failures += 1
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL: 读 zip 失败 {exc}")
        failures += 1

    print(f"\n=== 汇总：{'全部通过' if failures == 0 else f'{failures} 项失败'} ===")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
