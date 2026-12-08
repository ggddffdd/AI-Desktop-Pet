# -*- coding: utf-8 -*-
"""v0.44.0 变异验证：阶段 0 止血的每个改动点改坏必红、字节级还原。

覆盖：快捷键真实按键语法 / Win 组合拒绝 / 前台校验 / 填写转义 / 未验证不算失败 /
执行≠验证通过 / 启动类动作验证 / 结束进程跨盘 / 紧急刹车幂等 / 打包配置继承。

铁律：绝不用 git restore。还原时写回原始字节，并核对 SHA-256 与改动前一致。
"""
import hashlib
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mutation_locate import resolve_mutation_path  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

T_HOTKEY = "tests.test_v044_hotkey_fill"
T_UNVERIFIED = "tests.test_v044_unverified_not_failure"
T_BUILD = "tests.test_build_config_inherit"

MUTATIONS = [
    # ---- 快捷键 ----
    {
        "name": "A. Win 组合不再拒绝",
        "file": "app/ui_actions.py",
        "old": '    if "win" in parts:\n        raise ValueError(_HOTKEY_WIN_REFUSED)\n',
        "new": '    pass  # MUTATION: Win 组合放行\n',
        "tests": [f"{T_HOTKEY}.HotkeySequenceTests.test_win_combinations_refused",
                  f"{T_HOTKEY}.HotkeyGateTests.test_execute_refuses_win_combo_even_if_validation_was_bypassed"],
    },
    {
        "name": "B. 命名键退回原文（Escape/Enter 被当字母打进窗口）",
        "file": "app/ui_actions.py",
        "old": '        sequence += _HOTKEY_MAIN_TOKENS[key]\n',
        "new": '        sequence += key  # MUTATION\n',
        "tests": [f"{T_HOTKEY}.RealPywinautoParseTests.test_named_keys_are_virtual_keys_not_letters",
                  f"{T_HOTKEY}.HotkeySequenceTests.test_named_keys_translate_to_real_key_syntax"],
    },
    {
        "name": "C. 功能键退回原文（F5 被当字母打进窗口）",
        "file": "app/ui_actions.py",
        "old": '        sequence += "{" + key.upper() + "}"\n',
        "new": '        sequence += key  # MUTATION\n',
        "tests": [f"{T_HOTKEY}.RealPywinautoParseTests.test_named_keys_are_virtual_keys_not_letters",
                  f"{T_HOTKEY}.HotkeyGateTests.test_execute_sends_real_sequence_when_target_is_foreground"],
    },
    {
        "name": "D. 发送前不再校验目标窗口在前台",
        "file": "app/ui_actions.py",
        # v1.0.18 修锚：v1.0.15 在 _ensure_foreground 与 send_keys 之间插进了
        # `frame_baseline = _capture_baseline(fp["hwnd"])`（动作前抓基线），
        # 原两行连排的锚不再连续 → 0 命中失效。锚必须覆盖现在真实的三行。
        "old": ('    _ensure_foreground(fp["hwnd"])\n'
                '    frame_baseline = _capture_baseline(fp["hwnd"])\n'
                '    send_keys(sequence)\n'),
        "new": ('    frame_baseline = _capture_baseline(fp["hwnd"])\n'
                '    send_keys(sequence)  # MUTATION：不再校验前台\n'),
        "tests": [f"{T_HOTKEY}.HotkeyGateTests.test_execute_refuses_when_another_window_is_foreground"],
    },
    {
        "name": "E. 复核阶段不再核对规范化串",
        "file": "app/ui_actions.py",
        "old": ('    normalized, _sequence = _hotkey_sequence(value.get("keys"))\n'
                '    if value.get("normalized") not in (None, normalized):\n'
                '        raise ValueError("快捷键与确认时不一致，已取消")\n'
                '    fp = _check_fingerprint(value)\n'
                '    return ("", {**value, **fp})\n'),
        "new": ('    _hotkey_sequence(value.get("keys"))\n'
                '    fp = _check_fingerprint(value)\n'
                '    return ("", {**value, **fp})\n'),
        "tests": [f"{T_HOTKEY}.HotkeyGateTests.test_revalidate_refuses_tampered_normalized"],
    },
    # ---- 填写转义 ----
    {
        "name": "F. 键盘回退不再转义特殊字符（%{F4} 会真的按出 Alt+F4）",
        "file": "app/ui_actions.py",
        "old": '            out.append("{" + ch + "}")\n',
        "new": '            out.append(ch)  # MUTATION\n',
        "tests": [f"{T_HOTKEY}.FillEscapeTests.test_escape_for_keys",
                  f"{T_HOTKEY}.RealPywinautoParseTests.test_escaped_fill_text_types_only_characters"],
    },
    {
        "name": "G. 空格不再转义（填进去的空格丢失）",
        "file": "app/ui_actions.py",
        "old": '            out.append("{ }")\n',
        "new": '            out.append(" ")  # MUTATION\n',
        "tests": [f"{T_HOTKEY}.RealPywinautoParseTests.test_escaped_fill_text_types_only_characters"],
    },
    {
        "name": "H. 键盘回退不再拒绝回车/换行/Tab",
        "file": "app/ui_actions.py",
        "old": '    if refused:\n        raise ValueError(\n',
        "new": '    if False and refused:  # MUTATION\n        raise ValueError(\n',
        "tests": [f"{T_HOTKEY}.FillEscapeTests.test_fallback_refuses_enter_newline_tab_before_typing"],
    },
    # ---- 未验证不算失败 ----
    {
        "name": "I. 未验证步骤重新触发全局中止",
        "file": "app/workflow.py",
        "old": '        if step is not None and not ok and not unverified and step["on_fail"] == "abort":\n',
        "new": '        if step is not None and not ok and step["on_fail"] == "abort":  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.WorkflowUnverifiedTests.test_unverified_step_does_not_abort_or_block"],
    },
    {
        "name": "J. 未验证步骤重新阻塞依赖它的后续步骤",
        "file": "app/workflow.py",
        "old": '            if result is None or not (result["ok"] or result.get("unverified")):\n',
        "new": '            if result is None or not result["ok"]:  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.WorkflowUnverifiedTests.test_unverified_step_does_not_abort_or_block",
                  f"{T_UNVERIFIED}.WorkflowUnverifiedTests.test_dependency_on_unverified_prereq_is_satisfied"],
    },
    {
        "name": "K. 未验证步骤重新算作工作流失败",
        "file": "app/workflow.py",
        "old": '        return any(not r["ok"] and not r.get("unverified") for r in self._results.values())\n',
        "new": '        return any(not r["ok"] for r in self._results.values())  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.WorkflowUnverifiedTests.test_unverified_step_does_not_abort_or_block"],
    },
    {
        "name": "L. 大脑不再看验证结论（验证没通过也放行）",
        "file": "app/ai_client.py",
        "old": '                            and verification == "unverifiable"\n',
        "new": '                            and True  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.BrainLoopTests.test_legacy_call_without_verification_keeps_old_behaviour",
                  f"{T_UNVERIFIED}.BrainLoopTests.test_verification_failure_still_blocks_dependent_step"],
    },
    {
        "name": "M. 给模型的结果不再标明「未验证」",
        "file": "app/ai_client.py",
        "old": '                                "verified": False,\n',
        "new": '                                "verified_note_dropped": True,  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.BrainLoopTests.test_unverified_result_continues_plan_and_is_not_reported_as_failure"],
    },
    {
        "name": "N. Runtime 记账丢掉未验证标记",
        "file": "app/agent_runtime.py",
        "old": '                int(source_index), result.ok, to_legacy_status(result), unverified=unverified\n',
        "new": '                int(source_index), result.ok, to_legacy_status(result), unverified=False  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.AgentRuntimeUnverifiedTests.test_complete_unverified_is_not_failure_and_recovers_as_reobserve"],
    },
    {
        "name": "O. on_ok 重新把 unknown 当成没执行",
        "file": "main.py",
        "old": '                    request_id, status in ("completed", "unknown"), result, status=status,\n',
        "new": '                    request_id, status == "completed", result, status=status,  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.MainWiringTests.test_on_ok_treats_unknown_as_executed"],
    },
    {
        "name": "P. 执行结果不再带验证结论",
        "file": "main.py",
        "old": '        return (*action_result.to_legacy(), action_result.verification)\n',
        "new": '        return action_result.to_legacy()  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.MainWiringTests.test_execute_verified_returns_verification_as_fifth_item"],
    },
    # ---- 启动类动作验证 ----
    {
        "name": "Q. open_app 不再等窗口（退回无法验证）",
        "file": "app/actions.py",
        "old": '        return _wait_for_app_window(value, "应用")\n',
        "new": '        return None, ""  # MUTATION\n',
        "tests": [f"{T_UNVERIFIED}.LaunchVerifyTests.test_open_app_verified_when_window_appears"],
    },
    {
        "name": "R. open_app 等不到窗口也报验证通过",
        "file": "app/actions.py",
        "old": '        None,\n        f"已执行：已发出启动{title}的请求',
        "new": '        True,  # MUTATION\n        f"已执行：已发出启动{title}的请求',
        "tests": [f"{T_UNVERIFIED}.LaunchVerifyTests.test_open_app_unverifiable_when_no_window"],
    },
    {
        "name": "S. open_settings 等不到窗口也报验证通过",
        "file": "app/actions.py",
        "old": '    return (\n        None,\n        f"已执行：已发出打开{what}的请求',
        "new": '    return (\n        True,  # MUTATION\n        f"已执行：已发出打开{what}的请求',
        "tests": [f"{T_UNVERIFIED}.LaunchVerifyTests.test_open_settings_unverifiable_when_no_window"],
    },
    # ---- 结束进程跨盘 ----
    {
        "name": "T. 跨盘符重新被当成不允许",
        "file": "app/maintenance.py",
        "old": '        inside_windows = False\n    return not inside_windows\n',
        "new": '        return False  # MUTATION\n    return True\n',
        "tests": [f"{T_UNVERIFIED}.EndProcessDriveTests.test_other_drive_exe_is_allowed",
                  f"{T_UNVERIFIED}.EndProcessDriveTests.test_commonpath_value_error_means_outside_windows"],
    },
    # ---- 紧急刹车幂等 ----
    {
        "name": "U. 刹车恢复「已停止就直接返回」（先停下再按刹车不回滚）",
        "file": "main.py",
        "old": '        interrupt_stop.set()\n        if was_active:\n            chat.append_status(',
        "new": '        interrupt_stop.set()\n        if not was_active:\n            return\n        if was_active:\n            chat.append_status(',
        "tests": [f"{T_UNVERIFIED}.BrakeIdempotentTests.test_brake_after_plain_stop_still_cancels_and_rolls_back"],
    },
    # ---- 多行填写读回（真机实测发现）----
    {
        "name": "Z. 读回比较退回按字面比较（多行填写永远判不一致）",
        "file": "app/ui_actions.py",
        "old": '    return normalize(readback) == normalize(written)\n',
        "new": '    return str(readback or "").strip() == str(written or "").strip()  # MUTATION\n',
        "tests": [f"{T_HOTKEY}.FillEscapeTests.test_readback_treats_line_break_variants_as_equal"],
    },
    # ---- 打包配置继承 ----
    {
        "name": "V. 打包不再继承上一版配置（退回源码模板）",
        "file": "tools/inherit_config.py",
        "old": '    if previous and os.path.isfile(previous):\n        report["source_kind"] = "previous"\n',
        "new": '    if False and previous and os.path.isfile(previous):  # MUTATION\n        report["source_kind"] = "previous"\n',
        "tests": [f"{T_BUILD}.InheritConfigTests.test_previous_config_is_inherited_byte_for_byte",
                  f"{T_BUILD}.InheritConfigTests.test_cli_reports_source_and_exit_code"],
    },
    {
        "name": "W. 嵌套层级的明文 api_key 不再被文本护栏拦下",
        "file": "tools/inherit_config.py",
        "old": '    if PLAINTEXT_API_KEY.search(text):\n',
        "new": '    if False and PLAINTEXT_API_KEY.search(text):  # MUTATION\n',
        "tests": [f"{T_BUILD}.InheritConfigTests.test_plaintext_key_nested_in_section_is_rejected"],
    },
    {
        "name": "X. 损坏的旧配置被静默当成空配置",
        "file": "tools/inherit_config.py",
        "old": '        raise ConfigRejected(f"{origin} 不是合法的 JSON（{exc}）") from exc\n',
        "new": '        parsed = {}  # MUTATION\n',
        "tests": [f"{T_BUILD}.InheritConfigTests.test_corrupt_previous_is_rejected_not_replaced_by_template"],
    },
    {
        "name": "Y. build.ps1 不再把上一版配置交给继承工具",
        "file": "build.ps1",
        "old": '    $inheritArgs += @("--previous", $previousConfig)\n',
        "new": '    # MUTATION: previous config dropped\n',
        "tests": [f"{T_BUILD}.BuildScriptWiringTests.test_build_calls_inherit_tool"],
    },
]


