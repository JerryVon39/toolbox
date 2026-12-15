"""PDF 合并、拆分、页面管理、文本提取和压缩。"""

from __future__ import annotations

import base64
import io
import json
import math
import re
import shutil
import threading
import time
from pathlib import PurePath

from flask import Blueprint, Response, current_app, request

from .. import capabilities, config, storage
from ..helpers import (
    ToolError,
    clean_basename,
    format_size,
    make_id,
    ok,
    safe_ext,
    safe_stem,
    tool_route,
)
from ..textio import ensure_pdf_pages

bp = Blueprint("pdf", __name__)

# 文件名安全化用不到请求对象的公共兜底名
_FALLBACK_STEM = "document"

_ENCRYPTED_MESSAGE = "该 PDF 已加密，无法直接处理。请先解除密码保护后重试。"
_ENCRYPTED_CODE = "encrypted_pdf"


def _pypdf():
    try:
        from pypdf import PdfReader, PdfWriter  # noqa: PLC0415 - 惰性导入
    except Exception:  # noqa: BLE001
        raise ToolError(
            "未安装 pypdf，无法处理 PDF。请运行 pip install pypdf 后重启工具箱。",
            "engine_missing",
            503,
        )
    return PdfReader, PdfWriter


def _close_reader(reader) -> None:
    """尽力关闭 PdfReader（释放底层文件句柄）。"""
    if reader is None:
        return
    try:
        reader.close()
    except Exception:  # noqa: BLE001 - 关闭失败不影响结果
        pass


def _encrypted_error() -> ToolError:
    return ToolError(_ENCRYPTED_MESSAGE, _ENCRYPTED_CODE, 400)


def _open_reader(PdfReader, path):
    """打开 PDF 并校验加密状态；返回 reader，调用方负责 close()。

    审计修复 B3：旧代码只捕获 decrypt("") 抛异常的情况，而 pypdf 6.x 对错误
    密码返回 PasswordType.NOT_DECRYPTED（不抛异常），导致后续 500。这里必须
    判断返回值，并在数据读取阶段再次兜底。
    """
    reader = None
    try:
        reader = PdfReader(str(path))
        if getattr(reader, "is_encrypted", False):
            decrypted = False
            try:
                decrypted = bool(reader.decrypt(""))
            except Exception:  # noqa: BLE001 - 任何异常都视为无法解密
                decrypted = False
            if not decrypted:
                raise _encrypted_error()
        # 触发一次页表解析：加密未被识别/文件损坏时在这里变成中文 400
        try:
            _ = len(reader.pages)
        except Exception as exc:  # noqa: BLE001
            text = f"{type(exc).__name__} {exc}".lower()
            if "decrypt" in text or "encrypt" in text:
                raise _encrypted_error() from exc
            raise
        return reader
    except ToolError:
        _close_reader(reader)
        raise
    except Exception as exc:  # noqa: BLE001
        _close_reader(reader)
        raise ToolError(
            f"无法读取该 PDF：{exc}。文件可能已损坏，请换一个 PDF 重试。",
            "invalid_pdf",
            400,
        )


def _require_readable_pdf(path) -> int:
    """不解码内容地校验 PDF 可读/未加密，返回页数（供 pdfplumber 分支前置检查）。"""
    PdfReader, _ = _pypdf()
    reader = _open_reader(PdfReader, path)
    try:
        return len(reader.pages)
    finally:
        _close_reader(reader)


def _pdf_file_storage():
    storage_obj = request.files.get("file")
    if storage_obj is None or not storage_obj.filename:
        raise ToolError("请选择要处理的 PDF 文件。", "missing_file", 400)
    if safe_ext(storage_obj.filename, "") != "pdf":
        raise ToolError(
            f"「{clean_basename(storage_obj.filename)}」不是 PDF 文件，请选择 .pdf 文件后重试。",
            "unsupported_format",
            400,
        )
    return storage_obj


# ── 合并 ───────────────────────────────────────────────────


