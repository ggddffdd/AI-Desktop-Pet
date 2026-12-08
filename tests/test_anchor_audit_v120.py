"""v1.0.20 判据：锚体检必须覆盖全部变异脚本，且认出的 old 必须是真锚文本。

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
import sys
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
        """带 `# MUTATION` 标记的是 new，绝不能被当成 old。"""
        bad = []
        for n in _scripts():
            for it in A.collect(os.path.join(A.TOOLS, n), ROOT):
                if "MUTATION" in it["old"]:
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
        """v1.0.20 修好的 v110 M3/M5 锚必须真命中（三词表写法）。"""
        items = A.collect(os.path.join(A.TOOLS, "mutation_check_v110.py"), ROOT)
        self.assertGreater(len(items), 0)
        stale = []
        for it in items:
            kind, _w, _r, _h = A.classify(ROOT, it["file"], it["old"])
            if kind == "stale":
                stale.append(it["old"][:60])
        self.assertEqual(stale, [], f"v110 锚仍然失效：{stale}")


if __name__ == "__main__":
    unittest.main()
