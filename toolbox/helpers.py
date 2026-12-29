"""通用辅助：响应信封、业务错误、文件名安全化、文本解码、请求字段解析。"""

from __future__ import annotations

import codecs
import math
import mimetypes
import re
import secrets
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, Iterable

from flask import current_app, jsonify, request
from werkzeug.exceptions import HTTPException

from . import config

# ── 响应与错误 ─────────────────────────────────────────────


class ToolError(Exception):
    """可安全展示给用户的业务错误（中文）。"""

    def __init__(self, message: str, code: str | None = None, status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def ok(data: Any = None, message: str = "操作完成", status: int = 200):
    """成功信封：{ok, message, data}"""
    return jsonify({"ok": True, "message": message, "data": {} if data is None else data}), status


def fail(message: str, code: str | None = None, status: int = 400):
    """失败信封：{ok:false, error, code?}"""
    payload: dict[str, Any] = {"ok": False, "error": message}
    if code:
        payload["code"] = code
    return jsonify(payload), status


def tool_route(fn):
    """把业务异常/未捕获异常统一转换成中文 JSON 错误信封。"""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except HTTPException:
            raise  # 413/404 等 HTTP 错误交给 Flask 错误处理器，不能吞成 500
        except ToolError as exc:
            return fail(exc.message, exc.code, exc.status)
        except Exception:  # noqa: BLE001 - 兜底，避免 HTML 错误页
            try:
                current_app.logger.exception("未处理异常：%s", request.path)
            except Exception:  # pragma: no cover - 日志失败也绝不能再抛
                pass
            return fail(
                "处理失败：服务器内部出现异常，请稍后重试；"
                "如果持续失败，请查看终端日志。",
                "internal_error",
                500,
            )

    return wrapper


# ── 时间 / ID ──────────────────────────────────────────────


def make_id() -> str:
    """可读、可排序、且同秒内基本不重复的 ID。"""
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}"


