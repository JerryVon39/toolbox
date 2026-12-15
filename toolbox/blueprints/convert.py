"""ffmpeg 音视频格式转换。"""

from __future__ import annotations

import json
import math
import time
from functools import partial

from flask import Blueprint, request

from .. import capabilities, config, jobs, media_tasks, storage
from ..helpers import (
    ToolError,
    format_size,
    make_id,
    ok,
    request_tool,
    safe_ext,
    safe_stem,
    title_for,
    tool_route,
)
from ..subprocess_utils import ensure_success, media_duration, run
from ..media_tasks import run_with_progress as _run_with_progress

bp = Blueprint("convert", __name__)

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


def _probe_tracks(path, execute):
    probe = capabilities.ffprobe_executable()
    if not probe:
        return None
    result = execute(
        [probe, "-v", "error", "-show_entries",
         "stream=index,codec_name,codec_type:stream_tags=filename,mimetype:stream_disposition=default",
         "-of", "json", str(path)],
        timeout=15,
    )
    ensure_success(result, "读取媒体轨道")
    return json.loads(result.stdout).get("streams", [])


def _attachment_warning(target, dropped):
    return f"{target.upper()} 输出省略了 {dropped} 个不兼容的附件（可能包含字幕字体）。"


def _video_stream_args(path, target: str, execute=run) -> tuple[list[str], list[str]]:
    args = ["-map", "0:V:0?", "-map", "0:a?"]
    subtitle_encoder = _VIDEO_SUBTITLE_ENCODERS.get(target)
    tracks = _probe_tracks(path, execute)
    if tracks is None:
        if subtitle_encoder:
            if target == "mkv":
                return args + ["-map", "0:s?", "-codec:s", "copy", "-map", "0:t?", "-codec:t", "copy"], []
            return args + ["-map", "0:s?", "-codec:s", subtitle_encoder], [
                "缺少 FFprobe，无法检查输出是否省略了源视频附件。"
            ]
        return args, [f"缺少 FFprobe，无法检查源视频的字幕轨和附件。{target.upper()} 输出仅包含音视频。"]
    streams = [track for track in tracks if track.get("codec_type") == "subtitle"]
    kept = 0
    for stream in streams:
        codec = stream.get("codec_name")
        if target == "mkv" and codec in _MKV_COPY_SUBTITLES:
            encoder = "copy"
        elif subtitle_encoder and codec in _TEXT_SUBTITLE_CODECS:
            encoder = subtitle_encoder
        else:
            continue
        default = stream.get("disposition", {}).get("default")
        args += [
            "-map", f"0:{stream['index']}", f"-codec:s:{kept}", encoder,
            f"-disposition:s:{kept}", "+default" if default else "-default",
        ]
        kept += 1
    dropped = len(streams) - kept
    warnings = [f"{target.upper()} 输出省略了 {dropped} 条不兼容的字幕轨。"] if dropped else []
    attachments = [track for track in tracks if track.get("codec_type") == "attachment"]
    compatible = [
        track for track in attachments
        if target == "mkv" and track.get("tags", {}).get("mimetype", "").strip()
    ]
    for track in compatible:
        args += ["-map", f"0:{track['index']}"]
    if compatible:
        args += ["-codec:t", "copy"]
    if len(attachments) > len(compatible):
        warnings.append(_attachment_warning(target, len(attachments) - len(compatible)))
    return args, warnings


@bp.get("/api/ffmpeg/formats")
@tool_route
def formats():
    return ok(
        {
            "audio": list(config.AUDIO_FORMATS),
            "video": list(config.VIDEO_FORMATS),
        },
        "可用输出格式",
    )


def _conversion_upload():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要转换的音视频文件。", "missing_file", 400)
    target = str(request.form.get("format") or "").strip().lower()
    if not target:
        raise ToolError("请选择输出格式后再开始转换。", "missing_field", 400)
    if target not in config.CONVERT_FORMATS:
        raise ToolError(
            f"不支持的输出格式「{target}」。音频可选："
            + "、".join(config.AUDIO_FORMATS)
            + "；视频可选："
            + "、".join(config.VIDEO_FORMATS)
            + "。",
            "unsupported_format",
            400,
        )

    capabilities.require_engine(
        "ffmpeg",
        "未检测到 FFmpeg，无法转换音视频。",
    )

    tool_info = request_tool("convert", "格式转换")
    return upload.filename, target, storage.save_upload(upload, safe_ext(upload.filename, "bin")), tool_info


def _convert_file(upload_path, filename, target, tool_info, task_id=None):
    execute = media_tasks.monitored(task_id, run)
    out_name = f"{safe_stem(filename)}_convert_{make_id()}.{target}"
    out_path = storage.pending_output_path("conversions", out_name)
    try:
        started = time.perf_counter()
        cmd = ["ffmpeg", "-y", "-i", str(upload_path)]
        warnings = []
        if target in config.AUDIO_FORMATS:
            cmd += ["-vn", *_AUDIO_CODEC_ARGS[target]]
            tracks = _probe_tracks(upload_path, execute)
            attachments = sum(track.get("codec_type") == "attachment" for track in tracks or ())
            if attachments:
                warnings.append(_attachment_warning(target, attachments))
        else:
            stream_args, warnings = _video_stream_args(upload_path, target, execute)
            cmd += [*stream_args, *_VIDEO_CODEC_ARGS[target]]
        cmd.append(str(out_path))

        if task_id:
            duration = media_duration(upload_path, timeout=15, execute=execute)
            duration = duration if duration and math.isfinite(duration) else None
            jobs.update(task_id, stage="converting", duration_seconds=duration, progress=0.0 if duration else None)
            result = _run_with_progress(cmd, execute, task_id, duration)
        else:
            result = run(cmd, timeout=config.TIMEOUT_FFMPEG)
        ensure_success(result, "音视频转换")

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError(
                "转换没有生成有效的输出文件。请确认源文件包含音视频流后重试。",
                "output_missing",
                500,
            )

        elapsed = round(time.perf_counter() - started, 1)
        media_tasks.begin_publish(task_id)
        entry = storage.publish_output("conversions", out_path)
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
            extra={"warnings": warnings} if warnings else None,
        )
        tool, tool_name = tool_info
        storage.record_history(
            tool=tool, tool_name=tool_name, title=title_for(filename, [out_name]),
            files=[entry], meta=meta,
        )
        return data
    finally:
        storage.cleanup_paths(out_path)


@bp.post("/api/ffmpeg/convert")
@tool_route
def convert():
    filename, target, upload_path, tool_info = _conversion_upload()
    try:
        return ok(_convert_file(upload_path, filename, target, tool_info), "转换完成")
    finally:
        storage.remove_quietly(upload_path)


@bp.post("/api/ffmpeg/convert/jobs")
@tool_route
def start_conversion():
    filename, target, upload_path, tool_info = _conversion_upload()
    task_id = media_tasks.start("conversion", partial(_convert_file, upload_path, filename, target, tool_info), upload_path)
    return ok({"task_id": task_id}, "已提交转换任务", status=202)


@bp.get("/api/ffmpeg/convert/jobs/<task_id>")
@tool_route
def conversion_status(task_id):
    return ok(media_tasks.status(task_id, "conversion"), "转换任务状态")


@bp.delete("/api/ffmpeg/convert/jobs/<task_id>")
@tool_route
def cancel_conversion(task_id):
    return ok({"status": media_tasks.cancel(task_id, "conversion")}, "转换任务状态")
