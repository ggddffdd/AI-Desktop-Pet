# -*- coding: utf-8 -*-
"""变异脚本自身纪律的判据（判据的判据）。

踩过的坑：v114/v118 把解释器写死成某台机器的绝对路径，且注入变异后的
还原不在 try/finally 里。换机器或沙箱里 run_tests() 抛异常时，改坏的源码
就留在工作区，再打包就可能把坏代码打进包里。锚体检曾靠 stale=4 顺手抓到。

钉死三条纪律：
  1. 任何变异脚本不得把绝对路径字面量直接赋给 PY（无存在性校验）
  2. 凡是自己 write_text 注入变异的，注入调用必须位于带 finally 的 try 体内
  3. 真让 run_tests 崩一次（临时目录隔离），证明 finally 必把源码还原
"""
import ast
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))


def _mutation_scripts():
    return sorted((ROOT / "tools").glob("mutation_check_*.py"))


def _py_absolute_literals(tree):
    """找 PY = '<绝对路径>' 这种未经存在性校验的直接赋值。"""
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if not (isinstance(target, ast.Name) and target.id == "PY"):
                continue
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                text = value.value
                if len(text) >= 3 and text[1:3] == ":\\":
                    bad.append(text)
    return bad


def _injections(tree):
    """找所有 write_text(original.replace(...)) 注入调用的行号。"""
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "write_text" or not node.args:
            continue
        first = node.args[0]
        # 注入的特征：写进去的是 original.replace(old, new, 1)
        if (
            isinstance(first, ast.Call)
            and isinstance(first.func, ast.Attribute)
            and first.func.attr == "replace"
        ):
            found.append(node.lineno)
    return found


def _has_restore_guard(tree):
    """文件里是否存在 finally 块，且 finally 中真把原文写回（不是只打印）。"""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try) or not node.finalbody:
            continue
        for statement in node.finalbody:
            for sub in ast.walk(statement):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                    # write_text(原文) / copy2(backup) 都是真还原
                    if sub.func.attr in ("write_text", "write_bytes", "copy2", "copyfile"):
                        return True
    return False