def now_iso() -> str:
    """本地时区 ISO 时间（例如 2026-10-18T06:25:00+08:00）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def fmt_srt(seconds: float) -> str:
    """秒 → SRT 时间戳 HH:MM:SS,mmm"""
    whole, ms = divmod(math.floor(max(0, seconds) * 1000 + 0.5), 1000)
    minutes, s = divmod(whole, 60)
    h, m = divmod(minutes, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fmt_txt(seconds: float) -> str:
    """秒 → 可读时间戳 HH:MM:SS.cc"""
    whole, cs = divmod(math.floor(max(0, seconds) * 100 + 0.5), 100)
    minutes, s = divmod(whole, 60)
    h, m = divmod(minutes, 60)
    return f"{h:02d}:{m:02d}:{s:02d}.{cs:02d}"


def build_timed_txt(segments: Iterable[dict]) -> str:
    """生成带时间戳的转写文本。"""
    lines = []
    for seg in segments:
        lines.append(f"[{fmt_txt(seg['start'])} -> {fmt_txt(seg['end'])}] {seg['text']}")
    return "\n".join(lines)


def build_srt(segments: Iterable[dict]) -> str:
    """生成 SRT 字幕。"""
    blocks = []
    for index, seg in enumerate(segments, 1):
        blocks.append(
            f"{index}\n{fmt_srt(seg['start'])} --> {fmt_srt(seg['end'])}\n{seg['text']}\n"
        )
    return "\n".join(blocks)


# ── 文件名 / 格式 ──────────────────────────────────────────


def clean_basename(name: Any) -> str:
    """只保留文件名（去掉任何目录部分），禁止路径穿越。"""
    raw = str(name or "").replace("\\", "/").strip()
    return Path(raw).name.strip()


def safe_stem(name: Any, fallback: str = "file", max_len: int = 60) -> str:
    """把原始文件名 stem 变成 URL/文件系统安全的形式（保留 ASCII）。"""
    stem = Path(clean_basename(name)).stem
    stem = re.sub(r"[^0-9A-Za-z._-]+", "_", stem).strip("._-")
    stem = re.sub(r"_{2,}", "_", stem)
    return (stem or fallback)[:max_len]


def safe_ext(filename: Any, fallback: str = "bin") -> str:
    """只接受短小写字母数字扩展名，否则用 fallback。"""
    suffix = Path(clean_basename(filename)).suffix.lower().lstrip(".")
    if re.fullmatch(r"[a-z0-9]{1,10}", suffix or ""):
        return suffix
    return fallback


def format_size(num_bytes: int | float) -> str:
    """人类可读文件大小。"""
    size = max(float(num_bytes or 0), 0.0)
    if size < 1024:
        return f"{int(size)} B"
    for unit in ("KB", "MB", "GB", "TB"):
        size /= 1024.0
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
    return f"{size:.1f} TB"


# Windows 上 mimetypes 依赖注册表，可能缺失常见类型；显式表保证契约稳定。
_MIME_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "svg": "image/svg+xml",
    "ico": "image/x-icon",
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "flac": "audio/flac",
    "ogg": "audio/ogg",
    "m4a": "audio/mp4",
    "aac": "audio/aac",
    "opus": "audio/ogg",
    "wma": "audio/x-ms-wma",
    "aiff": "audio/aiff",
    "aif": "audio/aiff",
    "mka": "audio/x-matroska",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mkv": "video/x-matroska",
    "mov": "video/quicktime",
    "avi": "video/x-msvideo",
    "wmv": "video/x-ms-wmv",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "odt": "application/vnd.oasis.opendocument.text",
    "epub": "application/epub+zip",
    "zip": "application/zip",
    "json": "application/json",
    "xml": "application/xml",
    "html": "text/html",
    "htm": "text/html",
    "md": "text/markdown",
    "markdown": "text/markdown",
    "txt": "text/plain",
    "log": "text/plain",
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "srt": "text/plain",
    "vtt": "text/vtt",
    "rst": "text/x-rst",
    "tex": "text/x-tex",
    "latex": "text/x-tex",
}


def guess_mime(filename: str) -> str:
    """按扩展名给 MIME，显式表优先、mimetypes 兜底。"""
    ext = Path(str(filename or "")).suffix.lower().lstrip(".")
    explicit = _MIME_TYPES.get(ext)
    if explicit:
        return explicit
    return mimetypes.guess_type(str(filename or ""))[0] or "application/octet-stream"


def display_encoding(name: str) -> str:
    """编码名 → 展示名。"""
    key = (name or "").strip().lower().replace("_", "-")
    return config.TEXT_ENCODING_LABELS.get(key, key.upper() or "未知")


# ── 文本解码 ───────────────────────────────────────────────

_UNICODE_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
    (codecs.BOM_UTF8, "utf-8-sig"),
)


def decode_legacy(data: bytes, *, preview: bool = False) -> tuple[str, str]:
    """Lossless decoding alone doesn't distinguish common East Asian encodings."""
    match = None
    choices = []
    start = 0
    for encoding in ("gb18030", "shift-jis", "big5"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if match is None:
            match = (text, encoding)
        elif match[0] != text:
            if not choices:
                # Show nearby text, not a long ASCII header. Keep at most two full
                # decoded copies in memory, even if all three codecs are valid.
                start = max(0, next((i for i, (a, b) in enumerate(zip(match[0], text)) if a != b),
                                    min(len(match[0]), len(text))) - 6)
                choices.append((display_encoding(match[1]), match[0][start:start + 36]))
            choices.append((display_encoding(encoding), text[start:start + 36]))
        del text
    if choices:
        examples = [f"{label}「{sample}」" if preview else label for label, sample in choices]
        raise ToolError("文件可按多种编码解读，结果不同。请指定原始编码后重试。" + " 或 ".join(examples),
                        "ambiguous_encoding", 400)
    if match is None:
        raise ToolError("无法自动识别编码，请手动指定原始编码。", "unknown_encoding", 400)
    return match


def decode_bytes(data: bytes, *, strict: bool = False) -> tuple[str, str]:
    """Prefer an explicit Unicode signature. Never guess ambiguous conversion input."""
    for bom, encoding in _UNICODE_BOMS:
        if data.startswith(bom):
            try:
                return data.decode(encoding), encoding
            except UnicodeError as exc:
                raise ToolError("文件编码标记与内容不符，请检查原文件。", "decode_failed", 400) from exc
    if strict and b"\0" in data:
        raise ToolError("文件含空字节，请指定 UTF-16 等原始编码后重试。", "unknown_encoding", 400)
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    if strict:
        return decode_legacy(data, preview=True)
    for encoding in ("gbk", "gb18030", "shift-jis", "big5"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1"), "latin-1"


def detect_encoding(data: bytes) -> str:
    """探测文本字节的编码名；探测不到返回 utf-8。"""
    return decode_bytes(data)[1]


# ── 输出文件类型 / 预览 ────────────────────────────────────

_EXT_KIND: dict[str, str] = {}


def _register_kinds(exts: str, kind: str) -> None:
    for ext in exts.split():
        _EXT_KIND[ext] = kind


_register_kinds("png jpg jpeg webp gif bmp tif tiff svg ico avif", "image")
_register_kinds("mp3 wav flac ogg m4a aac opus wma aiff aif mka", "audio")
_register_kinds("mp4 webm mkv mov avi wmv m4v", "video")
_register_kinds("pdf doc docx odt epub rst md markdown html htm tex latex", "document")
_register_kinds("txt csv json srt vtt tsv log xml yaml yml", "text")
_register_kinds("zip", "archive")


def kind_for_ext(ext: Any) -> str:
    """输出扩展名 → files[].kind"""
    return _EXT_KIND.get(str(ext or "").lower().lstrip("."), "other")


def preview_type_for_ext(ext: Any) -> str:
    """输出扩展名 → preview.type"""
    ext = str(ext or "").lower().lstrip(".")
    kind = kind_for_ext(ext)
    if kind in ("image", "audio", "video", "text"):
        return kind
    if kind == "document" and ext == "pdf":
        return "pdf"
    return "none"


# ── 参数解析 ───────────────────────────────────────────────


def parse_float(
    value: Any,
    label: str,
    default: float | None = None,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    """解析浮点表单字段，失败抛中文 400。"""
    if value is None or str(value).strip() == "":
        if default is None:
            raise ToolError(f"缺少「{label}」参数，请填写后重试。", "missing_field", 400)
        result = float(default)
    else:
        try:
            result = float(str(value).strip())
        except (TypeError, ValueError, OverflowError):
            # 审计 A1：超大数字（1000…0）此前可能抛出未捕获的 OverflowError → 500
            raise ToolError(
                f"「{label}」必须是数字，收到的是「{value}」。请修改后重试。",
                "invalid_field",
                400,
            )
    if not math.isfinite(result):
        raise ToolError(f"「{label}」不是有效数字，请修改后重试。", "invalid_field", 400)
    if minimum is not None and result < minimum:
        raise ToolError(
            f"「{label}」不能小于 {minimum}，收到 {result:g}。请修改后重试。",
            "invalid_field",
            400,
        )
    if maximum is not None and result > maximum:
        raise ToolError(
            f"「{label}」不能大于 {maximum}，收到 {result:g}。请修改后重试。",
            "invalid_field",
            400,
        )
    return result


def parse_int(
    value: Any,
    label: str,
    default: int | None = None,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """解析整数表单字段，失败抛中文 400。"""
    if value is None or str(value).strip() == "":
        if default is None:
            raise ToolError(f"缺少「{label}」参数，请填写后重试。", "missing_field", 400)
        result = int(default)
    else:
        raw = str(value).strip()
        try:
            if re.fullmatch(r"[+-]?\d+\.0*", raw):
                # 审计 A1：超长数字 → float("1e999")/inf，int(inf) 会抛 OverflowError
                as_float = float(raw)
                if not math.isfinite(as_float):
                    raise OverflowError(raw)
                result = int(as_float)
            else:
                result = int(raw)
        except (TypeError, ValueError, OverflowError):
            raise ToolError(
                f"「{label}」必须是整数，收到的是「{value}」。请修改后重试。",
                "invalid_field",
                400,
            )
    if minimum is not None and result < minimum:
        raise ToolError(
            f"「{label}」不能小于 {minimum}，收到 {result}。请修改后重试。",
            "invalid_field",
            400,
        )
    if maximum is not None and result > maximum:
        raise ToolError(
            f"「{label}」不能大于 {maximum}，收到 {result}。请修改后重试。",
            "invalid_field",
            400,
        )
    return result


# ── 请求上下文 ─────────────────────────────────────────────


def json_body() -> dict:
    """安全读取 JSON 请求体：必须是 JSON 对象，空体返回 {}。

    审计 A3：JSON 数组/标量体此前会让 `request.get_json(...).get` 触发
    AttributeError → 500；这里统一转成中文 400，JSON 端点共用。
    """
    data = request.get_json(silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ToolError(
            "请求格式不正确：请提交 JSON 对象，不要提交数组或其它类型。",
            "invalid_body",
            400,
        )
    return data


def require_upload(field: str = "file"):
    """取必填上传文件；缺失时抛中文 400。"""
    storage = request.files.get(field)
    if storage is None or not getattr(storage, "filename", ""):
        raise ToolError("没有收到文件，请先选择要处理的文件后重试。", "missing_file", 400)
    return storage


def optional_upload(field: str):
    """取可选上传文件（文件名可能为空）。"""
    storage = request.files.get(field)
    if storage is None or not getattr(storage, "filename", ""):
        return None
    return storage


def require_uploads(field: str = "files", minimum: int = 1) -> list:
    """取多文件上传列表；数量不足抛中文 400。"""
    storages = [item for item in request.files.getlist(field) if item and item.filename]
    if len(storages) < minimum:
        raise ToolError("没有收到足够的文件，请重新选择后重试。", "missing_file", 400)
    return storages


def request_tool(default_id: str | None = None, default_name: str | None = None) -> tuple[str, str]:
    """读取请求里的 tool / tool_name，缺省时按端点/工具表兜底。"""
    body = json_body() if request.is_json else {}
    tool = (request.form.get("tool") or body.get("tool") or "").strip()
    tool_name = (request.form.get("tool_name") or body.get("tool_name") or "").strip()
    if not tool or not tool_name:
        mapped = config.ENDPOINT_TOOLS.get(request.path)
        if mapped:
            default_id = default_id or mapped[0]
            default_name = default_name or mapped[1]
    tool = tool or default_id or "tool"
    tool_name = tool_name or default_name or config.TOOL_NAMES.get(tool) or tool
    return tool, tool_name


def title_for(original_name: Any, output_names: Iterable[str]) -> str:
    """历史记录标题：原文件 → 输出文件。"""
    source = clean_basename(original_name) or "文件"
    names = [name for name in output_names if name]
    if not names:
        return source
    if len(names) == 1:
        return f"{source} → {names[0]}"
    return f"{source} → {len(names)} 个文件"
