"""v0.49.0 提权通道 + 命令白名单 + 高风险清单单一来源。

判据目标是「改坏必红」：
- 模型 / 调用方传不进任何命令内容：只认任务名，命令写死；
- 子进程只在「提权目录/result-口令.json + 同口令请求文件 + 任务名一致 + 未过期」
  时才干活，其余一律不写任何文件；
- 用户在系统授权窗口点「否」是「未完成」，不是失败；
- 高风险动作需要管理员时必须走带提示的逐项确认，不走批量放行；
- 高风险清单只剩注册表一处，旧名字从注册表取数。

测试里的提权启动一律用替身——**测试绝不弹系统授权窗口**。唯一真跑命令的一条
（不带提权执行刷新 DNS，预期被 Windows 拒绝）不产生任何副作用。
"""
import io
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import actions, capabilities, elevation, maintenance  # noqa: E402

T = "tests.test_v049_elevation"

_HIGH_RISK_SNAPSHOT = frozenset({
    "open_file", "type_text", "create_text_file", "clean_temp_files",
    "browser_navigate", "browser_click", "browser_fill",
    "bsk_navigate", "bsk_click", "bsk_fill",
    "clipboard_write", "clipboard_write_files", "start_menu_open",
    "end_process", "toggle_startup", "network_repair",
    "send_hotkey", "ui_click", "ui_select", "ui_fill", "mouse_click",
    "mouse_scroll", "mouse_drag", "mouse_double_click", "mouse_right_click",  # v0.82.0 键鼠原语
    "open_chat_conversation",  # v0.51.0：打开会话（会点开，高危逐项确认）
    "search_chat_conversation",  # v0.61.0：搜索并打开会话（会点开，高危逐项确认）
    "click_text_in_window",  # v0.62.0：看图点字一步式（会点开，高危逐项确认）
    # v0.53.0（B9）：打开网页/软件/设置进高风险清单，auto 档也不豁免。
    "open_website", "open_app", "open_settings",
    "append_text_file", "overwrite_text_file", "make_dir", "copy_file",
    "move_path", "delete_path", "xlsx_write_cells", "docx_write_text",
    "create_docx", "create_xlsx", "create_pptx", "create_pdf",  # v0.84.0 新建文档
    "delegate_cli", "delegate_gui", "agent_register",
    "sfc_scan",  # v0.59.0：系统文件只读校验，需管理员授权，逐项确认
    "firewall_rule_lookup",  # v0.59.0：防火墙规则按名查询，需管理员授权，逐项确认
    "set_power_plan",  # v0.63.0：切换电源计划（真实系统副作用，需管理员授权，逐项确认）
    "restart_service",  # v0.64.0：重启白名单服务（真实系统副作用，需管理员授权，逐项确认）
    "dism_scan",  # v0.66.0：DISM 组件存储只读扫描（需管理员授权，逐项确认）
    "edit_hosts",  # v0.67.0：编辑 hosts 系统文件（需管理员授权，可撤销）
    "empty_recycle_bin",  # v0.69.0：清空回收站（需管理员授权，不可撤销）
    "send_mail",  # v0.73.0：发送邮件（QQ 邮箱，不需要管理员授权，但不可撤销、逐项确认）
    "create_calendar_event",  # v0.74.0：新建日历日程（QQ 邮箱日历 CalDAV，不需要管理员授权，但不可撤销、逐项确认）
    "delete_calendar_event",  # v0.75.0：删除日历日程（QQ 邮箱日历 CalDAV DELETE，不需要管理员授权，但不可撤销、逐项确认）
})


def _completed(returncode=0, output=""):
    return subprocess.CompletedProcess([], returncode, output, "")


def _fake_clock(step, limit=5000):
    """假时钟：每调一次走 step 秒。调用超过 limit 次直接报错——万一哪条等待逻辑
    被改坏成死循环，测试要变红，而不是挂住。"""
    state = {"now": 1000.0, "calls": 0}

    def clock():
        state["calls"] += 1
        if state["calls"] > limit:
            raise AssertionError(f"等待循环没有按预期停下（已调用时钟 {state['calls']} 次）")
        state["now"] += step
        return state["now"]

    return clock