class MutationScriptDisciplineTests(unittest.TestCase):
    def test_no_hardcoded_python_path(self):
        bad = []
        for path in _mutation_scripts():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for literal in _py_absolute_literals(tree):
                bad.append((path.name, literal))
        self.assertEqual(bad, [], f"变异脚本写死了 Python 路径：{bad}")

    def test_every_self_writing_script_has_restore_guard(self):
        """自己 write_text 注入的脚本，必须有 finally 真把原文写回。"""
        bad = []
        for path in _mutation_scripts():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            if _injections(tree) and not _has_restore_guard(tree):
                bad.append((path.name, _injections(tree)))
        self.assertEqual(bad, [], f"变异注入没有 finally 还原保障：{bad}")

    def test_at_least_one_injection_is_checked(self):
        """判据不能空转：全仓必须真有被检查到的注入写法。"""
        total = sum(len(_injections(ast.parse(p.read_text(encoding="utf-8"))))
                    for p in _mutation_scripts())
        self.assertGreater(total, 0, "没找到任何注入写法，静态判据在空转")

    def test_pack_gate_blocks_dirty_source(self):
        """打包闸门：真造临时 git 仓库，脏源码必须拒绝，干净必须放行。"""
        import subprocess

        gate = ROOT / "tools" / "check_clean_source.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
            app = root / "app"
            app.mkdir()
            target = app / "environment.py"
            target.write_text("original = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=root, check=True)
            subprocess.run(
                ["git", "commit", "-qm", "init"], cwd=root, check=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

            blank = dict(os.environ)
            blank.pop("AI_DESKTOP_PET_ALLOW_DIRTY", None)
            clean = subprocess.run(
                [sys.executable, str(gate), "--root", str(root)],
                cwd=ROOT, capture_output=True, text=True,
                encoding="utf-8", errors="replace", env=blank,
            )
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)

            # 造一处未提交改动 → 必须拒绝并点名
            target.write_text("original = 2  # MUTATION\n", encoding="utf-8")
            dirty = subprocess.run(
                [sys.executable, str(gate), "--root", str(root)],
                cwd=ROOT, capture_output=True, text=True,
                encoding="utf-8", errors="replace", env=blank,
            )
            self.assertNotEqual(dirty.returncode, 0)
            self.assertIn("app/environment.py", dirty.stdout)

            # 点名放行后必须放行（放行通道只作用于指定文件）
            allowed = dict(blank, AI_DESKTOP_PET_ALLOW_DIRTY="app/environment.py")
            passed = subprocess.run(
                [sys.executable, str(gate), "--root", str(root)],
                cwd=ROOT, capture_output=True, text=True,
                encoding="utf-8", errors="replace", env=allowed,
            )
            self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)

    def test_build_script_calls_gate(self):
        """闸门必须真接进 build.ps1，且位置在 PyInstaller 之前。"""
        source = (ROOT / "build.ps1").read_text(encoding="utf-8")
        self.assertIn("check_clean_source.py", source)
        gate_line = source.index("& $Python $cleanGate")
        # 真正的 PyInstaller 调用（不是注释里提到的）必须在闸门之后
        build_line = source.index('$pyArgs = @("-m", "PyInstaller"')
        self.assertLess(gate_line, build_line)
        # 闸门失败必须中止，不能只警告
        self.assertIn("throw", source[gate_line:build_line])

    def test_crash_during_run_tests_restores_source(self):
        """真让 run_tests 崩一次，证明 finally 把源码还原（v114 样本）。"""
        import mutation_check_v114 as module

        with tempfile.TemporaryDirectory() as tmp:
            app_dir = pathlib.Path(tmp) / "app"
            app_dir.mkdir()
            target = app_dir / "environment.py"
            original = (ROOT / "app" / "environment.py").read_text(encoding="utf-8")
            target.write_text(original, encoding="utf-8")

            saved = (module.ROOT, module.PY, module.MUTATIONS)
            try:
                module.ROOT = pathlib.Path(tmp)
                module.PY = str(pathlib.Path(tmp) / "no-such-python.exe")
                module.MUTATIONS = [module.MUTATIONS[0]]
                with self.assertRaises(FileNotFoundError):
                    module.main()
                self.assertEqual(
                    target.read_text(encoding="utf-8"), original,
                    "run_tests 崩溃后源码没被 finally 还原",
                )
            finally:
                module.ROOT, module.PY, module.MUTATIONS = saved


