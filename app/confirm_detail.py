"""确认文案里的写入内容预览（v0.53.0 / B10 单一来源）。

写入类动作此前只在确认框里写路径或数量，用户点「同意」时看不到真正要
写进去的字。这里在 validate/revalidate 返回 label 后统一附加内容预览，
文件、表格、文档、派单四条路径都走同一函数，避免各引擎各写一份文案。

预览只展示、不改动作参数；长文本明确标注截断，疑似 API key / token 脱敏。
"""
import re

_MAX_FIELD_CHARS = 300
_MAX_CELL_CHARS = 48
_MAX_CELLS = 8
_MAX_DETAIL_CHARS = 900

_TOKEN_RE = re.compile(r"(sk|cpk|apk|wh|github_pat_)-[A-Za-z0-9_-]{8,}")

_TEXT_FIELD_ACTIONS = {
    "append_text_file": "content",
    "overwrite_text_file": "content",
    "create_text_file": "content",
    "docx_write_text": "text",
}
_DELEGATE_ACTIONS = frozenset({"delegate_cli", "delegate_gui"})


def compact(value, limit=_MAX_FIELD_CHARS):
    """把任意写入值压成单行预览；超长明示截断，不静默丢内容。"""
    text = str(value) if value is not None else ""
    text = _TOKEN_RE.sub(lambda match: match.group(1) + "-****(已脱敏)", text)
    lines = [
        re.sub(r"\s+", " ", line).strip()
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    ]
    preview = " ↵ ".join(lines)
    if len(preview) > limit:
        preview = preview[:limit] + f"…（共 {len(text)} 字符，已截断）"
    return preview or "（空）"


def augment_label(name, label, value):
    """给写入类动作的确认文案附加具体内容；非写入类原样返回。"""
    if not isinstance(value, dict):
        return label

    detail = ""
    field = _TEXT_FIELD_ACTIONS.get(name)
    if field and field in value:
        detail = f"写入内容：{compact(value[field])}"
    elif name == "xlsx_write_cells" and isinstance(value.get("cells"), dict):
        cells = value["cells"]
        parts = [
            f"{address}={compact(cell_value, _MAX_CELL_CHARS)}"
            for address, cell_value in list(cells.items())[:_MAX_CELLS]
        ]
        detail = "写入单元格：" + "，".join(parts)
        if len(cells) > _MAX_CELLS:
            detail += f"…等共 {len(cells)} 格"
    elif name in ("create_docx", "create_pdf"):
        paragraphs = value.get("paragraphs") or []
        preview = compact(" ↵ ".join(paragraphs[:3]))
        detail = f"标题：{compact(value.get('title'))}\n正文预览：{preview}"
        if len(paragraphs) > 3:
            detail += f"…等共 {len(paragraphs)} 段"
    elif name == "create_xlsx":
        rows = value.get("rows") or []
        parts = [" | ".join(str(cell) for cell in row) for row in rows[:3]]
        detail = "数据预览：" + " ↵ ".join(compact(part) for part in parts)
        if len(rows) > 3:
            detail += f"…等共 {len(rows)} 行"
    elif name == "create_pptx":
        slides = value.get("slides") or []
        parts = [
            f"{item.get('title')}: {'、'.join(str(b) for b in item.get('bullets', [])[:2])}"
            for item in slides[:3] if isinstance(item, dict)
        ]
        detail = f"封面：{compact(value.get('title'))}\n页预览：" + " ↵ ".join(compact(part) for part in parts)
        if len(slides) > 3:
            detail += f"…等共 {len(slides)} 页"
    elif name in _DELEGATE_ACTIONS and str(value.get("task") or "").strip():
        detail = f"任务内容：{compact(value['task'])}"

    if not detail:
        return label
    if len(detail) > _MAX_DETAIL_CHARS:
        detail = detail[:_MAX_DETAIL_CHARS] + "…（已截断）"
    return f"{label}\n{detail}"