def _copy_attachments(reader, writer, used_names: set[str]) -> None:
    for attachment in reader.attachment_list:
        original = attachment.name
        path = PurePath(original)
        name = original
        number = 2
        while name.casefold() in used_names:
            name = f"{path.stem} ({number}){path.suffix}"
            number += 1
        writer.add_attachment(name, attachment.content)
        used_names.add(name.casefold())


def _copy_page_labels(reader, writer, order) -> None:
    if "/PageLabels" not in reader.root_object:
        return
    labels = reader.page_labels
    for index, original in enumerate(order):
        # A literal prefix preserves the displayed original label even when
        # adjacent output pages have unrelated numbering systems.
        writer.set_page_label(index, index, prefix=labels[original])


def _prefix_form_fields(reader, document_number: int) -> None:
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject

    reference = reader.root_object.get("/AcroForm")
    if reference is None:
        return
    form = reference.get_object()
    if not isinstance(form, DictionaryObject):
        return
    for index, reference in enumerate(form.get("/Fields", ()), 1):
        field = reference.get_object()
        if not isinstance(field, DictionaryObject):
            continue
        name = field.get("/T") or f"field_{index}"
        field[NameObject("/T")] = TextStringObject(f"document_{document_number}_{name}")


@bp.post("/api/pdf/merge")
@tool_route
def merge():
    PdfReader, PdfWriter = _pypdf()
    storages = [item for item in request.files.getlist("files") if item and item.filename]
    if not storages:
        storages = [item for item in request.files.getlist("file") if item and item.filename]
    if len(storages) < 2:
        raise ToolError(
            "请至少选择 2 个 PDF 文件后再合并。",
            "missing_file",
            400,
        )
    for item in storages:
        if safe_ext(item.filename, "") != "pdf":
            raise ToolError(
                f"「{clean_basename(item.filename)}」不是 PDF 文件，"
                "请只选择 .pdf 文件后重试。",
                "unsupported_format",
                400,
            )

    upload_paths = []
    readers = []
    out_path = None
    try:
        writer = PdfWriter()
        total_pages = 0
        attachment_names: set[str] = set()
        for index, item in enumerate(storages, 1):
            path = storage.save_upload(item, "pdf")
            upload_paths.append(path)
            reader = _open_reader(PdfReader, path)
            readers.append(reader)
            total_pages += len(reader.pages)
            ensure_pdf_pages(total_pages, "合并后的 PDF")
            _prefix_form_fields(reader, index)
            writer.append(reader)
            _copy_attachments(reader, writer, attachment_names)

        if total_pages == 0:
            raise ToolError("这些 PDF 中没有可合并的页面。", "empty_pdf", 400)

        out_name = f"merged_{make_id()}.pdf"
        out_path = storage.pending_output_path("documents", out_name)
        writer.write(str(out_path))

        entry = storage.publish_output("documents", out_path)
        meta = [
            {"label": "页数", "value": str(total_pages)},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        data = storage.result_data(
            "file",
            files=[entry],
            meta=meta,
            preview=storage.preview_for_file(entry),
        )
        storage.record_tool_history(
            data,
            f"{len(storages)} 个 PDF 合并 → {out_name}",
            "pdf-merge",
            "PDF 合并",
        )
        return ok(data, "PDF 合并完成")
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        for reader in readers:
            _close_reader(reader)
        storage.remove_quietly(*upload_paths)


# ── 拆分 ───────────────────────────────────────────────────


_RANGE_SPLIT_RE = re.compile(r"\s*[,，;；、]+\s*")
_RANGE_TOKEN_RE = re.compile(r"^(\d+)\s*[-~至]\s*(\d+)$")
_INT_TOKEN_RE = re.compile(r"^[+-]?\d+$")
# 审计 A6：int() 对超长数字 token（>4300 位）抛 ValueError → 500；先限长再转换
_MAX_PAGE_TOKEN_DIGITS = 12


def _short_token(token: object) -> str:
    """错误文案里的超长 token 截断，避免把 5000 位数字原样回显。"""
    text = str(token or "")
    return text if len(text) <= 20 else text[:12] + "…"


def _parse_page_token(token: str, kind: str, code: str) -> int:
    """解析页码/份数 token：超长或非整数统一回中文 400（审计 A6）。"""
    raw = str(token or "").strip()
    if len(raw) > _MAX_PAGE_TOKEN_DIGITS:
        raise ToolError(
            f"{kind}「{_short_token(raw)}」数字太长，请填写正常范围的数字后重试。",
            code,
            400,
        )
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        raise ToolError(
            f"{kind}「{_short_token(raw)}」格式不正确，请填写数字后重试。",
            code,
            400,
        )


def _parse_page_groups(pages_raw: str, total: int) -> list[tuple[int, int]]:
    """解析 "1-3,5" → [(0,3),(4,5)]；参数非法抛中文 400。"""
    if not pages_raw:
        raise ToolError(
            "请填写要拆分的页码范围，例如「1-3,5」。",
            "missing_field",
            400,
        )
    groups: list[tuple[int, int]] = []
    output_pages = 0
    for token in _RANGE_SPLIT_RE.split(pages_raw.strip()):
        if not token:
            continue
        if token.isdigit():
            start = end = _parse_page_token(token, "页码", "invalid_pages")
        else:
            match = _RANGE_TOKEN_RE.match(token)
            if not match:
                raise ToolError(
                    f"页码「{_short_token(token)}」格式不正确，请使用「1-3」或「5」这样的写法。",
                    "invalid_pages",
                    400,
                )
            start = _parse_page_token(match.group(1), "页码", "invalid_pages")
            end = _parse_page_token(match.group(2), "页码", "invalid_pages")
        if start < 1 or end < 1:
            raise ToolError("页码必须从 1 开始。请修改后再试。", "invalid_pages", 400)
        if start > total or end > total:
            raise ToolError(
                f"页码范围「{_short_token(token)}」超出了 PDF 总页数（共 {total} 页）。"
                "请修改页码后重试。",
                "invalid_pages",
                400,
            )
        if start > end:
            raise ToolError(
                f"页码范围「{_short_token(token)}」的起始页大于结束页，请修改后重试。",
                "invalid_pages",
                400,
            )
        output_pages += end - start + 1
        # Each part has at least one page, so the same limit bounds file count.
        if output_pages > config.PDF_PAGE_LIMIT:
            raise ToolError(
                f"所选范围共 {output_pages} 页，单次最多导出 {config.PDF_PAGE_LIMIT} 页。请缩小范围或分次导出。",
                "pdf_too_many_pages", 422,
            )
        groups.append((start - 1, end))
    if not groups:
        raise ToolError(
            "没有解析出有效的页码范围，请填写成「1-3,5」这样的格式。",
            "invalid_pages",
            400,
        )
    return groups


@bp.post("/api/pdf/split")
@tool_route
def split():
    PdfReader, PdfWriter = _pypdf()
    upload = _pdf_file_storage()
    mode = str(request.form.get("mode") or "range").strip().lower()
    if mode not in ("range", "parts"):
        raise ToolError(
            "拆分方式只能是「按页码范围」或「按份数」。",
            "invalid_mode",
            400,
        )
    pages_raw = str(request.form.get("pages") or "").strip()

    upload_path = storage.save_upload(upload, "pdf")
    reader = None
    written_paths: list = []
    try:
        reader = _open_reader(PdfReader, upload_path)
        total = len(reader.pages)
        if total == 0:
            raise ToolError("该 PDF 没有可拆分的页面。", "empty_pdf", 400)
        if mode == "parts":
            if not pages_raw:
                raise ToolError(
                    "请填写要拆分的份数，例如「3」。",
                    "missing_field",
                    400,
                )
            # 审计修复 D3：仅接受整数 token，不再用 int(float()) 静默截断 "2.9"→2
            # 审计 A6：超长数字先限长，避免 int() 抛 ValueError → 500
            if not _INT_TOKEN_RE.match(pages_raw):
                raise ToolError(
                    f"份数「{_short_token(pages_raw)}」格式不正确，"
                    "请填写正整数（例如「3」）。",
                    "invalid_parts",
                    400,
                )
            count = _parse_page_token(pages_raw, "份数", "invalid_parts")
            if count < 1:
                raise ToolError("份数必须大于 0，请修改后重试。", "invalid_parts", 400)
            count = min(count, total)  # 份数超过总页数时按总页数
            base, remainder = divmod(total, count)
            limit = config.PDF_PAGE_LIMIT
            if count > limit or total > limit * 4:
                raise ToolError(
                    f"按份数拆分最多处理 {limit * 4} 页并生成 {limit} 份。请改按页码范围分批导出。",
                    "pdf_too_many_pages", 422,
                )
            if base + bool(remainder) > limit:
                needed = (total + limit - 1) // limit
                raise ToolError(
                    f"每份最多 {limit} 页。请至少拆成 {needed} 份，或改按页码范围导出。",
                    "pdf_too_many_pages", 422,
                )
            groups: list[tuple[int, int]] = []
            start = 0
            for index in range(count):
                size = base + (1 if index < remainder else 0)
                if size <= 0:
                    continue
                groups.append((start, start + size))
                start += size
        else:
            groups = _parse_page_groups(pages_raw, total)
        if not groups:
            raise ToolError(
                "拆分结果为空，请调整页码范围或份数后重试。",
                "empty_result",
                400,
            )

        outputs: list[dict] = []
        attachments_omitted = False
        has_attachments = next(iter(reader.attachment_list), None) is not None
        stem = safe_stem(upload.filename, _FALLBACK_STEM)
        for index, (start, end) in enumerate(groups, 1):
            if start == 0 and end == total:
                writer = PdfWriter(clone_from=reader)
            else:
                writer = PdfWriter()
                writer.append(reader, pages=(start, end))
                _copy_page_labels(reader, writer, range(start, end))
                attachments_omitted |= has_attachments
            out_name = f"{stem}_part{index}_{make_id()}.pdf"
            out_path = storage.pending_output_path("documents", out_name)
            written_paths.append(out_path)
            writer.write(str(out_path))
            if not out_path.is_file() or out_path.stat().st_size == 0:
                continue
            entry = storage.publish_output("documents", out_path)
            written_paths.append(storage.output_path("documents", out_name))
            entry["pages"] = end - start
            entry["meta"] = [{"label": "页数", "value": str(end - start)}]
            outputs.append(entry)

        if not outputs:
            raise ToolError(
                "没有生成任何拆分文件，请调整拆分参数后重试。",
                "empty_result",
                500,
            )

        data = storage.result_data(
            "files",
            files=outputs,
            meta=[
                {"label": "份数", "value": str(len(outputs))},
                {"label": "总页数", "value": str(total)},
            ],
            extra={"warnings": ["页面片段未复制文档级附件，可从原 PDF 访问。"]} if attachments_omitted else None,
        )
        storage.record_tool_history(
            data,
            f"{clean_basename(upload.filename)} → {len(outputs)} 个文件",
            "pdf-split",
            "PDF 拆分",
        )
        return ok(data, f"已拆分为 {len(outputs)} 个文件")
    except Exception:
        # 审计 D1：失败时清掉已写出的半成品拆分文件
        storage.cleanup_paths(*written_paths)
        raise
    finally:
        _close_reader(reader)
        storage.remove_quietly(upload_path)


# ── 页面管理 ───────────────────────────────────────────────


_PDFIUM_LOCK = threading.Lock()


def _read_page_edits(raw: str, total: int) -> list[tuple[int, int]]:
    try:
        items = json.loads(raw)
    except (ValueError, RecursionError):
        items = None
    if not isinstance(items, list) or not 1 <= len(items) <= total:
        raise ToolError("请至少保留一页，并检查导出的页码。", "invalid_pages", 400)
    edits = []
    seen = set()
    for item in items:
        page = item.get("page") if isinstance(item, dict) else None
        rotation = item.get("rotation", 0) if isinstance(item, dict) else None
        if (type(page) is not int or not 1 <= page <= total or page in seen
                or type(rotation) is not int or rotation not in (0, 90, 180, 270)):
            raise ToolError("页码必须有效且唯一，旋转角度须为 90 度的倍数。", "invalid_pages", 400)
        seen.add(page)
        edits.append((page - 1, rotation))
    return edits


def _pdf_thumbnail(document, index: int) -> str:
    with _PDFIUM_LOCK:
        page = document[index]
        try:
            width, height = page.get_size()
            longest_side = max(width, height)
            if not math.isfinite(longest_side) or min(width, height) <= 0:
                raise ValueError("invalid page size")
            bitmap = page.render(scale=min(2, 200 / longest_side), draw_annots=True)
            try:
                with io.BytesIO() as output:
                    bitmap.to_pil().convert("RGB").save(output, format="JPEG", quality=75)
                    return base64.b64encode(output.getvalue()).decode("ascii")
            finally:
                bitmap.close()
        finally:
            page.close()


@bp.post("/api/pdf/pages/preview")
@tool_route
def preview_pages():
    try:
        from pypdfium2 import PdfDocument
    except ImportError as exc:
        raise ToolError("PDF 缩略图组件不可用，请重新安装工具箱依赖。", "engine_missing", 503) from exc

    upload = _pdf_file_storage()
    path = storage.save_upload(upload, "pdf")
    try:
        total = ensure_pdf_pages(_require_readable_pdf(path), "该 PDF")
        if not total:
            raise ToolError("该 PDF 没有可调整的页面。", "empty_pdf", 400)
    except BaseException:
        storage.remove_quietly(path)
        raise

    logger = current_app.logger

    def generate():
        document = None
        try:
            yield json.dumps({"total": total}) + "\n"
            with _PDFIUM_LOCK:
                document = PdfDocument(path)
            for index in range(total):
                try:
                    image = _pdf_thumbnail(document, index)
                except Exception:
                    logger.warning("第 %d 页缩略图生成失败", index + 1, exc_info=True)
                    image = None
                yield json.dumps({"page": index + 1, "jpeg": image}) + "\n"
        except Exception:
            logger.warning("PDF 缩略图生成失败", exc_info=True)
            yield json.dumps({"error": "部分页面无法生成缩略图，仍可按页码编辑。"}) + "\n"
        finally:
            try:
                if document is not None:
                    with _PDFIUM_LOCK:
                        document.close()
            finally:
                storage.remove_quietly(path)

    response = Response(generate(), mimetype="application/x-ndjson", headers={"Cache-Control": "no-store"})
    response.call_on_close(lambda: storage.remove_quietly(path))
    return response


@bp.post("/api/pdf/pages")
@tool_route
def edit_pages():
    PdfReader, PdfWriter = _pypdf()
    upload = _pdf_file_storage()
    upload_path = storage.save_upload(upload, "pdf")
    reader = None
    out_path = None
    try:
        reader = _open_reader(PdfReader, upload_path)
        total = ensure_pdf_pages(len(reader.pages), "该 PDF")
        edits = _read_page_edits(request.form.get("pages", ""), total)
        order = [page for page, _ in edits]
        if order == list(range(total)):
            writer = PdfWriter(clone_from=reader)
        else:
            writer = PdfWriter()
            writer.append(reader, pages=order)
            if reader.metadata:
                writer.add_metadata(reader.metadata)
            _copy_attachments(reader, writer, set())
            _copy_page_labels(reader, writer, order)
        for page, (_, rotation) in zip(writer.pages, edits):
            if rotation:
                page.rotate(rotation)

        filename = clean_basename(upload.filename)
        stem = safe_stem(filename, _FALLBACK_STEM)
        out_path = storage.pending_output_path("documents", f"{stem}_pages_{make_id()}.pdf")
        writer.write(str(out_path))
        entry = storage.publish_output("documents", out_path)
        meta = [{"label": "页数", "value": str(len(edits))}]
        data = storage.result_data("file", files=[entry], meta=meta, preview=storage.preview_for_file(entry))
        storage.record_tool_history(data, filename, "pdf-pages", "PDF 页面管理")
        return ok(data, "已另存调整后的 PDF")
    finally:
        _close_reader(reader)
        storage.remove_quietly(upload_path, out_path)


# ── 提取文本 ───────────────────────────────────────────────


def _render_ocr_page(document, index):
    with _PDFIUM_LOCK:
        page = document[index]
        try:
            width, height = page.get_size()
            if not all(math.isfinite(side) and side > 0 for side in (width, height)):
                raise ValueError("invalid page size")
            scale = min(240 / 72, math.sqrt(12_000_000 / width / height), 8192 / max(width, height))
            bitmap = page.render(scale=scale)
            try:
                return bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
        finally:
            page.close()


def _ocr_missing_pages(path, pages_text, missing, language):
    from .documents import _recognize_image, _validate_ocr_language

    capabilities.require_engine("tesseract", "未检测到 Tesseract，无法识别扫描页。")
    language = _validate_ocr_language(language)
    try:
        from pypdfium2 import PdfDocument
    except ImportError as exc:
        raise ToolError("PDF OCR 组件不可用，请重新安装工具箱依赖。", "engine_missing", 503) from exc

    scanned = []
    deadline = time.monotonic() + config.TIMEOUT_TESSERACT
    try:
        with _PDFIUM_LOCK:
            document = PdfDocument(path)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ToolError("无法渲染 PDF 扫描页，请检查文件后重试。", "invalid_pdf", 400) from exc
    try:
        for number in missing:
            if time.monotonic() >= deadline:
                break
            try:
                with _render_ocr_page(document, number - 1) as rendered:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    scanned.append(number)
                    pages_text[number - 1] = _recognize_image(rendered, language, remaining)
            except (ToolError, OSError, ValueError, RuntimeError):
                current_app.logger.warning("PDF 第 %d 页 OCR 未完成", number, exc_info=True)
    finally:
        with _PDFIUM_LOCK:
            document.close()
    return scanned


@bp.post("/api/pdf/extract-text")
@tool_route
def extract_text():
    upload = _pdf_file_storage()
    ocr = request.form.get("ocr", "off")
    if ocr not in ("off", "missing"):
        raise ToolError("请选择仅提取文字层或识别没有文字的页面。", "invalid_ocr_mode", 400)
    try:
        import pdfplumber  # noqa: PLC0415 - 惰性导入
    except Exception:  # noqa: BLE001
        raise ToolError(
            "未安装 pdfplumber，无法提取 PDF 文本。"
            "请运行 pip install pdfplumber 后重启工具箱。",
            "engine_missing",
            503,
        )

    upload_path = storage.save_upload(upload, "pdf")
    out_path = None
    try:
        # 审计 B3：pdfplumber 分支同样先做加密/可读性检查，加密 PDF 返回 400 而非 500
        page_count = _require_readable_pdf(upload_path)
        ensure_pdf_pages(page_count, "该 PDF")

        started = time.perf_counter()
        try:
            pages_text: list[str] = []
            with pdfplumber.open(str(upload_path)) as pdf:
                for page in pdf.pages:
                    pages_text.append((page.extract_text() or "").strip())
                    page.close()
        except Exception as exc:  # noqa: BLE001
            raise ToolError(
                f"无法提取该 PDF 的文本：{exc}。"
                "文件可能已损坏或已加密，请换一个 PDF 重试。",
                "extract_failed",
                500,
            )
        missing = [index for index, text in enumerate(pages_text, 1) if not text]
        scanned = []
        if ocr == "missing" and missing:
            scanned = _ocr_missing_pages(upload_path, pages_text, missing, request.form.get("language", "eng"))
        no_text = [index for index in missing if not pages_text[index - 1]]
        warnings = []
        if no_text:
            shown = "、".join(str(index) for index in no_text[:20])
            suffix = f"等 {len(no_text)} 页" if len(no_text) > 20 else "页"
            hint = "可开启扫描页 OCR。" if ocr == "off" else "可检查扫描清晰度、识别语言或拆分后重试。"
            warnings.append(f"第 {shown} {suffix}没有提取到文字。{hint}")
        full_text = "\n\n".join(pages_text).strip()

        files = []
        preview = None
        if full_text:
            if missing:
                full_text = "\n\n".join(
                    f"第 {index} 页\n{text}" for index, text in enumerate(pages_text, 1) if text
                )
            out_name = f"{safe_stem(upload.filename, _FALLBACK_STEM)}_text_{make_id()}.txt"
            out_path = storage.pending_output_path("documents", out_name)
            out_path.write_text(full_text, encoding="utf-8")
            entry = storage.publish_output("documents", out_path)
            files = [entry]
            preview = storage.preview_for_file(entry)
        meta = [
            {"label": "页数", "value": str(len(pages_text))},
            {"label": "字数", "value": str(len(full_text))},
            {"label": "耗时", "value": f"{time.perf_counter() - started:.1f}s"},
        ]
        data = storage.result_data(
            "text",
            files=files,
            text=full_text,
            meta=meta,
            preview=preview,
            extra={"warnings": warnings, "pages_without_text": missing, "ocr_pages": scanned},
        )
        if files:
            storage.record_tool_history(
                data,
                f"{clean_basename(upload.filename)} → {out_name}",
                "pdf-extract",
                "提取文本",
            )
        message = (
            "文本提取完成"
            if full_text
            else "该 PDF 没有提取到文字。"
        )
        return ok(data, message)
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)


