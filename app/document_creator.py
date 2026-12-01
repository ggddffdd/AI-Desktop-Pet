"""办公文档创建引擎（v0.84.0 · 从零新建四类文档）。

在办公编辑引擎（office_ops.py，只改已存在文件）之上补齐「从零新建」：
- create_docx   标题 + 若干正文段落 → .docx
- create_xlsx   工作表 + 表头 + 数据行 → .xlsx
- create_pptx   每页标题 + 要点列表 → .pptx
- create_pdf    标题 + 正文段落 → .pdf（reportlab 内置 STSong-Light 宋体）

设计原则（对齐 file_ops.py / create_text_file）：
1. 位置语义复用 create_text_file：location = output（小伴输出，默认）/ desktop（桌面）。
   模型只能在这两处新建，绝不接任意路径。
2. 独占创建：目标同名文件已存在即拒绝，绝不覆盖；落盘用 'xb' 先占名，
   库写入失败则清理半成品（fail closed）。
3. 撤销 = 新建文件移入回收站（send2trash），不留垃圾、不谎报。
4. 内容参数全部有上限、拒控制字符；PDF 文本经 XML 转义防注入。
5. 五段式 validate / revalidate / execute / verify / undo，与现有动作引擎同构。

依赖：python-docx / openpyxl / python-pptx / reportlab（均已在系统 Python312
与打包 spec 中，reportlab 与 lxml 已在 hiddenimports）。
"""
import os
import re

from app.file_ops import _check_not_reparse, check_in_whitelist

try:
    import openpyxl
except ImportError:  # pragma: no cover - 打包环境已装
    openpyxl = None
try:
    from docx import Document
except ImportError:  # pragma: no cover - 打包环境已装
    Document = None
try:
    from pptx import Presentation
except ImportError:  # pragma: no cover - 打包环境已装
    Presentation = None
try:
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    from xml.sax.saxutils import escape
except ImportError:  # pragma: no cover - 打包环境已装
    pdfmetrics = None

# location → 中文显示名（与 actions._CREATE_LOCATIONS 对齐）
_CREATE_LOCATIONS = {"output": "小伴输出", "desktop": "桌面"}
# 每格式只允许的扩展名
_EXTENSIONS = {
    "create_docx": ".docx",
    "create_xlsx": ".xlsx",
    "create_pptx": ".pptx",
    "create_pdf": ".pdf",
}
_SUPPORTED = frozenset(_EXTENSIONS)

MAX_FILENAME_CHARS = 100
MAX_TITLE_CHARS = 200
MAX_PARAGRAPHS = 200
MAX_PARAGRAPH_CHARS = 5000
MAX_TOTAL_TEXT_CHARS = 50000
MAX_SHEET_CHARS = 80
MAX_TABLE_ROWS = 1000
MAX_TABLE_COLS = 40
MAX_CELL_CHARS = 500
MAX_SLIDES = 100
MAX_BULLETS_PER_SLIDE = 20
MAX_BULLET_CHARS = 500
MAX_FILE_BYTES_HINT = 20 * 1024 * 1024

_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _create_folder(location):
    """与 actions._create_folder 同源：output→文档\\小伴输出，desktop→桌面。"""
    from . import file_ops as _fo
    if location == "desktop":
        root = _fo.whitelist_roots()[0]  # whitelist_roots 第一项即真实桌面
        return root
    return _fo.output_folder()


def _validate_filename(filename, extension):
    if not isinstance(filename, str) or not 1 <= len(filename) <= MAX_FILENAME_CHARS:
        raise ValueError(f"文件名必须为 1 到 {MAX_FILENAME_CHARS} 个字符")
    if filename in {".", ".."} or filename.endswith((".", " ")) or re.search(r'[<>:"/\\|?*\x00-\x1f]', filename):
        raise ValueError("文件名包含不允许的路径或控制字符")
    stem, ext = os.path.splitext(filename)
    if not stem or ext.lower() != extension:
        raise ValueError(f"只允许创建 {extension} 文件")
    if stem.rstrip(" .").upper() in _WINDOWS_RESERVED:
        raise ValueError("该文件名是 Windows 保留名称")
    return filename


def _validate_location(location):
    location = location or "output"
    if location not in _CREATE_LOCATIONS:
        raise ValueError("location 只能是 output（小伴输出）或 desktop（桌面）")
    return location


