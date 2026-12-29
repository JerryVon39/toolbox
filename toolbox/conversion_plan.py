"""Resolve one server-probed input into a stream plan and FFmpeg arguments."""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field

from . import capabilities, clip_subtitles, config, video_options
from .helpers import ToolError, clean_basename, safe_ext

_AUDIO_CODEC_ARGS = {
    "mp3": ["-codec:a", "libmp3lame", "-q:a", "2"],
    "wav": ["-codec:a", "pcm_s16le"],
    "ogg": ["-codec:a", "libvorbis", "-q:a", "5"],
    "flac": ["-codec:a", "flac"],
    "m4a": ["-codec:a", "aac", "-b:a", "192k"],
    "aac": ["-codec:a", "aac", "-b:a", "192k"],
    "opus": ["-codec:a", "libopus", "-b:a", "128k"],
    "wma": ["-codec:a", "wmav2", "-b:a", "192k"],
}

_VIDEO_CODEC_ARGS = {
    "mp4": ["-codec:v", "libx264", "-preset", "fast", "-crf", "23",
            "-codec:a", "aac", "-b:a", "192k"],
    "mkv": ["-codec:v", "libx264", "-preset", "fast", "-crf", "23",
            "-codec:a", "aac", "-b:a", "192k"],
    "mov": ["-codec:v", "libx264", "-preset", "fast", "-crf", "23",
            "-codec:a", "aac", "-b:a", "192k"],
    "avi": ["-codec:v", "mpeg4", "-q:v", "4", "-codec:a", "libmp3lame", "-q:a", "3"],
    "webm": ["-codec:v", "libvpx", "-b:v", "1M", "-codec:a", "libopus", "-b:a", "128k"],
    "wmv": ["-codec:v", "wmv2", "-b:v", "2M", "-codec:a", "wmav2", "-b:a", "192k"],
}

_VIDEO_SUBTITLE_ENCODERS = {"mkv": "ass", "webm": "webvtt", "mp4": "mov_text", "mov": "mov_text"}
_MKV_COPY_SUBTITLES = {"ass", "ssa", "subrip", "dvd_subtitle", "dvb_subtitle", "hdmv_pgs_subtitle"}
_TEXT_SUBTITLE_CODECS = {
    "ass", "eia_608", "jacosub", "microdvd", "mov_text", "mpl2", "pjs", "realtext",
    "sami", "srt", "ssa", "stl", "subrip", "subviewer", "subviewer1", "text", "ttml",
    "vplayer", "webvtt",
}

_PROBE_FIELDS = (
    "format=format_name,duration,start_time:"
    "stream=index,codec_type,codec_name,channels,width,height,sample_aspect_ratio,pix_fmt,duration,start_time:"
    "stream_tags=language,title,filename,mimetype,rotate,DURATION:"
    "stream_disposition=default,forced,attached_pic,timed_thumbnails,still_image:stream_side_data=rotation"
)
_CODEC_NAMES = {
    "libx264": "h264", "libvpx": "vp8", "libmp3lame": "mp3", "libvorbis": "vorbis", "libopus": "opus",
}


