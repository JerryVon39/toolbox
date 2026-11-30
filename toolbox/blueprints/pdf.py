"""PDF 工具：合并、拆分、提取文本、压缩（pypdf / pdfplumber 惰性导入）。"""

from __future__ import annotations

import re
import shutil
import time

from flask import Blueprint, request

from .. import storage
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
        for item in storages:
            path = storage.save_upload(item, "pdf")
            upload_paths.append(path)
            reader = _open_reader(PdfReader, path)
            readers.append(reader)
            for page in reader.pages:
                writer.add_page(page)
            total_pages += len(reader.pages)

        if total_pages == 0:
            raise ToolError("这些 PDF 中没有可合并的页面。", "empty_pdf", 400)
        ensure_pdf_pages(total_pages, "合并后的 PDF")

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
        ensure_pdf_pages(output_pages, "拆分后的累计输出")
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
        ensure_pdf_pages(total, "该 PDF")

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
        stem = safe_stem(upload.filename, _FALLBACK_STEM)
        for index, (start, end) in enumerate(groups, 1):
            writer = PdfWriter()
            for page_index in range(start, end):
                writer.add_page(reader.pages[page_index])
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


# ── 提取文本 ───────────────────────────────────────────────


@bp.post("/api/pdf/extract-text")
@tool_route
def extract_text():
    upload = _pdf_file_storage()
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
                    pages_text.append(page.extract_text() or "")
        except Exception as exc:  # noqa: BLE001
            raise ToolError(
                f"无法提取该 PDF 的文本：{exc}。"
                "文件可能已损坏或已加密，请换一个 PDF 重试。",
                "extract_failed",
                500,
            )
        elapsed = round(time.perf_counter() - started, 1)
        full_text = "\n\n".join(pages_text).strip()

        out_name = f"{safe_stem(upload.filename, _FALLBACK_STEM)}_text_{make_id()}.txt"
        out_path = storage.pending_output_path("documents", out_name)
        out_path.write_text(full_text, encoding="utf-8")

        entry = storage.publish_output("documents", out_path)
        meta = [
            {"label": "页数", "value": str(len(pages_text))},
            {"label": "字数", "value": str(len(full_text))},
            {"label": "耗时", "value": f"{elapsed}s"},
        ]
        data = storage.result_data(
            "text",
            files=[entry],
            text=full_text,
            meta=meta,
            preview=storage.preview_for_file(entry),
        )
        storage.record_tool_history(
            data,
            f"{clean_basename(upload.filename)} → {out_name}",
            "pdf-extract",
            "提取文本",
        )
        message = (
            "文本提取完成"
            if full_text
            else "提取完成，但没有找到文字（可能是扫描版 PDF，可尝试 OCR）"
        )
        return ok(data, message)
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)


# ── 压缩 ───────────────────────────────────────────────────


@bp.post("/api/pdf/compress")
@tool_route
def compress():
    PdfReader, PdfWriter = _pypdf()
    upload = _pdf_file_storage()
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
