"""文本与工具：编码转换、CSV↔JSON、二维码、校验和、Markdown 预览。"""

from __future__ import annotations

import codecs
import csv
import io
import json
import math

from flask import Blueprint, request

from .. import config, storage
from ..textio import chunked_hash, read_text_file, read_upload_bytes, sanitize_html
from ..helpers import (
    ToolError,
    clean_basename,
    decode_bytes,
    display_encoding,
    format_size,
    json_body,
    make_id,
    ok,
    safe_ext,
    safe_stem,
    title_for,
    tool_route,
)

bp = Blueprint("text_tools", __name__)

_TEXT_EXTS = {"txt", "csv", "md", "markdown", "json", "html", "htm", "xml", "log"}
_ENCODING_CANONICAL = {
    "utf8": "utf-8",
    "utf-8": "utf-8",
    "gbk": "gbk",
    "gb2312": "gb18030",
    "gb18030": "gb18030",
    "shift-jis": "shift-jis",
    "shift_jis": "shift-jis",
    "sjis": "shift-jis",
    "latin-1": "latin-1",
    "latin1": "latin-1",
    "big5": "big5",
    "auto": "auto",
}


def _canonical_encoding(raw: str) -> str:
    key = str(raw or "").strip().lower()
    if not key:
        raise ToolError("请选择编码后再转换。", "missing_field", 400)
    return _ENCODING_CANONICAL.get(key, key)


def _lookup_codec(name: str) -> str:
    """校验编码名是真正的「字节 ↔ 文本」编解码器（排除 rot13 等文本变换）。"""
    try:
        codec = codecs.lookup(name)
    except LookupError:
        raise ToolError(
            f"不支持的编码「{name}」。"
            "可用编码：UTF-8、GBK、GB18030、Shift-JIS、Big5、Latin-1。",
            "invalid_encoding",
            400,
        )
    if not getattr(codec, "_is_text_encoding", True):
        raise ToolError(
            f"不支持的编码「{name}」，它不是可用于文件转换的文本编码。"
            "可用编码：UTF-8、GBK、GB18030、Shift-JIS、Big5、Latin-1。",
            "invalid_encoding",
            400,
        )
    # 双重保险：真正尝试一次空字符串的编解码
    try:
        b"".decode(codec.name)
        "".encode(codec.name)
    except (LookupError, UnicodeError):
        raise ToolError(
            f"不支持的编码「{name}」，它不是可用于文件转换的文本编码。",
            "invalid_encoding",
            400,
        )
    return codec.name


# ── 编码转换 ───────────────────────────────────────────────


