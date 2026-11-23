import os
import unittest
import winreg

from app import explorer_menu


@unittest.skipUnless(os.name == "nt", "Windows Explorer registry test")
class ExplorerMenuTests(unittest.TestCase):
    def setUp(self):
        self.original_path = explorer_menu.KEY_PATH
        self.test_path = r"Software\XiaobanAITest\ExplorerMenu"
        explorer_menu.KEY_PATH = self.test_path
        explorer_menu.disable()

    def tearDown(self):
        explorer_menu.disable()
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\XiaobanAITest")
        except OSError:
            pass
        explorer_menu.KEY_PATH = self.original_path

    def test_enable_creates_and_disable_removes_hkcu_entry(self):
        ok, _message = explorer_menu.enable()
        self.assertTrue(ok)
        self.assertTrue(explorer_menu.is_enabled())

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.test_path) as key:
            value, _kind = winreg.QueryValueEx(key, "")
            self.assertEqual(value, explorer_menu.DISPLAY_NAME)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.test_path + r"\command") as key:
            command, _kind = winreg.QueryValueEx(key, "")
            self.assertIn("--file", command)
            self.assertIn('%1', command)

        ok, _message = explorer_menu.disable()
        self.assertTrue(ok)
        self.assertFalse(explorer_menu.is_enabled())

    def test_command_targets_current_main_script(self):
        command = explorer_menu._command()
        self.assertIn("--file", command)
        self.assertIn("main.py", command)


if __name__ == "__main__":
    unittest.main()
