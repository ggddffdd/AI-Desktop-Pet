"""Small, local-only OCR bridge for document reading.

Preferred backend is the OCR engine shipped with Windows (``winsdk``).  It
requires no external executable and keeps image pixels on the machine.  If the
Windows engine is unavailable, pytesseract is used only when both the Python
package and the tesseract executable exist.  A missing backend is reported to
the caller; it is never silently replaced by a cloud request.
"""
import asyncio
import io
import os
import shutil

from PIL import Image, ImageOps

MAX_IMAGE_PIXELS = 24_000_000
MAX_OCR_CHARS = 30000


class OcrError(ValueError):
    """A user-facing OCR availability or extraction error."""


def _windows_engine(language=None):
    from winsdk.windows.globalization import Language
    from winsdk.windows.media.ocr import OcrEngine

    if language:
        return OcrEngine.try_create_from_language(Language(str(language)))
    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        engine = OcrEngine.try_create_from_language(Language("zh-Hans"))
    return engine


def _tesseract_command():
    command = os.environ.get("TESSERACT_CMD") or shutil.which("tesseract")
    if command and os.path.isfile(command):
        return command
    return None


def available():
    """Return a short backend name, or ``None`` when no OCR backend is usable."""
    try:
        if _windows_engine() is not None:
            return "windows"
    except Exception:
        pass
    if _tesseract_command():
        try:
            import pytesseract  # noqa: F401
            return "tesseract"
        except ImportError:
            pass
    return None


def _prepare_image(data):
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception:
        raise OcrError("图片无法解码")
    try:
        image = ImageOps.exif_transpose(image)
    except Exception:
        pass
    if image.width <= 0 or image.height <= 0:
        raise OcrError("图片尺寸无效")
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise OcrError("图片像素超过 OCR 上限")
    image = image.convert("RGB")
    # Keep OCR bounded without throwing away small text.  Windows OCR works
    # well around 2000-2400 px for a full page.
    if max(image.size) > 2400:
        ratio = 2400.0 / max(image.size)
        image = image.resize(
            (max(1, int(image.width * ratio)), max(1, int(image.height * ratio))),
            Image.LANCZOS,
        )
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


async def _windows_recognize(png_bytes, language=None):
    from winsdk.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat
    from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png_bytes)
    await writer.store_async()
    await writer.flush_async()
    writer.detach_stream()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async(
        BitmapPixelFormat.BGRA8, BitmapAlphaMode.PREMULTIPLIED
    )
    engine = _windows_engine(language)
    if engine is None:
        raise OcrError("Windows OCR 没有可用语言包")
    result = await engine.recognize_async(bitmap)
    lines = [line.text.strip() for line in result.lines if line.text and line.text.strip()]
    return "\n".join(lines), engine.recognizer_language.language_tag


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # A caller should not normally be inside an event loop, but do not break
    # synchronous document reading if it happens.
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _recognize_windows(png_bytes, language=None):
    text, language_tag = _run_async(_windows_recognize(png_bytes, language))
    return {
        "text": text,
        "engine": "windows",
        "language": language_tag,
    }


def _recognize_tesseract(png_bytes):
    command = _tesseract_command()
    if not command:
        raise OcrError("本机没有可用的 OCR 引擎")
    try:
        import pytesseract
    except ImportError:
        raise OcrError("本机没有可用的 OCR 引擎")
    pytesseract.pytesseract.tesseract_cmd = command
    image = Image.open(io.BytesIO(png_bytes))
    try:
        text = pytesseract.image_to_string(image, lang="chi_sim+eng", config="--psm 6")
    except Exception as exc:
        raise OcrError("Tesseract OCR 识别失败：%s" % exc)
    return {
        "text": text,
        "engine": "tesseract",
        "language": "chi_sim+eng",
    }