@bp.post("/api/text/convert-encoding")
@tool_route
def convert_encoding():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要转换编码的文本文件。", "missing_file", 400)

    from_raw = _canonical_encoding(str(request.form.get("from") or "auto"))
    to_raw = _canonical_encoding(str(request.form.get("to") or "utf-8"))
    if to_raw == "auto":
        raise ToolError(
            "目标编码不能是「自动检测」，请明确选择 UTF-8 / GBK / Shift-JIS 等编码。",
            "invalid_encoding",
            400,
        )
    to_codec = _lookup_codec(to_raw)

    # 审计 B5：限制单文件内存占用，超过 TEXT_FILE_LIMIT 返回 413
    data = read_upload_bytes(upload, "文本文件")

    if from_raw == "auto":
        text, actual = decode_bytes(data, strict=True)
    else:
        from_codec = _lookup_codec(from_raw)
        if from_codec == "utf-16" and (not data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
                                      or data.startswith(codecs.BOM_UTF32_LE)):
            raise ToolError("缺少有效的 UTF-16 标记，请检查原编码或指定 UTF-16 LE / BE。", "decode_failed", 400)
        if from_codec in ("utf-16-le", "utf-16-be") and data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            raise ToolError("文件带有编码标记，请改用自动检测。", "decode_failed", 400)
        try:
            text = data.decode("utf-8-sig" if from_codec == "utf-8" else from_codec)
        except UnicodeError:
            raise ToolError(
                f"无法按 {display_encoding(from_raw)} 解码该文件："
                "文件内容不是有效的该编码文本。"
                "请选择「自动检测」或正确的原始编码后重试。",
                "decode_failed",
                400,
            )
        actual = from_raw

    try:
        encoded = text.encode(to_codec)
    except (UnicodeEncodeError, LookupError):
        raise ToolError(
            f"目标编码 {display_encoding(to_raw)} 无法表示文件中的部分字符，"
            "请改用 UTF-8 后重试。",
            "encode_failed",
            400,
        )
    except Exception:  # noqa: BLE001 - 极端编码错误也必须是中文 400
        raise ToolError(
            f"无法用目标编码 {display_encoding(to_raw)} 保存该文件，请改用 UTF-8 后重试。",
            "encode_failed",
            400,
        )

    src_ext = safe_ext(upload.filename, "txt")
    out_ext = src_ext if src_ext in _TEXT_EXTS else "txt"
    out_name = f"{safe_stem(upload.filename)}_enc_{make_id()}.{out_ext}"
    out_path = storage.pending_output_path("documents", out_name)
    out_path.write_bytes(encoded)

    entry = storage.publish_output("documents", out_path)
    meta = [
        {"label": "原始编码", "value": display_encoding(actual)},
        {"label": "目标编码", "value": display_encoding(to_raw)},
        {"label": "字符数", "value": str(len(text))},
        {"label": "大小", "value": format_size(entry["size_bytes"])},
    ]
    data_payload = storage.result_data(
        "file", files=[entry], meta=meta, preview=storage.preview_for_file(entry)
    )
    storage.record_tool_history(
        data_payload,
        title_for(upload.filename, [out_name]),
        "text-encoding",
        "编码转换",
    )
    return ok(data_payload, f"已从 {display_encoding(actual)} 转换为 {display_encoding(to_raw)}")


# ── CSV → JSON ─────────────────────────────────────────────

_CSV_DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}
# Process-wide parser setting. A single field may occupy the entire upload.
csv.field_size_limit(max(csv.field_size_limit(), config.TEXT_FILE_LIMIT))
_CSV_LEGACY_ENCODINGS = ("gb18030", "big5", "shift-jis")
_CSV_ENCODINGS = {
    "utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "gbk",
    "latin-1", *_CSV_LEGACY_ENCODINGS,
}


def _read_csv(upload) -> tuple[str, str]:
    selected = _canonical_encoding(request.form.get("encoding", "auto"))
    if selected != "auto" and selected not in _CSV_ENCODINGS:
        raise ToolError("请选择支持的 CSV 原始编码。", "invalid_encoding", 400)

    raw = read_upload_bytes(upload, "CSV 文件")
    encoding = selected
    if encoding == "auto":
        if raw.startswith(codecs.BOM_UTF8):
            encoding = "utf-8-sig"
        elif raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            encoding = "utf-32"
        elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16"
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                pass
            else:
                if "\0" in text:
                    raise ToolError("该 CSV 含空字节，请选择文件的原始编码。", "unknown_csv_encoding", 400)
                return text, "utf-8"

        if encoding == "auto":
            match = None
            for candidate in _CSV_LEGACY_ENCODINGS:
                try:
                    text = raw.decode(candidate)
                except UnicodeDecodeError:
                    continue
                if match is None:
                    match = (text, candidate)
                elif text != match[0]:
                    raise ToolError(
                        "该 CSV 可按多种编码解读，结果不同。请选择文件的原始编码后重试。",
                        "ambiguous_csv_encoding",
                        400,
                    )
            if match is not None:
                return match
            raise ToolError("无法自动识别 CSV 编码。请选择文件的原始编码。", "unknown_csv_encoding", 400)

    try:
        # Explicit UTF-8 imports must also strip a BOM, so it is never a column name.
        codec = "utf-8-sig" if encoding == "utf-8" else encoding
        return raw.decode(codec), encoding
    except UnicodeError as exc:
        raise ToolError(
            f"无法按 {display_encoding(encoding)} 解码该 CSV，请选择正确的原始编码。",
            "decode_failed",
            400,
        ) from exc


