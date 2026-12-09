"""G5 名册自维护判据（v0.26.0，改坏必红）。

大哥拍板方向：定期提醒 + 按需工具；CLI + GUI 候选。
红线：
1. 扫描只读、只提示，绝不自动入册/启用/停用/删除；
2. agent_register 只接受现扫命中的候选名字，绝不接受任意命令/路径注入；
3. CLI 入册命令取 basename + {{task}} 默认模板；GUI 入册即「待配置」(pending)，
   locator 绝不猜，补全前 resolve 拒派；
4. 危险 shell/脚本宿主（AUTO_DISCOVERY_BLOCKLIST）绝不进候选；
5. 权限闸门：agent_register 挂 allow_delegate_cli 家族，高风险逐项确认；
6. agent_scan 只读工具，通信录未就绪如实报错；
7. RosterWatch 默认关、指纹去重、只提醒不执行、全屏静默。
"""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app import (
    actions,
    agent_register as ar,
    agent_registry,
    agent_scanner as sc,
    ai_client,
    capabilities,
    config as cfg,
    delegate_cli,
)
from app.roster_watch import RosterWatch


class FakeSettings:
    def __init__(self):
        self.data = {}

    def value(self, key, default=None):
        return self.data.get(key, default)

    def setValue(self, key, value):
        self.data[key] = value

    def remove(self, key):
        self.data.pop(key, None)


class StubRegistry:
    """只读名册替身：记录是否被写入（扫描绝不调用 register/remove/set_enabled）。"""

    def __init__(self, records=None):
        self._records = list(records or [])
        self.written = False

    def list(self):
        return [dict(r) for r in self._records]

    def register(self, *a, **k):
        self.written = True
        raise AssertionError("扫描绝不写名册")

    def remove(self, *a, **k):
        self.written = True
        raise AssertionError("扫描绝不写名册")

    def set_enabled(self, *a, **k):
        self.written = True
        raise AssertionError("扫描绝不写名册")


def _real_registry(tmp, agents=None):
    reg = agent_registry.AgentRegistry(os.path.join(tmp, "agents.json"))
    for a in agents or []:
        reg.register(a)
    return reg


class KeywordTests(unittest.TestCase):
    def test_substring_keywords(self):
        for name in ("claude", "ChatGPT", "豆包", "智谱清言", "qoder", "ollama"):
            self.assertTrue(sc.matches_keyword(name), name)

    def test_word_boundary_no_false_positive(self):
        # imaging 不该命中 ima；wxworklocal 不该命中 work；plain 不该命中 ai
        for name in ("imaging", "wxworklocal", "notepad", "calculator"):
            self.assertFalse(sc.matches_keyword(name), name)

    def test_word_boundary_positive(self):
        for name in ("my-ai-tool", "dsh", "agent-x", "ima.copilot"):
            self.assertTrue(sc.matches_keyword(name), name)

    def test_noise_excluded(self):
        for name in ("claude-updater", "Uninstall ChatGPT", "qoder-helper", "crashpad"):
            self.assertTrue(sc.is_noise(name), name)
        self.assertFalse(sc.is_noise("claude"))


class CliCollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _touch(self, name):
        with open(os.path.join(self.tmp, name), "w") as f:
            f.write("x")

    def _collect(self, known=frozenset()):
        with mock.patch.object(sc, "_npm_dir", return_value=""), \
             mock.patch.object(sc, "_path_dirs", return_value=[self.tmp]):
            return sc.collect_cli_candidates(known)

    def test_finds_keyword_commands_only(self):
        for fn in ("claude.cmd", "my-ai.exe", "notepad.exe", "claude-updater.exe"):
            self._touch(fn)
        names = {c["name"].lower() for c in self._collect()}
        self.assertIn("claude", names)
        self.assertIn("my-ai", names)
        self.assertNotIn("notepad", names)
        self.assertNotIn("claude-updater", names)

    def test_dangerous_host_blocklisted(self):
        # 危险宿主即使名字命中关键词，也必须被 blocklist 护栏挡下。
        # 用 claude（命中关键词）注入 blocklist，确保护栏本身被检验到。
        self._touch("claude.cmd")
        self._touch("powershell.exe")
        with mock.patch.object(delegate_cli, "AUTO_DISCOVERY_BLOCKLIST",
                               frozenset({"claude", "powershell"})):
            names = {c["name"].lower() for c in self._collect()}
        self.assertNotIn("claude", names)
        self.assertNotIn("powershell", names)

    def test_known_excluded(self):
        self._touch("claude.cmd")
        names = {c["name"].lower() for c in self._collect(frozenset({"claude"}))}
        self.assertNotIn("claude", names)

    def test_command_is_full_path(self):
        self._touch("claude.cmd")
        hit = [c for c in self._collect() if c["name"].lower() == "claude"][0]
        self.assertEqual(hit["channel"], "cli")
        self.assertTrue(os.path.isabs(hit["command"]))
        self.assertTrue(hit["command"].endswith("claude.cmd"))

    def test_candidate_cap(self):
        for i in range(sc.MAX_CANDIDATES + 10):
            self._touch(f"ai-{i:03d}.cmd")
        self.assertLessEqual(len(self._collect()), sc.MAX_CANDIDATES)


