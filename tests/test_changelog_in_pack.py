"""v1.0.11.1：CHANGELOG.md 必须打进发布包。

背景（2026-12-06 真机核查）：
spec 的 datas 只收 _tree("docs")，而 CHANGELOG.md 在仓库根目录，
导致 1.0.11 zip 全包 2928 条目里 search "changelog" 零命中。
load_version() 从 CHANGELOG.md 顶部读版本号，包内没有 → 返回 unknown。

判据（从 spec 源码实时抽取，不另抄一份——抄本不随源文件一起坏）：
1. spec 的 datas 声明里必须有 CHANGELOG.md，目标目录是 "."。
2. 源文件存在且顶部版本与 CHANGELOG 一致（不写死 1.0.11，避免版本 bump 后假红）。
3. 变异：把 spec 那行删掉 / 目标目录改成 docs → 必须红。
"""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SPEC = os.path.join(ROOT, "packaging", "AI-Desktop-Pet.spec")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")


def _spec_source():
    with open(SPEC, "r", encoding="utf-8") as handle:
        return handle.read()


def _changelog_declarations(source):
    """从 spec 源码里抽出所有 (os.path.join(ROOT, "CHANGELOG.md"), "<dest>") 声明。"""
    return re.findall(
        r'os\.path\.join\(ROOT,\s*["\']CHANGELOG\.md["\']\)\s*,\s*["\']([^"\']+)["\']',
        source,
    )


def _top_version(path):
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text.startswith("## "):
                continue
            head = text[3:].strip().lstrip("vV")
            token = head.split("—")[0].split("-")[0].strip().split()[0]
            parts = token.split(".")
            if 2 <= len(parts) <= 3 and all(p.isdigit() for p in parts):
                return token
    return "unknown"


class ChangelogInPackTests(unittest.TestCase):
    def test_spec_declares_changelog_at_root(self):
        """改坏必红：删掉 spec 的 CHANGELOG 声明 → 无匹配 → 红。"""
        destinations = _changelog_declarations(_spec_source())
        self.assertTrue(destinations, "spec 的 datas 里没有 CHANGELOG.md 声明")
        self.assertIn(".", destinations, f"CHANGELOG.md 必须放包根目录，实际目标={destinations}")

    def test_changelog_source_exists(self):
        """声明有了但源文件不在 → 打包时静默漏收。"""
        self.assertTrue(os.path.isfile(CHANGELOG), "仓库根目录 CHANGELOG.md 不存在")

    def test_top_version_parseable(self):
        """从 CHANGELOG 顶部解析版本，验证包内版本可自证。"""
        version = _top_version(CHANGELOG)
        self.assertNotEqual(version, "unknown", "CHANGELOG 顶部无合法版本号")
        self.assertRegex(version, r"^\d+\.\d+(\.\d+)?$")

    def test_doc_tree_alone_does_not_cover_changelog(self):
        """防「以为 _tree('docs') 顺带收了 CHANGELOG」——实际它在根目录。"""
        self.assertFalse(
            os.path.exists(os.path.join(ROOT, "docs", "CHANGELOG.md")),
            "若 CHANGELOG 已在 docs/ 下，根目录声明就冗余，此判据需重审",
        )


if __name__ == "__main__":
    unittest.main()
