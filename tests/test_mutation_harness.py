"""`tools/_mutation_harness.py` 的回归测试：四种情况必须分得清。

为什么要给"测试工具"写测试：它本身是**判据的判据**。如果它把"环境崩了"
当成"变异被抓住"，那么所有 mutation_check 脚本都会变成自我安慰机器——
每次都能报"全部变异都能被抓住"，而实际上一个都没验证。

这里全部用**真实 pytest 子进程**，不 mock 退出码。原因：我要验的正是
"真实 pytest 在各种情况下到底返回什么"，mock 掉就失去意义了。

覆盖：
  1. summary_line() 能从真实输出里捞出汇总行（而不是 warning 行）
  2. 通过 → red/green/unusable 判定为 green
  3. 真失败 → 判定为 red
  4. 收集崩溃（模拟缺模块，等价 libEGL 不可用）→ 判定为 unusable，**不是 red**
  5. 没收集到用例 → unusable，不是 red
  6. 基线闸门：不可用时 run() 直接中止，一条变异都不跑
  7. 锚文本过时 → 报 skip 并打印锚文本首行，不是"绿"也不是"红"
  8. 锚文本不唯一 → 报 skip
  9. 结束码：有 skip 就不能返回 0
"""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import _mutation_harness as mh  # noqa: E402


class SummaryLineTests(unittest.TestCase):
    """结论行必须是真的汇总行，不能是输出末尾的 warning。"""

    def test_picks_pass_summary_not_warning(self):
        out = (
            "........                                         [100%]\n"
            "=============================== warnings summary ===============================\n"
            "  requests/__init__.py:113: RequestsDependencyWarning: urllib3 (2.25.907)\n"
            "    warnings.warn(...)\n"
            "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n"
            "9 passed, 1 warning in 17.51s\n"
        )
        got = mh.summary_line(out)
        self.assertIn("9 passed", got)
        self.assertNotIn("warnings.warn", got)
        self.assertNotIn("PytestDeprecationWarning", got)

    def test_picks_failed_summary(self):
        out = "F\n1 failed, 8 passed in 3.20s\n"
        self.assertIn("1 failed", mh.summary_line(out))

    def test_picks_collection_error(self):
        out = (
            "ERROR tests/test_x.py\n"
            "!!!!!!! Interrupted: 1 error during collection !!!!!!!!\n"
            "1 error in 0.10s\n"
        )
        got = mh.summary_line(out)
        self.assertTrue("error" in got.lower(), got)

    def test_empty_output_returns_empty_not_noise(self):
        self.assertEqual(mh.summary_line(""), "")
        self.assertEqual(mh.summary_line(None), "")
        # 只有 warning、没有汇总行 → 宁可空，也不要拿 warning 凑数
        only_warn = "  warnings.warn(PytestDeprecationWarning(...))\n"
        self.assertEqual(mh.summary_line(only_warn), "")


class ClassifyTests(unittest.TestCase):
    """退出码语义（实测值与 pytest 官方一致）。"""

    def setUp(self):
        self.h = mh.Harness(title="t", spec="x")

    def test_zero_is_green(self):
        self.assertEqual(self.h.classify(0), "green")

    def test_one_is_red_only_case(self):
        self.assertEqual(self.h.classify(1), "red")

    def test_collection_error_is_unusable_not_red(self):
        for code in (2, 3, 4, 5):
            self.assertEqual(
                self.h.classify(code), "unusable",
                "exit=%d 说明测试没跑起来，不能算'红'" % code,
            )


