# -*- coding: utf-8 -*-
"""v0.84.0 真机 E2E：真生成四类文档到「小伴输出」，真读回验证，真回收站清理。

判据逐条打印，不伪造通过。跑完不残留文件（走 document_creator.undo → 回收站）。
"""
import os
import sys

# 从 tools/ 直接启动时，确保导入的是本项目 app 而非别处的同名包
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import document_creator as dc

PASS = 0
FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {label}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f" — {detail}" if detail else ""))


def main():
    print("=== v0.84.0 真机 E2E：四格式新建 ===")
    cases = [
        ("create_docx", {"filename": "E2E_测试文档.docx", "title": "季度工作总结",
                         "paragraphs": ["本季度完成了系统升级。", "下季度计划推进自动化。"]}),
        ("create_xlsx", {"filename": "E2E_测试表格.xlsx", "sheet": "成绩单",
                         "rows": [["姓名", "科目", "分数"], ["张三", "语文", 92], ["李四", "数学", 88]]}),
        ("create_pptx", {"filename": "E2E_测试演示.pptx", "title": "项目汇报",
                         "slides": [{"title": "背景", "bullets": ["现状", "目标"]},
                                    {"title": "方案", "bullets": ["第一步", "第二步", "第三步"]}]}),
        ("create_pdf", {"filename": "E2E_测试PDF.pdf", "title": "通知",
                        "paragraphs": ["这是一份中文通知，验证宋体正常显示。", "落款：小伴。"]}),
    ]
    created = []
    for name, args in cases:
        print(f"\n[{name}] {args['filename']}")
        label, value = dc.validate(name, args)
        check("validate 返回确认文案", bool(label) and args["filename"] in label)
        ok, _ = dc.revalidate(name, value)
        check("revalidate 通过", ok)
        result = dc.execute(name, value)
        path = value["path"]
        created.append((name, value, path))
        check("落盘成功且非空", os.path.isfile(path) and result["size"] > 0, f"{result['size']} 字节")
        ok, msg = dc.verify(name, value)
        check("读回验证一致", ok, msg)

    # 真读回内容抽查
    from docx import Document
    import openpyxl
    from pptx import Presentation
    doc = Document(created[0][2])
    check("docx 标题/段落真读回", [p.text for p in doc.paragraphs][:3] == ["季度工作总结", "本季度完成了系统升级。", "下季度计划推进自动化。"])
    wb = openpyxl.load_workbook(created[1][2], read_only=True)
    rows = [[c.value for c in row] for row in wb["成绩单"].iter_rows()]
    wb.close()
    check("xlsx 数据真读回", rows == [["姓名", "科目", "分数"], ["张三", "语文", 92], ["李四", "数学", 88]])
    prs = Presentation(created[2][2])
    check("pptx 页数真读回", len(list(prs.slides)) == 3)
    with open(created[3][2], "rb") as fh:
        head = fh.read(1024)
    check("pdf 字体引用真读回", head.startswith(b"%PDF-") and b"STSong" in head)

    # 独占防覆盖（真环境）
    print("\n[独占防覆盖]")
    try:
        dc.validate("create_docx", cases[0][1])
        check("同名已存在被拒绝", False)
    except ValueError:
        check("同名已存在被拒绝", True)

    # 真回收站清理
    print("\n[回收站清理]")
    for name, value, path in created:
        value["result"] = {"path": path}
        dc.undo(name, value)
        check(f"{name} 清理后文件不在", not os.path.exists(path))

    print(f"\n=== 结果：{PASS} PASS / {FAIL} FAIL ===")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
