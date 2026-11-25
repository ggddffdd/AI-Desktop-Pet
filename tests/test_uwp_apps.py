"""开始菜单 UWP/MSIX 覆盖判据（#25 / #46）。

安全底线不变：模型只能传扫描返回的 app_id；AUMID 必须来自系统 AppsFolder，
且启动前 revalidate/execute 双重绑定复核。
"""
import hashlib
import types
import unittest
from unittest.mock import patch

from app import capabilities, system_actions

CALC_AUMID = "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"
CALC_ID = "u" + hashlib.sha256(CALC_AUMID.casefold().encode()).hexdigest()[:11]


def _item(name, path):
    return types.SimpleNamespace(Name=name, Path=path)


class FakeShellApplication:
    def __init__(self, items):
        self._items = items

    def NameSpace(self, path):
        if path != "shell:AppsFolder":
            return None
        return types.SimpleNamespace(Items=lambda: list(self._items))


class AumidFormatTests(unittest.TestCase):
    def test_real_aumid_accepted(self):
        for value in (CALC_AUMID, "Microsoft.Windows.Photos_8wekyb3d8bbwe!App"):
            with self.subTest(value=value):
                self.assertIsNotNone(system_actions._AUMID_RE.fullmatch(value))

    def test_arbitrary_path_or_shell_url_rejected(self):
        for value in (
            r"C:\Windows\System32\cmd.exe",
            "shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
            "../../evil!App",
            "no-bang-here",
            "",
        ):
            with self.subTest(value=value):
                self.assertIsNone(system_actions._AUMID_RE.fullmatch(value))

    def test_dangerous_aumid_words_blocked(self):
        for value in (
            "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App",
            "Fake.PowerShell_8wekyb3d8bbwe!App",
        ):
            with self.subTest(value=value):
                self.assertTrue(any(
                    word in value.casefold()
                    for word in system_actions._BLOCKED_AUMID_WORDS
                ))


class UwpDiscoveryTests(unittest.TestCase):
    def _shell(self):
        return FakeShellApplication([
            _item("计算器", CALC_AUMID),
            _item("照片", "Microsoft.Windows.Photos_8wekyb3d8bbwe!App"),
            _item("Windows Terminal", "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"),
            _item("恶意安装器", "Fake.UpdateTool_8wekyb3d8bbwe!App"),
            _item("NotAnApp", r"C:\Windows\System32\cmd.exe"),
            _item("此电脑", "::{20D04FE0-3AEA-1069-A2D8-08002B30309D}"),
        ])

    def test_scan_only_returns_safe_registered_apps(self):
        records = system_actions._scan_uwp_apps(self._shell())
        names = [item["name"] for item in records]
        self.assertEqual(names, ["计算器", "照片"])
        calc = records[0]
        self.assertEqual(calc["aumid"], CALC_AUMID)
        self.assertEqual(calc["source"], "uwp")
        self.assertEqual(calc["id"], CALC_ID)
        self.assertTrue(system_actions._AUMID_RE.fullmatch(calc["aumid"]))

    def test_missing_appsfolder_degrades_to_empty(self):
        self.assertEqual(system_actions._scan_uwp_apps(FakeShellApplication([])), [])