def _csv_options() -> tuple[str, bool]:
    delimiter = _CSV_DELIMITERS.get(request.form.get("delimiter", "comma"))
    values = request.form.get("values", "text")
    if delimiter is None or values not in ("text", "json"):
        raise ToolError("请选择支持的 CSV 分隔符和单元格格式。", "invalid_csv_options", 400)
    return delimiter, values == "json"


def _reject_json_constant(token):
    raise ValueError(token)


class _JsonNumber(str):
    """A numeric token validated by the JSON decoder, distinct from a quoted string."""


def _finite_json_float(token):
    if not math.isfinite(float(token)):
        raise ValueError(token)
    return _JsonNumber(token)


def _table_json(value):
    # Preserve every decimal digit, including inside arrays and objects. Only
    # tokens from parse_float may be emitted without quoting or escaping.
    if isinstance(value, _JsonNumber):
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(_table_json(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _table_json(v)
                              for k, v in value.items()) + "}"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _parse_json_value(text):
    return json.loads(text, parse_constant=_reject_json_constant, parse_float=_finite_json_float)


def _typed_csv_row(row: dict, extra_column: str, line: int) -> dict:
    result = {}
    for name, value in row.items():
        try:
            if name == extra_column:
                result[name] = [None if cell == "" else _parse_json_value(cell) for cell in value]
            elif value not in (None, ""):
                result[name] = _parse_json_value(value)
        except (ValueError, RecursionError) as exc:
            raise ToolError(
                f"CSV 第 {line} 行的「{name}」列包含无效 JSON 值。",
                "invalid_csv_cell",
                400,
            ) from exc
    return result


def _csv_cell(value, typed: bool):
    if typed or isinstance(value, (dict, list)):
        return _table_json(value)
    return value


def _check_table_size(cells: int) -> None:
    if cells > config.CSV_CELL_LIMIT:
        raise ToolError(
            f"表格展开后超过 {config.CSV_CELL_LIMIT:,} 个单元格，请拆分文件或减少列数。",
            "table_too_large", 413,
        )


class _TableOutput:
    """Write UTF-8 a row at a time, bounding quoting and repeated header expansion."""

    def __init__(self, stream, limit):
        self.stream = stream
        self.limit = limit
        self.written = 0

    def write(self, text):
        data = text.encode("utf-8")
        if self.written + len(data) > self.limit:
            raise ToolError(
                f"转换结果超过 {format_size(self.limit)}，请拆分文件后重试。",
                "table_too_large", 413,
            )
        self.stream.write(data)
        self.written += len(data)
        return len(text)


@bp.post("/api/text/csv-to-json")
@tool_route
def csv_to_json():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要转换的 CSV 文件。", "missing_file", 400)
    delimiter, typed = _csv_options()
    text, encoding = _read_csv(upload)
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    out_name = f"{safe_stem(upload.filename)}_json_{make_id()}.json"
    out_path = storage.pending_output_path("documents", out_name)
    try:
        columns = list(reader.fieldnames or [])
        _check_table_size(len(columns))
        # Reserve original headers so a generated name cannot overwrite a real column.
        reserved = set(columns)
        seen = set()
        next_suffix = {}
        unique_columns = []
        for column in columns:
            name = column
            if column in seen:
                suffix = next_suffix.get(column, 2)
                while f"{column}_{suffix}" in reserved:
                    suffix += 1
                name = f"{column}_{suffix}"
                reserved.add(name)
                next_suffix[column] = suffix + 1
            seen.add(column)
            unique_columns.append(name)
        reader.fieldnames = unique_columns
        extra_column = "_extra_columns"
        suffix = 2
        while extra_column in reserved:
            extra_column = f"_extra_columns_{suffix}"
            suffix += 1
        reader.restkey = extra_column
        row_count = extra_rows = cells = 0
        with out_path.open("wb") as stream:
            output = _TableOutput(stream, config.TABLE_JSON_OUTPUT_LIMIT)
            output.write("[\n")
            for row in reader:
                cells += len(columns) + len(row.get(extra_column, ()))
                _check_table_size(cells)
                if typed:
                    row = _typed_csv_row(row, extra_column, reader.line_num)
                if extra_column in row:
                    extra_rows += 1
                if row_count:
                    output.write(",\n")
                output.write("  " + (_table_json(row) if typed else json.dumps(row, ensure_ascii=False)))
                row_count += 1
            if not row_count:
                raise ToolError(
                    "CSV 内容为空，或没有可解析的数据行。请换一个有数据的 CSV 文件重试。",
                    "empty_csv", 400,
                )
            output.write("\n]")
        entry = storage.publish_output("documents", out_path)
    except csv.Error as exc:
        raise ToolError(
            f"无法解析该 CSV（第 {reader.reader.line_num} 行附近）：{exc}。请核对分隔符和引号。",
            "invalid_csv",
            400,
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise ToolError("CSV 包含无法导出的单元格值。", "invalid_csv_cell", 400) from exc
    finally:
        storage.remove_quietly(out_path)
    meta = [
        {"label": "行数", "value": str(row_count)},
        {"label": "列数", "value": str(len(columns))},
        {"label": "原始编码", "value": display_encoding(encoding)},
        {"label": "大小", "value": format_size(entry["size_bytes"])},
    ]
    warnings = []
    if columns != unique_columns:
        warnings.append("发现重名列，已为重复列添加编号后缀，保留了所有列的值。")
    if extra_rows:
        warnings.append(f"{extra_rows} 行比表头多出的值已按原顺序保存在「{extra_column}」数组中。")
    data_payload = storage.result_data(
        "file", files=[entry], meta=meta, preview=storage.preview_for_file(entry),
        extra={"warnings": warnings} if warnings else None,
    )
    storage.record_tool_history(
        data_payload,
        title_for(upload.filename, [out_name]),
        "csv-to-json",
        "CSV 转 JSON",
    )
    return ok(data_payload, f"已转换 {row_count} 行数据为 JSON")


# ── JSON → CSV ─────────────────────────────────────────────


@bp.post("/api/text/json-to-csv")
@tool_route
def json_to_csv():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要转换的 JSON 文件。", "missing_file", 400)
    delimiter, typed = _csv_options()
    encoding = request.form.get("encoding", "utf-8")
    if encoding not in ("utf-8", "utf-8-sig"):
        raise ToolError("CSV 输出编码请选择 UTF-8 或 UTF-8 BOM。", "invalid_csv_options", 400)
    text, _encoding = read_text_file(upload, "JSON 文件")
    try:
        parsed = _parse_json_value(text)
    except json.JSONDecodeError as exc:
        raise ToolError(
            f"JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}。"
            "请检查文件格式后重试。",
            "invalid_json",
            400,
        )
    except (ValueError, RecursionError) as exc:
        raise ToolError("JSON 包含无法导出的数值或嵌套结构。", "invalid_json", 400) from exc
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list) or not parsed:
        raise ToolError(
            "JSON 内容为空或不是数组。请提供对象数组（例如 [{\"a\": 1}]）后重试。",
            "invalid_json",
            400,
        )
    if not all(isinstance(row, dict) for row in parsed):
        raise ToolError(
            "JSON 必须是对象数组（每个元素都是 {…}）才能转换为 CSV。",
            "invalid_json",
            400,
        )

    fieldnames = list(dict.fromkeys(key for row in parsed for key in row))
    if not fieldnames:
        raise ToolError("JSON 对象没有可用的列名。", "empty_csv_columns", 400)
    _check_table_size(len(parsed) * len(fieldnames))
    out_name = f"{safe_stem(upload.filename)}_csv_{make_id()}.csv"
    out_path = storage.pending_output_path("documents", out_name)
    try:
        with out_path.open("wb") as stream:
            output = _TableOutput(stream, config.TEXT_FILE_LIMIT)
            if encoding == "utf-8-sig":
                output.write("\ufeff")
            writer = csv.DictWriter(output, fieldnames=fieldnames, delimiter=delimiter)
            writer.writeheader()
            for row in parsed:
                writer.writerow({name: _csv_cell(value, typed) for name, value in row.items()})
        entry = storage.publish_output("documents", out_path)
    except (ValueError, RecursionError, csv.Error) as exc:
        raise ToolError("JSON 包含无法导出的单元格值，请检查文件内容。", "invalid_json", 400) from exc
    finally:
        storage.remove_quietly(out_path)
    meta = [
        {"label": "行数", "value": str(len(parsed))},
        {"label": "列数", "value": str(len(fieldnames))},
        {"label": "大小", "value": format_size(entry["size_bytes"])},
    ]
    data_payload = storage.result_data(
        "file", files=[entry], meta=meta, preview=storage.preview_for_file(entry)
    )
    storage.record_tool_history(
        data_payload,
        title_for(upload.filename, [out_name]),
        "json-to-csv",
        "JSON 转 CSV",
    )
    return ok(data_payload, f"已转换 {len(parsed)} 行数据为 CSV")


# ── 二维码 ─────────────────────────────────────────────────


@bp.post("/api/tools/qrcode")
@tool_route
def qrcode_generate():
    body = json_body()
    text = str(body.get("text") or request.form.get("text") or "").strip()
    if not text:
        raise ToolError(
            "请输入要生成二维码的内容（网址、文本或联系方式）。",
            "missing_field",
            400,
        )
    try:
        import qrcode  # noqa: PLC0415 - 惰性导入
    except Exception:  # noqa: BLE001
        raise ToolError(
            "未安装 qrcode，无法生成二维码。"
            "请运行 pip install \"qrcode[pil]\" 后重启工具箱。",
            "engine_missing",
            503,
        )

    buffer = io.BytesIO()
    try:
        qr = qrcode.QRCode(box_size=10, border=2)
        qr.add_data(text)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        image.save(buffer, format="PNG")
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            f"生成二维码失败：{exc}。内容可能过长，请缩短后重试。",
            "qrcode_failed",
            400,
        )

    out_name = f"qrcode_{make_id()}.png"
    out_path = storage.pending_output_path("media", out_name)
    out_path.write_bytes(buffer.getvalue())

    entry = storage.publish_output("media", out_path)
    meta = [
        {"label": "内容长度", "value": f"{len(text)} 字符"},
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
        f"二维码 · {len(text)} 字符",
        "qrcode",
        "二维码",
    )
    return ok(data, "二维码生成完成")


