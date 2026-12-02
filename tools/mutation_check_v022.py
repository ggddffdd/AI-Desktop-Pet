# -*- coding: utf-8 -*-
"""v0.22.0 变异验证：改坏 open_app 任意应用 + 打字停止词真链路 → 判据必红 → 字节级还原。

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
        "name": "A. 路径注入放行（应用名校验失效）",
        "file": "app/actions.py",
        "old": '    if len(name) > 64 or _APP_NAME_FORBIDDEN_RE.search(name):',
        "new": '    if False:\n        pass  # MUTATION',
        "tests": [
            "tests.test_actions.ActionValidationTests.test_open_app_rejects_path_like_name",
            # 上面那条用例的非法样本在发现层原本就查不到，删掉格式校验它照样抛
            # ValueError（变异改坏仍绿）。补的这条把发现层打桩成"什么都能找到"，
            # 格式校验才成为唯一拦截点，改坏必红。
            "tests.test_actions.ActionValidationTests.test_open_app_rejects_path_like_name_even_if_discoverable",
        ],
    },
    {
        "name": "B. 找到应用也报找不到（发现层被无视）",
        "file": "app/actions.py",
        "old": '    hit = app_discovery.find_app(name)\n    if hit is None:',
        "new": '    hit = None  # MUTATION: 发现结果被丢弃\n    if hit is None:',
        "tests": [
            "tests.test_actions.ActionValidationTests.test_open_app_resolves_discovered_app",
            "tests.test_capabilities.CapabilityRegistryTests.test_open_app_discovered_name_passes_builtin_gate",
        ],
    },
    {
        "name": "C. .lnk 快捷方式改走 Popen（启动方式破坏）",
        "file": "app/actions.py",
        "old": '        if str(launcher).lower().endswith(".lnk"):',
        "new": '        if False:  # MUTATION',
        "tests": [
            "tests.test_actions.ActionValidationTests.test_open_app_execute_discovered_lnk_uses_startfile",
        ],
    },
    {
        "name": "D. 发现结果不缓存（execute 找不到而失败）",
        "file": "app/actions.py",
        "old": '    _DISCOVERED_APPS[lower] = hit\n    return f"打开应用：{title}", lower',
        "new": '    return f"打开应用：{title}", lower  # MUTATION: 缓存丢弃',
        "tests": [
            "tests.test_actions.ActionValidationTests.test_open_app_resolves_discovered_app",
        ],
    },
    {
        "name": "E. 内置四件套权限闸门被拆（勾选失效）",
        "file": "app/capabilities.py",
        "old": '            if name == "focus_app" or key in actions.APPS:\n                if key not in self.allowed_apps:\n                    raise PermissionDenied("该应用不在当前权限范围内")',
        "new": '            if False:  # MUTATION\n                raise PermissionDenied("该应用不在当前权限范围内")',
        "tests": [
            "tests.test_capabilities.CapabilityRegistryTests.test_web_and_app_scope_policy_is_enforced",
        ],
    },
    {
        "name": "F. 发现应用被权限闸门拦死（点名就派失效）",
        "file": "app/capabilities.py",
        "old": '            if name == "focus_app" or key in actions.APPS:',
        "new": '            if True:  # MUTATION',
        "tests": [
            "tests.test_capabilities.CapabilityRegistryTests.test_open_app_discovered_name_passes_builtin_gate",
        ],
    },
    {
        "name": "G. open_app schema 退回四件套 enum（模型传不了微信）",
        "file": "app/capabilities.py",
        "old": '        {"app": {"type": "string", "description": "应用名称，如 微信 / WeChat / Chrome"}},',
        "new": '        {"app": {"type": "string", "enum": APP_ENUM}},  # MUTATION',
        "tests": [
            "tests.test_capabilities.CapabilityRegistryTests.test_open_app_tool_schema_accepts_free_text",
        ],
    },
    {
        "name": "H. busy 时打字停止词失效（16 次零反馈回归）",
        "file": "app/chat_panel.py",
        "old": '            # 取消当前任务；普通内容排队，等当前任务结束后自动发送。\n            intent = classify_voice_interrupt(text)',
        "new": '            # 取消当前任务；普通内容排队，等当前任务结束后自动发送。\n            intent = "pass"  # MUTATION: 打字停止词失效',
        "tests": [
            "tests.test_voice_interrupt.TypedInputInterruptTests.test_typed_stop_cancels_worker_and_clears_queue",
        ],
    },
    {
        "name": "I. busy 时普通打字文本仍被静默吞掉",
        "file": "app/chat_panel.py",
        "old": '            self.input.clear()\n            self.voice_queue.append(text)\n            self.append_status(f"任务运行中，这条先排队了：{text[:60]}")\n            return',
        "new": '            return  # MUTATION: 静默吞掉',
        "tests": [
            "tests.test_voice_interrupt.TypedInputInterruptTests.test_typed_normal_text_queues_with_feedback",
        ],
    },
    {
        "name": "J. 卸载器快捷方式混入发现结果",
        "file": "app/app_discovery.py",
        "old": '        if any(mark in stem.lower() for mark in _UNINSTALL_MARKS):\n            continue',
        "new": '        if False:\n            continue  # MUTATION',
        "tests": [
            "tests.test_app_discovery.ShortcutMatchTests.test_uninstall_shortcuts_are_skipped",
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