class GuiCollectorTests(unittest.TestCase):
    def test_all_desktop_apps_included_except_noise(self):
        # v1.0.24：不再按 AI 关键词白名单过滤——Chrome/Notepad 等本机真实
        # 软件都要进候选，否则 ASR 转写对了也认不到。噪声仍排除。
        paths = ["/x/Claude.lnk", "/x/豆包.lnk", "/x/Notepad.lnk",
                 "/x/Google Chrome.lnk", "/x/Claude Uninstall.lnk"]
        with mock.patch("app.app_discovery._candidate_dirs", return_value=["/x"]), \
             mock.patch("app.app_discovery._iter_lnk_files", return_value=iter(paths)):
            hits = sc.collect_gui_candidates()
        names = {c["name"] for c in hits}
        self.assertIn("Claude", names)
        self.assertIn("豆包", names)
        self.assertIn("Notepad", names)
        self.assertIn("Google Chrome", names)
        self.assertNotIn("Claude Uninstall", names)
        for c in hits:
            self.assertEqual(c["channel"], "gui")
            self.assertEqual(c["app_name"], c["name"])
            self.assertNotIn("launcher", c)

    def test_dangerous_host_excluded_when_whitelist_removed(self):
        # 白名单撤销后 cmd/PowerShell/Python 不能再靠白名单间接挡住；
        # 必须由 is_dangerous_app 显式排除，否则 ASR 候选会把它当普通软件。
        paths = ["/x/Google Chrome.lnk", "/x/Windows PowerShell.lnk",
                 "/x/Command Prompt.lnk", "/x/Python 3.12.lnk", "/x/WSL.lnk"]
        with mock.patch("app.app_discovery._candidate_dirs", return_value=["/x"]), \
             mock.patch("app.app_discovery._iter_lnk_files", return_value=iter(paths)):
            hits = sc.collect_gui_candidates()
        names = {c["name"] for c in hits}
        self.assertIn("Google Chrome", names)
        for danger in ("Windows PowerShell", "Command Prompt", "Python 3.12", "WSL"):
            self.assertNotIn(danger, names)

    def test_launcher_path_is_opt_in_for_internal_exact_open(self):
        with mock.patch("app.app_discovery._candidate_dirs", return_value=["/x"]), \
             mock.patch("app.app_discovery._iter_lnk_files", return_value=iter(["/x/Claude.lnk"])):
            hits = sc.collect_gui_candidates(include_launcher=True)
        self.assertEqual(hits[0]["launcher"], "/x/Claude.lnk")


class StaleTests(unittest.TestCase):
    def test_stale_only_reports(self):
        records = [
            {"id": "a", "name": "A", "channel": "cli", "command": "gone.cmd"},
            {"id": "b", "name": "B", "channel": "gui", "app_name": "GoneApp"},
        ]
        stale = sc.find_stale(records, command_checker=lambda c: False, app_checker=lambda a: False)
        self.assertEqual(len(stale), 2)
        self.assertEqual({s["agent_id"] for s in stale}, {"a", "b"})
        # 原记录未被修改（只报告，不自动停用/删除）
        self.assertTrue(records[0].get("command"))
        self.assertNotIn("enabled", records[0])

    def test_present_not_stale(self):
        records = [{"id": "a", "name": "A", "channel": "cli", "command": "ok.cmd"}]
        stale = sc.find_stale(records, command_checker=lambda c: True, app_checker=lambda a: True)
        self.assertEqual(stale, [])


