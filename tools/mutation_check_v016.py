# -*- coding: utf-8 -*-
"""v0.16.0 变异验证：改坏生产代码 → 判据必须变红 → 精确还原。

依然遵守铁律：绝不用 git restore，每轮按字节替换并在 finally 还原。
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
        "name": "A. UWP 扫描不再校验 AUMID 格式",
        "file": "app/system_actions.py",
        "old": "if not name or not _AUMID_RE.fullmatch(aumid):",
        "new": "if not name:",
        "tests": [
            "tests.test_uwp_apps.UwpDiscoveryTests.test_scan_only_returns_safe_registered_apps",
        ],
    },
    {
        "name": "B. 复核不再强制刷新开始菜单（旧缓存可掩盖目标篡改）",
        "file": "app/system_actions.py",
        "old": "        _scan_start_menu(force=True)\n        label, current = validate(name, {\"app_id\": value.get(\"app_id\")})",
        "new": "        pass  # mutated: stale cache\n        label, current = validate(name, {\"app_id\": value.get(\"app_id\")})",
        "tests": [
            "tools/eval_gap_check.py::StartMenuTamperTests.test_target_change_and_deletion_are_rejected",
        ],
    },
    {
        "name": "C. 能力 schema 拒绝 UWP app_id",
        "file": "app/capabilities.py",
        "old": "\"pattern\": \"^(?:[0-9a-f]{12}|u[0-9a-f]{11})$\"",
        "new": "\"pattern\": \"^[0-9a-f]{12}$\"",
        "tests": [
            "tests.test_uwp_apps.UwpValidateRevalidateExecuteTests.test_tool_spec_pattern_allows_uwp_id",
        ],
    },
    {
        "name": "D. 剪贴板上限抬到 20000（12001 字被放行）",
        "file": "app/system_actions.py",
        "old": "CLIPBOARD_MAX_CHARS = 12000",
        "new": "CLIPBOARD_MAX_CHARS = 20000",
        "tests": [
            "tools/eval_gap_check.py::ClipboardRealEntrypointTests.test_12001_chars_and_control_bytes_rejected_without_touching_clipboard",
        ],
    },
    {
        "name": "E. 系统对话框不再阻断 window_control",
        "file": "app/system_actions.py",
        "old": "    if win32gui.GetClassName(hwnd) in _BLOCKED_WINDOW_CLASSES:\n        raise ValueError(\"不操作系统外壳、对话框或权限提示窗口\")",
        "new": "    if False:\n        raise ValueError(\"不操作系统外壳、对话框或权限提示窗口\")",
        "tests": [
            "tools/eval_gap_check.py::SystemDialogTests.test_active_system_dialog_is_blocked",
        ],
    },
]


def run_test(target):
    if "::" in target:
        module, case = target.split("::", 1)
        cmd = [PY, os.path.join(ROOT, module), case]
    else:
        cmd = [PY, "-m", "unittest", target]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=180)
    return result.returncode, (result.stderr or result.stdout)[-1800:]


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
