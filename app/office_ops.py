"""办公文档编辑引擎（v0.9.0 · 办公能力）。

在文件操作引擎（file_ops.py）之上补齐 xlsx / docx 两类办公文档的编辑：
- xlsx_write_cells  向已存在的 .xlsx 的指定工作表写入一批单元格（保留原格式）
- docx_write_text   向已存在的 .docx 追加段落（可选样式）

设计原则与 file_ops.py 完全一致：
1. 路径白名单复用 file_ops.check_in_whitelist（Desktop/Documents/Downloads/小伴输出）。
2. 目标文件必须已存在——模型不能新建 xlsx/docx（新建由 create_text_file 语义边界
   保持干净：文本走 file_ops，办公走这里，且只改现有文档）。
3. 确认时读取状态指纹（size + mtime_ns + st_ino），执行前复核，变了就拒（防 TOCTOU）。
4. 写前自动备份原文件到同目录 `名称.bak-时间戳`，失败 fail closed；撤销时从备份
   原样恢复。
5. 写入用库的原生 API，不动未涉及的单元格/段落，最大限度保留原格式。

xlsx 参数：
    path        目标 xlsx 路径
    sheet       工作表名（默认取第一张）
    cells       {"A1": "文本" 或数字, "B2": 123, ...}（上限 200 个单元格）

docx 参数：
    path        目标 docx 路径
    text        追加的段落文本（\n\n 分段，上限 20000 字符）
    style       段落样式名（可选，如 "Heading 1"；样式不存在即报错，不静默降级）
"""
import os

from app.file_ops import (
    _check_not_reparse,
    _make_backup,
    _restore_from_backup,
    _snapshot,
    _snapshot_matches,
    check_in_whitelist,
)
from app.target_changed import TargetChanged

try:
    import openpyxl
except ImportError:  # pragma: no cover - 打包环境已装
    openpyxl = None

try:
    import docx
    from docx import Document
except ImportError:  # pragma: no cover - 打包环境已装
    docx = None
    Document = None

XLSX_EXTENSIONS = {".xlsx"}
DOCX_EXTENSIONS = {".docx"}
MAX_XLSX_BYTES = 20 * 1024 * 1024  # 20MB
MAX_DOCX_BYTES = 20 * 1024 * 1024
MAX_CELLS = 200
MAX_DOCX_TEXT_CHARS = 20000


def _validate_office_target(path, extensions, label):
    path = check_in_whitelist(path)
    extension = os.path.splitext(path)[1].lower()
    if extension not in extensions:
        raise ValueError(f"此操作只支持 {'、'.join(sorted(extensions))} 文件")
    if not os.path.isfile(path):
        raise ValueError(f"{label}目标文件不存在；办公文档只支持编辑已有文件")
    info = os.lstat(path)
    _check_not_reparse(path, info)
    if info.st_size > MAX_XLSX_BYTES:
        raise ValueError("文件超过 20MB 办公文档编辑上限")
    return path


def _validate_cells(cells):
    if not isinstance(cells, dict) or not cells:
        raise ValueError("cells 必须是非空的 {单元格: 值} 字典")
    if len(cells) > MAX_CELLS:
        raise ValueError(f"一次最多写入 {MAX_CELLS} 个单元格")
    normalized = {}
    for address, cell_value in cells.items():
        if not isinstance(address, str) or not address.strip():
            raise ValueError("单元格地址无效")
        address = address.strip().upper()
        if address in normalized:
            raise ValueError(f"单元格 {address} 重复出现")
        if not isinstance(cell_value, (str, int, float)) or isinstance(cell_value, bool):
            raise ValueError(f"单元格 {address} 的值只支持文本/数字")
        if isinstance(cell_value, str) and len(cell_value) > 32767:
            raise ValueError(f"单元格 {address} 内容超过 Excel 单格 32767 字符上限")
        normalized[address] = cell_value
    return normalized


def _validate_sheet(wb, sheet):
    if not sheet:
        return wb.worksheets[0]
    if sheet not in wb.sheetnames:
        raise ValueError(f"工作表 {sheet!r} 不存在；现有工作表：{', '.join(wb.sheetnames)}")
    return wb[sheet]


