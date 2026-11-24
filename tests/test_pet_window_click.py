"""pet_window 左键交互回归：单击 = 摸摸（开心动画），不再弹管家面板。

面板入口保留在右键菜单（_show_menu）。判据为 AST 级，改坏必红：
- _on_click 内若重新 emit panel_requested（单击弹面板回归）→ 红
- _on_click 必须走 _play_happy（摸摸交互）→ 删除即红
- _show_menu 必须保留电脑管家面板入口 → 删除即红
"""
import ast
import os
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _module_source(relpath):
    with open(os.path.join(_ROOT, relpath), "r", encoding="utf-8") as fh:
        return fh.read()


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def _dump(node):
    return ast.dump(node, include_attributes=False)


class LeftClickInteractionTests(unittest.TestCase):
    def setUp(self):
        self.tree = ast.parse(_module_source("app/pet_window.py"))

    def test_left_click_plays_happy_not_panel(self):
        fn = _func(self.tree, "_on_click")
        self.assertIsNotNone(fn, "_on_click 不存在")
        dump = _dump(fn)
        self.assertNotIn("panel_requested", dump,
                         "左键单击又弹面板了（应只做摸摸交互）")
        self.assertIn("_play_happy", dump,
                      "_on_click 未调用摸摸交互 _play_happy")

    def test_context_menu_keeps_panel_entry(self):
        fn = _func(self.tree, "_show_menu")
        self.assertIsNotNone(fn, "_show_menu 不存在")
        dump = _dump(fn)
        self.assertIn("panel_requested", dump,
                      "右键菜单丢了电脑管家面板入口")
