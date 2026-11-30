"""ffmpeg 音视频格式转换。"""

from __future__ import annotations

import json
import time

from flask import Blueprint, request

from .. import capabilities, config, storage
from ..helpers import (
    ToolError,
    format_size,
    make_id,
    ok,
    safe_ext,
    safe_stem,
    title_for,
    tool_route,
)
from ..subprocess_utils import ensure_success, run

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

# These muxers already auto-selected a text subtitle before audio mapping became explicit.
_VIDEO_SUBTITLE_ENCODERS = {"mkv": "ass", "webm": "webvtt"}
_TEXT_SUBTITLE_CODECS = {
    "ass", "eia_608", "jacosub", "microdvd", "mov_text", "mpl2", "pjs", "realtext",
    "sami", "srt", "ssa", "stl", "subrip", "subviewer", "subviewer1", "text", "ttml",
    "vplayer", "webvtt",
}


def _video_stream_args(path, target: str) -> list[str]:
    args = ["-map", "0:V:0?", "-map", "0:a?"]
    subtitle_encoder = _VIDEO_SUBTITLE_ENCODERS.get(target)
    if not subtitle_encoder:
        return args
    probe = capabilities.ffprobe_executable()
    if not probe:
        return args + ["-map", "0:s:0?", "-codec:s", subtitle_encoder]
    result = run(
        [probe, "-v", "error", "-select_streams", "s",
         "-show_entries", "stream=index,codec_name", "-of", "json", str(path)],
        timeout=15,
    )
    ensure_success(result, "读取字幕轨")
    for stream in json.loads(result.stdout).get("streams", []):
        if stream.get("codec_name") in _TEXT_SUBTITLE_CODECS:
            return args + ["-map", f"0:{stream['index']}", "-codec:s", subtitle_encoder]
    return args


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


@bp.post("/api/ffmpeg/convert")
@tool_route
def convert():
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

    src_ext = safe_ext(upload.filename, "bin")
    upload_path = storage.save_upload(upload, src_ext)
    out_ext = target
    out_name = f"{safe_stem(upload.filename)}_convert_{make_id()}.{out_ext}"
    out_path = storage.pending_output_path("conversions", out_name)
    try:
        started = time.perf_counter()
        cmd = ["ffmpeg", "-y", "-i", str(upload_path)]
        if target in config.AUDIO_FORMATS:
            cmd += ["-vn", *_AUDIO_CODEC_ARGS[target]]
        else:
            cmd += [*_video_stream_args(upload_path, target), *_VIDEO_CODEC_ARGS[target]]
        cmd.append(str(out_path))

        result = run(cmd, timeout=config.TIMEOUT_FFMPEG)
        ensure_success(result, "音视频转换")

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError(
                "转换没有生成有效的输出文件。请确认源文件包含音视频流后重试。",
                "output_missing",
                500,
            )

        elapsed = round(time.perf_counter() - started, 1)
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
        )
        storage.record_tool_history(
            data, title_for(upload.filename, [out_name]), "convert", "格式转换"
        )
        return ok(data, "转换完成")
    except Exception:
        # 审计 D1：失败时清掉 ffmpeg 写出的半成品
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)