# ── 文件校验 ───────────────────────────────────────────────


@bp.post("/api/tools/checksum")
@tool_route
def checksum():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要计算校验和的文件。", "missing_file", 400)
    filename = clean_basename(upload.filename)
    # 审计 B5：分块读取更新哈希，不把整个文件读进内存（也不拒绝大文件）
    total, digests = chunked_hash(upload.stream, ("md5", "sha256"))

    fields = [
        {"label": "文件名", "value": filename},
        {"label": "大小", "value": format_size(total)},
        {"label": "MD5", "value": digests["md5"], "copy": True},
        {"label": "SHA256", "value": digests["sha256"], "copy": True},
    ]
    data = storage.result_data(
        "fields",
        fields=fields,
        extra={"size_bytes": total, "digests": digests},
        meta=[{"label": "算法", "value": "MD5 / SHA-256"}],
    )
    return ok(data, "校验和计算完成")


# ── Markdown 预览 ──────────────────────────────────────────


@bp.post("/api/tools/markdown-preview")
@tool_route
def markdown_preview():
    body = json_body()
    text = str(body.get("text") or request.form.get("text") or "")
    if not text.strip():
        raise ToolError("请输入 Markdown 内容后再渲染。", "missing_field", 400)
    try:
        import markdown as markdown_lib  # noqa: PLC0415 - 惰性导入
    except Exception:  # noqa: BLE001
        raise ToolError(
            "未安装 markdown，无法渲染预览。"
            "请运行 pip install markdown 后重启工具箱。",
            "engine_missing",
            503,
        )
    try:
        html = markdown_lib.markdown(
            text,
            extensions=["extra", "codehilite", "tables", "fenced_code"],
        )
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            f"Markdown 渲染失败：{exc}。请检查内容后重试。",
            "render_failed",
            500,
        )
    # 审计 S1：markdown 允许内联 HTML，输出前做白名单清洗（去 script/on*/javascript:）
    html = sanitize_html(html)
    data = storage.result_data(
        "html",
        html=html,
        meta=[{"label": "字数", "value": str(len(text))}],
    )
    return ok(data, "Markdown 渲染完成")
