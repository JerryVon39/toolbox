"""Subtitle conversion, encoding and timeline adjustment."""

from __future__ import annotations

import codecs
import html
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from .helpers import ToolError, decode_legacy

ENCODINGS = {
    "auto": None,
    "utf-8": "utf-8",
    "utf-16le": "utf-16-le",
    "utf-16be": "utf-16-be",
    "gb18030": "gb18030",
    "big5": "big5",
    "shift_jis": "shift_jis",
    "windows-1252": "cp1252",
}
_BOMS = {
    codecs.BOM_UTF8: "utf-8", codecs.BOM_UTF16_LE: "utf-16le", codecs.BOM_UTF16_BE: "utf-16be",
}
_DEFAULT_FIELDS = "layer start end style name marginl marginr marginv effect text".split()
_SECTION = re.compile(r"\s*\[([^\]]+)\]\s*")
_TIMESTAMP = re.compile(r"([0-9]{1,5}):([0-5]?[0-9]):([0-5]?[0-9])\.([0-9]{1,3})")
_SRT_TIMING = re.compile(r"\s*([\d:]+[,.][0-9]{1,3})\s*-->\s*([\d:]+[,.][0-9]{1,3})([ \t].*)?\s*")
_SRT_STYLE = re.compile(r"<(/?)([bius])\s*>", re.IGNORECASE)
_TEXT_PART = re.compile(r"\\[Nnh{}]|\{[^{}]*\}|[^\\{]+|[\\{]")
_OVERRIDE = re.compile(r"\\(?:p\s*(?P<drawing>[0-9]+)|q\s*(?P<wrap>[0-3])|(?P<reset>r[^\\}]*))")
_ESCAPE_TEXT = {"\\N": "\n", "\\h": "\u00a0", "\\{": "{", "\\}": "}"}
_PREVIEW_CUES = 5
_PREVIEW_CHARS = 2400
_WINDOWS_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
SUPPORTED_FORMATS = frozenset({"srt", "ass", "ssa"})


def valid_download_name(name: str, extension: str) -> bool:
    stem, _, suffix = name.rpartition(".")
    return bool(stem and suffix == extension and not _WINDOWS_INVALID_FILENAME.search(name))


def set_download_name(file: dict[str, Any]) -> None:
    """Use the original subtitle name for downloads, leaving its stored identity intact."""
    source_name = file.get("source_name")
    if not isinstance(source_name, str):
        return
    stem, _, source_extension = source_name.rpartition(".")
    extension = str(file.get("name", "")).rpartition(".")[2].lower()
    allowed = {"srt": {"ass", "ssa", "vtt"}, "ass": {"srt"}, "vtt": {"srt"}}
    name = f"{stem}.{extension}"
    if source_extension.lower() not in allowed.get(extension, ()) or not valid_download_name(name, extension):
        return
    file["download_name"] = name
    query = urlencode({"download": 1, "download_name": name})
    file["url"] = f"{file['inline_url']}?{query}"


@dataclass(frozen=True)
class SubtitleResult:
    text: str
    preview: str
    count: int
    invalid: int
    empty: int
    encoding: str


def _decode(data: bytes, encoding: str) -> tuple[str, str]:
    bom, detected = next(
        ((bom, label) for bom, label in _BOMS.items() if data.startswith(bom)), (b"", None),
    )
    if detected and encoding not in ("auto", detected):
        raise ToolError("文件标记与所选编码不一致，请试试自动识别。", "subtitle_encoding_mismatch", 400)
    if detected:
        data = data[len(bom):]
        encoding = detected
    if encoding == "auto":
        head = data[:128]
        even = head[::2].count(b"\0")
        odd = head[1::2].count(b"\0")
        if odd >= 4 and odd > 3 * even:
            encoding = "utf-16le"
        elif even >= 4 and even > 3 * odd:
            encoding = "utf-16be"
    candidate = "utf-8" if encoding == "auto" else encoding
    try:
        text = data.decode(ENCODINGS[candidate])
        if "\0" not in text:
            return text, candidate
    except UnicodeDecodeError:
        if encoding == "auto" and b"\0" not in data:
            text, detected = decode_legacy(data, preview=True)
            return text, detected.replace("shift-jis", "shift_jis")
    raise ToolError("无法按所选编码读取字幕，请手动选择原文件编码。", "invalid_subtitle_encoding", 400)