class BaselineGateCoverageTests(unittest.TestCase):
    """工单 2026-12-10：17 个变异脚本必须开局先跑基线，基线不绿直接拒跑。

    病根：变异脚本的价值建立在「红 = 变异被抓住」上。开局基线本身是红的
    （环境病/判据坏）时，每条变异都会显示「抓住」，全是假红，结论整个作废。
    2026-12-09 只修了 v114/v118，其余 17 个今天统一补齐。

    判据抓真结构（AST），不靠源码子串：
      1. main() 开头（第一条循环 / 第一次写盘之前）必须调用 run_tests 跑基线；
      2. 必须把基线结果落到名字含 baseline 的变量上；
      3. 必须有一个「条件引用 baseline 变量 + return 非 0」的拒跑分支；
      4. 拒跑文案必须写明「基线不绿」。
    删掉闸门、只留调用不留拒跑、把闸门挪到注入之后，都会让本判据变红。
    """

    SCRIPTS = (
        "v110", "v111", "v1112", "v112", "v113", "v116", "v119", "v120",
        "v121", "v122", "v123", "v124", "v125", "v126", "v127", "v128",
        "v129",
    )
    WRITE_ATTRS = ("write_text", "write_bytes", "write")

    def _main_statements(self, path):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        main_fn = next(n for n in tree.body
                       if isinstance(n, ast.FunctionDef) and n.name == "main")
        stmts = []
        for stmt in main_fn.body:
            if (isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)):
                continue  # 跳过 docstring
            stmts.append(stmt)
        return stmts

    def _has_loop(self, stmt):
        return any(isinstance(n, (ast.For, ast.While)) for n in ast.walk(stmt))

    def _has_write(self, stmt):
        for call in ast.walk(stmt):
            if not isinstance(call, ast.Call):
                continue
            func = call.func
            if isinstance(func, ast.Attribute) and func.attr in self.WRITE_ATTRS:
                return True
        return False

    def _prefix(self, stmts):
        """main() 开头到「第一条循环 / 第一次写盘」之前的那一段。"""
        out = []
        for stmt in stmts:
            if self._has_loop(stmt) or self._has_write(stmt):
                break
            out.append(stmt)
        return out

    def _is_baseline_call(self, call):
        return (isinstance(call.func, ast.Name)
                and call.func.id in ("run_tests", "run_baseline"))

    def test_seventeen_scripts_are_listed_and_exist(self):
        self.assertEqual(len(self.SCRIPTS), 17, "工单点名 17 个脚本，名单不许缩水")
        missing = [n for n in self.SCRIPTS
                   if not (ROOT / "tools" / ("mutation_check_%s.py" % n)).exists()]
        self.assertEqual(missing, [], "名单里的脚本不存在：%s" % missing)

    def test_every_script_runs_baseline_before_any_loop_or_write(self):
        for name in self.SCRIPTS:
            with self.subTest(script=name):
                path = ROOT / "tools" / ("mutation_check_%s.py" % name)
                prefix = self._prefix(self._main_statements(path))
                calls = [c for stmt in prefix for c in ast.walk(stmt)
                         if isinstance(c, ast.Call) and self._is_baseline_call(c)]
                self.assertTrue(
                    calls,
                    "%s main() 开头（第一条循环/第一次写盘之前）必须先跑基线" % name)

    def test_every_script_records_baseline_result(self):
        for name in self.SCRIPTS:
            with self.subTest(script=name):
                path = ROOT / "tools" / ("mutation_check_%s.py" % name)
                prefix = self._prefix(self._main_statements(path))
                assigned = set()
                for stmt in prefix:
                    for node in ast.walk(stmt):
                        if not isinstance(node, ast.Assign):
                            continue
                        for target in node.targets:
                            # 基线结果常写成 `a, b = run_tests(...)`，目标可能是元组
                            for sub in ast.walk(target):
                                if isinstance(sub, ast.Name):
                                    assigned.add(sub.id)
                self.assertTrue(
                    any("baseline" in n for n in assigned),
                    "%s 必须把基线结果落到名字含 baseline 的变量上：%s"
                    % (name, sorted(assigned)))

    def test_every_script_refuses_with_nonzero_exit_when_baseline_is_red(self):
        for name in self.SCRIPTS:
            with self.subTest(script=name):
                path = ROOT / "tools" / ("mutation_check_%s.py" % name)
                prefix = self._prefix(self._main_statements(path))
                ok = False
                for stmt in prefix:
                    if not isinstance(stmt, ast.If):
                        continue
                    cond_names = {n.id for n in ast.walk(stmt.test)
                                  if isinstance(n, ast.Name)}
                    if not any("baseline" in n for n in cond_names):
                        continue
                    for node in ast.walk(stmt):
                        if not isinstance(node, ast.Return):
                            continue
                        value = node.value
                        if (isinstance(value, ast.Constant)
                                and isinstance(value.value, int)
                                and not isinstance(value.value, bool)
                                and value.value != 0):
                            ok = True
                self.assertTrue(
                    ok,
                    "%s 基线不绿时必须 return 非 0 拒跑（不许只打印不退出）" % name)

    def test_every_script_prints_the_refusal_reason(self):
        for name in self.SCRIPTS:
            with self.subTest(script=name):
                path = ROOT / "tools" / ("mutation_check_%s.py" % name)
                prefix = self._prefix(self._main_statements(path))
                texts = [n.value for stmt in prefix for n in ast.walk(stmt)
                         if isinstance(n, ast.Constant) and isinstance(n.value, str)]
                self.assertTrue(
                    any("基线不绿" in t for t in texts),
                    "%s 拒跑时必须打印「基线不绿」文案，让人一眼看出是闸门拦的" % name)


if __name__ == "__main__":
    unittest.main()
