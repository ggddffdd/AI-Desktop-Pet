# -*- coding: utf-8 -*-
"""v0.49.0 变异验证：每个改动点改坏必红、字节级还原。

覆盖：提权任务白名单、提权目录里的请求 / 结果文件核对、进程入口分流、
等待与清理、用户拒绝授权的记账、高风险清单单一来源、确认框与批量放行的门。

铁律：绝不用 git restore。还原时写回原始字节，并核对 SHA-256 与改动前一致。
运行器沿用 v0.48 的（超时记失败、还原后必须回绿）。
用法：python tools/mutation_check_v049.py            # 全量
      python tools/mutation_check_v049.py A. B.      # 只跑指定几轮
"""
import os
import sys

# 按「python tools/xxx.py」启动时，脚本目录是 tools/；把项目根目录加进来才能找到 tools 包。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import mutation_check_v048 as _base

T = "tests.test_v049_elevation"
W = f"{T}.WhitelistTests"
F = f"{T}.RequestAndResultFileTests"
J = f"{T}.RunJobTests"
R = f"{T}.RunElevatedTests"
MI = f"{T}.MaintenanceIntegrationTests"
A = f"{T}.ActionWorkerDeclinedTests"
H = f"{T}.HighRiskSingleSourceTests"
P = f"{T}.EntryPointAndConfirmationAnchors"