def recognize_image_bytes(data, language=None):
    """OCR one in-memory image and return text plus backend metadata."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise OcrError("图片内容为空")
    png_bytes = _prepare_image(bytes(data))
    backend = available()
    if backend == "windows":
        try:
            result = _recognize_windows(png_bytes, language)
            result["text"] = (result.get("text") or "").strip()[:MAX_OCR_CHARS]
            return result
        except OcrError:
            raise
        except Exception as exc:
            raise OcrError("Windows OCR 识别失败：%s" % exc)
    if backend == "tesseract":
        result = _recognize_tesseract(png_bytes)
        result["text"] = (result.get("text") or "").strip()[:MAX_OCR_CHARS]
        return result
    raise OcrError("本机没有可用的 OCR 引擎；扫描件和图片未读取")


def recognize_image_file(path, language=None):
    try:
        with open(path, "rb") as f:
            data = f.read(32 * 1024 * 1024 + 1)
    except OSError:
        raise OcrError("读取图片失败")
    if len(data) > 32 * 1024 * 1024:
        raise OcrError("图片超过 32MB 读取上限")
    return recognize_image_bytes(data, language=language)


# ---- 带坐标的识别（v0.50.0 屏幕文字定位专用）-----------------------------
# 上面的 recognize_image_bytes 面向文档读取：会缩放图片并丢弃每行文字的位置。
# 「在屏幕上找文字」需要相反的约定——图片原样送入、每行文字的外框原样返回。

async def _windows_lines_with_boxes(png_bytes, language=None):
    """Windows OCR：返回 [{"text", "box": [x, y, w, h]}]，坐标为图片像素。"""
    from winsdk.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat
    from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png_bytes)
    await writer.store_async()
    await writer.flush_async()
    writer.detach_stream()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async(
        BitmapPixelFormat.BGRA8, BitmapAlphaMode.PREMULTIPLIED
    )
    engine = _windows_engine(language)
    if engine is None:
        raise OcrError("Windows OCR 没有可用语言包")
    result = await engine.recognize_async(bitmap)
    lines = []
    for line in result.lines:
        words = list(line.words)
        text = (line.text or "").strip()
        if not text or not words:
            continue
        left = min(int(w.bounding_rect.x) for w in words)
        top = min(int(w.bounding_rect.y) for w in words)
        right = max(int(w.bounding_rect.x) + int(w.bounding_rect.width) for w in words)
        bottom = max(int(w.bounding_rect.y) + int(w.bounding_rect.height) for w in words)
        if right <= left or bottom <= top:
            continue
        lines.append({"text": text, "box": [left, top, right - left, bottom - top]})
    return lines


# ---- v0.50.0 识别引擎选择（方案 A：默认 RapidOCR，Windows 自带保留）------------------
# 真机实测（微信 4.x 会话列表，同一张截图）：Windows 自带识别 6 个会话名只稳定读出 3 个、
# 搜索框灰字「搜索」一次都没读出；RapidOCR 7/7 全对。所以画面文字定位默认走 RapidOCR，
# Windows 自带留作可配置的回退（system.ocr_engine）。两种引擎都只在本地跑，不联网。

ENGINE_RAPID = "rapid"
ENGINE_WINDOWS = "windows"
KNOWN_ENGINES = (ENGINE_RAPID, ENGINE_WINDOWS)
DEFAULT_ENGINE = ENGINE_RAPID
# 各引擎的放大倍数：Windows 自带要放大才认得清中文；RapidOCR 原始分辨率就够。
ENGINE_SCALES = {ENGINE_RAPID: (1, 2), ENGINE_WINDOWS: (2, 3, 4)}
# RapidOCR 每行带可信度，低于它的多为噪声（图标、装饰、半个字），直接丢。
RAPID_MIN_CONFIDENCE = 0.60

_rapid_engine = None


def engine_of(value=None):
    """把配置里的引擎名归一化；不认识的如实报错，不回退成别的引擎。"""
    name = str(value or DEFAULT_ENGINE).strip().lower()
    if name not in KNOWN_ENGINES:
        raise OcrError("不认识的识别引擎：%s（可选 %s）" % (name, "、".join(KNOWN_ENGINES)))
    return name


def engine_scales(name):
    """某个引擎该用哪些放大倍数；引擎名先归一化。"""
    return ENGINE_SCALES[engine_of(name)]


def _rapid_recognizer():
    global _rapid_engine
    if _rapid_engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise OcrError(
                "识别引擎 rapidocr_onnxruntime 未安装（pip install rapidocr_onnxruntime）"
            ) from exc
        _rapid_engine = RapidOCR()
    return _rapid_engine


def _rapid_lines(png_bytes):
    """RapidOCR：返回 [{"text", "box", "confidence"}]，坐标为图片像素。"""
    image = Image.open(io.BytesIO(png_bytes))
    image.load()
    result, _elapse = _rapid_recognizer()(image.convert("RGB"))
    lines = []
    for item in result or ():
        box, text, score = item[0], item[1], item[2]
        text = str(text or "").strip()
        if not text or float(score) < RAPID_MIN_CONFIDENCE:
            continue
        lefts = [float(point[0]) for point in box]
        tops = [float(point[1]) for point in box]
        left, right = int(min(lefts)), int(max(lefts))
        top, bottom = int(min(tops)), int(max(tops))
        if right <= left or bottom <= top:
            continue
        lines.append({
            "text": text,
            "box": [left, top, right - left, bottom - top],
            "confidence": round(float(score), 3),
        })
    return lines


def recognize_with_boxes(png_bytes, language=None, engine=None):
    """识别一张内存图片，返回每行文字及其在图片上的外框（像素）。

    供屏幕文字定位使用：不缩放图片（坐标要准），不做字数截断，图片不落盘。
    engine 为 "rapid"（默认，离线开源引擎，中文界面召回好）或 "windows"
    （Windows 自带，机器上必须装了它）；不认识的引擎名如实报错。
    """
    if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes:
        raise OcrError("图片内容为空")
    try:
        image = Image.open(io.BytesIO(bytes(png_bytes)))
        image.load()
        image = image.convert("RGB")
    except Exception:
        raise OcrError("图片无法解码")
    if image.width <= 0 or image.height <= 0:
        raise OcrError("图片尺寸无效")
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise OcrError("图片像素超过 OCR 上限")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    name = engine_of(engine)
    if name == ENGINE_RAPID:
        try:
            lines = _rapid_lines(buffer.getvalue())
        except OcrError:
            raise
        except Exception as exc:
            raise OcrError("RapidOCR 识别失败：%s" % exc)
        return {
            "lines": lines,
            "engine": ENGINE_RAPID,
            "width": image.width,
            "height": image.height,
        }
    if available() != "windows":
        raise OcrError("本机没有支持文字定位的识别引擎（需要 Windows 自带文字识别）")
    try:
        lines = _run_async(_windows_lines_with_boxes(buffer.getvalue(), language))
    except OcrError:
        raise
    except Exception as exc:
        raise OcrError("Windows OCR 识别失败：%s" % exc)
    return {"lines": lines, "engine": ENGINE_WINDOWS, "width": image.width, "height": image.height}
