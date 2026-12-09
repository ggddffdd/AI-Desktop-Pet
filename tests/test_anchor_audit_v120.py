"""v1.0.19 之后的工具轮 · 判据：锚体检必须覆盖全部变异脚本，且认出的 old 必须是真锚文本。

背景（实测）：`audit_mutation_anchors.py` 早先只认 `ast.Dict` 与 `Mutation()` 两种
写法，而项目里 76 个脚本中有 42 个用**元组**、2 个用**变量**写 file 字段 ——
体检静默跳过它们，报「30 个脚本 / 333 条锚 / stale=0」看起来很健康，
实际上**近一半的变异闸门从来没被体检过**。

修解析器时踩过的坑（每一条都对应下面一个用例）：
1. 用 ast.walk 扫全树 Tuple → 把 `return (code, out)` 这类普通代码元组
   误认成变异定义（v114/v118 被误报 stale）。
2. 按「剩余字符串里取最长」猜 old → 11 条 new 被当成 old（假 stale）。
3. 按固定 index 2 取 old → v083 这类 `(file, old, new, tests)` 认反。
   最终改成「拿候选去源码里查，命中的是 old」才可靠。

判据抓真行为：真跑 collect() + 真读源码核对，不靠源码字符串。
"""
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import audit_mutation_anchors as A  # noqa: E402


def _scripts():
    return sorted(
        n for n in os.listdir(A.TOOLS)
        if n.startswith("mutation_check_") and n.endswith(".py")
    )


class CoverageMustIncludeEveryScriptTests(unittest.TestCase):
    """体检不能静默跳过任何变异脚本。"""

    def test_every_script_yields_at_least_one_anchor(self):
        empty = [n for n in _scripts() if not A.collect(os.path.join(A.TOOLS, n), ROOT)]
        self.assertEqual(
            empty, [],
            f"这些脚本一条锚都抽不出来（体检等于没覆盖它们）：{empty}",
        )

    def test_tuple_style_scripts_are_covered(self):
        """v083 用 (file, old, new, tests) 元组，必须能抽出锚。"""
        items = A.collect(os.path.join(A.TOOLS, "mutation_check_v083.py"), ROOT)
        self.assertGreater(len(items), 0, "元组写法脚本抽不出锚")

    def test_variable_file_field_is_resolved(self):
        """v119 用 "file": MAIN（变量），必须能解析成真路径。"""
        items = A.collect(os.path.join(A.TOOLS, "mutation_check_v119.py"), ROOT)
        self.assertGreater(len(items), 0)
        for it in items:
            self.assertEqual(
                it["file"], "main.py",
                f"变量 file 字段没解析成相对路径：{it['file']}",
            )


class OldMustBeTheRealAnchorTests(unittest.TestCase):
    """认出的 old 必须是变异**前**的原文，不能是 new。"""

    def test_recognized_old_actually_exists_in_source(self):
        """每条锚的 old 都必须真在源码里出现（new 是变异后的，源码里不该有）。

        注意：登记文件可能已过时（代码搬了家），那叫 `relocatable` —— 只要
        全项目里有唯一一处命中就算数。所以这里查「登记文件 or 全项目候选」，
        不能只查登记文件（v035/v036 的提示词从 ai_client.py 搬到了 brain/prompts.py）。
        """
        missing = []
        for n in _scripts():
            for it in A.collect(os.path.join(A.TOOLS, n), ROOT):
                kind, _where, _reg, _hits = A.classify(ROOT, it["file"], it["old"])
                if kind == "stale":
                    missing.append((n, it["file"], it["old"][:60]))
        self.assertEqual(
            missing, [],
            f"这些锚全项目都找不到（多半是把 new 当成了 old）：{missing[:5]}",
        )

    def test_old_is_not_the_mutated_text(self):
        """带 `# MUTATION` 标记的是 new，绝不能被当成 old。

        ⚠️ 判据必须认 `# MUTATION`（带井号）而不是裸 `MUTATION`：
        v120 的 M1 锚原文里就有注释「只认 MUTATIONS 列表里的元组」，
        那是**正常源码**不是变异标记。裸 `MUTATION` 会把它误判成 new。
        （实测：现有 76 个脚本的 old 里零条含 `# MUTATION`，改动不影响它们。）
        """
        bad = []
        for n in _scripts():
            for it in A.collect(os.path.join(A.TOOLS, n), ROOT):
                if "# MUTATION" in it["old"]:
                    bad.append((n, it["old"][:60]))
        self.assertEqual(bad, [], f"把变异后文本当成了 old：{bad[:5]}")

    def test_v083_old_is_the_pre_mutation_value(self):
        """v083 第 1 条：old 必须是 TOOL_PREFIX = "mcp__"（源码真值），
        不是 "xxx__"（变异值）。"""
        items = A.collect(os.path.join(A.TOOLS, "mutation_check_v083.py"), ROOT)
        olds = [it["old"] for it in items]
        self.assertIn('TOOL_PREFIX = "mcp__"', olds)
        self.assertNotIn('TOOL_PREFIX = "xxx__"', olds)


class OrdinaryTuplesAreNotMutationsTests(unittest.TestCase):
    """普通代码元组不能被误认成变异定义（v114/v118 曾被误报 stale）。"""

    def test_no_anchor_points_at_nonexistent_file(self):
        """抽出的锚，file 必须指向真实存在的文件。"""
        bad = []
        for n in _scripts():
            for it in A.collect(os.path.join(A.TOOLS, n), ROOT):
                if not os.path.exists(os.path.join(ROOT, it["file"].replace("/", os.sep))):
                    bad.append((n, it["file"]))
        self.assertEqual(bad, [], f"锚指向不存在的文件（多半是误认了普通元组）：{bad[:5]}")

    def test_v114_anchors_are_real(self):
        """v114 的锚必须指向 app/environment.py 的真代码。"""
        items = A.collect(os.path.join(A.TOOLS, "mutation_check_v114.py"), ROOT)
        self.assertGreater(len(items), 0)
        for it in items:
            self.assertTrue(it["file"].startswith("app/"), f"可疑 file：{it['file']}")


