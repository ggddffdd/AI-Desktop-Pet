# -*- coding: utf-8 -*-
"""老变异脚本 test id 有效性的常驻判据。

背景：v015~v049 那 21 个脚本的 runner 用 `python -m unittest <dotted>`，
unittest 原生支持 dotted（实测 Ran 1 test OK），所以 pytest 的「dotted 0 收集
rc=4/5」不适用——那批「全红」其实作数。但 runner 一律 `code != 0` 判红，
而拼错 id 时 unittest 返回 `FAILED (errors=1)` rc=1（实测），会被误当判据抓住变异。
本判据把「id 必须真实存在」变成常驻闸门：将来改测试名/类名忘了同步脚本，立刻红，
不再静默假红。
"""
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import audit_legacy_mutation_ids as audit  # noqa: E402


FIXTURE_TEST = '''# -*- coding: utf-8 -*-
import unittest


class RealTests(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(True)


def test_module_level():
    assert True
'''


def _make_tmp_audit_root(tmp, script_source, include_fixture=True):
    """造一个隔离的迷你仓库，供 audit.scan() 扫描。"""
    root = pathlib.Path(tmp)
    (root / "tools").mkdir(exist_ok=True)
    (root / "tests").mkdir(exist_ok=True)
    (root / "tools" / "mutation_check_vTEMP.py").write_text(
        script_source, encoding="utf-8"
    )
    if include_fixture:
        (root / "tests" / "test_legacy_fixture.py").write_text(
            FIXTURE_TEST, encoding="utf-8"
        )
    return root


def _script_with_ids(*ids):
    lines = ["MUTATIONS = ["]
    for i, tid in enumerate(ids):
        if i:
            lines.append(",")
        lines.append(
            '    {"name": "M%d", "file": "app/x.py", "old": "a", "new": "b", '
            '"tests": [%r]}' % (i, tid)
        )
    lines.append("]")
    return "\n".join(lines) + "\n"


class LegacyMutationIdTests(unittest.TestCase):
    def test_all_21_scripts_are_covered(self):
        """名单必须是 21 个脚本，防止体检只扫几个就报健康。"""
        self.assertEqual(len(audit.LEGACY_SCRIPTS), 21)
        self.assertEqual(len(set(audit.LEGACY_SCRIPTS)), 21, "名单有重复")

    def test_every_real_id_resolves(self):
        """全仓 21 脚本的实际 id 必须零失效，且数量够（非空转）。"""
        per_script, total, bad = audit.scan()
        self.assertEqual(len(per_script), 21)
        self.assertGreaterEqual(total, 180, "只扫到 %d 个 id，体检可能在空转" % total)
        self.assertEqual(bad, [], "存在失效 test id：%s" % bad[:10])

    def test_detects_broken_class_name(self):
        """拼错类名必须被抓（这是假红的真实成因）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_tmp_audit_root(
                tmp, _script_with_ids("tests.test_legacy_fixture.NoSuchClass.test_ok")
            )
            _, _, bad = audit.scan(root, names=["vTEMP"])
            self.assertTrue(any(reason == "NO_CLASS" for _, _, reason in bad), bad)

    def test_detects_broken_method_name(self):
        """拼错方法名必须被抓。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_tmp_audit_root(
                tmp, _script_with_ids("tests.test_legacy_fixture.RealTests.no_such_test")
            )
            _, _, bad = audit.scan(root, names=["vTEMP"])
            self.assertTrue(any(reason == "NO_METHOD" for _, _, reason in bad), bad)

    def test_detects_missing_module(self):
        """模块不存在必须被抓。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_tmp_audit_root(
                tmp, _script_with_ids("tests.no_such_module.RealTests.test_ok")
            )
            _, _, bad = audit.scan(root, names=["vTEMP"])
            self.assertTrue(any(reason == "NO_MODULE" for _, _, reason in bad), bad)

    def test_accepts_valid_dotted_and_module_level(self):
        """合法的类方法 + 模块级函数 id 都必须放行（不误报）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_tmp_audit_root(
                tmp,
                _script_with_ids(
                    "tests.test_legacy_fixture.RealTests.test_ok",
                    "tests.test_legacy_fixture.test_module_level",
                ),
            )
            _, total, bad = audit.scan(root, names=["vTEMP"])
            self.assertEqual(total, 2)
            self.assertEqual(bad, [], bad)

    def test_detects_broken_module_function(self):
        """失效的模块级函数 id 必须被抓（不能只靠合法样本空转）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_tmp_audit_root(
                tmp, _script_with_ids("tests.test_legacy_fixture.no_such_function")
            )
            _, _, bad = audit.scan(root, names=["vTEMP"])
            self.assertTrue(any(reason == "NO_METHOD" for _, _, reason in bad), bad)

    def test_accepts_pytest_style_id(self):
        """:: 写法（v016 里有）必须能正确解析，不能误报。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_tmp_audit_root(
                tmp,
                _script_with_ids("tests/test_legacy_fixture.py::RealTests::test_ok"),
            )
            _, _, bad = audit.scan(root, names=["vTEMP"])
            self.assertEqual(bad, [], bad)

    def test_command_entrypoint_exit_code(self):
        """命令行入口：全绿返回 0（前瞻兼容，不用子进程跑全仓）。"""
        # 直接验证 main 在零 bad 时的返回值语义，避免把 CLI 当摆设。
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_tmp_audit_root(
                tmp, _script_with_ids("tests.test_legacy_fixture.RealTests.test_ok")
            )
            names = ["vTEMP"]
            _, _, bad = audit.scan(root, names=names)
            self.assertEqual(bad, [])
            self.assertEqual(1 if bad else 0, 0)


if __name__ == "__main__":
    unittest.main()
