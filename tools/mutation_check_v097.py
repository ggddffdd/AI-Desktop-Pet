"""v0.97.0 变异校验：DOCX 表格结构还原，改坏必红。

铁律：真实改源码 → 跑对应测试 → 原文精确定位还原（不用 git restore、不用备份覆盖）。
每个变异对应一个真实会犯的错；判据必须翻红。

覆盖：
- 把 _extract_docx 改回 root.iter(w:p) 拍扁表格 → 表格行列判据必须红
- _table_to_lines 单元格多段落不连接（只取第一段）→ 多段落判据必须红
- 不输出 table_count 字段 → 有表格/无表格判据必须红
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
DR = os.path.join(ROOT, "app", "document_reader.py")
TEST = "tests/test_document_reader.py"


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run_tests(spec):
    proc = subprocess.run(
        [PY, "-m", "pytest"] + spec.split() + ["-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]
    return proc.returncode == 0, tail[0]


MUTATIONS = [
    # 1. 表格拍扁回旧逻辑：把表格分支的 return 改成空，让表格不被识别
    ("1 不识别表格（拍扁丢失结构）", DR,
     '        elif child.tag == _qn(W_NS, "tbl"):\n'
     '            table_count += 1',
     '        elif child.tag == _qn(W_NS, "tbl"):\n'
     '            continue\n'
     '            table_count += 1'),
    # 2. 单元格内多段落不连接，只取第一段
    ("2 单元格多段落只取第一段", DR,
     '            cell_text = " / ".join(p for p in cell_paragraphs if p)',
     '            cell_text = cell_paragraphs[0] if cell_paragraphs else ""'),
    # 3. 不输出 table_count 字段
    ("3 不输出 table_count 字段", DR,
     '    if table_count:\n'
     '        extra["table_count"] = table_count',
     '    if False:\n'
     '        extra["table_count"] = table_count'),
]


def main():
    original = read(DR)
    results = []
    try:
        ok, tail = run_tests(TEST)
        print(f"[基线] {TEST}: {'绿' if ok else '红'} | {tail}")
        if not ok:
            print("基线不绿，中止变异校验")
            return 2

        for label, path, old, new in MUTATIONS:
            text = read(path)
            if old not in text:
                print(f"[FAIL] {label}: 原文定位不到，跳过")
                results.append((label, False, "定位失败"))
                continue
            write(path, text.replace(old, new, 1))
            try:
                ok, tail = run_tests(TEST)
                print(f"[{'红✓' if not ok else '绿✗'}] {label} | {tail}")
                results.append((label, not ok, tail))
            finally:
                write(path, text)  # 原文精确定位还原

        ok, tail = run_tests(TEST)
        print(f"[还原] {TEST}: {'绿' if ok else '红'} | {tail}")
        results.append(("还原后基线", ok, tail))
    finally:
        write(DR, original)

    red = sum(1 for label, ok, _ in results[:-1] if ok)
    total = len(MUTATIONS)
    restored = results[-1][1] if results else False
    print("\n" + "=" * 60)
    print(f"变异：{red}/{total} 全红；还原后基线：{'绿' if restored else '红'}")
    return 0 if red == total and restored else 1


if __name__ == "__main__":
    raise SystemExit(main())