class StaleCountIsHonestTests(unittest.TestCase):
    """体检报的 stale 数必须与逐条核对一致（不能靠解析器放水）。"""

    def test_hit_anchors_really_hit_exactly_once(self):
        """报 hit 的锚，源码里必须恰好命中 1 次。"""
        bad = []
        for n in _scripts():
            for it in A.collect(os.path.join(A.TOOLS, n), ROOT):
                kind, where, _reg, _hits = A.classify(ROOT, it["file"], it["old"])
                if kind != "hit":
                    continue
                body = A._read(where)
                if body is None or body.count(A._norm(it["old"])) != 1:
                    bad.append((n, it["file"], it["old"][:50]))
        self.assertEqual(bad, [], f"报 hit 但实际不是恰好 1 次：{bad[:5]}")

    def test_v110_anchors_all_resolve(self):
        """v1.0.19 之后的工具轮修好的 v110 M3/M5 锚必须真命中（三词表写法）。"""
        items = A.collect(os.path.join(A.TOOLS, "mutation_check_v110.py"), ROOT)
        self.assertGreater(len(items), 0)
        stale = []
        for it in items:
            kind, _w, _r, _h = A.classify(ROOT, it["file"], it["old"])
            if kind == "stale":
                stale.append(it["old"][:60])
        self.assertEqual(stale, [], f"v110 锚仍然失效：{stale}")


class ZeroAnchorScriptsMustBeReportedTests(unittest.TestCase):
    """零锚脚本必须让体检**报警并失败**，绝不能静默跳过。

    实测教训：`mutation_check_v120.py` 的变异定义没写 `file` 字段，
    被 `collect()` 的收尾条件丢弃，体检照报「76 脚本 / stale=0」——
    少扫一个脚本却看起来完全健康。这条闸门就是防它再犯。
    """

    def test_v120_itself_is_covered(self):
        """v120 必须能被抽出锚，且 file 解析成 tools/audit_mutation_anchors.py。"""
        items = A.collect(os.path.join(A.TOOLS, "mutation_check_v120.py"), ROOT)
        self.assertGreater(len(items), 0, "v120 抽不出锚（体检等于没覆盖它）")
        for it in items:
            self.assertEqual(
                it["file"], "tools/audit_mutation_anchors.py",
                f"v120 的 file 字段没解析对：{it['file']}",
            )

    def test_real_repo_has_no_zero_anchor_script(self):
        """真仓库里必须一个零锚脚本都没有。"""
        _counts, _stale, _per, empty = A.scan(ROOT)
        self.assertEqual(empty, [], f"这些脚本体检完全没覆盖：{empty}")

    def test_scan_reports_scripts_without_anchors(self):
        """真造一个零锚脚本目录，scan() 必须把它放进 empty。"""
        with tempfile.TemporaryDirectory() as td:
            tools = os.path.join(td, "tools")
            os.makedirs(tools)
            with open(os.path.join(tools, "mutation_check_v999.py"), "w", encoding="utf-8") as f:
                f.write("MUTATIONS = []\n")
            _counts, _stale, per_script, empty = A.scan(td)
            self.assertIn("mutation_check_v999.py", empty)
            self.assertNotIn("mutation_check_v999.py", per_script)

    def test_main_exits_nonzero_when_a_script_has_no_anchors(self):
        """真跑 main()：有零锚脚本时退出码必须非 0。"""
        with tempfile.TemporaryDirectory() as td:
            tools = os.path.join(td, "tools")
            os.makedirs(tools)
            with open(os.path.join(tools, "mutation_check_v999.py"), "w", encoding="utf-8") as f:
                f.write("MUTATIONS = []\n")
            proc = subprocess.run(
                [sys.executable, os.path.join(A.TOOLS, "audit_mutation_anchors.py"),
                 "--root", td],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300,
            )
            self.assertNotEqual(
                proc.returncode, 0,
                f"零锚脚本存在却退出码 0（体检假装健康）：\n{proc.stdout[-800:]}",
            )

    def test_main_output_names_the_uncovered_script(self):
        """报警必须点名是哪个脚本没被覆盖，不能只给个数字。"""
        with tempfile.TemporaryDirectory() as td:
            tools = os.path.join(td, "tools")
            os.makedirs(tools)
            with open(os.path.join(tools, "mutation_check_v999.py"), "w", encoding="utf-8") as f:
                f.write("MUTATIONS = []\n")
            proc = subprocess.run(
                [sys.executable, os.path.join(A.TOOLS, "audit_mutation_anchors.py"),
                 "--root", td],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300,
            )
            self.assertIn(
                "mutation_check_v999.py", proc.stdout,
                f"报警没点名具体脚本：\n{proc.stdout[-800:]}",
            )

    def test_main_exits_zero_when_every_script_is_covered(self):
        """反向：全仓库零锚脚本为空时，退出码必须回 0（闸门不能一直红）。"""
        proc = subprocess.run(
            [sys.executable, os.path.join(A.TOOLS, "audit_mutation_anchors.py")],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=600,
        )
        self.assertEqual(
            proc.returncode, 0,
            f"体检本该全过却退出非 0：\n{proc.stdout[-1200:]}",
        )


if __name__ == "__main__":
    unittest.main()