def _milliseconds(value: str) -> int | None:
    match = _TIMESTAMP.fullmatch(value.strip())
    if not match:
        return None
    hour, minute, second, fraction = match.groups()
    return (int(hour) * 3600 + int(minute) * 60 + int(second)) * 1000 + int(fraction.ljust(3, "0"))


def _srt_time(value: int) -> str:
    seconds, milliseconds = divmod(value, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


def _event_values(payload: str, fields: list[str]) -> list[str]:
    if not {"start", "end", "text"}.issubset(fields):
        return []
    text_index = fields.index("text")
    left = payload.split(",", text_index)
    after_text = len(fields) - text_index - 1
    right = left[-1].rsplit(",", after_text)
    if len(left) != text_index + 1 or len(right) != after_text + 1:
        return []
    return left[:-1] + right


def _event_format(value: str) -> list[str]:
    columns = value.split(",", 64)
    return [field.strip().lower() for field in columns] if len(columns) <= 64 else []


def _visible_text(value: str, default_wrap: int) -> str:
    drawing = False
    wrap = default_wrap
    chunks = []
    for match in _TEXT_PART.finditer(value):
        part = match.group()
        if part.startswith("{") and part.endswith("}"):
            # Style transforms may contain override syntax, but don't change the
            # dialogue's literal text/drawing state.
            depth = 0
            tags = []
            for char in part:
                if char == "(":
                    depth += 1
                elif char == ")" and depth:
                    depth -= 1
                elif not depth:
                    tags.append(char)
            for override in _OVERRIDE.finditer("".join(tags)):
                if override["drawing"] is not None:
                    drawing = bool(override["drawing"].strip("0"))
                elif override["wrap"] is not None:
                    wrap = int(override["wrap"])
                else:
                    drawing, wrap = False, default_wrap
        elif not drawing:
            if part == "\\n":
                chunks.append("\n" if wrap == 2 else " ")
            else:
                chunks.append(_ESCAPE_TEXT.get(part, part))
    # Empty lines terminate cues in SubRip.
    return "\n".join(line for line in (line.strip() for line in "".join(chunks).split("\n")) if line)


def convert_ass(data: bytes, encoding: str) -> SubtitleResult:
    source, detected_encoding = _decode(data, encoding)
    section = ""
    found_events = False
    default_wrap = 0
    fields = _DEFAULT_FIELDS
    invalid = empty = 0
    cues = []
    for line in source.splitlines():
        if match := _SECTION.fullmatch(line):
            section = match[1].strip().lower()
            if section == "events":
                found_events = True
                fields = _DEFAULT_FIELDS
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        if section == "script info" and key == "wrapstyle" and value.strip() in {"0", "1", "2", "3"}:
            default_wrap = int(value)
        if section != "events":
            continue
        if key == "format":
            fields = _event_format(value)
        elif key == "dialogue":
            event = dict(zip(fields, _event_values(value, fields)))
            start = _milliseconds(event.get("start", ""))
            end = _milliseconds(event.get("end", ""))
            if start is None or end is None or end <= start:
                invalid += 1
                continue
            text = _visible_text(event["text"], default_wrap)
            if text:
                cues.append((start, end, text))
            else:
                empty += 1

    if not found_events or not cues:
        if not found_events:
            message = "找不到 [Events] 段，请检查是否为 ASS 或 SSA 字幕。"
        elif invalid:
            message = "没有可转换且时间轴有效的字幕，请检查原文件。"
        else:
            message = "没有可转换的文字字幕。"
        raise ToolError(message, "invalid_subtitle", 400)

    cues.sort(key=lambda cue: cue[0])
    blocks = [
        f"{index}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}"
        for index, (start, end, text) in enumerate(cues, 1)
    ]
    preview = "\n\n".join(blocks[:_PREVIEW_CUES])
    if len(preview) > _PREVIEW_CHARS:
        preview = preview[:_PREVIEW_CHARS].rstrip() + "\n…"
    srt = ("\n\n".join(blocks) + "\n").replace("\n", "\r\n")
    return SubtitleResult(srt, preview, len(cues), invalid, empty, detected_encoding)


def _read_srt(text: str):
    cues = []
    invalid = 0
    for block in re.split(r"\n[ \t]*\n+", text.replace("\r\n", "\n").replace("\r", "\n").strip()):
        lines = block.split("\n")
        timing = lines.pop(0)
        if timing.strip().isdigit() and lines:
            timing = lines.pop(0)
        match = _SRT_TIMING.fullmatch(timing)
        start = _milliseconds(match[1].replace(",", ".")) if match else None
        end = _milliseconds(match[2].replace(",", ".")) if match else None
        if start is None or end is None or end <= start or not lines:
            invalid += 1
            continue
        cues.append((start, end, match[3] or "", lines))
    return cues, invalid


def convert_webvtt(data: bytes, encoding: str, source_format: str):
    """Convert ordinary cues, preserving millisecond timing and supported inline emphasis."""
    text, detected = _decode(data, encoding)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    vtt = source_format == "vtt"
    lossy = False
    if vtt:
        blocks = re.split(r"\n[ \t]*\n+", text)
        header = blocks.pop(0)
        if not re.fullmatch(r"WEBVTT(?:[ \t][^\n]*)?(?:\n[^\n]*)*", header) or "-->" in header:
            raise ToolError("WebVTT 文件头无效，请检查 WEBVTT 标记和空行。", "invalid_subtitle", 400)
        lossy = header != "WEBVTT"
        cues = []
        for block in blocks:
            if re.match(r"^(?:NOTE|STYLE|REGION)(?:\s|$)", block):
                lossy = True
                continue
            lines = block.split("\n")
            if "-->" not in lines[0] and len(lines) > 1:
                lines.pop(0)
                lossy = True
            match = _SRT_TIMING.fullmatch(lines.pop(0))
            if not match or not lines:
                raise ToolError("WebVTT 包含缺少时间或正文的条目。", "invalid_subtitle", 400)
            def millis(value):
                return _milliseconds(("00:" if value.count(":") == 1 else "") + value)
            start, end = millis(match[1]), millis(match[2])
            if start is None or end is None or end <= start:
                raise ToolError("WebVTT 时间轴无效。", "invalid_subtitle", 400)
            cues.append((start, end, match[3], lines))
    else:
        cues, invalid = _read_srt(text)
        if invalid:
            raise ToolError("SRT 包含无效条目，请检查时间和正文。", "invalid_srt", 400)
    if not cues:
        raise ToolError("没有可转换的字幕。", "invalid_subtitle", 400)
    rendered = []
    for i, (start, end, settings, lines) in enumerate(cues, 1):
        timing = f"{_srt_time(start)} --> {_srt_time(end)}"
        if not vtt:
            timing = timing.replace(",", ".")
        body = "\n".join(lines)
        cleaned = re.sub(r"<(?!/?(?:b|i|u)>)(?:/?[A-Za-z][^>\n]*|[0-9][^>\n]*)>", "", body, flags=re.I)
        lossy |= bool(settings) or cleaned != body
        if vtt:
            cleaned = html.unescape(cleaned)
        else:
            cleaned = "".join(piece if re.fullmatch(r"</?[biu]>", piece, re.I)
                              else html.escape(piece, quote=False)
                              for piece in re.split(r"(</?[biu]>)", cleaned, flags=re.I))
        if not cleaned.strip():
            raise ToolError(f"第 {i} 条没有可显示的文字。", "invalid_subtitle", 400)
        rendered.append(f"{i}\n{timing}\n{cleaned}" if vtt else f"{timing}\n{cleaned}")
    output = ("" if vtt else "WEBVTT\n\n") + "\n\n".join(rendered) + "\n"
    preview = "\n\n".join(rendered[:_PREVIEW_CUES])[:_PREVIEW_CHARS]
    return SubtitleResult(output, preview, len(cues), 0, 0, detected), lossy


def editable_srt(data: bytes, encoding: str):
    if encoding not in ENCODINGS:
        raise ToolError("请选择可用的字幕编码。", "invalid_encoding", 400)
    text, _ = _decode(data, encoding)
    cues, invalid = _read_srt(text)
    if invalid or not cues:
        raise ToolError(f"有 {invalid} 条字幕缺少有效时间或正文，请检查 SRT 后重试。",
                        "invalid_srt", 400)
    return [dict(start=_srt_time(start), end=_srt_time(end), suffix=suffix, text="\n".join(lines))
            for start, end, suffix, lines in cues]


def _ass_time(value: int, *, round_up=False) -> str:
    seconds, centiseconds = divmod((value + (9 if round_up else 0)) // 10, 100)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}.{centiseconds:02}"


def _srt_style_text(lines: list[str]) -> str:
    pieces = []
    for line in lines:
        # Break literal ASS escapes and quote braces before inserting any style overrides.
        escaped = re.sub(r"\\(?=[Nnh])", lambda _: "\\\u2060", line)
        escaped = escaped.replace("{", r"\{").replace("}", r"\}")
        pieces.append(_SRT_STYLE.sub(
            lambda match: "{\\" + match[2].lower() + ("0" if match[1] else "1") + "}", escaped
        ))
    return r"\N".join(pieces)


def convert_srt(data: bytes, encoding: str, font_size: int) -> SubtitleResult:
    source, detected_encoding = _decode(data, encoding)
    cues, invalid = _read_srt(source)
    if not cues:
        raise ToolError("没有可转换的 SRT 字幕，请检查时间轴。", "invalid_subtitle", 400)
    cues.sort(key=lambda cue: cue[0])
    dialogues = [
        f"Dialogue: 0,{_ass_time(start)},{_ass_time(end, round_up=True)},Default,,0,0,0,,{_srt_style_text(lines)}"
        for start, end, _, lines in cues
    ]
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,Arial,{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        "0,0,0,0,100,100,0,0,1,2,1,2,30,30,32,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    preview = "\n\n".join(
        "\n".join([f"{_ass_time(start)} → {_ass_time(end, round_up=True)}", *lines])
        for start, end, _, lines in cues[:_PREVIEW_CUES]
    )
    if len(preview) > _PREVIEW_CHARS:
        preview = preview[:_PREVIEW_CHARS].rstrip() + "\n…"
    ass = (header + "\n".join(dialogues) + "\n").replace("\n", "\r\n")
    return SubtitleResult(ass, preview, len(cues), invalid, 0, detected_encoding)


def prepare_burn_subtitles(data: bytes, extension: str, offset_ms: int, encoding: str = "auto") -> str:
    source, _ = _decode(data, encoding)
    if not offset_ms:
        return source
    if extension == "srt":
        cues, invalid = _read_srt(source)
        kept = [(max(0, start + offset_ms), end + offset_ms, settings, lines)
                for start, end, settings, lines in cues if end + offset_ms > 0]
        if invalid:
            raise ToolError("SRT 包含无效时间轴，无法应用偏移。", "invalid_subtitle", 400)
        if kept:
            blocks = ["\n".join([str(index), f"{_srt_time(start)} --> {_srt_time(end)}{settings}", *lines])
                      for index, (start, end, settings, lines) in enumerate(kept, 1)]
            return "\n\n".join(blocks) + "\n"
    else:
        shifted = _shift_ass(source, offset_ms)
        if shifted is not None:
            return shifted
    raise ToolError("偏移后没有可显示的字幕，请调整偏移量。", "empty_subtitle_timeline", 400)


def _shift_ass(source: str, offset_ms: int) -> str | None:
    section = ""
    fields = _DEFAULT_FIELDS
    lines = []
    visible = False
    for line in source.splitlines():
        if match := _SECTION.fullmatch(line):
            section = match[1].strip().lower()
            fields = _DEFAULT_FIELDS
        key, sep, payload = line.partition(":")
        kind = key.strip().lower()
        if section == "events":
            if kind == "format":
                fields = _event_format(payload)
            if kind == "dialogue":
                values = _event_values(payload, fields)
                times = dict(zip(fields, values))
                start = _milliseconds(times.get("start", ""))
                end = _milliseconds(times.get("end", ""))
                if start is None or end is None or end <= start:
                    raise ToolError("ASS 或 SSA 包含无效时间轴，无法应用偏移。", "invalid_subtitle", 400)
                if end + offset_ms <= 0:
                    continue
                values[fields.index("start")] = _ass_time(max(0, start + offset_ms))
                values[fields.index("end")] = _ass_time(end + offset_ms, round_up=True)
                line = key + sep + ",".join(values)
                visible = True
        lines.append(line)
    return "\n".join(lines) + "\n" if visible else None
