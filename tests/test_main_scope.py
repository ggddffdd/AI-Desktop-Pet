import ast
import os
import unittest


class MainConfirmationScopeTests(unittest.TestCase):
    def test_ask_confirmation_does_not_rebind_outer_label(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "main.py"), "r", encoding="utf-8") as source:
            tree = ast.parse(source.read())

        ask = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "ask_confirmation":
                ask = node
                break
        self.assertIsNotNone(ask, "main.py 中找不到 ask_confirmation")

        assigned = {
            node.id
            for node in ast.walk(ask)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
        }
        self.assertNotIn("label", assigned)
        self.assertIn("action_label", assigned)

    def test_open_chat_restores_minimized_window(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "main.py"), "r", encoding="utf-8") as source:
            tree = ast.parse(source.read())

        open_chat = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "open_chat":
                open_chat = node
                break
        self.assertIsNotNone(open_chat, "main.py 中找不到 open_chat")

        attrs = {
            node.attr
            for node in ast.walk(open_chat)
            if isinstance(node, ast.Attribute)
        }
        self.assertIn("isMinimized", attrs)
        self.assertIn("showNormal", attrs)
        self.assertIn("raise_", attrs)
        self.assertIn("activateWindow", attrs)


if __name__ == "__main__":
    unittest.main()