MUTATIONS = [
    # ---- 白名单 ----
    {
        "name": "A. 白名单外的任务名也放行",
        "file": "app/elevation.py",
        # v0.59.0：job_command 从单一 if 判断改成「先查 ELEVATED_JOBS 再查
        # PARAMETERIZED_JOBS，都不在才拒绝」的两段式；真正兜底拒绝白名单外
        # 任务名的是函数末尾这一行 raise。变异点改成删掉它（函数隐式返回
        # None，相当于「不拒绝也不报错地放行」），意图不变。
        "old": '    raise ValueError("这个任务不在可提权执行的白名单里")\n',
        "new": '    pass  # MUTATION: 删掉兜底拒绝\n',
        "tests": [f"{W}.test_unknown_or_malformed_job_is_rejected",
                  f"{R}.test_job_outside_the_whitelist_never_launches_anything"],
    },
    {
        "name": "B. 命令输出解码又依赖运行环境",
        "file": "app/elevation.py",
        # v0.59.0（sfc_scan）：固定 _COMMAND_TIMEOUT 换成了按任务查表的
        # command_timeout（为单独放宽 sfc_verify 的超时），变异点的字符串
        # 跟着改名，意图不变——去掉 mbcs 解码换成依赖运行环境默认编码。
        "old": '                timeout=command_timeout, encoding="mbcs", errors="replace",\n',
        "new": '                timeout=command_timeout, text=True,  # MUTATION\n',
        "tests": [f"{J}.test_each_command_runs_without_shell_and_output_is_decoded_as_ansi"],
    },
    {
        "name": "C. 命令卡住时直接抛异常而不记录",
        "file": "app/elevation.py",
        "old": ('        except (OSError, subprocess.SubprocessError) as exc:\n'
                '            record["output"] = f"{type(exc).__name__}: {exc}"[-2000:]\n'),
        "new": '        except (OSError, subprocess.SubprocessError) as exc:\n            raise  # MUTATION\n',
        "tests": [f"{J}.test_hung_or_missing_command_is_recorded_not_raised"],
    },
    # ---- 结果文件核对 ----
    {
        "name": "D. 结果文件可以落在提权目录之外",
        "file": "app/elevation.py",
        "old": ('    if os.path.dirname(full) != directory:\n'
                '        raise ValueError("结果文件必须在小伴的提权目录里")\n'),
        "new": '    if False:  # MUTATION\n        raise ValueError("结果文件必须在小伴的提权目录里")\n',
        "tests": [f"{F}.test_result_path_outside_directory_is_rejected_and_nothing_is_written"],
    },
    {
        "name": "E. 结果文件名里的口令不查格式",
        "file": "app/elevation.py",
        "old": ('    if not _TOKEN_RE.match(token):\n'
                '        raise ValueError("结果文件名里的口令无效")\n'),
        "new": '    if False:  # MUTATION\n        raise ValueError("结果文件名里的口令无效")\n',
        "tests": [f"{F}.test_malformed_result_name_is_rejected"],
    },
    {
        "name": "F. 不要求请求文件事先存在",
        "file": "app/elevation.py",
        "old": ('    if not os.path.isfile(request_file):\n'
                '        raise ValueError("找不到对应的请求文件")\n'),
        "new": '    if False:  # MUTATION\n        raise ValueError("找不到对应的请求文件")\n',
        # 「坏文件名」那条测试靠的是口令格式检查，不依赖请求文件是否存在，不列在这里。
        "tests": [f"{F}.test_request_file_must_exist"],
    },
    {
        "name": "G. 请求文件里的任务名不比对",
        "file": "app/elevation.py",
        "old": '    if not isinstance(request, dict) or request.get("job") != job:\n',
        "new": '    if not isinstance(request, dict):  # MUTATION\n',
        "tests": [f"{F}.test_job_name_must_match_the_request",
                  f"{F}.test_invocation_never_runs_the_runner_when_validation_fails"],
    },
    {
        "name": "H. 过期的请求文件照用",
        "file": "app/elevation.py",
        "old": '    if not (0.0 <= age <= _REQUEST_MAX_AGE):\n',
        "new": '    if False:  # MUTATION\n',
        "tests": [f"{F}.test_expired_or_future_request_is_rejected"],
    },
    # ---- 进程入口 ----
    {
        "name": "I. 入口不再接住提权启动（会掉进正常启动）",
        "file": "app/elevation.py",
        "old": ('    if not args or args[0] != _ARG_JOB:\n'
                '        return False\n'),
        "new": '    return False  # MUTATION\n',
        # 「无标记参数返回 False」在改坏后仍然成立，没有区分力，不列在这里。
        "tests": [f"{F}.test_invocation_runs_the_job_and_writes_the_result"],
    },
    {
        "name": "J. 入口把异常吞掉不写进结果",
        "file": "app/elevation.py",
        "old": '            "error": f"{type(exc).__name__}: {exc}"[:2000],\n',
        "new": '            "error": "",  # MUTATION\n',
        "tests": [f"{F}.test_invocation_turns_any_exception_into_an_error_field"],
    },
    {
        "name": "K. 校验没过也先把任务跑了",
        "file": "app/elevation.py",
        # v0.59.0：validate_result_path 现在返回 (token, param)，解包赋值给
        # _token, param；payload 透传 param 而不是单独的 job。变异点的意图
        # 不变——顺序颠倒后校验没过也先把任务跑了，对应测试仍要能检测出来。
        "old": ('        _token, param = validate_result_path(result_path, job, directory)\n'
                '        payload = (runner or run_job)(job, param)\n'),
        "new": ('        payload = (runner or run_job)(job, None)  # MUTATION\n'
                '        _token, param = validate_result_path(result_path, job, directory)\n'),
        "tests": [f"{F}.test_invocation_never_runs_the_runner_when_validation_fails"],
    },
    # ---- 等待与清理 ----
    {
        "name": "L. 已是管理员权限还要再弹授权窗口",
        "file": "app/elevation.py",
        "old": '    if (is_elevated() if elevated is None else bool(elevated)):\n',
        "new": '    if False:  # MUTATION\n',
        "tests": [f"{R}.test_already_admin_runs_in_place_without_launching"],
    },
    {
        "name": "M. 等待没有超时",
        "file": "app/elevation.py",
        "old": ('            if now >= deadline:\n'
                '                raise ElevationError(\n'),
        "new": ('            if False:  # MUTATION\n'
                '                raise ElevationError(\n'),
        "tests": [f"{R}.test_no_answer_on_the_system_prompt_times_out"],
    },
    {
        "name": "N. 带回的结果不核对任务名",
        "file": "app/elevation.py",
        "old": '        if result.get("job") != job:\n',
        "new": '        if False and result.get("job") != job:  # MUTATION\n',
        "tests": [f"{R}.test_result_for_a_different_job_is_rejected"],
    },
    {
        "name": "O. 请求文件和结果文件用完不删",
        "file": "app/elevation.py",
        "old": '        for leftover in (request_file, result_path):\n',
        "new": '        for leftover in ():  # MUTATION\n',
        "tests": [f"{R}.test_round_trip_returns_the_result_and_cleans_up",
                  f"{R}.test_declined_authorization_is_cancelled_not_a_generic_error"],
    },
    # ---- 接入 network_repair ----
    {
        "name": "P. 用户拒绝授权被并进一般错误",
        "file": "app/maintenance.py",
        # v0.59.0：sfc_scan / firewall_rule_lookup 的 _execute_* 也各有一份
        # 同样的 except elevation.ElevationCancelled: raise，字符串替换会
        # 匹配到三处而不是一处。这个变异点原意只验证 network_repair 这条
        # 路径，加一行它独有的上下文（run_elevated(value) 不带 timeout=，
        # 另两处都带）把锚点锁定到 _execute_network_repair 这一处。
        "old": ('        result = elevation.run_elevated(value)\n'
                '    except elevation.ElevationCancelled:\n'
                '        raise  # 用户拒绝授权：交给上层按「未完成」记账\n'),
        "new": ('        result = elevation.run_elevated(value)\n'
                '    # MUTATION: 删掉单独放行\n'),
        "tests": [f"{MI}.test_declined_authorization_reaches_the_caller_as_cancelled"],
    },
    {
        "name": "Q. 命令失败的原因和输出不带回",
        "file": "app/maintenance.py",
        "old": '        raise RuntimeError("网络修复命令没有成功：" + detail)\n',
        "new": '        raise RuntimeError("网络修复命令没有成功")  # MUTATION\n',
        "tests": [f"{MI}.test_command_failure_keeps_return_code_and_output_in_the_message"],
    },
    {
        "name": "R. 命令没成功也报「已执行」",
        "file": "app/maintenance.py",
        # `if not result.get("ok"):` 在 maintenance.py 里出现两处：network_repair
        # 与 clean_recycle_bin。目标测试只测网络修复，锚必须钉在第一处，
        # 否则可能改到回收站那条、测试却不红（看起来"判据不足"，其实是打偏了）。
        "old": (
            '    steps = list(result.get("steps") or [])\n'
            '    if not result.get("ok"):\n'
            '        # 如实带回每一步的返回码和命令输出，不吞成一句「执行失败」。'
        ),
        "new": (
            '    steps = list(result.get("steps") or [])\n'
            '    if False:  # MUTATION\n'
            '        # 如实带回每一步的返回码和命令输出，不吞成一句「执行失败」。'
        ),
        "tests": [f"{MI}.test_command_failure_keeps_return_code_and_output_in_the_message",
                  "tests.test_maintenance.NetworkRepairTests.test_nonzero_returncode_raises"],
    },
    {
        "name": "S. 命令又在 maintenance 里另抄一份",
        "file": "app/maintenance.py",
        "old": '_NETWORK_COMMANDS = elevation.ELEVATED_JOBS\n',
        "new": ('_NETWORK_COMMANDS = {"flush_dns": (("ipconfig", "/flushdns"),),  # MUTATION\n'
                '                   "renew_ip": (("ipconfig", "/release"), ("ipconfig", "/renew"))}\n'),
        "tests": [f"{W}.test_whitelist_matches_the_network_actions_exactly"],
    },
    {
        "name": "R2. 参数是字典 / 列表时又抛出没意义的 TypeError",
        "file": "app/maintenance.py",
        "old": '    if not isinstance(action, str) or action not in NETWORK_ACTIONS:\n',
        "new": '    if action not in NETWORK_ACTIONS:  # MUTATION\n',
        "tests": ["tests.test_maintenance.NetworkRepairTests.test_only_known_actions_accepted"],
    },
    # ---- 高风险清单单一来源 ----
    {
        "name": "T. 旧名字返回的高风险清单少了 network_repair",
        "file": "app/actions.py",
        "old": '    return frozenset(capabilities.high_risk_names())\n',
        "new": ('    return frozenset(n for n in capabilities.high_risk_names()  # MUTATION\n'
                '                     if n != "network_repair")\n'),
        "tests": [f"{H}.test_old_name_now_reads_from_the_registry",
                  "tests.test_maintenance.RegistrationTests.test_risk_primary_source_agrees_with_actions"],
    },
    {
        "name": "U. 旧名字不再被识别",
        "file": "app/actions.py",
        "old": '    if name == "HIGH_RISK_ACTIONS":\n',
        "new": '    if False:  # MUTATION\n',
        "tests": [f"{H}.test_old_name_now_reads_from_the_registry"],
    },
    # ---- main.py ----
    {
        "name": "V. 需要管理员的动作又走批量放行",
        "file": "main.py",
        "old": '                and not needs_elevation\n            ):\n',
        "new": '                and True  # MUTATION\n            ):\n',
        "tests": [f"{P}.test_needing_elevation_is_excluded_from_batch_execution"],
    },
    {
        "name": "W. 拒绝授权当成失败上报",
        "file": "main.py",
        "old": '            self.declined.emit(label, str(exc), self.batch)\n',
        "new": '            self.failed.emit(label, str(exc), False, self.batch)  # MUTATION\n',
        "tests": [f"{A}.test_declined_authorization_emits_declined_not_failed"],
    },
    {
        "name": "X. 提权进程不再在入口被接住",
        "file": "main.py",
        "old": ('    if elevation.handle_elevated_invocation(sys.argv[1:]):\n'
                '        sys.exit(0)\n'),
        "new": ('    if False and elevation.handle_elevated_invocation(sys.argv[1:]):  # MUTATION\n'
                '        sys.exit(0)\n'),
        "tests": [f"{P}.test_elevated_invocation_is_handled_before_the_gui_starts"],
    },
    {
        "name": "Y. 拒绝授权后记成「失败」",
        "file": "main.py",
        "old": '                chat.resolve_action(request_id, False, text, status="cancelled")\n',
        "new": '                chat.resolve_action(request_id, False, text, status="failed")  # MUTATION\n',
        "tests": [f"{P}.test_declined_signal_is_wired_to_the_unfinished_bookkeeping"],
    },
    {
        "name": "Z. 确认框不提示系统会弹授权窗口",
        "file": "main.py",
        "old": '                    + elevation_hint + _confirmation_hint()\n',
        "new": '                    + _confirmation_hint()  # MUTATION\n',
        "tests": [f"{P}.test_confirmation_box_tells_the_user_about_the_system_prompt"],
    },
    {
        "name": "AA. 拒绝授权的信号没接到记账",
        "file": "main.py",
        "old": '            worker.declined.connect(on_declined)\n',
        "new": '            worker.failed.connect(on_declined)  # MUTATION\n',
        "tests": [f"{P}.test_declined_signal_is_wired_to_the_unfinished_bookkeeping"],
    },
]


if __name__ == "__main__":
    _base.MUTATIONS = MUTATIONS
    sys.exit(_base.main())