class DiagnoseTests(unittest.TestCase):
    """环境不可用时要报**最具体**的原因，不能瞎猜、也不能张冠李戴。

    之前 `libegl` 关键词排在诊断表最前，导致一个 `import libegl_absent_xyz` 的
    普通缺模块错误被报成「Qt 平台插件加载失败」。诊断说错比不说更糟——
    它会把人引向错误的排查方向。现在按特异性排序：先认真实异常类型，
    再退到关键词，认不出就返回空串。
    """

    def test_missing_module_reported_as_missing_module(self):
        got = mh._diagnose("ModuleNotFoundError: No module named 'libegl_absent_xyz'")
        self.assertIn("缺模块", got)
        self.assertIn("libegl_absent_xyz", got)
        self.assertNotIn("Qt 平台插件", got, "缺模块 ≠ Qt 插件加载失败")

    def test_qt_plugin_failure_reported_as_plugin_failure(self):
        got = mh._diagnose('qt.qpa.plugin: Could not load the Qt platform plugin "xcb"')
        self.assertIn("Qt 平台插件", got)

    def test_real_libegl_shared_object_error(self):
        got = mh._diagnose("ImportError: libEGL.so.1: cannot open shared object file")
        self.assertTrue("libEGL" in got or "libegl" in got.lower(), got)

    def test_collection_error(self):
        self.assertIn("收集", mh._diagnose("Interrupted: 1 error during collection"))

    def test_no_tests_ran(self):
        self.assertIn("没收集到", mh._diagnose("no tests ran in 0.01s"))

    def test_unknown_returns_empty_not_guess(self):
        self.assertEqual(mh._diagnose("something weird happened"), "")