def _validate_text(value, label, max_chars):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}不能为空")
    if len(value) > max_chars:
        raise ValueError(f"{label}超过 {max_chars} 字符上限")
    if any(ord(char) < 32 and char not in "\r\n\t" for char in value):
        raise ValueError(f"{label}包含不支持的控制字符")
    return value


def _validate_paragraphs(paragraphs):
    if not isinstance(paragraphs, list) or not paragraphs or len(paragraphs) > MAX_PARAGRAPHS:
        raise ValueError(f"paragraphs 必须是 1 到 {MAX_PARAGRAPHS} 段的数组")
    total = 0
    out = []
    for part in paragraphs:
        text = _validate_text(part, "正文段落", MAX_PARAGRAPH_CHARS)
        total += len(text)
        if total > MAX_TOTAL_TEXT_CHARS:
            raise ValueError(f"正文总字数超过 {MAX_TOTAL_TEXT_CHARS} 字符上限")
        out.append(text)
    return out


def _validate_table(rows):
    if not isinstance(rows, list) or not rows or len(rows) > MAX_TABLE_ROWS:
        raise ValueError(f"rows 必须是 1 到 {MAX_TABLE_ROWS} 行的数组")
    width = None
    out = []
    for row in rows:
        if not isinstance(row, list) or not row:
            raise ValueError("每一行必须是非空数组")
        if len(row) > MAX_TABLE_COLS:
            raise ValueError(f"一行最多 {MAX_TABLE_COLS} 列")
        if width is None:
            width = len(row)
        elif len(row) != width:
            raise ValueError("各行列数必须一致")
        cells = []
        for cell in row:
            if isinstance(cell, bool) or not isinstance(cell, (str, int, float)):
                raise ValueError("单元格只支持文本或数字")
            if isinstance(cell, str):
                cell = _validate_text(cell, "单元格", MAX_CELL_CHARS)
            cells.append(cell)
        out.append(cells)
    return out


def _validate_slides(slides):
    if not isinstance(slides, list) or not slides or len(slides) > MAX_SLIDES:
        raise ValueError(f"slides 必须是 1 到 {MAX_SLIDES} 页的数组")
    out = []
    for slide in slides:
        if not isinstance(slide, dict):
            raise ValueError("每一页必须是 {title, bullets} 对象")
        title = _validate_text(slide.get("title"), "幻灯片标题", MAX_TITLE_CHARS)
        bullets = slide.get("bullets")
        if not isinstance(bullets, list) or not bullets or len(bullets) > MAX_BULLETS_PER_SLIDE:
            raise ValueError(f"每页要点必须是 1 到 {MAX_BULLETS_PER_SLIDE} 条的数组")
        clean_bullets = [_validate_text(b, "要点", MAX_BULLET_CHARS) for b in bullets]
        out.append({"title": title, "bullets": clean_bullets})
    return out


def _resolve_target(name, arguments):
    """统一校验并返回 (path, location, display)。目标必须尚不存在。"""
    if not isinstance(arguments, dict):
        raise ValueError("文档创建参数格式无效")
    extension = _EXTENSIONS[name]
    filename = _validate_filename(arguments.get("filename"), extension)
    location = _validate_location(arguments.get("location"))
    folder = _create_folder(location)
    path = check_in_whitelist(os.path.join(folder, filename))
    # 父目录若已存在且是重解析点，拒绝写入
    parent = os.path.dirname(path)
    if os.path.isdir(parent):
        _check_not_reparse(parent)
    if os.path.lexists(path):
        raise ValueError("同名文件已存在；为防止覆盖，请换一个文件名或位置")
    return path, location, f"{_CREATE_LOCATIONS[location]}\\{filename}"


def validate(name, arguments):
    """确认框文案 + 归一化 value；只读校验，绝不落盘。"""
    if name not in _SUPPORTED:
        raise ValueError("不支持此文档创建操作")
    path, location, display = _resolve_target(name, arguments)
    if name in ("create_docx", "create_pdf"):
        title = _validate_text(arguments.get("title"), "标题", MAX_TITLE_CHARS)
        paragraphs = _validate_paragraphs(arguments.get("paragraphs"))
        value = {"path": path, "location": location, "title": title, "paragraphs": paragraphs}
        label = f"新建文档 {display}（标题：{title}，{len(paragraphs)} 段）"
        if name == "create_pdf":
            label = f"新建 PDF {display}（标题：{title}，{len(paragraphs)} 段）"
    elif name == "create_xlsx":
        sheet = arguments.get("sheet")
        if sheet is not None:
            sheet = _validate_text(sheet, "工作表名", MAX_SHEET_CHARS)
            if any(ch in sheet for ch in "\\/?*[]:"):
                raise ValueError("工作表名包含不允许的字符")
        rows = _validate_table(arguments.get("rows"))
        value = {"path": path, "location": location, "sheet": sheet or "Sheet1", "rows": rows}
        label = f"新建表格 {display}（工作表 {value['sheet']}，{len(rows)} 行）"
    else:  # create_pptx
        title = _validate_text(arguments.get("title"), "演示标题", MAX_TITLE_CHARS)
        slides = _validate_slides(arguments.get("slides"))
        value = {"path": path, "location": location, "title": title, "slides": slides}
        label = f"新建演示文稿 {display}（封面：{title}，共 {len(slides)} 页）"
    return label, value


