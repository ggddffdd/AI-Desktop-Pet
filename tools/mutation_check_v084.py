# -*- coding: utf-8 -*-
"""v0.84.0 变异测试：改坏必红，验证新能力的关键判据不是空断言。

每个变异点：把生产代码的某个关键判据改坏 → 跑指定测试断言它必须失败 →
立即还原源码。8 个点全红 = 判据有效。（避开有 fallback 的点，选无兜底的直接判据。）
"""
import io
import subprocess
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PY = sys.executable
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (文件, 原文, 改坏, 判据测试)
MUTATIONS = [
    # 点1：文件名扩展名判据——改成永远通过，docx 创建 txt 不该被放行
    ("app/document_creator.py",
     '    if not stem or ext.lower() != extension:\n        raise ValueError(f"只允许创建 {extension} 文件")',
     '    if False:\n        raise ValueError(f"只允许创建 {extension} 文件")',
     "tests/test_document_creator.py::ValidationTests::test_reject_bad_extension"),
    # 点2：同名防覆盖——去掉存在性检查
    ("app/document_creator.py",
     '    if os.path.lexists(path):\n        raise ValueError("同名文件已存在；为防止覆盖，请换一个文件名或位置")',
     '    if False:\n        raise ValueError("同名文件已存在；为防止覆盖，请换一个文件名或位置")',
     "tests/test_document_creator.py::ValidationTests::test_reject_existing_file"),
    # 点3：控制字符校验——去掉
    ("app/document_creator.py",
     '    if any(ord(char) < 32 and char not in "\\r\\n\\t" for char in value):\n        raise ValueError(f"{label}包含不支持的控制字符")',
     '    if False:\n        raise ValueError(f"{label}包含不支持的控制字符")',
     "tests/test_document_creator.py::ValidationTests::test_reject_control_chars"),
    # 点4：列数一致判据——去掉
    ("app/document_creator.py",
     '        elif len(row) != width:\n            raise ValueError("各行列数必须一致")',
     '        elif False:\n            raise ValueError("各行列数必须一致")',
     "tests/test_document_creator.py::ValidationTests::test_reject_ragged_rows"),
    # 点5：PDF 字体注册——去掉 reportlab 中文支撑（verify 依赖 STSong 引用）
    ("app/document_creator.py",
     '    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))',
     '    pass  # MUTATION 去掉中文字体',
     "tests/test_document_creator.py::CreateRoundTripTests::test_pdf_roundtrip"),
    # 点6：写入失败清理半成品——去掉清理
    ("app/document_creator.py",
     '            if os.path.lexists(path):\n                os.remove(path)\n        except OSError:\n            pass\n        raise RuntimeError(f"文档创建失败，已清理未完成文件：{exc}") from exc',
     '            pass  # MUTATION 不清理\n        except OSError:\n            pass\n        raise RuntimeError(f"文档创建失败，已清理未完成文件：{exc}") from exc',
     "tests/test_document_creator.py::FailClosedTests::test_writer_failure_cleans_partial"),
    # 点7：高风险接线——把 create_docx 风险从 high 改成 normal
    ("app/capabilities.py",
     '    "create_docx": ("high", "file", True),',
     '    "create_docx": ("normal", "file", True),  # MUTATION',
     "tests/test_document_creator.py::WiringTests::test_high_risk_and_undoable"),
    # 点8：撤销引擎接线——把 create_docx 的 undo 指回 actions.undo
    ("app/capabilities.py",
     '            (engine.undo if (name in _FILE_OPS_ACTIONS or name in _CREATE_DOC_ACTIONS) else actions.undo)',
     '            (engine.undo if name in _FILE_OPS_ACTIONS else actions.undo)  # MUTATION',
     "tests/test_document_creator.py::WiringTests::test_high_risk_and_undoable"),
]


def run_test(node):
    proc = subprocess.run(
        [PY, "-m", "pytest", node, "-q", "--no-header"],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    return proc.returncode


def main():
    passed = 0
    for index, (relpath, original, mutated, test_node) in enumerate(MUTATIONS, 1):
        path = os.path.join(ROOT, relpath)
        with io.open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        if original not in source:
            print(f"[SKIP] 变异点 {index}：原文未找到（可能已移位）— {relpath}")
            continue
        # 改坏
        with io.open(path, "w", encoding="utf-8") as handle:
            handle.write(source.replace(original, mutated, 1))
        try:
            rc = run_test(test_node)
            # 期望：改坏后测试必须失败（rc != 0）
            if rc != 0:
                print(f"[OK] 变异点 {index}：改坏必红 ✓ — {test_node}")
                passed += 1
            else:
                print(f"[FAIL] 变异点 {index}：改坏仍绿 ✗ — {test_node}")
        finally:
            # 还原：写回原文（绝不用 git restore）
            with io.open(path, "w", encoding="utf-8") as handle:
                handle.write(source)
    print(f"\n结果：{passed}/{len(MUTATIONS)} 变异点改坏必红")
    return 0 if passed == len(MUTATIONS) else 1


if __name__ == "__main__":
    sys.exit(main())
