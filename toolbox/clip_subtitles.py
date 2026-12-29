"""Rebase embedded subtitle tracks before muxing an exact video selection."""

from __future__ import annotations

from . import config, storage, subtitles
from .helpers import ToolError, make_id


class UnsupportedTrack(Exception):
    """This track cannot be safely cut for the requested container."""


def _srt(text, begin, end, *, single):
    cues, invalid = subtitles._read_srt(text)
    if invalid:
        raise UnsupportedTrack("含有无法解析的字幕时间或正文")
    blocks = []
    previous = 0
    for start, stop, suffix, lines in cues:
        start, stop = max(begin, start) - begin, min(end, stop) - begin
        if start >= stop:
            continue
        if single and start < previous:
            # mov_text cannot show two simultaneous cues on the same track.
            raise UnsupportedTrack("字幕时间重叠，请改用 MKV 保留重叠字幕")
        previous = stop
        timing = f"{subtitles._srt_time(start)} --> {subtitles._srt_time(stop)}{suffix}"
        blocks.append("\n".join([str(len(blocks) + 1), timing, *lines]))
    return "\n\n".join(blocks) + "\n" if blocks else None


def _ass(text, begin, end):
    # Keep styles, positioning, layers, and the text (including embedded commas).
    fields = subtitles._DEFAULT_FIELDS
    lines = []
    kept = False
    for line in text.splitlines():
        key, _, payload = line.partition(":")
        if key.strip().lower() == "format" and "start" in payload.lower():
            fields = subtitles._event_format(payload)
        if key.strip().lower() == "dialogue":
            values = subtitles._event_values(payload, fields)
            event = dict(zip(fields, values))
            start = subtitles._milliseconds(event.get("start", ""))
            stop = subtitles._milliseconds(event.get("end", ""))
            if start is None or stop is None or stop <= start:
                raise UnsupportedTrack("ASS 时间轴无效")
            start, stop = max(begin, start) - begin, min(end, stop) - begin
            if start >= stop:
                continue
            if start // 10 == stop // 10:
                raise UnsupportedTrack("裁剪后有字幕短于 ASS 的最小时间单位")
            values[fields.index("start")] = subtitles._ass_time(start)
            values[fields.index("end")] = subtitles._ass_time(stop)
            line = key + ":" + ",".join(values)
            kept = True
        lines.append(line)
    return "\n".join(lines) + "\n" if kept else None


def prepare(path, stream, target, start, duration, execute, scratch):
    """Extract on the source playback clock, intersect cues, then rebase to zero."""
    codec = stream.get("codec")
    ass = codec in {"ass", "ssa"} and target == "mkv"
    ext = "ass" if ass else "srt"
    file = storage.temporary_upload_path(f"clip_{make_id()}.{ext}")
    scratch.append(file)
    result = execute([
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
        "-map", f"0:{stream['index']}", "-c:s", "copy" if ass or codec == "subrip" else "srt",
        "-fs", str(config.SUBTITLE_FILE_LIMIT + 1), str(file),
    ], timeout=config.TIMEOUT_FFMPEG)
    if result.returncode or not file.is_file():
        raise UnsupportedTrack("无法读取原始字幕")
    if file.stat().st_size > config.SUBTITLE_FILE_LIMIT:
        raise UnsupportedTrack("字幕超过单轨处理上限")
    try:
        text = file.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UnsupportedTrack("字幕编码无效") from exc
    begin = round(start * 1000)
    end = begin + round(duration * 1000)
    if ass:
        clipped = _ass(text, begin, end)
    else:
        clipped = _srt(text, begin, end, single=target in {"mp4", "mov"})
    if clipped is None:
        return None
    file.write_text(clipped, encoding="utf-8", newline="\n")
    return file


def omission(reason, index, allowed):
    message = f"第 {index} 条字幕轨{reason}。"
    if not allowed:
        raise ToolError(
            message + "已停止精确裁剪。可更换输出格式，或勾选「允许省略无法精确裁剪的字幕轨」后重试。",
            "subtitle_clip_unsupported", 422,
        )
    return "已省略" + message
