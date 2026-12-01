"""Pandoc 文档转换与 Tesseract OCR。"""

from __future__ import annotations

import base64
import io
import shutil
import subprocess
import threading
import time

from flask import Blueprint, request

from .. import capabilities, config, storage
from ..helpers import (
    ToolError,
    format_size,
    make_id,
    ok,
    safe_ext,
    safe_stem,
    title_for,
    tool_route,
)
from ..subprocess_utils import ensure_success, run
from ..textio import ensure_image_count, sanitize_html
from .images import _open_image, _oriented_page, _page_pixels, _tiff_page_count

bp = Blueprint("documents", __name__)


# ── Pandoc ─────────────────────────────────────────────────

_FORMATS_TTL = 300.0
_formats_lock = threading.Lock()
_formats_cache: dict = {"ts": 0.0, "data": None}


def _pandoc_list(flag: str, fallback: list[str]) -> list[str]:
    exe = shutil.which("pandoc")
    if not exe:
        return fallback
    try:
        result = subprocess.run(
            [exe, flag],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return fallback
    formats = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return formats or fallback


def _pandoc_formats() -> dict:
    """进程内缓存 Pandoc 格式探测（审计性能 P2：每请求不再 spawn 2 次 pandoc）。"""
    with _formats_lock:
        cached = _formats_cache.get("data")
        if (
            cached is not None
            and time.time() - float(_formats_cache.get("ts") or 0) < _FORMATS_TTL
        ):
            return cached
    data = {
        "input_formats": _pandoc_list(
            "--list-input-formats", list(config.PANDOC_FALLBACK_INPUTS)
        ),
        "output_formats": _pandoc_list(
            "--list-output-formats", list(config.PANDOC_FALLBACK_OUTPUTS)
        ),
    }
    with _formats_lock:
        _formats_cache["data"] = data
        _formats_cache["ts"] = time.time()
    return data


def _docx_image_source(value: str) -> str:
    """Keep browser-readable images embedded and convert ordinary TIFF images to PNG."""
    header, _, payload = value.partition(",")
    if header.lower() in {
        "data:image/png;base64", "data:image/jpeg;base64", "data:image/gif;base64",
        "data:image/webp;base64", "data:image/bmp;base64", "data:image/x-ms-bmp;base64",
        # Base64 SVG is only allowed in an img src, where the browser disables scripts.
        "data:image/svg+xml;base64",
    } and payload:
        return value
    if header.lower() == "data:image/tiff;base64":
        from PIL import Image

        try:
            with Image.open(io.BytesIO(base64.b64decode(payload, validate=True)), formats=("TIFF",)) as image:
                if image.n_frames == 1 and image.width * image.height <= config.IMAGE_PIXEL_LIMIT:
                    result = io.BytesIO()
                    with image.convert("RGBA") as frame:
                        frame.save(result, format="PNG")
                    return "data:image/png;base64," + base64.b64encode(result.getvalue()).decode("ascii")
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    raise ToolError(
        "文档含有无法完整显示的内嵌图片。请在 Word 中将该图片另存为 PNG 或 JPEG，替换后重试。",
        "docx_image_unsupported",
        422,
    )


def _sanitize_html_output(path, *, docx: bool = False) -> None:
    """Pandoc 生成的 HTML 落盘前做白名单清洗（审计 S1：防 script/handler 注入）。"""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    cleaned = sanitize_html(raw, allow_document=True, image_source=_docx_image_source if docx else None)
    if cleaned != raw:
        try:
            path.write_text(cleaned, encoding="utf-8")
        except OSError:
            pass


@bp.get("/api/doc/formats")
@tool_route
def doc_formats():
    return ok(_pandoc_formats(), "Pandoc 支持的格式")


@bp.post("/api/doc/convert")
@tool_route
def doc_convert():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要转换的文档文件。", "missing_file", 400)
    target = str(request.form.get("format") or "").strip().lower()
    if not target:
        raise ToolError("请选择输出格式后再开始转换。", "missing_field", 400)
    if target not in config.DOC_OUTPUT_FORMATS:
        raise ToolError(
            f"不支持的文档输出格式「{target}」。可选："
            + "、".join(config.DOC_OUTPUT_FORMATS)
            + "。",
            "unsupported_format",
            400,
        )

    capabilities.require_engine(
        "pandoc",
        "未检测到 Pandoc，无法转换文档。",
    )

    src_ext = safe_ext(upload.filename, "bin")
    upload_path = storage.save_upload(upload, src_ext)
    spec = config.DOC_OUTPUT_FORMATS[target]
    out_name = f"{safe_stem(upload.filename)}_doc_{make_id()}.{spec['ext']}"
    out_path = storage.pending_output_path("documents", out_name)
    try:
        started = time.perf_counter()
        # 审计 H2：0 字节文档会让 pandoc 返回晦涩的 process_failed 500，这里明确 400
        try:
            input_size = upload_path.stat().st_size
        except OSError:
            input_size = 0
        if input_size == 0:
            raise ToolError(
                "该文档是空文件（0 字节），无法转换。请换一个内容非空的文件后重试。",
                "invalid_doc",
                400,
            )
        cmd = ["pandoc", str(upload_path), "-o", str(out_path), "-t", spec["writer"]]
        src_format = config.DOC_INPUT_FORMATS.get(src_ext)
        if src_format:
            cmd += ["-f", src_format]
        if target == "html":
            cmd.append("--standalone")
            if src_format == "docx":
                # Embedded Word images are in Pandoc's media bag. Sandbox external resources.
                cmd.extend(["--sandbox", "--embed-resources"])
        result = run(cmd, timeout=config.TIMEOUT_PANDOC)
        ensure_success(result, "文档转换")

        if target == "html":
            _sanitize_html_output(out_path, docx=src_format == "docx")

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError(
                "文档转换没有生成有效输出。请确认源文档内容非空后重试。",
                "output_missing",
                500,
            )

        elapsed = round(time.perf_counter() - started, 1)
        entry = storage.publish_output("documents", out_path)
        meta = [
            {"label": "格式", "value": target.upper()},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
            {"label": "耗时", "value": f"{elapsed}s"},
        ]
        data = storage.result_data(
            "file",
            files=[entry],
            meta=meta,
            preview=storage.preview_for_file(entry),
        )
        storage.record_tool_history(
            data, title_for(upload.filename, [out_name]), "doc-convert", "文档转换"
        )
        return ok(data, "文档转换完成")
    except Exception:
        # 失败时清掉可能写了一半的输出文件（审计 D1）
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)


