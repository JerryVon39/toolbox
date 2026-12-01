"""ffmpeg 音视频格式转换。"""

from __future__ import annotations

import json
import math
import threading
import time
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import Blueprint, current_app, request

from .. import capabilities, config, jobs, storage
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


def _video_stream_args(path, target: str, execute=run) -> tuple[list[str], list[str]]:
    args = ["-map", "0:V:0?", "-map", "0:a?"]
    subtitle_encoder = _VIDEO_SUBTITLE_ENCODERS.get(target)
    probe = capabilities.ffprobe_executable()
    if not probe:
        if subtitle_encoder:
            encoder = "copy" if target == "mkv" else subtitle_encoder
            return args + ["-map", "0:s?", "-codec:s", encoder], []
        return args, [f"缺少 FFprobe，无法检查源视频的字幕轨。{target.upper()} 输出仅包含音视频。"]
    result = execute(
        [probe, "-v", "error", "-select_streams", "s",
         "-show_entries", "stream=index,codec_name:stream_disposition=default", "-of", "json", str(path)],
        timeout=15,
    )
    ensure_success(result, "读取字幕轨")
    streams = json.loads(result.stdout).get("streams", [])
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


class _ConversionCancelled(Exception):
    pass


def _check_cancelled(task_id):
    task = jobs.get(task_id)
    if task is None or task["status"] == "cancelling":
        raise _ConversionCancelled()


def _run_with_progress(cmd, execute, task_id, duration):
    offset = 0
    pending = b""
    seconds = 0.0
    with TemporaryDirectory(prefix="toolbox-convert-progress-") as directory:
        progress_path = Path(directory) / "progress.txt"

        def read_progress():
            nonlocal offset, pending, seconds
            try:
                with progress_path.open("rb") as source:
                    source.seek(offset)
                    chunk = source.read()
                    offset = source.tell()
            except FileNotFoundError:
                return
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                key, _, value = line.strip().partition(b"=")
                if key == b"out_time_us" and value.isdigit():
                    seconds = max(seconds, int(value) / 1_000_000)
            if lines:
                progress = min(0.99, seconds / duration) if duration else None
                jobs.update(task_id, processed_seconds=round(seconds, 2), progress=progress)

        command = [cmd[0], "-nostdin", "-nostats", "-loglevel", "error",
                   "-progress", "file:" + str(progress_path), *cmd[1:]]
        result = execute(command, timeout=config.TIMEOUT_FFMPEG, on_tick=read_progress)
        read_progress()
        return result


def _convert_file(upload_path, filename, target, tool_info, task_id=None):
    execute = partial(run, check=partial(_check_cancelled, task_id)) if task_id else run
    out_name = f"{safe_stem(filename)}_convert_{make_id()}.{target}"
    out_path = storage.pending_output_path("conversions", out_name)
    try:
        started = time.perf_counter()
        cmd = ["ffmpeg", "-y", "-i", str(upload_path)]
        warnings = []
        if target in config.AUDIO_FORMATS:
            cmd += ["-vn", *_AUDIO_CODEC_ARGS[target]]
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
        if task_id and not jobs.transition(task_id, "processing", status="publishing", stage="publishing"):
            raise _ConversionCancelled()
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


def _conversion_worker(app, task_id, upload_path, filename, target, tool_info):
    with app.app_context():
        try:
            data = _convert_file(upload_path, filename, target, tool_info, task_id)
        except _ConversionCancelled:
            final = {"status": "cancelled"}
        except ToolError as exc:
            final = {"status": "error", "error": exc.message}
        except Exception:
            app.logger.exception("后台转换失败：%s", task_id)
            final = {"status": "error", "error": "转换失败，请检查文件或查看日志。"}
        else:
            final = {"status": "done", "progress": 1.0, "result": data}
        finally:
            storage.remove_quietly(upload_path)
        if not jobs.transition(task_id, "processing", **final):
            if not jobs.transition(task_id, "cancelling", status="cancelled"):
                jobs.update(task_id, **final)


@bp.post("/api/ffmpeg/convert/jobs")
@tool_route
def start_conversion():
    filename, target, upload_path, tool_info = _conversion_upload()
    task_id = uuid4().hex
    try:
        jobs.create(task_id, {
            "kind": "conversion", "stage": "preparing", "progress": None, "processed_seconds": 0,
        })
        threading.Thread(
            target=_conversion_worker,
            args=(current_app._get_current_object(), task_id, upload_path, filename, target, tool_info),
            daemon=True,
        ).start()
    except Exception:
        jobs.remove(task_id)
        storage.remove_quietly(upload_path)
        raise
    return ok({"task_id": task_id}, "已提交转换任务", status=202)


def _conversion_task(task_id):
    task = jobs.get(task_id)
    if task is None or task.get("kind") != "conversion":
        raise ToolError("转换任务不存在，可能已过期或工具箱已重启。", "task_not_found", 404)
    return task


@bp.get("/api/ffmpeg/convert/jobs/<task_id>")
@tool_route
def conversion_status(task_id):
    task = _conversion_task(task_id)
    data = {key: task.get(key) for key in (
        "status", "stage", "progress", "processed_seconds", "duration_seconds", "error",
    )}
    if task["status"] == "done":
        result = task["result"]
        file = result["files"][0]
        if not storage.resolve_output_file(file["category"], file["name"]).is_file():
            raise ToolError("转换结果已被删除。", "file_not_found", 404)
        data["result"] = result
    data["elapsed_seconds"] = round((task.get("finished_at") or time.time()) - task["created_at"], 1)
    return ok(data, "转换任务状态")


@bp.delete("/api/ffmpeg/convert/jobs/<task_id>")
@tool_route
def cancel_conversion(task_id):
    _conversion_task(task_id)
    jobs.transition(task_id, "processing", status="cancelling")
    return ok({"status": _conversion_task(task_id)["status"]}, "转换任务状态")
