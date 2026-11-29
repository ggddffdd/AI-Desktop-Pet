"""托盘「撤销上一步」的确认文案（纯函数，便于测试）。

v0.55.x（自检 B6）：此前 main.py 只给 create_text_file / toggle_startup 生成文案，
文件引擎与办公引擎早已实现的撤销（追加/覆盖/建目录/复制/移动/写表格/写文档）
在托盘里一律显示「暂不支持撤销」。这里补齐，并且只在撤销所需信息齐全时才给文案，
信息不全返回 None，由调用方提示不支持，绝不弹出一个注定失败的确认框。
"""


def _backup_of(value):
    result = value.get("result")
    return result.get("backup") if isinstance(result, dict) else None


def undo_prompt(name, value):
    """按能力名生成撤销确认文案；返回 (标题, 正文)，不支持或信息不全返回 None。"""
    if not isinstance(value, dict):
        return None
    if name == "create_text_file":
        return (
            "撤销创建文件",
            f"将删除刚才创建的文件：\n\n{value.get('path', '')}\n\n"
            "只删除内容未被修改的文件。",
        )
    if name in {"create_docx", "create_xlsx", "create_pptx", "create_pdf"}:
        # v0.84.0：新建文档撤销 = 移入回收站（可捡回），缺路径不弹注定失败的框。
        path = value.get("path") or (value.get("result") or {}).get("path")
        if not path:
            return None
        return (
            "撤销新建文档",
            f"将把刚才新建的文档移入回收站：\n\n{path}\n\n"
            "回收站里可以找回；之后在这个文件里做的修改会一并丢弃。",
        )
    if name == "toggle_startup":
        return (
            "撤销禁用开机自启",
            f"将恢复刚才禁用的启动项：\n\n{value.get('name', '')}\n\n"
            "按原命令和类型写回当前用户的启动清单。",
        )
    if name == "set_volume":
        # v0.79.0：旧音量经 undo_receipt 存进 value["result"]["backup"]，
        # 缺这个凭据就不能撤销——绝不猜一个「大约 50%」去改用户系统。
        backup = _backup_of(value)
        if backup is None:
            return None
        return (
            "撤销音量调整",
            f"将把系统音量恢复到调整前的 {backup}%。",
        )
    if name in {"append_text_file", "overwrite_text_file", "xlsx_write_cells", "docx_write_text"}:
        path = value.get("path")
        if not path or not _backup_of(value):
            return None
        what = {
            "append_text_file": "追加内容",
            "overwrite_text_file": "覆盖内容",
            "xlsx_write_cells": "表格写入",
            "docx_write_text": "文档写入",
        }[name]
        return (
            f"撤销{what}",
            f"将用写入前的备份恢复文件：\n\n{path}\n\n"
            "写入之后你在这个文件里做的其他修改也会一起被还原。",
        )
    if name == "make_dir":
        if not value.get("path"):
            return None
        return (
            "撤销创建文件夹",
            f"将删除刚才创建的文件夹：\n\n{value['path']}\n\n只删除仍为空的文件夹。",
        )
    if name == "copy_file":
        if not value.get("dst"):
            return None
        return (
            "撤销复制",
            f"将把复制出的副本移入回收站：\n\n{value['dst']}\n\n源文件不受影响。",
        )
    if name == "move_path":
        src, dst = value.get("src"), value.get("dst")
        if not src or not dst:
            return None
        return (
            "撤销移动",
            f"将把它移回原位置：\n\n{dst}\n→ {src}\n\n原位置已有同名项目时会拒绝。",
        )
    return None
