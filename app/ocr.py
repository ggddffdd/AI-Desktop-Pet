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