class ScanTests(unittest.TestCase):
    def test_scan_readonly_and_counts(self):
        reg = StubRegistry([{"id": "dsh", "name": "dsh", "channel": "cli", "command": "dsh.cmd"}])
        cli = [{"name": "claude", "channel": "cli", "command": "/x/claude.cmd"}]
        gui = [{"name": "豆包", "channel": "gui", "app_name": "豆包"}]
        report = sc.scan(
            reg,
            cli_collector=lambda known: cli,
            gui_collector=lambda known: gui,
            command_checker=lambda c: True,
            app_checker=lambda a: True,
        )
        self.assertFalse(reg.written)
        self.assertEqual(report["counts"]["new_cli"], 1)
        self.assertEqual(report["counts"]["new_gui"], 1)
        self.assertEqual(report["counts"]["registered"], 1)
        self.assertIn("只读", report["note"])

    def test_known_passed_to_collectors(self):
        reg = StubRegistry([{"id": "claude", "name": "Claude", "channel": "cli", "command": "c"}])
        seen = {}

        def cli_collector(known):
            seen["cli"] = set(known)
            return []

        sc.scan(reg, cli_collector=cli_collector, gui_collector=lambda k: [],
                command_checker=lambda c: True, app_checker=lambda a: True)
        self.assertIn("claude", seen["cli"])

    def test_fingerprint_stable_and_empty(self):
        report = {
            "new_cli": [{"name": "Claude"}],
            "new_gui": [{"name": "豆包"}],
            "stale": [{"agent_id": "dsh"}],
        }
        fp1 = sc.fingerprint(report)
        fp2 = sc.fingerprint(dict(report))
        self.assertEqual(fp1, fp2)
        self.assertTrue(fp1)
        self.assertEqual(sc.fingerprint({"new_cli": [], "new_gui": [], "stale": []}), "")