class RealPytestTests(unittest.TestCase):
    """用真实 pytest 子进程验证——这套工具的用途就是判退出码，mock 掉就没意义了。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="_harness_probe_", dir=ROOT)
        os.makedirs(os.path.join(self.tmp, "tests"), exist_ok=True)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, name, code):
        path = os.path.join(self.tmp, "tests", name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(code)
        return "tests/" + name

    def _harness(self, spec):
        h = mh.Harness(title="t", spec=spec)
        h.root = self.tmp        # 指向临时目录
        return h

    def test_baseline_green(self):
        spec = self._write("test_ok.py", "def test_a():\n    assert True\n")
        h = self._harness(spec)
        usable, msg = h.check_baseline()
        self.assertTrue(usable, msg)
        self.assertIn("基线绿", msg)
        self.assertIn("passed", msg)
        self.assertNotIn("warnings.warn", msg)

    def test_baseline_red(self):
        spec = self._write("test_bad.py", "def test_a():\n    assert 1 == 2\n")
        h = self._harness(spec)
        usable, msg = h.check_baseline()
        self.assertFalse(usable)
        self.assertIn("基线就是红的", msg)

    def test_collection_crash_is_unusable_not_red(self):
        """模拟 libEGL 环境：模块导入就崩，测试一个都没跑。"""
        spec = self._write(
            "test_egl.py",
            "import libegl_absent_module_xyz\n\ndef test_a():\n    assert True\n",
        )
        h = self._harness(spec)
        code, out, summary = h.run_tests()
        self.assertEqual(code, 2, "收集失败应返回 2，实际 %d" % code)
        self.assertEqual(h.classify(code), "unusable")
        usable, msg = h.check_baseline()
        self.assertFalse(usable)
        self.assertIn("基线不可用", msg)
        # 诊断要指向真正原因（缺模块），不能笼统说成 Qt 插件问题
        self.assertIn("缺模块", msg)

    def test_no_tests_collected_is_unusable(self):
        spec = self._write("test_empty.py", "# 没有任何测试\n")
        h = self._harness(spec)
        code, _, _ = h.run_tests()
        self.assertEqual(code, 5)
        self.assertEqual(h.classify(code), "unusable")

    def test_aborts_when_baseline_unusable(self):
        """基线不可用时，一条变异都不能跑，也不能产出"红"的结论。"""
        spec = self._write(
            "test_egl2.py",
            "import libegl_absent_module_xyz\n\ndef test_a():\n    assert True\n",
        )
        target = self._write("test_target.py", "def test_b():\n    assert True\n")
        h = self._harness(spec)
        ran = []
        original_write = h._write

        def spy(path, text):
            ran.append(path)
            return original_write(path, text)

        h._write = spy
        h.run([mh.Mutation("x", os.path.join(self.tmp, target), "assert True", "assert False")])
        self.assertEqual(ran, [], "基线不可用时不该写任何文件")
        # 这里曾断言 `h.results == []`，但实现的契约是**逐条记 unusable**：
        # 报告要能说清"哪几条没验证、为什么"，空列表等于把结论丢掉了。
        # 断言改成钉住真正要防的两件事：一条都不能记成红，退出码必须非 0。
        self.assertEqual([s for _, s, _ in h.results], ["unusable"])
        self.assertIn("基线不绿", h.results[0][2])
        self.assertEqual(h.counts()["red"], 0, "不可用不能被记成红")
        self.assertNotEqual(h.exit_code(), 0)


class MutationLocateTests(unittest.TestCase):
    def test_exact_hit(self):
        m = mh.Mutation("n", "p", "abc", "xyz")
        self.assertEqual(m.locate("xx abc yy"), 1)

    def test_stale_anchor_zero_hits(self):
        """v099 第 2 条的真实形态：锚带 8 空格缩进的两行，代码已变 `elif`。

        `        if self._prefetch_ready() is False:` 在
        `        elif self._prefetch_ready() is False:` 里**匹配不到**——
        8 个空格后面是 `elif` 而不是 `if`，所以命中 0 次、变异被静默跳过。
        这正是本次要修的缺陷，必须能被 `locate()` 如实报出来。
        """
        m = mh.Mutation(
            "n", "p",
            "        if self._prefetch_ready() is False:\n"
            "            was_deferred = self._deferred_send",
            "        if False:\n            was_deferred = self._deferred_send",
        )
        actual = (
            "        elif self._prefetch_ready() is False:\n"
            "            was_deferred = self._deferred_send"
        )
        self.assertEqual(m.locate(actual), 0, "缩进后的 if 不该匹配 elif")

    def test_substring_trap_elif_contains_if(self):
        """⚠️ 陷阱：不加缩进的 `if cond:` 是 `elif cond:` 的子串。

        "el**if cond:**" —— 所以锚文本一旦不带行首空白，就会**悄悄匹配到 elif 行**，
        看起来"注入成功"，实际改的是另一个分支。v099 之所以暴露问题，
        纯粹是因为锚文本带了两行结构；如果只锚单行，这个变异会静默"成功"，
        更难发现。所以锚文本务必带上行首缩进或换行边界。
        """
        m = mh.Mutation("n", "p", "if cond:", "if False:")
        self.assertEqual(m.locate("xx elif cond: yy"), 1, "'if cond:' 确实是 'elif cond:' 的子串")

        # 带行首空白后就不会误匹配
        m2 = mh.Mutation("n", "p", "    if cond:", "    if False:")
        self.assertEqual(m2.locate("xx elif cond: yy"), 0)

    def test_ambiguous_anchor_multiple_hits(self):
        m = mh.Mutation("n", "p", "abc", "xyz")
        self.assertEqual(m.locate("abc abc"), 2)


class VerdictTests(unittest.TestCase):
    def _h(self, statuses):
        h = mh.Harness(title="t", spec="x")
        h.results = [("m%d" % i, s, "d") for i, s in enumerate(statuses)]
        return h

    def test_all_red_passes(self):
        h = self._h(["red", "red"])
        self.assertEqual(h.exit_code(), 0)
        self.assertIn("全部 2 条", h.verdict())

    def test_any_skip_fails_exit_code(self):
        """有跳过就不能说"全绿"——这正是 v099 第 2 条被静默 SKIP 的教训。"""
        h = self._h(["red", "skip"])
        self.assertNotEqual(h.exit_code(), 0)
        self.assertIn("锚文本过时", h.verdict())
        self.assertNotIn("全部", h.verdict())

    def test_unusable_reported_separately_from_red(self):
        h = self._h(["red", "unusable"])
        self.assertNotEqual(h.exit_code(), 0)
        self.assertIn("环境不可用", h.verdict())

    def test_skip_and_miss_are_distinguishable(self):
        """SKIP 与"真没抓住"必须能区分——这是本次修的核心诉求。"""
        skip_verdict = self._h(["red", "skip"]).verdict()
        miss_verdict = self._h(["red", "green"]).verdict()
        self.assertIn("锚文本过时", skip_verdict)
        self.assertNotIn("锚文本过时", miss_verdict)
        self.assertIn("判据不足", miss_verdict)

    def test_empty_results(self):
        h = self._h([])
        self.assertNotEqual(h.exit_code(), 0)
        self.assertIn("没有可执行的变异", h.verdict())


if __name__ == "__main__":
    unittest.main(verbosity=2)