# ── OCR ────────────────────────────────────────────────────


@bp.get("/api/ocr/languages")
@tool_route
def ocr_languages():
    languages = capabilities.tesseract_languages()
    return ok({"languages": languages}, "OCR 可用语言")


def _validate_ocr_language(raw: str) -> str:
    language = str(raw or "eng").strip() or "eng"
    available = capabilities.tesseract_languages()
    tokens = [token.strip() for token in language.split("+") if token.strip()]
    if not tokens:
        raise ToolError("请选择识别语言后再开始识别。", "missing_field", 400)
    missing = [token for token in tokens if token not in available]
    if missing:
        installed = "、".join(available[:12]) if available else "无"
        raise ToolError(
            f"识别语言「{'、'.join(missing)}」未安装。当前可用：{installed}。"
            "请从语言列表中选择，或安装对应 Tesseract 语言包后重试。",
            "invalid_language",
            400,
        )
    return "+".join(tokens)


@bp.post("/api/ocr")
@tool_route
def ocr():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要识别的图片文件。", "missing_file", 400)
    language = _validate_ocr_language(str(request.form.get("language") or "eng"))

    capabilities.require_engine(
        "tesseract",
        "未检测到 Tesseract OCR，无法识别图片文字。",
    )
    try:
        import pytesseract
        from PIL import Image
    except Exception:  # noqa: BLE001
        raise ToolError(
            "OCR 组件缺失（pytesseract / Pillow）。"
            "请运行 pip install pytesseract Pillow 后重启工具箱。",
            "engine_missing",
            503,
        )

    upload_path = storage.save_upload(upload, safe_ext(upload.filename, "png"))
    out_path = None
    try:
        started = time.perf_counter()
        try:
            pages = []
            total_pixels = 0
            with _open_image(Image, upload_path) as image:
                count = ensure_image_count(_tiff_page_count(image), "识别页")
                for index in range(count):
                    image.seek(index)
                    total_pixels += _page_pixels(image, total_pixels, config.IMAGE_PDF_PIXEL_LIMIT)
                    with _oriented_page(image) as page:
                        timeout = config.TIMEOUT_TESSERACT
                        if count > 1:
                            timeout -= time.perf_counter() - started
                        if timeout <= 0:
                            raise RuntimeError("OCR timeout")
                        pages.append(pytesseract.image_to_string(page, lang=language, timeout=timeout).strip())
        except ToolError:
            raise
        except pytesseract.TesseractNotFoundError:
            raise ToolError(
                "未找到 Tesseract 可执行程序，无法识别图片文字。"
                "请安装 Tesseract 并加入系统 PATH 后重启工具箱。",
                "engine_missing",
                503,
            )
        except RuntimeError as exc:
            if "timeout" in str(exc).lower():
                raise ToolError(
                    f"OCR 识别超时：Tesseract 未能在 {config.TIMEOUT_TESSERACT} 秒内完成。"
                    "请缩小图片尺寸、降低分辨率或分区域识别后重试。",
                    "ocr_timeout",
                    504,
                )
            raise ToolError(
                f"无法识别该图片：{exc}。请换一张清晰的 PNG/JPG 图片重试。",
                "ocr_failed",
                500,
            )
        except Exception as exc:  # noqa: BLE001
            raise ToolError(
                f"无法识别该图片：{exc}。请换一张清晰的 PNG/JPG 图片重试。",
                "ocr_failed",
                500,
            )
        elapsed = round(time.perf_counter() - started, 1)
        text = pages[0]
        if len(pages) > 1 and any(pages):
            text = "\n\n".join(f"第 {index} 页\n{page}" for index, page in enumerate(pages, 1))

        out_name = f"{safe_stem(upload.filename)}_ocr_{make_id()}.txt"
        out_path = storage.pending_output_path("documents", out_name)
        out_path.write_text(text, encoding="utf-8")

        entry = storage.publish_output("documents", out_path)
        meta = [
            {"label": "识别语言", "value": language},
            {"label": "耗时", "value": f"{elapsed}s"},
            {"label": "字数", "value": str(len(text))},
        ]
        data = storage.result_data(
            "text",
            files=[entry],
            text=text,
            meta=meta,
            preview=storage.preview_for_file(entry),
        )
        storage.record_tool_history(
            data,
            title_for(upload.filename, [out_name]),
            "ocr",
            "图片转文字",
        )
        message = "识别完成" if text else "识别完成，但图片中没有识别到文字"
        return ok(data, message)
    except Exception:
        if out_path is not None:
            storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)
