"""Convert ASS/SSA dialogue to plain UTF-8 SubRip subtitles."""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from .helpers import ToolError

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
_TEXT_PART = re.compile(r"\\[Nnh{}]|\{[^{}]*\}|[^\\{]+|[\\{]")
_OVERRIDE = re.compile(r"\\(?:p\s*(?P<drawing>[0-9]+)|q\s*(?P<wrap>[0-3])|(?P<reset>r[^\\}]*))")
_ESCAPE_TEXT = {"\\N": "\n", "\\h": "\u00a0", "\\{": "{", "\\}": "}"}
_PREVIEW_CUES = 5
_PREVIEW_CHARS = 2400
_WINDOWS_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


def valid_srt_name(name: str) -> bool:
    stem, _, extension = name.rpartition(".")
    return bool(stem and extension == "srt" and not _WINDOWS_INVALID_FILENAME.search(name))


def set_download_name(file: dict[str, Any]) -> None:
    """Use the original subtitle name for downloads, leaving its stored identity intact."""
    source_name = file.get("source_name")
    if not isinstance(source_name, str):
        return
    stem, _, extension = source_name.rpartition(".")
    name = f"{stem}.srt"
    if extension.lower() not in {"ass", "ssa"} or not valid_srt_name(name):
        return
    file["download_name"] = name
    query = urlencode({"download": 1, "download_name": name})
    file["url"] = f"{file['inline_url']}?{query}"


@dataclass(frozen=True)
class SubtitleResult:
    srt: str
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
    codecs_to_try = ("utf-8", "gb18030") if encoding == "auto" else (encoding,)
    for candidate in codecs_to_try:
        try:
            text = data.decode(ENCODINGS[candidate])
        except UnicodeDecodeError:
            continue
        if "\0" not in text:
            return text, candidate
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


def _event_fields(payload: str, fields: list[str]) -> dict[str, str]:
    if not {"start", "end", "text"}.issubset(fields):
        return {}
    text_index = fields.index("text")
    left = payload.split(",", text_index)
    after_text = len(fields) - text_index - 1
    right = left[-1].rsplit(",", after_text)
    if len(left) != text_index + 1 or len(right) != after_text + 1:
        return {}
    return dict(zip(fields, left[:-1] + right))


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
            columns = value.split(",", 64)
            fields = [field.strip().lower() for field in columns] if len(columns) <= 64 else []
        elif key == "dialogue":
            event = _event_fields(value, fields)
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
