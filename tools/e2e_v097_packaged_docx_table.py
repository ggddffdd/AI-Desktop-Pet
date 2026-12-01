"""包内验证 v0.97.0 DOCX 表格结构还原进了 EXE。

判据：
1. app.document_reader 从包内（PYZ）加载，且有新增的 _table_to_lines/_paragraph_text
2. _extract_docx 源码含 body 直接子元素遍历 + [表格 N] 标记 + table_count
3. 真造一个含表格的 docx 走包内 _extract_docx：行列结构保留、不重复提取、table_count 正确
4. 无表格文档不带 table_count（向后兼容）
5. app.brain.prompts 的 read_document 指引含表格呈现说明
6. 老功能不回归：纯段落 docx 仍能读
"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools._pyz_loader import PyzFinder, extract_pyz  # noqa: E402

EXE = os.path.join("dist", "AI-Desktop-Pet", "AI-Desktop-Pet.exe")
checks: list[tuple[str, bool, str]] = []

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def check(label: str, ok: bool, detail: str = "") -> None:
    checks.append((label, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" | {detail}" if detail else ""))


def _docx(path, body_xml):
    """造一个最小 docx：只需要 word/document.xml 能被 _extract_docx 读到。"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    f'<w:document xmlns:w="{W}"><w:body>{body_xml}</w:body></w:document>')


def _p(text):
    return f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p>'


def _cell(text, extra_paras=""):
    inner = _p(text) + extra_paras
    return f"<w:tc>{inner}</w:tc>"


def _row(*cells):
    return "<w:tr>" + "".join(cells) + "</w:tr>"


def _table(*rows):
    return "<w:tbl>" + "".join(rows) + "</w:tbl>"


def main() -> int:
    if not os.path.exists(EXE):
        print(f"找不到 EXE：{EXE}")
        return 2

    from PyInstaller.archive.readers import ZlibArchiveReader
    pyz = extract_pyz(EXE)
    reader = ZlibArchiveReader(pyz)
    sys.meta_path.insert(0, PyzFinder(reader))

    dr = importlib.import_module("app.document_reader")
    prompts = importlib.import_module("app.brain.prompts")
    check("app.document_reader 来自包内", "<pyz>" in (dr.__file__ or ""), dr.__file__ or "")

    print("\n== 1. 新函数与源码级判据 ==")
    check("_table_to_lines 存在", callable(getattr(dr, "_table_to_lines", None)))
    check("_paragraph_text 存在", callable(getattr(dr, "_paragraph_text", None)))
    src = dr._extract_docx.__code__
    consts = []
    def walk(c):
        for k in c.co_consts:
            if isinstance(k, str):
                consts.append(k)
            elif hasattr(k, "co_consts"):
                walk(k)
            elif isinstance(k, tuple):
                for v in k:
                    if isinstance(v, str):
                        consts.append(v)
                    elif hasattr(v, "co_consts"):
                        walk(v)
    walk(src)
    consts_blob = "\n".join(consts)
    check("源码含 [表格 标记", "[表格" in consts_blob)
    check("源码含 table_count 字段", "table_count" in consts_blob)

    print("\n== 2. 真 docx 表格：行列保留 + 不重复 ==")
    body = (
        _p("开头段落") +
        _table(
            _row(_cell("姓名"), _cell("部门"), _cell("工资")),
            _row(_cell("张三"), _cell("技术部"), _cell("8000")),
            _row(_cell("李四"), _cell("财务部"), _cell("9000")),
        ) +
        _p("结尾段落")
    )
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "t.docx")
        _docx(path, body)
        text, extra = dr._extract_docx(path)
        lines = [l for l in text.split("\n") if l]
        check("table_count=1", extra.get("table_count") == 1, str(extra))
        check("有 [表格 1] 标记", "[表格 1]" in lines, str(lines))
        check("表头行 Tab 分隔完整", "姓名\t部门\t工资" in lines, str(lines))
        check("张三行 Tab 分隔完整", "张三\t技术部\t8000" in lines, str(lines))
        check("李四行 Tab 分隔完整", "李四\t财务部\t9000" in lines, str(lines))
        check("表格内容不重复抓成独立段落（无裸 姓名 行）", "姓名" not in [l.strip() for l in lines], str(lines))
        check("开头段落保留", "开头段落" in lines, str(lines))
        check("结尾段落保留", "结尾段落" in lines, str(lines))
        check("文档顺序正确（开头在表格前，结尾在表格后）",
              lines.index("开头段落") < lines.index("[表格 1]") < lines.index("结尾段落"), str(lines))

        print("\n== 3. 单元格内多段落 + 空单元格 ==")
        body2 = _table(
            _row(_cell("A", _p("B")), _cell("")),
            _row(_cell("C"), _cell("D")),
        )
        path2 = os.path.join(td, "t2.docx")
        _docx(path2, body2)
        text2, extra2 = dr._extract_docx(path2)
        lines2 = text2.split("\n")
        check("单元格内多段落用 / 连接", any("A / B" in l for l in lines2), str(lines2))
        check("空单元格保留为空、整行不丢", any(l.startswith("\t") or l.endswith("\t") for l in lines2), str(lines2))

        print("\n== 4. 无表格文档向后兼容 ==")
        path3 = os.path.join(td, "t3.docx")
        _docx(path3, _p("只有段落") + _p("第二行"))
        text3, extra3 = dr._extract_docx(path3)
        check("无表格不带 table_count", "table_count" not in extra3, str(extra3))
        check("纯段落仍能读", text3 == "只有段落\n第二行", repr(text3))

    print("\n== 5. 提示词表格呈现指引 ==")
    pblob = ""
    for c in prompts.__dict__.values():
        if isinstance(c, str):
            pblob += c
        elif isinstance(c, (list, tuple)):
            pblob += " ".join(x for x in c if isinstance(x, str))
    check("read_document 指引含表格按行列理解", "表格" in pblob and "行列" in pblob)

    passed = sum(1 for _, ok, _ in checks if ok)
    print("\n" + "=" * 60)
    print(f"结果：{passed}/{len(checks)} 通过")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