def _seconds(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _timestamp(value):
    """Matroska DURATION tags often describe the absolute end PTS."""
    if not isinstance(value, str) or value.count(":") != 2:
        return None
    hours, minutes, seconds = value.split(":")
    if not hours.isdigit() or not minutes.isdigit() or len(hours) > 8 or len(minutes) > 2:
        return None
    seconds = _seconds(seconds)
    if seconds is None or not 0 <= seconds < 60 or int(minutes) >= 60:
        return None
    return int(hours) * 3600 + int(minutes) * 60 + seconds


def _rotation(stream):
    values = [row["rotation"] for row in stream.get("side_data_list", []) if "rotation" in row]
    angle = _seconds(values[0] if values else stream.get("tags", {}).get("rotate", 0))
    return round(angle, 3) if angle is not None else None


def _display_size(width, height, rotation):
    if rotation is None or rotation % 90:
        return None, None
    return (height, width) if rotation % 180 else (width, height)


def _label(value):
    if not isinstance(value, str):
        return None
    return "".join(c for c in value[:256] if c.isprintable()).strip() or None


def _metadata(info):
    container = info.get("format", {})
    origin = _seconds(container.get("start_time"))
    duration = _seconds(container.get("duration"))
    matroska = "matroska" in container.get("format_name", "").split(",")
    counts = Counter()
    streams = []
    for stream in info.get("streams", []):
        index = stream["index"]
        if type(index) is not int or index < 0:
            raise ValueError("Invalid stream index")
        tags = stream.get("tags", {})
        flags = stream.get("disposition", {})
        kind = stream.get("codec_type")
        if kind == "video" and any(flags.get(k) for k in ("attached_pic", "timed_thumbnails", "still_image")):
            kind = "cover"
        elif kind not in ("video", "audio", "subtitle", "attachment", "data"):
            kind = "unknown"
        counts[kind] += 1
        start = _seconds(stream.get("start_time"))
        offset = round(start - origin, 6) if start is not None and origin is not None else None
        length = _seconds(stream.get("duration"))
        if length is None and matroska and start is not None:
            end = _timestamp(tags.get("DURATION"))
            if end is not None and end > start:
                length = round(end - start, 6)
        row = {
            "type": kind, "index": index, "number": counts[kind],
            "codec": _label(stream.get("codec_name")), "channels": stream.get("channels"),
            "default": bool(flags.get("default")), "forced": bool(flags.get("forced")),
            "start_seconds": start, "offset_seconds": offset, "duration_seconds": length,
            "filename": _label(clean_basename(tags.get("filename"))),
            **{key: _label(tags.get(key)) for key in ("language", "title", "mimetype")},
        }
        if kind == "video":
            row.update(width=stream.get("width") or None, height=stream.get("height") or None, rotation=_rotation(stream),
                       sample_aspect_ratio=stream.get("sample_aspect_ratio"), pixel_format=stream.get("pix_fmt"))
        streams.append(row)

    if not streams:
        raise ValueError("No streams")
    video = next((s for s in streams if s["type"] == "video"), {})
    width, height, rotation = video.get("width"), video.get("height"), video.get("rotation")
    display_w, display_h = _display_size(width, height, rotation)
    # FFmpeg's Matroska muxer can count a non-zero time origin in its
    # duration. Only correct it when the per-track end timestamps agree.
    ends = [s["offset_seconds"] + s["duration_seconds"] for s in streams
            if s["type"] in ("audio", "video") and s["offset_seconds"] is not None and s["duration_seconds"]]
    if matroska and origin and duration and ends and abs(max(ends) + origin - duration) < .01:
        duration = round(duration - origin, 6)
    if not duration or duration < 0:
        duration = None
    source = {
        "duration_seconds": duration, "start_seconds": origin, "container": _label(container.get("format_name")),
        "width": width, "height": height, "rotation": rotation,
        "display_width": display_w, "display_height": display_h,
        "sample_aspect_ratio": video.get("sample_aspect_ratio"),
    }
    return {"source": source, "streams": streams}


def probe(path, execute):
    """One metadata-only probe. No media paths or unselected tags enter the cache."""
    exe = capabilities.ffprobe_executable()
    if not exe:
        return None
    result = execute([exe, "-v", "error", "-show_entries", _PROBE_FIELDS, "-of", "json", str(path)], timeout=15)
    try:
        if result.returncode:
            raise ValueError("Unreadable input")
        return _metadata(json.loads(result.stdout))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise ToolError("无法读取媒体轨道。请检查文件是否完整，或换一个文件重试。", "invalid_media", 400) from exc


def options(form, filename, *, default=None):
    """Accept multipart fields and typed JSON scalars with the same validation."""
    raw = form.get("format", default)
    target = raw.strip().lower() if isinstance(raw, str) else ""
    if not target:
        raise ToolError("请选择输出格式后再开始转换。", "missing_field", 400)
    if target not in config.CONVERT_FORMATS:
        raise ToolError(
            "不支持的输出格式。音频可选：" + "、".join(config.AUDIO_FORMATS)
            + "；视频可选：" + "、".join(config.VIDEO_FORMATS) + "。",
            "unsupported_format", 400,
        )
    keys = ("trim", "profile", "resolution", "audio_track", "start", "end", "subtitle_policy")
    for key in keys:
        if isinstance(form.get(key), (list, dict, bool)):
            raise ToolError("转换参数格式无效，请检查设置。", "invalid_field", 400)
    fields = {key: str(form[key]) for key in keys if form.get(key) is not None}
    return target, video_options.options(fields, target, safe_ext(filename, "bin"))


@dataclass
class Plan:
    source: dict
    output: dict
    streams: list
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    before: list = field(default_factory=list)
    after: list = field(default_factory=list)

    def preview(self):
        return {
            "source": self.source, "output": self.output, "streams": self.streams,
            "audio": [s for s in self.streams if s["type"] == "audio"],
            "warnings": self.warnings, "blocking": [e.message for e in self.errors],
            "review_reasons": self.review_reasons(),
        }

    def review_reasons(self):
        """Surface meaningful choices without flagging ordinary video-to-audio extraction."""
        reasons = list(self.warnings)
        if not self.errors:
            omitted = Counter(row["type"] for row in self.streams if row["action"] == "omit")
            if omitted["audio"] and any(
                row["type"] == "audio" and row["action"] != "omit" for row in self.streams
            ):
                reasons.append(f"将省略 {omitted['audio']} 条音轨，请确认保留的语言或版本。")
            if omitted["subtitle"] and self.output["format"] in config.AUDIO_FORMATS:
                reasons.append(f"音频输出不包含原片的 {omitted['subtitle']} 条字幕轨。")
            if count := omitted["data"] + omitted["unknown"]:
                reasons.append(f"将省略 {count} 条附加数据流。")
            for row in self.streams:
                if row["type"] == "subtitle" and row["action"] in {"unknown", "transcode"}:
                    reasons.append("字幕轨需在转换时检查内容、重叠与样式。" if row["action"] == "unknown"
                                   else "字幕轨将重新编码，样式和定位可能变化。")
                if row["type"] == "subtitle" and row["action"] == "copy" and self.output["trim"] == "keyframe":
                    reasons.append("按关键帧裁剪时，边界字幕可能提前或缺少。")
        return list(dict.fromkeys(reasons))

    def require_valid(self):
        if self.errors:
            raise self.errors[0]


def _decision(row, action, reason, codec=None):
    row.update(action=action, reason=reason, output_codec=codec)


def _overlap(row, start, end):
    offset, length = row["offset_seconds"], row["duration_seconds"]
    if offset is None:
        return None
    if end is not None and offset >= end:
        return 0
    if not length:
        return None
    stop = offset + length
    if end is not None:
        stop = min(stop, end)
    return max(0, round(stop - max(offset, start), 6))


def _subtitle(plan, row, params):
    target = plan.output["format"]
    codec = row["codec"]
    number = row["number"]
    encoder = _VIDEO_SUBTITLE_ENCODERS.get(target)
    if params.get("trim") == "keyframe":
        _decision(row, "copy", "按关键帧复制，边界字幕可能提前或缺少。", codec)
    elif params.get("trim") == "exact":
        if encoder and codec in _TEXT_SUBTITLE_CODECS:
            preferred = ("ass" if codec in {"ass", "ssa"} else "subrip") if target == "mkv" else encoder
            _decision(row, "unknown", "转换时重排字幕。选段内无内容会跳过，重叠和样式兼容性需实际检查。", preferred)
        else:
            reason = f"（{codec or '未知格式'}）不能精确裁剪到 {target.upper()}"
            _decision(row, "omit", reason)
            try:
                plan.warnings.append(clip_subtitles.omission(reason, number, params.get("subtitle_policy") == "omit"))
            except ToolError as error:
                plan.errors.append(error)
    elif target == "mkv" and codec in _MKV_COPY_SUBTITLES:
        _decision(row, "copy", "保留原字幕编码。", codec)
    elif encoder and codec in _TEXT_SUBTITLE_CODECS:
        _decision(row, "transcode", "转换字幕编码，样式和定位可能变化。", encoder)
    else:
        _decision(row, "omit", f"{target.upper()} 不支持此字幕轨。")


def _select_audio(plan, params, audio_only, copy):
    rows = [row for row in plan.streams if row["type"] == "audio"]
    requested = params.get("audio_track")
    output = plan.output
    target = output["format"]
    if requested and requested > len(rows):
        output["audio_codec"] = None
        plan.errors.append(ToolError(f"源文件仅有 {len(rows)} 条音轨，请重新选择。", "invalid_track", 400))
        return
    if not rows:
        output["audio_codec"] = None
        if audio_only:
            plan.errors.append(ToolError("源文件没有音轨，无法导出音频。请改选视频格式。", "no_audio", 400))
        return

    if requested:
        selected = [rows[requested - 1]]
    elif audio_only:
        # Resolve auto once and pass an explicit stream index to FFmpeg.
        selected = [max(rows, key=lambda r: (r["default"], r["channels"] or 0))]
    else:
        selected = rows
    selected_indices = {row["index"] for row in selected}
    for row in rows:
        if row["index"] not in selected_indices:
            _decision(row, "omit", "未选中此音轨。" if requested else "音频输出只提取一条音轨。")
            continue
        available = _overlap(row, output["start_seconds"], output["end_seconds"])
        if not copy and len(selected) == 1:
            output["audio_duration_seconds"] = available
        if not copy and available == 0:
            reason = f"第 {row['number']} 条音轨与选段没有交集。"
            _decision(row, "omit", reason)
            if requested or audio_only:
                plan.errors.append(ToolError(reason + "请调整选段或更换音轨。", "empty_audio_selection", 400))
            else:
                plan.warnings.append(reason + "已省略此音轨。")
            continue
        reason = "保留这条音轨。"
        if requested:
            reason = "按指定音轨提取。"
        elif audio_only:
            reason = "自动选择。优先默认音轨，其次比较声道数，条件相同选靠前的音轨。"
        offset = row["offset_seconds"]
        if offset is None:
            reason += "无法判断起始延迟。"
            if target == "avi":
                plan.warnings.append(f"第 {row['number']} 条音轨起点未知，AVI 可能重置延迟。建议改用 MKV 或 MP4。")
        elif offset > output["start_seconds"]:
            delay = offset - output["start_seconds"]
            if target == "avi" and round(delay * 1000):
                # AVI starts MP3 packets at zero. Represent the source delay
                # with real silent samples, relative to the selected interval.
                row["leading_silence_ms"] = round(delay * 1000)
                reason += f"为保持同步，开头补 {row['leading_silence_ms']} 毫秒静音。"
                plan.warnings.append(f"AVI 第 {row['number']} 条音轨将补 {delay:.3f} 秒前置静音以保持同步。")
            elif delay > .005:
                hint = "提取时不自动补足前段静音。" if audio_only else "编码后实际起点可能略有偏差。"
                if target in {"wmv", "wma", "opus"}:
                    hint += "容器报告的时长可能包含起始延迟，与有效播放时长不同。"
                plan.warnings.append(f"第 {row['number']} 条音轨比选段起点晚 {delay:.3f} 秒。{hint}")
        if available is None and params.get("trim"):
            reason += "选段内的音频时长需转换时确认。"
        _decision(row, "copy" if copy else "transcode", reason, row["codec"] if copy else output["audio_codec"])
    selected_codecs = {s["output_codec"] for s in selected if s["action"] != "omit"}
    output["audio_codec"] = next(iter(selected_codecs)) if len(selected_codecs) == 1 else None


def _select_video(plan, row, params, copy):
    output = plan.output
    if row["number"] > 1:
        _decision(row, "omit", "只保留第一条视频轨。")
        plan.warnings.append(f"已省略第 {row['number']} 条视频轨。")
        return
    if not copy and _overlap(row, output["start_seconds"], output["end_seconds"]) == 0:
        output["video_codec"] = None
        plan.errors.append(ToolError("视频画面与选段没有交集，请调整选段。", "empty_video_selection", 400))
        return
    rotation = row["rotation"]
    if copy:
        width, height = row["width"], row["height"]
        output["video_codec"] = row["codec"]
    else:
        width, height = video_options.dimensions(
            plan.source["display_width"], plan.source["display_height"], params
        )
        rotation = 0
        if not width or not height:
            plan.warnings.append("原片尺寸或旋转角度不明确，无法预判输出尺寸。")
        elif params.get("profile") == "compatible" and not params.get("resolution") and (
            width != plan.source["display_width"] or height != plan.source["display_height"]
        ):
            plan.warnings.append("兼容编码要求偶数尺寸，奇数边将补 1 像素黑边。")
    display_w, display_h = _display_size(width, height, rotation)
    output.update(width=width, height=height, rotation=rotation, display_width=display_w, display_height=display_h)
    if row.get("sample_aspect_ratio") not in (None, "1:1", "0:1", "N/A"):
        plan.warnings.append("原视频使用非方形像素。这里显示像素尺寸，播放器会按像素宽高比调整画面。")
    reason = "按关键帧复制，保留原旋转信息。" if copy else "按显示方向重新编码。"
    _decision(row, "copy" if copy else "transcode", reason, output["video_codec"])


def _initial(metadata, filename, target, params):
    source = dict(metadata["source"], format=safe_ext(filename))
    output = {
        "format": target, "trim": params.get("trim", "none"), "exact": params.get("trim") != "keyframe",
        "start_seconds": params.get("start", 0), "end_seconds": None, "duration_seconds": None,
        "audio_duration_seconds": None, "width": None, "height": None, "display_width": None, "display_height": None,
        "rotation": None, "video_codec": None, "audio_codec": None,
    }
    streams = [dict(s, action="unknown", reason="请先检查转换设置。", output_codec=None) for s in metadata["streams"]]
    return Plan(source, output, streams)


def build(metadata, filename, target, params):
    """Plan solely from trusted server metadata and validated conversion options."""
    plan = _initial(metadata, filename, target, params)
    output = plan.output
    plan.before, plan.after, length = video_options.selection(params, plan.source["duration_seconds"], plan.warnings)
    output["duration_seconds"] = length
    if length is not None:
        output["end_seconds"] = round(output["start_seconds"] + length, 6)
    else:
        plan.warnings.append("无法预判源文件的时长。")

    copy = params.get("trim") == "keyframe"
    if copy and plan.source["container"]:
        expected_container = "matroska" if target == "mkv" else "mov"
        if expected_container not in plan.source["container"].split(","):
            raise ToolError("源文件容器与扩展名不符，请切换为精确裁剪。", "invalid_trim", 400)
    audio_only = target in config.AUDIO_FORMATS
    args = _AUDIO_CODEC_ARGS[target] if audio_only else _VIDEO_CODEC_ARGS[target]
    audio_codec = args[args.index("-codec:a") + 1]
    output["audio_codec"] = _CODEC_NAMES.get(audio_codec, audio_codec)
    has_video = any(s["type"] == "video" for s in plan.streams)
    if not audio_only:
        if has_video:
            output["video_codec"] = _CODEC_NAMES.get(args[1], args[1])
        elif any(s["type"] == "audio" for s in plan.streams):
            plan.warnings.append("源文件没有视频画面，输出容器仅包含音频。")
        else:
            plan.errors.append(ToolError("未找到可转换的音视频轨道。", "no_media_stream", 400))

    _select_audio(plan, params, audio_only, copy)
    for row in plan.streams:
        kind = row["type"]
        if kind == "audio":
            continue
        if kind == "cover":
            _decision(row, "omit", "封面图片不作为视频画面输出。")
        elif kind == "attachment" and target == "mkv" and row["mimetype"]:
            _decision(row, "copy", "保留原附件。", row["codec"])
        elif kind == "attachment":
            _decision(row, "omit", "目标格式不支持附件或原附件缺少类型。")
        elif audio_only:
            _decision(row, "omit", "只提取所选音轨。")
        elif kind == "video":
            _select_video(plan, row, params, copy)
        elif kind == "subtitle":
            _subtitle(plan, row, params)
        else:
            _decision(row, "omit", "此类附加数据不参与转换。")

    dropped = Counter(row["type"] for row in plan.streams if row["action"] == "omit")
    if dropped["subtitle"] and not (audio_only or params.get("trim") == "exact"):
        plan.warnings.append(f"{target.upper()} 输出省略了 {dropped['subtitle']} 条不兼容的字幕轨。")
    if dropped["attachment"]:
        plan.warnings.append(f"{target.upper()} 输出省略了 {dropped['attachment']} 个不兼容的附件（可能包含字幕字体）。")
    if dropped["cover"]:
        plan.warnings.append(f"输出省略了 {dropped['cover']} 张封面图片。")
    return plan


def preview(metadata, filename, form):
    try:
        target, params = options(form, filename, default="mp3")
        plan = build(metadata, filename, target, params)
    except ToolError as error:
        # Invalid controls do not invalidate the uploaded file or trigger
        # another probe. The user can pick a different format/track/interval.
        plan = _initial(metadata, filename, form.get("format") if isinstance(form.get("format"), str) else None, {})
        plan.errors.append(error)
    return plan.preview()


def _map_subtitle(plan, row, index, path, params, execute, scratch):
    codec = row["codec"]
    source = f"0:{row['index']}"
    encoder = "copy" if row["action"] == "copy" else row["output_codec"]
    inputs, args = [], []
    if params.get("trim") == "exact":
        target = plan.output["format"]
        number = row["number"]
        try:
            file = clip_subtitles.prepare(path, row, target, params["start"], plan.output["duration_seconds"],
                                          execute, scratch)
        except clip_subtitles.UnsupportedTrack as exc:
            plan.warnings.append(clip_subtitles.omission(str(exc), number, params.get("subtitle_policy") == "omit"))
            return [], []
        if file is None:
            plan.warnings.append(f"第 {number} 条字幕轨在选段内没有字幕，已跳过。")
            return [], []
        inputs = ["-i", str(file)]
        source = f"{index + 1}:s:0"
        encoder = "copy" if target == "mkv" else encoder
        if codec in {"ass", "ssa", "webvtt"} and file.suffix == ".srt":
            plan.warnings.append(f"第 {number} 条字幕轨已转换为文字字幕，部分样式和定位可能丢失。")
        # -map_metadata:s would disable automatic audio and attachment tags.
        for key in ("language", "title"):
            if row[key]:
                args += [f"-metadata:s:s:{index}", f"{key}={row[key]}"]
    flags = "+default" if row["default"] else "-default"
    if row["forced"]:
        flags += "+forced"
    args += ["-map", source, f"-codec:s:{index}", encoder, f"-disposition:s:{index}", flags]
    return inputs, args


def command(plan, path, params, execute, scratch):
    """Materialize the planned stream indices, resolving subtitle content only now."""
    plan.require_valid()
    target = plan.output["format"]
    inputs = ["ffmpeg", "-y", *plan.before, "-i", str(path)]
    args = list(plan.after)
    kept = 0
    audio_index = 0
    has_attachment = False
    for kind in ("video", "audio", "subtitle", "attachment"):
        for row in plan.streams:
            if row["type"] != kind or row["action"] == "omit":
                continue
            if kind == "subtitle":
                extra, mapping = _map_subtitle(plan, row, kept, path, params, execute, scratch)
                inputs.extend(extra)
                args.extend(mapping)
                if mapping:
                    kept += 1
            else:
                args += ["-map", f"0:{row['index']}"]
                if kind == "audio":
                    if delay := row.get("leading_silence_ms"):
                        args += [f"-filter:a:{audio_index}", f"asetpts=PTS-STARTPTS,adelay={delay}:all=1"]
                    audio_index += 1
                has_attachment |= kind == "attachment"
    if has_attachment and params.get("trim") != "keyframe":
        args += ["-codec:t", "copy"]
    if target in config.AUDIO_FORMATS:
        args += ["-vn", *_AUDIO_CODEC_ARGS[target]]
    else:
        size = plan.output["width"], plan.output["height"]
        args += video_options.codecs(params, _VIDEO_CODEC_ARGS[target], size=size)
    return inputs + args


def without_probe(path, target):
    """Keep the existing basic conversion path for FFmpeg-only installations."""
    args = ["ffmpeg", "-y", "-i", str(path)]
    warnings = ["缺少 FFprobe，无法确认音轨、字幕轨及附件的保留情况。"]
    if target in config.AUDIO_FORMATS:
        return args + ["-vn", *_AUDIO_CODEC_ARGS[target]], warnings
    args += ["-map", "0:V:0?", "-map", "0:a?"]
    if target == "mkv":
        args += ["-map", "0:s?", "-codec:s", "copy", "-map", "0:t?", "-codec:t", "copy"]
    elif target in _VIDEO_SUBTITLE_ENCODERS:
        args += ["-map", "0:s?", "-codec:s", _VIDEO_SUBTITLE_ENCODERS[target]]
    return args + _VIDEO_CODEC_ARGS[target], warnings