# ── 压缩 ───────────────────────────────────────────────────


_IMAGE_PROFILES = {"balanced": (1800, 72), "small": (1200, 57)}
_SIMPLE_IMAGE_FIELDS = {
    "/Type", "/Subtype", "/Length", "/Width", "/Height", "/BitsPerComponent",
    "/ColorSpace", "/Filter", "/DecodeParms", "/Interpolate",
}


def _compress_page_images(pages, profile):
    """Re-encode simple scan images while leaving page contents and other resources intact."""
    from PIL import Image
    from pypdf.errors import PdfReadError
    from pypdf.generic import DictionaryObject, IndirectObject, NameObject

    side, quality = _IMAGE_PROFILES[profile]
    seen = set()
    changed = used_pixels = 0
    for page in pages:
        resources = page.get("/Resources")
        objects = resources.get_object().get("/XObject") if resources is not None else None
        if objects is None or not isinstance(xobjects := objects.get_object(), DictionaryObject):
            continue
        for name, reference in xobjects.items():
            if not isinstance(reference, IndirectObject) or reference.idnum in seen:
                continue
            seen.add(reference.idnum)
            try:
                original = reference.get_object()
                if (
                    not isinstance(original, DictionaryObject)
                    or original.get("/Subtype") != "/Image"
                    or set(original) - _SIMPLE_IMAGE_FIELDS
                    or original.get("/ColorSpace") not in ("/DeviceRGB", "/DeviceGray")
                    or original.get("/BitsPerComponent") != 8
                ):
                    continue
                width, height = int(original["/Width"]), int(original["/Height"])
                pixels = width * height
                if min(width, height) < 1 or pixels > config.IMAGE_PIXEL_LIMIT:
                    continue
                if used_pixels + pixels > config.IMAGE_PDF_PIXEL_LIMIT:
                    return changed
                used_pixels += pixels
                # Keep the original indirect object and the original page
                # drawing instructions. Replacement only changes image data.
                entry = page.images[name]
                if entry.image is None or entry.image.mode not in ("RGB", "L") or entry.image.info.get("icc_profile"):
                    continue
                with entry.image.copy() as resized:
                    resized.thumbnail((side, side), Image.Resampling.LANCZOS)
                    with io.BytesIO() as jpeg:
                        resized.save(jpeg, "JPEG", quality=quality)
                        # Compare actual compressed lengths. In particular do
                        # not replace already small JPEGs with larger images.
                        if jpeg.tell() >= len(original._data):
                            continue
                    entry.replace(resized, quality=quality)
                if "/Interpolate" in original:
                    replacement = reference.get_object()
                    replacement[NameObject("/Interpolate")] = original["/Interpolate"]
                changed += 1
            except (Image.DecompressionBombError, PdfReadError, OSError, ValueError, TypeError, KeyError, NotImplementedError):
                current_app.logger.warning("无法压缩 PDF 内嵌图片", exc_info=True)
    return changed