class RegistryPendingTests(unittest.TestCase):
    def _gui(self, **over):
        rec = {
            "id": "doubao", "name": "豆包", "channel": "gui", "app_name": "豆包",
            "input_locator": {}, "pending": True, "enabled": True,
        }
        rec.update(over)
        return rec

    def test_pending_without_locator_ok(self):
        rec = agent_registry.validate_agent(self._gui())
        self.assertTrue(rec["pending"])

    def test_non_pending_without_locator_rejected(self):
        with self.assertRaises(ValueError):
            agent_registry.validate_agent(self._gui(pending=False))

    def test_locator_clears_pending(self):
        rec = agent_registry.validate_agent(self._gui(input_locator={"auto_id": "Edit"}))
        self.assertFalse(rec["pending"])

    def test_resolve_pending_denies(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _real_registry(tmp, [self._gui()])
            with self.assertRaises(PermissionError):
                reg.resolve("doubao")

    def test_resolve_disabled_denies(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _real_registry(tmp, [self._gui(enabled=False, input_locator={"auto_id": "E"})])
            with self.assertRaises(PermissionError):
                reg.resolve("doubao")


class SafeIdTests(unittest.TestCase):
    def test_ascii_name_kept(self):
        self.assertEqual(ar._safe_id("claude"), "claude")

    def test_cjk_name_hashed_and_valid(self):
        sid = ar._safe_id("豆包")
        self.assertTrue(sid.startswith("agent-"))
        self.assertTrue(agent_registry._ID_RE.match(sid))

    def test_space_name_slug_hashed(self):
        sid = ar._safe_id("Claude Desktop")
        self.assertTrue(agent_registry._ID_RE.match(sid))
        self.assertNotEqual(sid, "claude desktop")


class RegisterEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(self._cleanup)
        self.reg = _real_registry(self.tmp)
        self.cli_cand = {"name": "claude", "channel": "cli", "command": "/x/claude.cmd"}
        self.gui_cand = {"name": "豆包", "channel": "gui", "app_name": "豆包"}
        self.scanner = mock.Mock()
        self.scanner.scan.return_value = {
            "new_cli": [self.cli_cand], "new_gui": [self.gui_cand], "stale": [],
        }
        self.client = ar.AgentRegisterClient(self.reg, scanner=self.scanner)

    def _cleanup(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_plan_cli_label(self):
        label, value = self.client.plan("claude")
        self.assertIn("claude.cmd", label)
        self.assertIn(agent_registry.TASK_PLACEHOLDER, label)
        self.assertEqual(value["channel"], "cli")

    def test_plan_gui_pending_label(self):
        label, value = self.client.plan("豆包")
        self.assertIn("待配置", label)
        self.assertEqual(value["channel"], "gui")

    def test_unknown_name_refused(self):
        with self.assertRaises(ar.AgentRegisterError):
            self.client.plan("powershell")
        with self.assertRaises(ar.AgentRegisterError):
            self.client.plan("任意命令")

    def test_execute_cli_basename_template(self):
        _label, value = self.client.plan("claude")
        receipt = self.client.execute(value)
        self.assertTrue(receipt["ok"])
        rec = self.reg.get(receipt["agent_id"])
        self.assertEqual(rec["command"], "claude.cmd")
        self.assertEqual(rec["args_template"], agent_registry.TASK_PLACEHOLDER)
        self.assertTrue(rec["enabled"])
        self.assertEqual(rec["channel"], "cli")

    def test_execute_gui_pending_cannot_dispatch(self):
        _label, value = self.client.plan("豆包")
        receipt = self.client.execute(value)
        self.assertTrue(receipt["pending"])
        rec = self.reg.get(receipt["agent_id"])
        self.assertTrue(rec["pending"])
        with self.assertRaises(PermissionError):
            self.reg.resolve(receipt["agent_id"])

    def test_execute_cjk_gui_registers(self):
        _label, value = self.client.plan("豆包")
        receipt = self.client.execute(value)
        self.assertTrue(agent_registry._ID_RE.match(receipt["agent_id"]))
        ok, _note = self.client.verify(value, receipt)
        self.assertTrue(ok)

    def test_verify_mismatch_fails(self):
        _label, value = self.client.plan("claude")
        receipt = self.client.execute(value)
        bad = dict(receipt, agent_name="别的名字")
        ok, _note = self.client.verify(value, bad)
        self.assertFalse(ok)

    def test_revalidate_rescans(self):
        ar.configure(self.client)
        self.addCleanup(ar.configure, None)
        _label, value = self.client.plan("claude")
        ar.revalidate("agent_register", value)
        self.assertGreaterEqual(self.scanner.scan.call_count, 2)

    def test_module_unconfigured_refuses(self):
        ar.configure(None)
        self.addCleanup(ar.configure, None)
        with self.assertRaises(ar.AgentRegisterError):
            ar.validate("agent_register", {"agent": "claude"})

    def test_module_configure_and_validate(self):
        ar.configure(self.client)
        self.addCleanup(ar.configure, None)
        label, value = ar.validate("agent_register", {"agent": "claude"})
        self.assertEqual(value["channel"], "cli")
        self.assertTrue(label)


class PermissionTests(unittest.TestCase):
    def test_family_gate_default_open(self):
        pol = capabilities.policy_from_config({"permissions": {}})
        self.assertTrue(pol.allow_delegate_cli)
        pol.check_toggle("agent_register")
        pol.check("agent_register", {})

    def test_family_gate_closed_denies(self):
        pol = capabilities.policy_from_config({"permissions": {"allow_delegate_cli": False}})
        with self.assertRaises(capabilities.PermissionDenied):
            pol.check_toggle("agent_register")
        with self.assertRaises(capabilities.PermissionDenied):
            pol.check("agent_register", {})


class CapabilityRegistrationTests(unittest.TestCase):
    def test_registered_high_risk_engine(self):
        cap = capabilities.registry().get("agent_register")
        self.assertTrue(cap.high_risk)
        self.assertEqual(cap.scope_kind, "delegate")
        self.assertIs(cap.execute, ar.execute)
        self.assertIs(cap.validate, ar.validate)

    def test_in_action_names_and_high_risk(self):
        self.assertIn("agent_register", actions.ACTION_NAMES)
        self.assertIn("agent_register", actions.HIGH_RISK_ACTIONS)
        self.assertTrue(actions.is_high_risk("agent_register"))

    def test_tool_spec_present(self):
        names = {t["function"]["name"] for t in capabilities.tool_specs()}
        self.assertIn("agent_register", names)


class ReadonlyScanToolTests(unittest.TestCase):
    def test_agent_scan_in_readonly_tools(self):
        names = {t["function"]["name"] for t in ai_client._READONLY_TOOLS}
        self.assertIn("agent_scan", names)
        self.assertIn("agent_scan", ai_client.TOOL_LABELS)
        self.assertIn("agent_register", ai_client.TOOL_LABELS)

    def test_scan_rejects_extra_args(self):
        with self.assertRaises(ValueError):
            ai_client.run_readonly_tool("agent_scan", {"x": 1})

    def test_scan_registry_not_ready_reports(self):
        with mock.patch.object(delegate_cli, "client", return_value=None):
            with self.assertRaises(ValueError) as ctx:
                ai_client.run_readonly_tool("agent_scan", {})
        self.assertIn("通信录未就绪", str(ctx.exception))

    def test_scan_returns_report_when_ready(self):
        reg = StubRegistry([])
        client = mock.Mock()
        client.registry = reg
        with mock.patch.object(delegate_cli, "client", return_value=client), \
             mock.patch.object(sc, "collect_cli_candidates", return_value=[]), \
             mock.patch.object(sc, "collect_gui_candidates", return_value=[]):
            report = ai_client.run_readonly_tool("agent_scan", {})
        self.assertIn("counts", report)
        self.assertIn("note", report)

    def test_system_prompt_g5_clause(self):
        self.assertIn("名册自维护铁律（G5", ai_client.SYSTEM_PROMPT)
        self.assertIn("绝不自动入册", ai_client.SYSTEM_PROMPT)


class RosterWatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _watch(self, enabled=True, report=None, registry="unset", settings=None):
        cfgd = {"delegate": {"roster_watch_enabled": enabled, "roster_watch_hours": 24}}
        scanner = mock.Mock()
        scanner.scan.return_value = report if report is not None else {
            "new_cli": [{"name": "claude"}], "new_gui": [], "stale": [],
            "counts": {"new_cli": 1, "new_gui": 0, "stale": 0},
        }
        scanner.fingerprint.side_effect = sc.fingerprint
        reg = StubRegistry([]) if registry == "unset" else registry
        watch = RosterWatch(
            cfgd,
            registry_getter=lambda: reg,
            clock=lambda: 1000.0,
            settings=settings or FakeSettings(),
            scanner=scanner,
        )
        self.addCleanup(watch.stop)
        self.events = []
        watch.reminder.connect(lambda t, m: self.events.append((t, m)))
        return watch

    def test_default_disabled(self):
        watch = self._watch(enabled=False)
        self.assertFalse(watch.enabled)
        watch.check_once()
        self.assertEqual(self.events, [])

    def test_default_config_off(self):
        self.assertFalse(cfg.DEFAULTS["delegate"]["roster_watch_enabled"])

    def test_emits_once_then_dedup(self):
        settings = FakeSettings()
        watch = self._watch(settings=settings)
        watch.check_once()
        self.assertEqual(len(self.events), 1)
        self.assertIn("点名", self.events[0][1])
        self.assertIn("不会自动入册", self.events[0][1])
        watch.check_once()  # 同一指纹不再打扰
        self.assertEqual(len(self.events), 1)

    def test_quiet_suppresses(self):
        watch = self._watch()
        watch.set_quiet(True)
        watch.check_once()
        self.assertEqual(self.events, [])

    def test_registry_none_skips(self):
        watch = self._watch(registry=None)
        watch.check_once()
        self.assertEqual(self.events, [])

    def test_empty_report_no_emit(self):
        watch = self._watch(report={"new_cli": [], "new_gui": [], "stale": [], "counts": {}})
        watch.check_once()
        self.assertEqual(self.events, [])

    def test_scan_never_writes_registry(self):
        reg = StubRegistry([])
        watch = self._watch(registry=reg)
        watch.check_once()
        self.assertFalse(reg.written)


if __name__ == "__main__":
    unittest.main()