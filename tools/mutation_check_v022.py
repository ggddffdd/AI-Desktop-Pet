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
            # v1.0.18 修判据登记（不是删判据）：
            # `test_open_app_rejects_path_like_name` 用的非法样本（带路径/控制字符/
            # 超长串）**在发现层本来就查不到**，所以把格式校验整段删掉它照样抛
            # ValueError——它天生抓不住这条变异，登记在这里只会让本脚本恒 FAIL。
            # 脚本注释当年就论证过这件事，但没落实到 tests 列表；v1.0.18 真跑
            # v022 才发现「这个脚本在当前代码下从来没 PASS 过」。
            # 该用例本身保留在 tests/test_actions.py 里（它仍独立验证「查不到的应用
            # 如实拒绝」），只是不再充当本条变异的判据。真正盯住格式校验的是下面这条。
            "tests.test_actions.ActionValidationTests.test_open_app_rejects_path_like_name_even_if_discoverable",
        ],
    },
    {
        "name": "B. 找到应用也报找不到（发现层被无视）",
        "file": "app/actions.py",
        # v1.0.18 修锚：v1.0.11 引入本机应用库后，actions.py 的发现层从
        # `app_discovery.find_app(name)` 换成 `app_catalog.resolve(name)`
        # （app_catalog 内部仍 `find = finder or app_discovery.find_app`，
        # 所以原两条 tests 的 patch 依旧生效、不是靠本机装了微信）。
        # 原锚 0 命中 → 变异意图不变，锚换成现在真正的发现层调用。
        "old": '    hit = app_catalog.resolve(name)\n    if hit is None:',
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