@bp.post("/api/pdf/compress")
@tool_route
def compress():
    PdfReader, PdfWriter = _pypdf()
    upload = _pdf_file_storage()
    profile = request.form.get("profile", "lossless")
    if profile != "lossless" and profile not in _IMAGE_PROFILES:
        raise ToolError("请选择无损、均衡或较小的 PDF 压缩档位。", "invalid_compression_profile", 400)
    upload_path = storage.save_upload(upload, "pdf")
    reader = None
    out_path = None
    try:
        reader = _open_reader(PdfReader, upload_path)
        if len(reader.pages) == 0:
            raise ToolError("该 PDF 没有可压缩的页面。", "empty_pdf", 400)
        ensure_pdf_pages(len(reader.pages), "该 PDF")

        # Preserve the document catalog (bookmarks, forms and metadata) and
        # compress the writer-owned pages.
        from pypdf.errors import PdfReadError

        writer = PdfWriter(clone_from=reader)
        compressed_images = _compress_page_images(writer.pages, profile) if profile != "lossless" else 0
        skipped_pages = 0
        for page in writer.pages:
            try:
                page.compress_content_streams()
            except (PdfReadError, ValueError, TypeError, NotImplementedError):
                skipped_pages += 1

        out_name = f"compressed_{make_id()}.pdf"
        out_path = storage.pending_output_path("documents", out_name)
        writer.write(str(out_path))
        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError("PDF 压缩没有生成有效输出，请重试。", "output_missing", 500)

        original_size = upload_path.stat().st_size
        saved_bytes = original_size - out_path.stat().st_size
        if saved_bytes > 0:
            status = f"已节省 {format_size(saved_bytes)}"
            message = "PDF 压缩完成"
        else:
            shutil.copyfile(upload_path, out_path)
            compressed_images = 0
            status = "体积未缩小，已保留原文件内容"
            message = "PDF 体积未缩小"
        entry = storage.publish_output("documents", out_path)
        output_size = entry["size_bytes"]
        meta = [
            {"label": "原始大小", "value": format_size(original_size)},
            {"label": "输出大小", "value": format_size(output_size)},
            {"label": "压缩比", "value": f"{output_size / original_size * 100:.1f}%"},
            {"label": "压缩结果", "value": status},
        ]
        warnings = [f"{skipped_pages} 页的内容流无法压缩。"] if skipped_pages else []
        if profile != "lossless":
            meta.append({"label": "重压缩图片", "value": str(compressed_images)})
            if not compressed_images:
                warnings.append("未找到可以缩小的兼容扫描图片，保留了原图。")
        data = storage.result_data(
            "file",
            files=[entry],
            meta=meta,
            preview=storage.preview_for_file(entry),
            extra={"warnings": warnings},
        )
        storage.record_tool_history(
            data,
            f"{clean_basename(upload.filename)} → {out_name}",
            "pdf-compress",
            "PDF 压缩",
        )
        return ok(data, message)
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        _close_reader(reader)
        storage.remove_quietly(upload_path)