def revalidate(name, value):
    """执行前复核：路径仍在白名单、同名文件仍未出现。"""
    if not isinstance(value, dict) or name not in _SUPPORTED:
        raise ValueError("文档创建确认数据无效")
    path = check_in_whitelist(value.get("path"))
    if os.path.lexists(path):
        raise ValueError("同名文件在确认后出现，未覆盖；请换个文件名再试")
    parent = os.path.dirname(path)
    if os.path.isdir(parent):
        _check_not_reparse(parent)
    return True, "复核通过"


def _write_docx(path, value):
    document = Document()
    document.add_heading(value["title"], 0)
    for paragraph in value["paragraphs"]:
        document.add_paragraph(paragraph)
    document.save(path)


def _write_xlsx(path, value):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = value["sheet"]
    for row in value["rows"]:
        sheet.append(row)
    workbook.save(path)


def _write_pptx(path, value):
    presentation = Presentation()
    # 第 1 页用标题版式做封面，其余用「标题 + 内容」版式
    cover = presentation.slides.add_slide(presentation.slide_layouts[0])
    cover.shapes.title.text = value["title"]
    if len(cover.placeholders) > 1:
        cover.placeholders[1].text = ""
    for item in value["slides"]:
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = item["title"]
        body = slide.placeholders[1].text_frame
        body.text = item["bullets"][0]
        for bullet in item["bullets"][1:]:
            body.add_paragraph().text = bullet
    presentation.save(path)


def _write_pdf(path, value):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    title_style = ParagraphStyle(
        "doc_title", fontName="STSong-Light", fontSize=18, leading=26,
        spaceAfter=12, alignment=TA_LEFT,
    )
    body_style = ParagraphStyle(
        "doc_body", fontName="STSong-Light", fontSize=11, leading=18, alignment=TA_LEFT,
    )
    document = SimpleDocTemplate(path, pagesize=A4)
    story = [Paragraph(escape(value["title"]), title_style)]
    for paragraph in value["paragraphs"]:
        # 单段内 \n 转 <br/> 以保留换行；escape 先做，防 XML 注入
        story.append(Paragraph(escape(paragraph).replace("\n", "<br/>"), body_style))
        story.append(Spacer(1, 8))
    document.build(story)


_WRITERS = {
    "create_docx": _write_docx,
    "create_xlsx": _write_xlsx,
    "create_pptx": _write_pptx,
    "create_pdf": _write_pdf,
}


def execute(name, value):
    """独占占名 → 库写入 → 失败清理半成品（fail closed）。"""
    if not isinstance(value, dict) or name not in _SUPPORTED:
        raise ValueError("文档创建确认数据无效")
    path = check_in_whitelist(value["path"])
    if os.path.lexists(path):
        raise ValueError("同名文件已存在，未覆盖")
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    # 'xb' 独占占名：确认后到执行间若有别人抢先建同名文件，这里直接失败
    try:
        handle = open(path, "xb")
    except FileExistsError as exc:
        raise RuntimeError("同名文件刚刚出现，未覆盖；请换一个文件名再试") from exc
    handle.close()
    try:
        _WRITERS[name](path, value)
    except Exception as exc:
        # 写入失败：删掉半成品，绝不留下损坏文件冒充成功
        try:
            if os.path.lexists(path):
                os.remove(path)
        except OSError:
            pass
        raise RuntimeError(f"文档创建失败，已清理未完成文件：{exc}") from exc
    size = os.path.getsize(path)
    if size == 0:
        os.remove(path)
        raise RuntimeError("文档创建失败：生成的文件为空，已清理")
    if size > MAX_FILE_BYTES_HINT:
        os.remove(path)
        raise RuntimeError("文档创建失败：生成文件超过 20MB 上限，已清理")
    return {"message": f"已创建 {os.path.basename(path)}（{size} 字节）", "path": path, "size": size}