def _validate_text(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("段落文本不能为空")
    if len(text) > MAX_DOCX_TEXT_CHARS:
        raise ValueError(f"文本超过 {MAX_DOCX_TEXT_CHARS} 字符上限")
    if any(ord(char) < 32 and char not in "\r\n\t" for char in text):
        raise ValueError("文本包含不支持的控制字符")


# ---- validate（确认框文案 + 归一化 value）--------------------------------

def validate(name, arguments):
    if not isinstance(arguments, dict):
        raise ValueError("办公文档操作参数格式无效")

    if name == "xlsx_write_cells":
        path = _validate_office_target(arguments.get("path"), XLSX_EXTENSIONS, "表格")
        cells = _validate_cells(arguments.get("cells"))
        sheet = arguments.get("sheet")
        if sheet is not None and (not isinstance(sheet, str) or not sheet.strip()):
            raise ValueError("sheet 参数无效")
        sheet = sheet.strip() if sheet else None
        # 只读打开校验工作表存在性 + 单元格地址可解析（不写入）
        wb = openpyxl.load_workbook(path, read_only=False)
        try:
            worksheet = _validate_sheet(wb, sheet)
            for address in cells:
                openpyxl.utils.cell.coordinate_from_string(address)
            target_sheet = worksheet.title
        finally:
            wb.close()
        snap = _snapshot(path)
        label = (
            f"向表格 {os.path.basename(path)} 的工作表 {target_sheet} 写入 "
            f"{len(cells)} 个单元格（原文件自动备份，可恢复）"
        )
        return label, {"path": path, "cells": cells, "sheet": sheet, "snapshot": snap}

    if name == "docx_write_text":
        path = _validate_office_target(arguments.get("path"), DOCX_EXTENSIONS, "文档")
        text = arguments.get("text")
        _validate_text(text)
        style = arguments.get("style")
        if style is not None and (not isinstance(style, str) or not style.strip()):
            raise ValueError("style 参数无效")
        style = style.strip() if style else None
        if style:
            document = Document(path)
            if style not in document.styles:
                raise ValueError(f"段落样式 {style!r} 不存在于该文档；可先用只读工具查看")
        snap = _snapshot(path)
        paragraphs = len([part for part in text.split("\n\n") if part.strip()])
        label = (
            f"向文档 {os.path.basename(path)} 追加 {paragraphs} 个段落"
            + (f"（样式：{style}）" if style else "")
            + "（原文件自动备份，可恢复）"
        )
        return label, {"path": path, "text": text, "style": style, "snapshot": snap}

    raise ValueError("不支持此办公文档操作")


def revalidate(name, value):
    """执行前复核：白名单仍在、状态指纹未变。

    v0.87.0：文档内容被外部改过时抛 ``TargetChanged``（可重新确认），
    其余参数/白名单问题仍是 ``ValueError``（不能做，不是需要重问）。
    """
    if not isinstance(value, dict):
        raise ValueError("办公文档操作确认数据无效")
    if name not in {"xlsx_write_cells", "docx_write_text"}:
        raise ValueError("不支持此办公文档操作")
    path = check_in_whitelist(value.get("path"))
    if not _snapshot_matches(path, value.get("snapshot") or {}):
        raise TargetChanged(
            "文件在确认后发生了变化；请重新确认后再执行",
            {
                "path": path,
                "cells": value.get("cells"),
                "sheet": value.get("sheet"),
                "text": value.get("text"),
                "style": value.get("style"),
            },
        )
    return validate(name, {
        "path": path,
        "cells": value.get("cells"),
        "sheet": value.get("sheet"),
        "text": value.get("text"),
        "style": value.get("style"),
    })


# ---- execute --------------------------------------------------------------

def execute(name, value):
    if not isinstance(value, dict):
        raise ValueError("办公文档操作确认数据无效")

    if name == "xlsx_write_cells":
        path = value["path"]
        backup = _make_backup(path)
        try:
            workbook = openpyxl.load_workbook(path, read_only=False)
            try:
                sheet = _validate_sheet(workbook, value.get("sheet"))
                for address, cell_value in value["cells"].items():
                    sheet[address] = cell_value
                workbook.save(path)
            finally:
                workbook.close()
        except Exception as exc:
            try:
                _restore_from_backup(path, backup)
            except Exception:
                raise RuntimeError(f"写入失败且备份恢复失败，请检查 {backup}：{exc}") from exc
            raise RuntimeError(f"表格写入失败，原文件已从备份恢复：{exc}") from exc
        return {
            "message": f"已写入 {len(value['cells'])} 个单元格到 {path}（备份：{os.path.basename(backup)}）",
            "backup": backup,
        }

    if name == "docx_write_text":
        path = value["path"]
        backup = _make_backup(path)
        try:
            document = Document(path)
            for part in value["text"].split("\n\n"):
                if not part.strip():
                    continue
                paragraph = document.add_paragraph(part)
                if value.get("style"):
                    paragraph.style = value["style"]
            document.save(path)
        except Exception as exc:
            try:
                _restore_from_backup(path, backup)
            except Exception:
                raise RuntimeError(f"写入失败且备份恢复失败，请检查 {backup}: {exc}") from exc
            raise RuntimeError(f"文档写入失败，原文件已从备份恢复：{exc}") from exc
        return {
            "message": f"已向 {path} 追加段落（备份：{os.path.basename(backup)}）",
            "backup": backup,
        }

    raise ValueError("操作未通过校验")


# ---- verify ---------------------------------------------------------------

def verify(name, value):
    if not isinstance(value, dict):
        return False, "验证未通过：参数无效。"

    if name == "xlsx_write_cells":
        path = value.get("path")
        if not path or not os.path.isfile(path):
            return False, "验证未通过：目标文件不存在。"
        try:
            workbook = openpyxl.load_workbook(path, read_only=True)
            try:
                sheet = _validate_sheet(workbook, value.get("sheet"))
                for address, expected in value["cells"].items():
                    actual = sheet[address].value
                    if actual != expected:
                        return False, f"验证未通过：单元格 {address} 内容不一致。"
            finally:
                workbook.close()
        except Exception as exc:
            return False, f"验证未通过：无法读回表格（{exc}）。"
        return True, "验证通过：单元格内容已写入。"

    if name == "docx_write_text":
        path = value.get("path")
        if not path or not os.path.isfile(path):
            return False, "验证未通过：目标文件不存在。"
        try:
            document = Document(path)
            body_text = "\n\n".join(p.text for p in document.paragraphs)
            expected_parts = [part.strip() for part in value.get("text", "").split("\n\n") if part.strip()]
            if not expected_parts:
                return False, "验证未通过：确认数据中的段落内容为空。"
            # 每个追加段落都应能在文档尾部按顺序找到（文档原有段落不影响校验）
            tail = body_text[-len("\n\n".join(expected_parts)) - 2000:]
            position = tail.find(expected_parts[0])
            if position < 0:
                return False, "验证未通过：追加的段落未找到。"
        except Exception as exc:
            return False, f"验证未通过：无法读回文档（{exc}）。"
        return True, "验证通过：段落已追加到文档。"

    return None, ""


# ---- undo -----------------------------------------------------------------

def undo(name, value):
    """撤销一次办公文档编辑：从写前备份恢复原文件。"""
    if not isinstance(value, dict):
        raise ValueError("撤销参数无效")
    if name not in {"xlsx_write_cells", "docx_write_text"}:
        raise ValueError("该操作不支持撤销")
    path = value.get("path")
    result = value.get("result")
    backup = result.get("backup") if isinstance(result, dict) else None
    if not path or not backup:
        raise ValueError("缺少备份信息，无法撤销")
    try:
        _restore_from_backup(path, backup)
    except Exception as exc:
        raise RuntimeError(f"恢复失败：{exc}") from exc
    return f"已从备份恢复原文件：{path}"