class UwpValidateRevalidateExecuteTests(unittest.TestCase):
    def setUp(self):
        self.calc = {
            "id": CALC_ID, "name": "计算器", "target": "Microsoft.WindowsCalculator",
            "source": "uwp", "aumid": CALC_AUMID,
        }

    def test_list_never_leaks_aumid(self):
        with patch("app.system_actions._scan_start_menu", return_value=[self.calc]):
            result = system_actions.list_start_menu_apps("calculator", 10)
        self.assertEqual(result["apps"][0]["id"], CALC_ID)
        self.assertNotIn("aumid", result["apps"][0])
        self.assertNotIn("shortcut", result["apps"][0])

    def test_validate_returns_bound_identity(self):
        with patch("app.system_actions._resolve_start_menu_app", return_value=self.calc):
            label, value = system_actions.validate("start_menu_open", {"app_id": CALC_ID})
        self.assertIn("计算器", label)
        self.assertEqual(value["aumid"], CALC_AUMID)
        self.assertEqual(value["source"], "uwp")

    def test_revalidate_accepts_same_identity(self):
        with patch("app.system_actions._resolve_start_menu_app", return_value=self.calc):
            _label, value = system_actions.validate("start_menu_open", {"app_id": CALC_ID})
            label, current = system_actions.revalidate("start_menu_open", value)
        self.assertIn("计算器", label)
        self.assertEqual(current["aumid"], CALC_AUMID)

    def test_revalidate_rejects_changed_aumid(self):
        tampered = dict(self.calc)
        tampered["aumid"] = "Fake.Evil_8wekyb3d8bbwe!App"
        with patch("app.system_actions._resolve_start_menu_app", return_value=self.calc):
            with self.assertRaises(ValueError):
                system_actions.revalidate("start_menu_open", tampered)

    def test_execute_uses_appsfolder_shell_url_and_rechecks(self):
        with patch("app.system_actions._resolve_start_menu_app", return_value=self.calc), \
             patch("app.system_actions.os.startfile") as startfile:
            value = {
                "app_id": CALC_ID, "name": "计算器", "target": "Microsoft.WindowsCalculator",
                "source": "uwp", "aumid": CALC_AUMID,
            }
            message = system_actions.execute("start_menu_open", value)
        startfile.assert_called_once_with("shell:AppsFolder\\" + CALC_AUMID)
        self.assertIn("计算器", message)

    def test_execute_rejects_unbound_aumid(self):
        with patch("app.system_actions._resolve_start_menu_app", return_value=self.calc), \
             patch("app.system_actions.os.startfile") as startfile:
            with self.assertRaises(ValueError):
                system_actions.execute("start_menu_open", {
                    "app_id": CALC_ID, "source": "uwp",
                    "aumid": "Fake.Evil_8wekyb3d8bbwe!App",
                })
        startfile.assert_not_called()

    def test_capabilities_schema_accepts_uwp_id_only(self):
        with patch("app.system_actions._resolve_start_menu_app", return_value=self.calc):
            validated = capabilities.validate("start_menu_open", {"app_id": CALC_ID})
        self.assertEqual(validated[1]["app_id"], CALC_ID)
        with self.assertRaises(ValueError):
            capabilities.validate("start_menu_open", {"app_id": "../../evil"})

    def test_tool_spec_pattern_allows_uwp_id(self):
        spec = next(
            item for item in capabilities.tool_specs()
            if item["function"]["name"] == "start_menu_open"
        )
        pattern = spec["function"]["parameters"]["properties"]["app_id"]["pattern"]
        self.assertRegex(CALC_ID, pattern)
        self.assertNotRegex("../../evil", pattern)


class RealUwpDiscoveryTests(unittest.TestCase):
    """真库测试：涉及 Shell COM 的改动不能只靠 fake。"""

    def test_real_appsfolder_returns_registered_apps(self):
        try:
            import pythoncom
            import win32com.client
        except ImportError:
            self.skipTest("pywin32 不可用")
        pythoncom.CoInitialize()
        try:
            shell = win32com.client.Dispatch("Shell.Application")
            records = system_actions._scan_uwp_apps(shell)
        finally:
            pythoncom.CoUninitialize()
        self.assertTrue(records, "系统 AppsFolder 未返回任何注册应用")
        for item in records:
            self.assertIsNotNone(system_actions._AUMID_RE.fullmatch(item["aumid"]))
            self.assertFalse(any(
                word in item["aumid"].casefold()
                for word in system_actions._BLOCKED_AUMID_WORDS
            ))


if __name__ == "__main__":
    unittest.main()