def verify(name, value):
    """读回验证：真实打开生成的文件，确认内容与确认数据一致。"""
    if not isinstance(value, dict) or name not in _SUPPORTED:
        return False, "验证未通过：参数无效。"
    path = value.get("path")
    if not path or not os.path.isfile(path):
        return False, "验证未通过：目标文件不存在。"
    try:
        if name == "create_docx":
            document = Document(path)
            texts = [p.text for p in document.paragraphs]
            if not texts or texts[0] != value["title"]:
                return False, "验证未通过：文档标题不一致。"
            expected = value["paragraphs"]
            if [t for t in texts[1:] if t] != expected:
                return False, "验证未通过：正文段落不一致。"
        elif name == "create_xlsx":
            workbook = openpyxl.load_workbook(path, read_only=True)
            try:
                sheet = workbook[value["sheet"]]
                rows = [[c.value for c in row] for row in sheet.iter_rows()]
                if rows != [list(r) for r in value["rows"]]:
                    return False, "验证未通过：表格数据不一致。"
            finally:
                workbook.close()
        elif name == "create_pptx":
            presentation = Presentation(path)
            slides = list(presentation.slides)
            if len(slides) != len(value["slides"]) + 1:
                return False, "验证未通过：幻灯片页数不一致。"
            if slides[0].shapes.title.text != value["title"]:
                return False, "验证未通过：封面标题不一致。"
            for index, item in enumerate(value["slides"], start=1):
                if slides[index].shapes.title.text != item["title"]:
                    return False, f"验证未通过：第 {index + 1} 页标题不一致。"
        elif name == "create_pdf":
            with open(path, "rb") as handle:
                head = handle.read(1024)
            if not head.startswith(b"%PDF-"):
                return False, "验证未通过：不是有效的 PDF 文件。"
            if b"STSong" not in head:
                return False, "验证未通过：PDF 缺少中文宋体字体引用。"
    except Exception as exc:
        return False, f"验证未通过：无法读回文件（{exc}）。"
    return True, "验证通过：文件内容与确认数据一致。"


def undo(name, value):
    """撤销新建：把新建文件移入回收站（可捡回，不谎报）。

    v0.92.0 修复：这里原来只检查路径在白名单且文件存在，没有像
    actions.create_text_file 的撤销那样做重解析点/符号链接拦截和"内容未被
    篡改"校验——"撤销上次操作"在托盘/右键菜单里是持续可用的，不是创建后
    立即弹出的一次性选项，用户可能在创建文档之后、点撤销之前的任意时间
    打开过这个文件并编辑保存了有价值的新内容，或者该路径被替换成了指向
    别处的符号链接/联接点；此时如果仍无条件送进回收站，就会丢失用户的
    新内容或误删别处文件。这里补齐两道闸门，和 create_text_file 对等。
    """
    if not isinstance(value, dict) or name not in _SUPPORTED:
        raise ValueError("撤销参数无效")
    result = value.get("result")
    path = result.get("path") if isinstance(result, dict) else value.get("path")
    if not path:
        raise ValueError("缺少文件路径，无法撤销")
    path = check_in_whitelist(path)
    if not os.path.lexists(path):
        raise ValueError("文件已不存在，无需撤销")
    # 闸门一：拒绝链接/重解析点——复用 file_ops 里已验证过的同一个检查函数，
    # 和 validate/revalidate/execute 三处对父目录做的检查是同一条逻辑，这里
    # 检查的是文件本身。
    _check_not_reparse(path)
    # 闸门二：内容未被篡改——复用 verify() 的"按格式读回比对"逻辑；用户在
    # 创建之后、撤销之前编辑过这个文件，就拒绝撤销以保护后续修改，不无条件
    # 送回收站。verify() 需要完整的确认数据（title/paragraphs/rows/... 等），
    # 但 path 字段必须用上面白名单校验后的这个 path——不能让 verify 读到
    # value 顶层可能不一致的旧 path，确保"校验的文件"和"真正撤销的文件"
    # 绝对是同一个，不留校验目标和操作目标不一致的空子。
    verify_value = dict(value)
    verify_value["path"] = path
    ok, message = verify(name, verify_value)
    if not ok:
        raise ValueError(f"文件内容已变化，拒绝撤销以保护后续修改（{message}）")
    import send2trash  # 延迟导入：打包已显式收录

    send2trash.send2trash(path)
    return f"已将新建文件移入回收站：{path}"
