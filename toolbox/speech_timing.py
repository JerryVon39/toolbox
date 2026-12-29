"""Relate contiguous decoded speech samples to the original media clock."""

from __future__ import annotations

import math
import tempfile
from bisect import bisect_left, bisect_right
from pathlib import Path

from . import config, storage
from .helpers import ToolError
from .subprocess_utils import run


def _fields(line):
    return dict(
        part.split("=", 1) for part in line.rstrip().split("|")[1:] if "=" in part
    )


def _clock(report, check):
    # FFprobe emits the stream and format *after* the frames. Keep the report
    # on disk so an hours-long recording costs memory only at discontinuities.
    rate = 0
    origin = None
    for i, line in enumerate(report):
        if not i % 4096:
            check()
        if line.startswith("stream|"):
            rate = int(_fields(line)["sample_rate"])
        elif line.startswith("format|"):
            origin = float(_fields(line)["start_time"])
    if rate <= 0 or origin is None or not math.isfinite(origin):
        raise ValueError("Missing audio clock")

    report.seek(0)
    points, shifts = [], []
    samples = 0
    for i, line in enumerate(report):
        if not i % 4096:
            check()
        if not line.startswith("frame|"):
            continue
        frame = _fields(line)
        seconds = float(frame["best_effort_timestamp_time"]) - origin
        offset = round((seconds - samples / rate) * 1000)
        # Container timestamps are frequently rounded to whole milliseconds.
        # Compare absolute counts instead of summing rounded packet durations.
        if not shifts or abs(offset - shifts[-1]) > 3:
            if shifts and offset < shifts[-1]:
                raise ValueError("Audio timestamps run backwards")
            points.append(round(samples * 1000 / rate))
            shifts.append(max(0, offset))
        samples += int(frame["nb_samples"])
    if not points:
        raise ValueError("Missing timestamped audio frames")
    return points, shifts


def on_media_clock(path, segments, check):
    """Rebase the same PCM timeline for Whisper, faster-whisper and Qwen."""
    if not segments or Path(path).suffix.lower() == ".wav":
        return segments, []
    try:
        with tempfile.TemporaryDirectory(
            dir=storage.temporary_upload_path("session").parent, prefix="clock-"
        ) as temp:
            report = Path(temp) / "audio.txt"
            probe = run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "frame=best_effort_timestamp_time,nb_samples:stream=sample_rate:format=start_time",
                    "-of",
                    "compact",
                    "-o",
                    str(report),
                    str(path),
                ],
                timeout=config.TIMEOUT_FFMPEG,
                check=check,
            )
            if probe.returncode:
                raise ValueError("Audio clock unavailable")
            with report.open("r", encoding="utf-8") as stream:
                points, shifts = _clock(stream, check)
    except (ToolError, OSError, KeyError, ValueError, OverflowError):
        check()
        return segments, [
            "无法核对原媒体音轨时间，已保留识别时间。请在烧录前试听并校订。"
        ]

    if shifts == [0]:
        return segments, []
    mapped = []
    crosses_gap = False
    for row in segments:
        start, end = (round(row[key] * 1000) for key in ("start", "end"))
        # The end of a cue is exclusive. At the exact cut it belongs to the
        # previous span while the following cue starts *after* the gap.
        left = bisect_right(points, start) - 1
        right = bisect_left(points, end) - 1
        crosses_gap |= left != right
        mapped.append(
            dict(
                row,
                start=(start + shifts[left]) / 1000,
                end=(end + shifts[right]) / 1000,
            )
        )
    return mapped, [
        "部分字幕跨越音轨中断处，已保留完整语句，请试听并校订。"
    ] if crosses_gap else []