def run_test(target):
    result = subprocess.run(
        [PY, "-m", "unittest", target], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    return result.returncode, (result.stderr or result.stdout)[-600:]


def main():
    failed = []
    for mutation in MUTATIONS:
        path = resolve_mutation_path(ROOT, mutation["file"], mutation["old"])
        with open(path, "rb") as fh:
            original = fh.read()
        before = hashlib.sha256(original).hexdigest()
        bom = original.startswith(b"\xef\xbb\xbf")
        text = original.decode("utf-8-sig" if bom else "utf-8")
        crlf = "\r\n" in text
        normalized = text.replace("\r\n", "\n")
        count = normalized.count(mutation["old"])
        if count != 1:
            failed.append((mutation["name"], f"变异点数量异常：{count}（预期 1）"))
            print(f"  [SKIP] {mutation['name']}：变异点数量 {count}")
            continue
        mutated = normalized.replace(mutation["old"], mutation["new"], 1)
        if crlf:
            mutated = mutated.replace("\n", "\r\n")
        payload = (b"\xef\xbb\xbf" if bom else b"") + mutated.encode("utf-8")
        try:
            with open(path, "wb") as fh:
                fh.write(payload)
            for target in mutation["tests"]:
                code, output = run_test(target)
                if code == 0:
                    failed.append((mutation["name"], f"判据没变红：{target}"))
                    print(f"  [FAIL] {target}")
                else:
                    print(f"  [RED OK] {target}")
        finally:
            with open(path, "wb") as fh:
                fh.write(original)
        if hashlib.sha256(open(path, "rb").read()).hexdigest() != before:
            failed.append((mutation["name"], "还原后字节不一致"))
            print("  [RESTORE FAIL] 字节不一致")
        for target in mutation["tests"]:
            code, output = run_test(target)
            if code != 0:
                failed.append((mutation["name"], f"还原后判据仍红：{target}"))
                print(f"  [RESTORE FAIL] {target}\n{output}")
            else:
                print(f"  [RESTORED GREEN] {mutation['name']} :: {target}")
    print("\n=== 变异验证汇总 ===")
    if failed:
        for name, reason in failed:
            print(f"FAIL  {name}: {reason}")
        return 1
    print(f"PASS  {len(MUTATIONS)}/{len(MUTATIONS)} 轮改坏必红 + 还原必绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