def _read_main_source():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with io.open(os.path.join(here, "main.py"), encoding="utf-8") as handle:
        return handle.read()


class WhitelistTests(unittest.TestCase):
    def test_commands_are_fixed_and_cannot_be_changed_through_the_handle(self):
        self.assertEqual(elevation.job_command("flush_dns"), (("ipconfig", "/flushdns"),))
        self.assertEqual(
            elevation.job_command("renew_ip"),
            (("ipconfig", "/release"), ("ipconfig", "/renew")),
        )
        self.assertIsInstance(elevation.job_command("flush_dns"), tuple)
        self.assertIsInstance(elevation.job_command("flush_dns")[0], tuple)

    def test_unknown_or_malformed_job_is_rejected(self):
        for bad in ("format_c:", "shutdown", "ipconfig /flushdns", "", None, ["flush_dns"], 1):
            with self.subTest(job=bad):
                with self.assertRaises(ValueError):
                    elevation.job_command(bad)

    def test_whitelist_matches_the_network_actions_exactly(self):
        # v0.59.0：提权白名单不再只服务网络动作——sfc_scan 也要走同一条提权通道，
        # 命令写死在 ELEVATED_JOBS 里。原意图（网络动作必须全部在提权白名单里，
        # 不能漏保护）改成子集断言；非网络提权任务（sfc_verify / v0.66.0 dism_scanhealth）
        # 单独列出核对，不让白名单悄悄多出未经审查的其他任务名。
        self.assertTrue(set(maintenance.NETWORK_ACTIONS).issubset(set(elevation.ELEVATED_JOBS)))
        self.assertEqual(
            set(elevation.ELEVATED_JOBS) - set(maintenance.NETWORK_ACTIONS),
            {"sfc_verify", "dism_scanhealth"},
        )
        self.assertIs(maintenance._NETWORK_COMMANDS, elevation.ELEVATED_JOBS)

    def test_model_facing_tool_only_takes_the_action_name(self):
        spec = next(
            (t.get("function", t) for t in capabilities.tool_specs()
             if t.get("function", t).get("name") == "network_repair"),
            None,
        )
        self.assertIsNotNone(spec)
        params = spec["parameters"]
        self.assertEqual(list(params["properties"]), ["action"])
        self.assertEqual(params["properties"]["action"]["enum"], ["flush_dns", "renew_ip"])
        self.assertFalse(params.get("additionalProperties", True))

    def test_network_repair_is_high_risk_and_needs_elevation(self):
        self.assertTrue(elevation.action_needs_elevation("network_repair"))
        self.assertFalse(elevation.action_needs_elevation("rebuild_index"))
        self.assertTrue(capabilities.is_high_risk("network_repair"))

    def test_parameterized_jobs_are_disjoint_from_elevated_jobs(self):
        # v0.59.0：参数化任务字典必须和零参数任务字典的键不重叠——否则
        # job_command 里「先查 ELEVATED_JOBS 再查 PARAMETERIZED_JOBS」的
        # 分支顺序会让某个任务名被静默地按错误的一套逻辑处理。
        self.assertFalse(set(elevation.ELEVATED_JOBS) & set(elevation.PARAMETERIZED_JOBS))

    def test_every_parameterized_job_has_a_param_validator_and_needs_elevation(self):
        # 每个参数化任务必须有对应的校验函数，且必须出现在 ELEVATED_ACTIONS
        # 里——否则一个新参数化任务可能绕过提权确认，或者校验函数缺失导致
        # job_command 对任何参数都拒绝（功能性 bug，但方向是安全的）。
        for job in elevation.PARAMETERIZED_JOBS:
            with self.subTest(job=job):
                self.assertIn(job, elevation._PARAM_VALIDATORS)
                self.assertIn(job, elevation.ELEVATED_ACTIONS)

    def test_firewall_rule_name_validator_accepts_safe_names_only(self):
        valid = ["Remote Desktop", "远程桌面", "File Sharing (SMB-In)", "a" * 64]
        invalid = [
            "", "a" * 65, None, 123,
            '"; rm -rf /', 'name="x" & calc', "rule`whoami`", "rule|dir",
            "rule$(whoami)", "rule\\path", "rule;del", "rule'quote",
        ]
        for name in valid:
            with self.subTest(name=name):
                self.assertTrue(elevation._valid_firewall_rule_name(name))
        for name in invalid:
            with self.subTest(name=name):
                self.assertFalse(elevation._valid_firewall_rule_name(name))

    def test_job_command_rejects_invalid_firewall_rule_param(self):
        with self.assertRaises(ValueError):
            elevation.job_command("firewall_rule_lookup", "rule; del *")
        with self.assertRaises(ValueError):
            elevation.job_command("firewall_rule_lookup", None)

    def test_job_command_builds_firewall_rule_command_from_valid_param(self):
        command = elevation.job_command("firewall_rule_lookup", "Remote Desktop")
        self.assertEqual(
            command,
            (("netsh", "advfirewall", "firewall", "show", "rule", 'name=Remote Desktop'),),
        )

    def test_firewall_rule_lookup_is_high_risk_and_needs_elevation(self):
        self.assertTrue(elevation.action_needs_elevation("firewall_rule_lookup"))
        self.assertTrue(capabilities.is_high_risk("firewall_rule_lookup"))


class RequestAndResultFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pet_elev_")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def _request(self, job="flush_dns"):
        return elevation.create_request(job, self.dir)

    def test_valid_request_is_accepted_and_returns_token(self):
        _d, token, result = self._request()
        # v0.59.0：返回值从单独的 token 改成 (token, param)；flush_dns 是零参数
        # 任务，param 恒为 None。
        self.assertEqual(
            elevation.validate_result_path(result, "flush_dns", self.dir),
            (token, None),
        )

    def test_result_path_outside_directory_is_rejected_and_nothing_is_written(self):
        _d, token, _r = self._request()
        out_dir = tempfile.mkdtemp(prefix="pet_elev_out_")
        self.addCleanup(lambda: __import__("shutil").rmtree(out_dir, ignore_errors=True))
        outside = os.path.join(out_dir, "result-" + token + ".json")
        with self.assertRaises(ValueError) as caught:
            elevation.validate_result_path(outside, "flush_dns", self.dir)
        self.assertIn("提权目录", str(caught.exception))
        handled = elevation.handle_elevated_invocation(
            ["--elevated-job", "flush_dns", "--result", outside], runner=lambda job: {"job": job}, directory=self.dir,
        )
        self.assertTrue(handled, "带提权标记的启动必须被这个进程吃掉，不能掉进正常启动")
        self.assertFalse(os.path.exists(outside), "提权进程绝不住提权目录之外写文件")

    def test_malformed_result_name_is_rejected(self):
        _d, token, _r = self._request()
        # 每种坏名字都要因为「它自己那个原因」被拒，不能碰巧被别的检查拦下。
        # 口令大小写不算坏名字：Windows 文件名不分大小写，是同一个口令。
        cases = [
            ("result.json", "文件名无效"),
            ("result-.json", "口令无效"),
            ("result-" + token[:-1] + ".json", "口令无效"),
            ("result-" + token + "0.json", "口令无效"),
            ("result-" + token + ".txt", "文件名无效"),
            ("other-" + token + ".json", "文件名无效"),
            ("result-" + "z" * 32 + ".json", "口令无效"),   # z 不是十六进制
        ]
        for bad, reason in cases:
            with self.subTest(name=bad):
                with self.assertRaises(ValueError) as caught:
                    elevation.validate_result_path(os.path.join(self.dir, bad), "flush_dns", self.dir)
                self.assertIn(reason, str(caught.exception))

    def test_request_file_must_exist(self):
        _d, token, result = self._request()
        os.remove(os.path.join(self.dir, "request-" + token + ".json"))
        with self.assertRaises(ValueError) as caught:
            elevation.validate_result_path(result, "flush_dns", self.dir)
        self.assertIn("找不到对应的请求文件", str(caught.exception))

    def test_job_name_must_match_the_request(self):
        _d, _token, result = self._request("flush_dns")
        with self.assertRaises(ValueError) as caught:
            elevation.validate_result_path(result, "renew_ip", self.dir)
        self.assertIn("任务名对不上", str(caught.exception))

    def test_expired_or_future_request_is_rejected(self):
        _d, _token, result = self._request()
        import time as _time
        now = _time.time()
        self.assertGreaterEqual(elevation._REQUEST_MAX_AGE, 60)
        with self.assertRaises(ValueError) as caught:
            elevation.validate_result_path(result, "flush_dns", self.dir, now=now + elevation._REQUEST_MAX_AGE + 5)
        self.assertIn("过期", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            elevation.validate_result_path(result, "flush_dns", self.dir, now=now - 5)
        self.assertIn("过期", str(caught.exception))
        # 有效期内正常放行
        elevation.validate_result_path(result, "flush_dns", self.dir, now=now + 30)

    def test_invocation_without_marker_is_left_to_normal_startup(self):
        for argv in ([], ["--open", "x"], ["elevated-job", "flush_dns"], ["-elevated-job"]):
            with self.subTest(argv=argv):
                self.assertFalse(elevation.handle_elevated_invocation(argv, directory=self.dir))

    def test_invocation_runs_the_job_and_writes_the_result(self):
        _d, _token, result = self._request()
        seen = []

        def runner(job, param=None):
            seen.append(job)
            return {"job": job, "ok": True, "steps": [], "elevated": True}

        handled = elevation.handle_elevated_invocation(
            ["--elevated-job", "flush_dns", "--result", result], runner=runner, directory=self.dir,
        )
        self.assertTrue(handled)
        self.assertEqual(seen, ["flush_dns"])
        self.assertTrue(elevation.read_result(result)["ok"])

    def test_invocation_turns_any_exception_into_an_error_field(self):
        _d, _token, result = self._request()

        def runner(job, param=None):
            raise ZeroDivisionError("子进程里出了意外")

        elevation.handle_elevated_invocation(
            ["--elevated-job", "flush_dns", "--result", result], runner=runner, directory=self.dir,
        )
        payload = elevation.read_result(result)
        self.assertFalse(payload["ok"])
        self.assertIn("ZeroDivisionError", payload["error"])
        self.assertIn("子进程里出了意外", payload["error"])

    def test_invocation_never_runs_the_runner_when_validation_fails(self):
        _d, _token, result = self._request("flush_dns")
        called = []
        argv = ["--elevated-job", "renew_ip", "--result", result]
        elevation.handle_elevated_invocation(argv, runner=lambda job: called.append(job), directory=self.dir)
        self.assertEqual(called, [], "校验没过绝不能执行任务")
        self.assertFalse(elevation.read_result(result)["ok"])
        self.assertIn("任务名对不上", elevation.read_result(result)["error"])


class RunJobTests(unittest.TestCase):
    def test_each_command_runs_without_shell_and_output_is_decoded_as_ansi(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return _completed(1, "请求的操作需要提升。")

        with patch.object(elevation.subprocess, "run", side_effect=fake_run):
            result = elevation.run_job("flush_dns")
        self.assertEqual(calls[0][0], ["ipconfig", "/flushdns"])
        self.assertIs(calls[0][1]["shell"], False)
        self.assertEqual(calls[0][1]["encoding"], "mbcs", "不能依赖运行环境的 UTF-8 设置")
        self.assertEqual(calls[0][1]["errors"], "replace")
        self.assertFalse(result["ok"])
        self.assertEqual(result["steps"][0]["returncode"], 1)
        self.assertIn("请求的操作需要提升", result["steps"][0]["output"])

    def test_renew_runs_release_then_renew_and_stops_reporting_each_step(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return _completed(0, "ok")

        with patch.object(elevation.subprocess, "run", side_effect=fake_run):
            result = elevation.run_job("renew_ip")
        self.assertEqual(calls, [["ipconfig", "/release"], ["ipconfig", "/renew"]])
        self.assertTrue(result["ok"])
        self.assertEqual([s["returncode"] for s in result["steps"]], [0, 0])

    def test_hung_or_missing_command_is_recorded_not_raised(self):
        with patch.object(elevation.subprocess, "run", side_effect=subprocess.TimeoutExpired("ipconfig", 60)):
            result = elevation.run_job("flush_dns")
        self.assertFalse(result["ok"])
        self.assertIsNone(result["steps"][0]["returncode"])
        self.assertIn("TimeoutExpired", result["steps"][0]["output"])

    @unittest.skipUnless(os.name == "nt" and not elevation.is_elevated(),
                         "只在 Windows 普通权限下真跑（已是管理员时会真的刷新 DNS）")
    def test_real_unelevated_run_is_refused_by_windows(self):
        # 唯一一条真跑命令的测试：不带提权刷新 DNS，Windows 会拒绝，没有副作用。
        result = elevation.run_job("flush_dns")
        self.assertFalse(result["ok"])
        self.assertNotEqual(result["steps"][0]["returncode"], 0)
        self.assertTrue(result["steps"][0]["output"].strip(), "拒绝原因要如实带回")
        self.assertFalse(result["elevated"])


class RunElevatedTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pet_elev_run_")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.patcher = patch.object(elevation, "is_elevated", return_value=False)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def _leftovers(self):
        return sorted(os.listdir(self.dir))

    def _child_launcher(self, runner, captured):
        """替身：像真的提权进程一样，按同一套入口规则执行任务、写结果、然后结束。"""
        def launcher(args, cwd):
            captured.append(list(args))
            argv = args[args.index("--elevated-job"):]

            def finished():
                elevation.handle_elevated_invocation(argv, runner=runner, directory=cwd)
                return True
            return finished
        return launcher

    def test_round_trip_returns_the_result_and_cleans_up(self):
        captured = []
        runner = lambda job, param=None: {"job": job, "ok": True, "steps": [{"command": "ipconfig /flushdns", "returncode": 0}], "elevated": True}  # noqa: E731
        result = elevation.run_elevated(
            "flush_dns", directory=self.dir,
            launcher=self._child_launcher(runner, captured),
            sleep=lambda _s: None, clock=_fake_clock(0.1),
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["job"], "flush_dns")
        args = captured[0]
        self.assertIn("--elevated-job", args)
        self.assertEqual(args[-4:], ["--elevated-job", "flush_dns", "--result", args[-1]])
        self.assertTrue(os.path.dirname(os.path.abspath(args[-1])) == os.path.abspath(self.dir))
        self.assertEqual(self._leftovers(), [], "请求文件和结果文件用完都要删")

    def test_declined_authorization_is_cancelled_not_a_generic_error(self):
        def launcher(args, cwd):
            raise elevation.ElevationCancelled("你拒绝了管理员授权")

        with self.assertRaises(elevation.ElevationCancelled):
            elevation.run_elevated("flush_dns", directory=self.dir, launcher=launcher,
                                   sleep=lambda _s: None, clock=_fake_clock(0.1))
        self.assertEqual(self._leftovers(), [])
        self.assertTrue(issubclass(elevation.ElevationCancelled, elevation.ElevationError))
        self.assertIsNot(elevation.ElevationCancelled, elevation.ElevationError)

    def test_launcher_failure_is_an_elevation_error_and_cleans_up(self):
        def launcher(args, cwd):
            raise elevation.ElevationError("无法启动管理员任务（错误码 5）")

        with self.assertRaises(elevation.ElevationError) as caught:
            elevation.run_elevated("flush_dns", directory=self.dir, launcher=launcher,
                                   sleep=lambda _s: None, clock=_fake_clock(0.1))
        self.assertNotIsInstance(caught.exception, elevation.ElevationCancelled)
        self.assertEqual(self._leftovers(), [])

    def test_no_answer_on_the_system_prompt_times_out(self):
        with self.assertRaises(elevation.ElevationError) as caught:
            elevation.run_elevated("flush_dns", timeout=5, directory=self.dir,
                                   launcher=lambda args, cwd: (lambda: False),
                                   sleep=lambda _s: None, clock=_fake_clock(1.0))
        self.assertIn("超时", str(caught.exception))
        self.assertEqual(self._leftovers(), [])

    def test_child_exits_without_writing_a_result(self):
        with self.assertRaises(elevation.ElevationError) as caught:
            elevation.run_elevated("flush_dns", timeout=60, directory=self.dir,
                                   launcher=lambda args, cwd: (lambda: True),
                                   sleep=lambda _s: None, clock=_fake_clock(0.5))
        self.assertIn("读不出来", str(caught.exception))
        self.assertEqual(self._leftovers(), [])

    def test_result_for_a_different_job_is_rejected(self):
        captured = []
        runner = lambda job, param=None: {"job": "renew_ip", "ok": True, "steps": []}  # noqa: E731
        with self.assertRaises(elevation.ElevationError) as caught:
            elevation.run_elevated("flush_dns", directory=self.dir,
                                   launcher=self._child_launcher(runner, captured),
                                   sleep=lambda _s: None, clock=_fake_clock(0.1))
        self.assertIn("对不上任务名", str(caught.exception))
        self.assertEqual(self._leftovers(), [])

    def test_job_outside_the_whitelist_never_launches_anything(self):
        launched = []
        with self.assertRaises(ValueError):
            elevation.run_elevated("format_c:", directory=self.dir,
                                   launcher=lambda args, cwd: launched.append(args) or (lambda: True),
                                   sleep=lambda _s: None, clock=_fake_clock(0.1))
        self.assertEqual(launched, [])
        self.assertEqual(self._leftovers(), [])

    def test_already_admin_runs_in_place_without_launching(self):
        launched = []
        with patch.object(elevation, "run_job", return_value={"job": "flush_dns", "ok": True}) as job:
            result = elevation.run_elevated("flush_dns", directory=self.dir, elevated=True,
                                            launcher=lambda args, cwd: launched.append(args) or (lambda: True))
        self.assertEqual(launched, [], "已是管理员权限就不该再弹授权窗口")
        self.assertTrue(result["ok"])
        # v0.59.0：run_elevated 统一透传 param（零参数任务恒为 None）。
        job.assert_called_once_with("flush_dns", None)

    def test_self_command_line_puts_the_marker_after_the_program(self):
        line = elevation.self_command_line(["--elevated-job", "flush_dns", "--result", "x"],
                                           main_script=r"D:\nowhere\main.py")
        self.assertEqual(line[-4:], ["--elevated-job", "flush_dns", "--result", "x"])
        self.assertNotIn("--elevated-job", line[:-4])


class MaintenanceIntegrationTests(unittest.TestCase):
    def test_execute_goes_through_the_elevation_channel(self):
        _label, value = maintenance.validate("network_repair", {"action": "flush_dns"})
        payload = {"job": "flush_dns", "ok": True, "elevated": True,
                   "steps": [{"command": "ipconfig /flushdns", "returncode": 0, "output": ""}]}
        with patch.object(elevation, "run_elevated", return_value=payload) as run:
            result = maintenance.execute("network_repair", value)
        run.assert_called_once_with("flush_dns")
        self.assertIn("ipconfig /flushdns", result)
        self.assertIn("管理员权限", result)

    def test_declined_authorization_reaches_the_caller_as_cancelled(self):
        _label, value = maintenance.validate("network_repair", {"action": "flush_dns"})

        def declined(job):
            raise elevation.ElevationCancelled("你拒绝了管理员授权")

        with patch.object(elevation, "run_elevated", side_effect=declined):
            with self.assertRaises(elevation.ElevationCancelled):
                maintenance.execute("network_repair", value)

    def test_channel_failure_is_reported_as_not_executed(self):
        _label, value = maintenance.validate("network_repair", {"action": "flush_dns"})

        def broken(job):
            raise elevation.ElevationError("等待管理员任务超时")

        with patch.object(elevation, "run_elevated", side_effect=broken):
            with self.assertRaises(RuntimeError) as caught:
                maintenance.execute("network_repair", value)
        self.assertNotIsInstance(caught.exception, elevation.ElevationCancelled)
        self.assertIn("网络修复没有执行", str(caught.exception))

    def test_command_failure_keeps_return_code_and_output_in_the_message(self):
        _label, value = maintenance.validate("network_repair", {"action": "flush_dns"})
        payload = {"job": "flush_dns", "ok": False, "elevated": True,
                   "steps": [{"command": "ipconfig /flushdns", "returncode": 1, "output": "请求的操作需要提升。"}]}
        with patch.object(elevation, "run_elevated", return_value=payload):
            with self.assertRaises(RuntimeError) as caught:
                maintenance.execute("network_repair", value)
        message = str(caught.exception)
        self.assertIn("ipconfig /flushdns", message)
        self.assertIn("返回码 1", message)
        self.assertIn("请求的操作需要提升。", message)


class ActionWorkerDeclinedTests(unittest.TestCase):
    def _run(self, executor):
        import main as pet_main

        declined, failed, ok = [], [], []
        with patch("app.capabilities.revalidate", return_value=("网络修复：刷新 DNS", "flush_dns")):
            worker = pet_main.ActionWorker(
                "network_repair",
                {"label": "网络修复：刷新 DNS", "value": "flush_dns"},
                policy=None, executor=executor, batch=False,
            )
            worker.declined.connect(lambda *a: declined.append(a))
            worker.failed.connect(lambda *a: failed.append(a))
            worker.ok.connect(lambda *a: ok.append(a))
            worker.run()
        return declined, failed, ok

    def test_declined_authorization_emits_declined_not_failed(self):
        def executor(name, value):
            raise elevation.ElevationCancelled("你拒绝了管理员授权")

        declined, failed, ok = self._run(executor)
        self.assertEqual(len(declined), 1)
        self.assertEqual(declined[0][0], "网络修复：刷新 DNS")
        self.assertIn("拒绝", declined[0][1])
        self.assertIs(declined[0][2], False)
        self.assertEqual(failed, [], "拒绝授权不是失败")
        self.assertEqual(ok, [], "什么都没执行")

    def test_other_elevation_errors_still_go_to_failed(self):
        def executor(name, value):
            raise elevation.ElevationError("等待管理员任务超时")

        _declined, failed, ok = self._run(executor)
        self.assertEqual(len(failed), 1)
        self.assertIn("超时", failed[0][1])
        self.assertIs(failed[0][2], False, "通道出错不是权限拒绝，不记执行边界拒绝")
        self.assertEqual(ok, [])


class HighRiskSingleSourceTests(unittest.TestCase):
    def test_old_name_now_reads_from_the_registry(self):
        self.assertEqual(actions.HIGH_RISK_ACTIONS, frozenset(capabilities.high_risk_names()))
        self.assertEqual(actions.is_high_risk("network_repair"), capabilities.is_high_risk("network_repair"))
        self.assertEqual(actions.is_high_risk("rebuild_index"), capabilities.is_high_risk("rebuild_index"))

    def test_registry_high_risk_set_is_the_known_36(self):
        # 快照：谁从注册表里去掉一个高风险动作，或悄悄加一个新的，这里立刻变红。
        # v0.51.0：新增 open_chat_conversation，32→33；
        # v0.53.0：open_website/open_app/open_settings 进清单，33→36；
        # v0.59.0：新增 sfc_scan + firewall_rule_lookup，36→38；
        # v0.61.0：新增 search_chat_conversation，38→39；
        # v0.62.0：新增 click_text_in_window，39→40；
        # v0.63.0~v0.67.0：新增 set_power_plan/restart_service/dism_scan/edit_hosts，40→44；
        # v0.69.0：新增 empty_recycle_bin，44→45；v0.73.0：新增 send_mail，45→46；v0.74.0：新增 create_calendar_event，46→47；
        # v0.75.0：新增 delete_calendar_event，47→48。
        # v0.82.0：新增 4 个键鼠原语（scroll/drag/double/right），48→52。
        # 方法名保留旧名，避免变异脚本按名定位失效。
        self.assertEqual(frozenset(capabilities.high_risk_names()), _HIGH_RISK_SNAPSHOT)

    def test_actions_module_no_longer_keeps_its_own_copy(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with io.open(os.path.join(here, "app", "actions.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("HIGH_RISK_ACTIONS = {", source)
        self.assertIn("def __getattr__(name):", source)

    def test_registry_change_is_seen_through_the_old_name(self):
        # 证明旧名字是「实时取数」而不是又抄了一份：注册表那边多一个，旧名字立刻跟上。
        with patch.object(capabilities, "high_risk_names",
                          return_value=list(capabilities.high_risk_names()) + ["v049_probe_high"]):
            self.assertIn("v049_probe_high", actions.HIGH_RISK_ACTIONS)
            self.assertTrue(actions.is_high_risk("v049_probe_high"))
        self.assertNotIn("v049_probe_high", actions.HIGH_RISK_ACTIONS)
        self.assertFalse(actions.is_high_risk("v049_probe_high"))


class EntryPointAndConfirmationAnchors(unittest.TestCase):
    """main.py 的入口分流和确认框提示：按源码锚点守住（闭包嵌套深，直接跑不起来）。"""

    def setUp(self):
        self.src = _read_main_source()

    def _block(self, start, end):
        i = self.src.index(start)
        j = self.src.index(end, i)
        return self.src[i:j]

    def test_elevated_invocation_is_handled_before_the_gui_starts(self):
        block = self._block('if __name__ == "__main__":', "\n    main()\n")
        self.assertIn("if elevation.handle_elevated_invocation(sys.argv[1:]):", block)
        self.assertIn("sys.exit(0)", block)
        self.assertLess(block.index("handle_elevated_invocation"), block.index("sys.exit(0)"))

    def test_needing_elevation_is_excluded_from_batch_execution(self):
        block = self._block("            all_once = bool(details.get(\"all_once\"))",
                            "                run_action_async(action_label, plan_step, batch_approved=True)\n                return\n            # 会话信任")
        self.assertIn("needs_elevation = (", block)
        self.assertIn("elevation.action_needs_elevation(name) and not elevation.is_elevated()", block)
        self.assertIn("and not needs_elevation", block)
        self.assertLess(block.index("needs_elevation = ("), block.index("and not needs_elevation"))

    def test_confirmation_box_tells_the_user_about_the_system_prompt(self):
        self.assertIn("+ elevation_hint + _confirmation_hint()", self.src)
        self.assertIn("+ elevation_spoken", self.src)
        self.assertIn("Windows 会弹出授权窗口，请点「是」", self.src)
        self.assertIn("请在系统弹窗里点「是」", self.src)
        # 提示只在真的需要提权时出现
        self.assertIn("if needs_elevation else \"\"", self.src)

    def test_declined_signal_is_wired_to_the_unfinished_bookkeeping(self):
        self.assertIn("declined = Signal(str, str, bool)", self.src)
        self.assertIn("worker.declined.connect(on_declined)", self.src)
        block = self._block("            def on_declined(label, message, was_batch):", "            worker.ok.connect(on_ok)")
        self.assertIn('status="cancelled"', block)
        self.assertIn("chat.resolve_action(request_id, False, text, status=\"cancelled\")", block)
        self.assertIn("没有执行", block)


if __name__ == "__main__":
    unittest.main()
