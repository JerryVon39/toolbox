"""媒体工具：音频裁剪、变速变调、视频转 GIF、视频截帧、字幕烧录。"""

from __future__ import annotations

import zipfile
from functools import partial

from flask import Blueprint, request
from werkzeug.datastructures import FileStorage

from .. import capabilities, config, jobs, media_tasks, storage, subtitles
from ..helpers import (
    ToolError,
    clean_basename,
    format_size,
    make_id,
    ok,
    parse_float,
    parse_int,
    request_tool,
    safe_ext,
    safe_stem,
    title_for,
    tool_route,
)
from ..subprocess_utils import ensure_success, media_duration, media_sample_rate, run
from ..textio import read_upload_bytes

bp = Blueprint("media", __name__)

_AUDIO_EXTS = {
    "mp3", "wav", "ogg", "flac", "m4a", "aac", "opus", "wma", "aiff", "aif", "mka",
}

# 视频截帧上限（审计性能 P1：避免一次请求生成上万张图片/巨大 ZIP）
_MAX_FRAMES = 1200
_MAX_FPS = 30.0


def _require_ffmpeg() -> None:
    capabilities.require_engine("ffmpeg", "未检测到 FFmpeg，无法处理音视频。")


def _require_file(label: str = "音视频文件"):
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError(f"请选择要处理的{label}。", "missing_file", 400)
    return upload


def _audio_output_ext(filename: str) -> str:
    ext = safe_ext(filename, "mp3")
    return ext if ext in _AUDIO_EXTS else "mp3"


def _check_clip_start(start, source_duration, label):
    if source_duration is not None and start >= source_duration:
        raise ToolError(
            f"起始时间 {start:g}s 已到达或超过{label}末尾（{source_duration:.3f}s）。"
            "请把起始时间调小后重试。",
            "invalid_time",
            400,
        )


def _clip_result(start, requested, source_duration, actual):
    warnings = []
    if source_duration is not None and start + requested > source_duration + 0.001:
        warnings.append("所选片段超过源文件末尾，已截取到末尾。")
    if actual is None:
        warnings.append("无法测量输出时长，请用播放器核对。")
    return {
        "duration_seconds": actual,
        "requested_duration_seconds": requested,
        "warnings": warnings,
    }


def _duration_text(duration):
    return f"{duration:.3f}".rstrip("0").rstrip(".") + "s" if duration is not None else "无法测量"


# ── 音频裁剪 ───────────────────────────────────────────────


@bp.post("/api/media/audio-trim")
@tool_route
def audio_trim():
    upload = _require_file("音频文件")
    start = parse_float(request.form.get("start"), "起始时间", default=0.0, minimum=0.0)
    duration = parse_float(
        request.form.get("duration"), "截取时长", default=30.0, minimum=0.1
    )
    _require_ffmpeg()

    upload_path = storage.save_upload(upload, safe_ext(upload.filename, "mp3"))
    out_ext = _audio_output_ext(upload.filename)
    out_name = f"{safe_stem(upload.filename)}_trim_{make_id()}.{out_ext}"
    out_path = storage.pending_output_path("media", out_name)
    try:
        # 审计 A7：start 超出源时长时 ffmpeg 仍可能成功并产出 0 帧空文件
        try:
            source_duration = media_duration(upload_path)
        except Exception:  # noqa: BLE001 - 探测失败不阻断正常裁剪
            source_duration = None
        _check_clip_start(start, source_duration, "音频")
        cmd = [
            "ffmpeg", "-y", "-ss", f"{start}", "-i", str(upload_path),
            "-t", f"{duration}", "-vn", "-c:a", "copy", str(out_path),
        ]
        result = run(cmd, timeout=config.TIMEOUT_FFMPEG)
        if result.returncode != 0:
            # 编码不兼容时退化为重新编码
            cmd = [
                "ffmpeg", "-y", "-ss", f"{start}", "-i", str(upload_path),
                "-t", f"{duration}", "-vn", str(out_path),
            ]
            result = run(cmd, timeout=config.TIMEOUT_FFMPEG)
        ensure_success(result, "音频裁剪")

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError(
                "音频裁剪没有生成有效输出，请确认文件包含音频流后重试。",
                "output_missing",
                500,
            )

        # 审计 A7：输出用 ffprobe（wav 兜底）校验实际时长，0 帧空文件回 400
        out_duration = media_duration(out_path)
        if out_duration is None:
            try:
                import wave

                with wave.open(str(out_path), "rb") as handle:
                    rate = handle.getframerate()
                    if rate:
                        out_duration = handle.getnframes() / float(rate)
            except Exception:  # noqa: BLE001 - 非 wav 时只依赖 ffprobe
                out_duration = None
        if out_duration is not None and out_duration <= 0:
            raise ToolError(
                "起始时间超出音频时长，没有生成有效音频。请把起始时间调小后重试。",
                "invalid_time",
                400,
            )

        entry = storage.publish_output("media", out_path)
        meta = [
            {"label": "起始", "value": f"{start:g}s"},
            {"label": "时长", "value": _duration_text(out_duration)},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        data = storage.result_data(
            "file", files=[entry], meta=meta, preview=storage.preview_for_file(entry),
            extra=_clip_result(start, duration, source_duration, out_duration),
        )
        storage.record_tool_history(
            data, title_for(upload.filename, [out_name]), "audio-trim", "音频裁剪"
        )
        return ok(data, "音频裁剪完成")
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)


# ── 变速变调 ───────────────────────────────────────────────


def _atempo_chain(rate: float) -> list[str]:
    """atempo 只接受 0.5–2.0，超出范围时拆成链式 atempo。"""
    chain: list[str] = []
    value = float(rate)
    while value > 2.0 + 1e-9:
        chain.append("atempo=2.0")
        value /= 2.0
    while value < 0.5 - 1e-9:
        chain.append("atempo=0.5")
        value /= 0.5
    chain.append(f"atempo={value:.6f}")
    return chain


@bp.post("/api/media/pitch-speed")
@tool_route
def pitch_speed():
    upload = _require_file("音频文件")
    speed = parse_float(
        request.form.get("speed"), "速度", default=1.0, minimum=0.5, maximum=2.0
    )
    pitch = parse_float(
        request.form.get("pitch"), "音调", default=1.0, minimum=0.5, maximum=2.0
    )
    _require_ffmpeg()

    upload_path = storage.save_upload(upload, safe_ext(upload.filename, "mp3"))
    out_ext = _audio_output_ext(upload.filename)
    out_name = f"{safe_stem(upload.filename)}_pitch_{make_id()}.{out_ext}"
    out_path = storage.pending_output_path("media", out_name)
    try:
        filters: list[str] = []
        if abs(pitch - 1.0) > 1e-6:
            sample_rate = media_sample_rate(upload_path) or 44100
            filters.extend(
                [
                    f"asetrate={int(round(sample_rate * pitch))}",
                    f"aresample={sample_rate}",
                    *(_atempo_chain(1.0 / pitch)),
                ]
            )
        if abs(speed - 1.0) > 1e-6:
            filters.extend(_atempo_chain(speed))
        if not filters:
            filters = ["anull"]

        cmd = [
            "ffmpeg", "-y", "-i", str(upload_path),
            "-vn", "-filter:a", ",".join(filters), str(out_path),
        ]
        result = run(cmd, timeout=config.TIMEOUT_FFMPEG)
        ensure_success(result, "变速变调")

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError(
                "变速变调没有生成有效输出，请确认文件包含音频流后重试。",
                "output_missing",
                500,
            )

        entry = storage.publish_output("media", out_path)
        meta = [
            {"label": "速度", "value": f"{speed:g}×"},
            {"label": "音调", "value": f"{pitch:g}×"},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        data = storage.result_data(
            "file", files=[entry], meta=meta, preview=storage.preview_for_file(entry)
        )
        storage.record_tool_history(
            data, title_for(upload.filename, [out_name]), "pitch-speed", "变速变调"
        )
        return ok(data, "变速变调完成")
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)


# ── 视频转 GIF ─────────────────────────────────────────────


def _gif_upload():
    upload = _require_file("视频文件")
    start = parse_float(request.form.get("start"), "起始时间", default=0.0, minimum=0.0)
    duration = parse_float(
        request.form.get("duration"), "时长", default=5.0, minimum=0.1
    )
    fps = parse_int(request.form.get("fps"), "帧率", default=10, minimum=1, maximum=60)
    width = parse_int(request.form.get("width"), "宽度", default=320, minimum=16, maximum=1920)
    _require_ffmpeg()

    tool_info = request_tool("video-gif", "视频转 GIF")
    path = storage.save_upload(upload, safe_ext(upload.filename, "mp4"))
    return path, upload.filename, start, duration, fps, width, tool_info


def _make_gif(upload_path, filename, start, duration, fps, width, tool_info, task_id=None):
    execute = media_tasks.monitored(task_id, run)
    out_name = f"{safe_stem(filename)}_gif_{make_id()}.gif"
    out_path = storage.pending_output_path("media", out_name)
    palette_path = storage.temporary_upload_path(f"palette_{make_id()}.png")
    try:
        source_duration = media_duration(upload_path, timeout=15, execute=execute)
        _check_clip_start(start, source_duration, "视频")
        clip_duration = min(duration, source_duration - start) if source_duration is not None else duration
        filter_chain = f"fps={fps}:round=up,scale={width}:-1:flags=lanczos"
        source = ["ffmpeg", "-y", "-ss", str(start), "-t", str(duration), "-i", str(upload_path)]
        palette_cmd = [
            *source, "-map", "0:V:0", "-vf", filter_chain + ",palettegen", "-frames:v", "1",
            str(palette_path),
        ]
        if task_id:
            jobs.update(task_id, stage="preparing", duration_seconds=clip_duration)
        result = execute(palette_cmd, timeout=config.TIMEOUT_FFMPEG)
        ensure_success(result, "生成 GIF 调色板")
        if not palette_path.is_file():
            raise ToolError(
                "选定时间段没有视频画面，请减小起始时间或延长截取时长。",
                "no_video_frames",
                400,
            )

        cmd = [
            *source, "-i", str(palette_path), "-lavfi", f"[0:V:0]{filter_chain}[x];[x][1:v]paletteuse",
            "-loop", "0", str(out_path),
        ]
        if task_id:
            jobs.update(task_id, stage="converting", progress=0.0)
            result = media_tasks.run_with_progress(cmd, execute, task_id, clip_duration)
        else:
            result = execute(cmd, timeout=config.TIMEOUT_FFMPEG)
        ensure_success(result, "视频转 GIF")

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError(
                "没有生成有效的 GIF，请确认视频时长与起始时间设置后重试。",
                "output_missing",
                500,
            )

        actual_duration = media_duration(out_path, timeout=15, execute=execute)
        media_tasks.begin_publish(task_id)
        entry = storage.publish_output("media", out_path)
        meta = [
            {"label": "帧率", "value": f"{fps}fps"},
            {"label": "宽度", "value": f"{width}px"},
            {"label": "时长", "value": _duration_text(actual_duration)},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        data = storage.result_data(
            "file", files=[entry], meta=meta, preview=storage.preview_for_file(entry),
            extra=_clip_result(start, duration, source_duration, actual_duration),
        )
        tool, tool_name = tool_info
        storage.record_history(
            tool=tool, tool_name=tool_name, title=title_for(filename, [out_name]), files=[entry], meta=meta,
        )
        return data
    finally:
        storage.remove_quietly(out_path, palette_path)


@bp.post("/api/media/video-to-gif")
@tool_route
def video_to_gif():
    args = _gif_upload()
    try:
        return ok(_make_gif(*args), "GIF 生成完成")
    finally:
        storage.remove_quietly(args[0])


@bp.post("/api/media/video-to-gif/jobs")
@tool_route
def start_gif():
    args = _gif_upload()
    task_id = media_tasks.start(
        "media", partial(_make_gif, *args), args[0], tool="video-gif", filename=args[1],
        params=dict(zip(("start", "duration", "fps", "width"), args[2:6])),
    )
    return ok({"task_id": task_id}, "已提交 GIF 转换任务", status=202)


# ── 视频截帧 ───────────────────────────────────────────────


@bp.post("/api/media/extract-frames")
@tool_route
def extract_frames():
    upload = _require_file("视频文件")
    fps = parse_float(
        request.form.get("fps"), "抽帧频率", default=1.0, minimum=0.1, maximum=60.0
    )
    _require_ffmpeg()
    # 审计 D4：ffprobe 缺失时明确 503，而不是后面误报「文件损坏」400
    if capabilities.ffprobe_executable() is None:
        raise ToolError(
            "未找到 ffprobe，无法读取视频时长，暂时无法截帧。"
            "请安装完整的 FFmpeg（含 ffprobe）后重试。",
            "engine_missing",
            503,
        )
    if fps > _MAX_FPS:
        raise ToolError(
            f"抽帧频率不能超过 {_MAX_FPS:g} 帧/秒（当前 {fps:g} 帧/秒），"
            "请调低抽帧频率后重试。",
            "fps_too_high",
            422,
        )

    upload_path = storage.save_upload(upload, safe_ext(upload.filename, "mp4"))
    frames_dir = storage.temporary_upload_path(f"frames_{make_id()}")
    out_name = f"{safe_stem(upload.filename)}_frames_{make_id()}.zip"
    out_path = storage.pending_output_path("media", out_name)
    try:
        # 审计性能 P1：按 ffprobe 时长估算帧数，超过上限直接 422，避免磁盘/内存失控
        duration = media_duration(upload_path)
        if duration and duration * fps > _MAX_FRAMES:
            estimated_frames = int(duration * fps) + 1
            raise ToolError(
                f"按 {fps:g} 帧/秒截取 {duration:.0f} 秒视频会生成约 {estimated_frames} 帧，"
                f"超过 {_MAX_FRAMES} 帧上限。请降低抽帧频率或先截短视频后重试。",
                "too_many_frames",
                422,
            )
        frames_dir.mkdir(parents=True, exist_ok=True)
        command = ["ffmpeg", "-y", "-i", str(upload_path), "-map", "0:V:0"]
        frame_path = str(frames_dir / "frame_%04d.jpg")
        if duration is None or duration * fps >= 1:
            result = run(
                [*command, "-vf", f"fps={fps}", "-frames:v", str(_MAX_FRAMES), "-q:v", "2", frame_path],
                timeout=config.TIMEOUT_FFMPEG,
            )
        else:
            result = None
        frames = sorted(frames_dir.glob("frame_*.jpg"))
        using_first_frame = not frames
        if using_first_frame:
            fallback = run([*command, "-frames:v", "1", "-q:v", "2", frame_path], timeout=config.TIMEOUT_FFMPEG)
            if fallback.returncode != 0 and result is not None:
                ensure_success(result, "视频截帧")
            ensure_success(fallback, "提取首帧")
            frames = sorted(frames_dir.glob("frame_*.jpg"))
        elif result is not None:
            ensure_success(result, "视频截帧")
        if not frames:
            raise ToolError(
                "没有截取到任何画面，请确认视频有效且抽帧频率大于 0 后重试。",
                "no_frames",
                500,
            )

        with zipfile.ZipFile(str(out_path), "w", zipfile.ZIP_DEFLATED) as archive:
            for frame in frames:
                archive.write(str(frame), frame.name)

        entry = storage.publish_output("media", out_path)
        meta = [
            {"label": "帧数", "value": str(len(frames))},
            {"label": "抽帧频率", "value": f"{fps:g} 帧/秒"},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        extra = {"warnings": ["按所选频率未得到画面，已保留视频首帧。"]} if using_first_frame else None
        data = storage.result_data("file", files=[entry], meta=meta, extra=extra)
        storage.record_tool_history(
            data, title_for(upload.filename, [out_name]), "extract-frames", "视频截帧"
        )
        return ok(data, f"已截取 {len(frames)} 帧并打包为 ZIP")
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path, frames_dir)


# ── 字幕烧录 ───────────────────────────────────────────────


@bp.post("/api/media/subtitle-convert")
@tool_route
def subtitle_convert():
    uploads = [
        (index, item) for index, item in enumerate(request.files.getlist("file")) if item.filename
    ]
    if not uploads:
        raise ToolError("请至少选择一个 ASS、SSA、SRT 或 WebVTT 字幕文件。", "missing_file", 400)
    if len(uploads) > config.SUBTITLE_BATCH_LIMIT:
        raise ToolError(
            f"一次最多转换 {config.SUBTITLE_BATCH_LIMIT} 个字幕文件，请分批处理。",
            "too_many_subtitles",
            422,
        )
    encoding = (request.form.get("encoding") or "auto").strip().lower()
    if encoding not in subtitles.ENCODINGS:
        raise ToolError("请选择支持的字幕编码。", "invalid_encoding", 400)
    srt_target = request.form.get("srt_target", "ass")
    if srt_target not in ("ass", "vtt"):
        raise ToolError("SRT 输出请选择 ASS 或 WebVTT。", "unsupported_format", 400)
    font_size = parse_int(request.form.get("font_size"), "ASS 字号", default=48, minimum=16, maximum=120)

    files = []
    converted_indices = []
    warnings = []
    errors = []
    output_paths = []
    try:
        for index, upload in uploads:
            name = upload.filename.replace("\\", "/").rsplit("/", 1)[-1]
            extension = safe_ext(name, "")
            try:
                if extension not in subtitles.SUPPORTED_FORMATS and extension != "vtt":
                    raise ToolError("请选择 ASS、SSA、SRT 或 WebVTT 字幕。", "unsupported_format", 400)
                raw = read_upload_bytes(upload, limit=config.SUBTITLE_FILE_LIMIT)
                if extension == "vtt" or (extension == "srt" and srt_target == "vtt"):
                    result, lossy = subtitles.convert_webvtt(raw, encoding, extension)
                    output_format = "srt" if extension == "vtt" else "vtt"
                    if lossy:
                        warnings.append(f"「{name}」中的样式、定位、标识或注释无法完整保留，请复核预览。")
                elif extension == "srt":
                    result = subtitles.convert_srt(raw, encoding, font_size)
                    output_format = "ass"
                else:
                    result = subtitles.convert_ass(raw, encoding)
                    output_format = "srt"
            except ToolError as exc:
                if exc.status >= 500:
                    raise
                errors.append(exc)
                warnings.append(f"「{name}」{exc.message}")
                continue

            out_name = f"{safe_stem(name, 'subtitle')}_{make_id()}.{output_format}"
            path = storage.pending_output_path("media", out_name)
            output_paths.append(path)
            path.write_text(result.text, encoding="utf-8-sig", newline="")
            file = storage.publish_output("media", path)
            output_paths.append(storage.output_path("media", out_name))
            file["source_name"] = name
            subtitles.set_download_name(file)
            file["text_preview"] = result.preview
            file["meta"] = [
                {"label": "原编码", "value": result.encoding},
                {"label": "字幕", "value": f"{result.count} 条"},
            ]
            if result.invalid or result.empty:
                warnings.append(
                    f"「{name}」跳过 {result.invalid} 条时间轴无效、{result.empty} 条绘图或空字幕。"
                )
            files.append(file)
            converted_indices.append(index)
    except Exception:
        storage.cleanup_paths(*output_paths)
        raise

    if not files:
        raise ToolError(warnings[0], errors[0].code, errors[0].status)
    meta = [
        {"label": "已转换", "value": f"{len(files)} / {len(uploads)} 个文件"},
        {"label": "输出编码", "value": "UTF-8"},
    ]
    data = storage.result_data(
        "files", files=files, meta=meta,
        extra={"warnings": warnings, "converted_indices": converted_indices},
    )
    history_files = [{key: value for key, value in file.items() if key != "text_preview"} for file in files]
    storage.record_tool_history(
        {**data, "files": history_files},
        title_for(files[0]["source_name"], [file.get("download_name", file["name"]) for file in files]),
        "subtitle-convert",
        "字幕格式转换",
    )
    return ok(data, f"已转换 {len(files)} 个字幕文件")


@bp.post("/api/media/subtitles/edit")
@tool_route
def edit_subtitle():
    upload = _require_file("SRT 字幕")
    extension = safe_ext(upload.filename, "")
    if extension not in ("srt", "vtt"):
        raise ToolError("校订支持 SRT 和 WebVTT。", "unsupported_format", 400)
    raw = read_upload_bytes(upload, limit=config.SUBTITLE_FILE_LIMIT)
    mode = request.form.get("mode", "open")
    if mode == "open":
        encoding = request.form.get("encoding", "auto")
        if encoding not in subtitles.ENCODINGS:
            raise ToolError("请选择有效编码。", "invalid_encoding", 400)
        if extension == "vtt":
            result, lossy = subtitles.convert_webvtt(raw, encoding, extension)
            return ok({"cues": subtitles.editable_srt(result.text.encode(), "utf-8"), "lossy": lossy})
        return ok({"cues": subtitles.editable_srt(raw, encoding)})
    if mode != "save" or extension != "srt":
        raise ToolError("请选择打开或另存字幕。", "invalid_mode", 400)
    cues = subtitles.editable_srt(raw, "utf-8")
    if request.form.get("count", type=int) != len(cues):
        raise ToolError("字幕条数与编辑内容不一致，请检查空行。", "invalid_srt", 400)
    text = "\n\n".join(
        f"{i}\n{cue['start']} --> {cue['end']}{cue['suffix']}\n{cue['text']}"
        for i, cue in enumerate(cues, 1)
    ) + "\n"
    if len(text.encode("utf-8")) > config.SUBTITLE_FILE_LIMIT:
        raise ToolError("另存字幕超过 4 MiB，请分批处理。", "file_too_large", 413)
    source = clean_basename(upload.filename)
    name = f"{safe_stem(source, 'subtitle')}_edited_{make_id()}.srt"
    path = storage.pending_output_path("media", name)
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
        entry = storage.publish_output("media", path)
    finally:
        storage.remove_quietly(path)
    entry["source_name"] = source
    data = storage.result_data("file", files=[entry], meta=[{"label": "字幕", "value": f"{len(cues)} 条"}])
    storage.record_history(tool="subtitle-convert", tool_name="字幕校订", title=f"{source} · 校订版",
                           files=[entry], meta=data["meta"])
    return ok(data, "已另存新的 SRT 字幕")


def _burn_upload():
    video = _require_file("视频文件")
    upload = request.files.get("srt")
    stored_category = request.form.get("srt_category", "")
    stored_name = request.form.get("srt_name", "")
    has_upload = upload is not None and bool(upload.filename)
    has_reference = "srt_category" in request.form or "srt_name" in request.form
    if has_upload and has_reference:
        raise ToolError("请选择一个字幕来源。", "invalid_subtitle_source", 400)
    if not has_upload and not has_reference:
        raise ToolError("请选择要烧录的 SRT、ASS 或 SSA 字幕。", "missing_file", 400)

    subtitle_name = upload.filename if has_upload else stored_name
    extension = safe_ext(subtitle_name, "")
    if extension not in subtitles.SUPPORTED_FORMATS and extension != "vtt":
        raise ToolError("请选择 SRT、WebVTT、ASS 或 SSA 字幕。", "unsupported_format", 400)
    offset = parse_int(request.form.get("offset_ms"), "字幕偏移", default=0, minimum=-86_400_000, maximum=86_400_000)
    stored_path = None
    if has_reference:
        if stored_category not in {"media", "transcriptions"}:
            raise ToolError("请选择工具箱生成的字幕文件。", "invalid_subtitle_source", 400)
        stored_path = storage.resolve_output_file(stored_category, stored_name)
        if stored_path.suffix.lower() != "." + extension:
            raise ToolError("请选择 .srt、.ass 或 .ssa 字幕。", "unsupported_format", 400)
        if not stored_path.is_file():
            raise ToolError("选中的字幕已不存在，请重新选择字幕。", "file_not_found", 404)
    _require_ffmpeg()
    tool_info = request_tool("burn-subtitles", "字幕烧录")

    video_path = None
    # Copy to private working storage with a filter-safe ASCII filename.
    burn_format = "srt" if extension == "vtt" else extension
    subtitle_path = storage.temporary_upload_path(f"subtitle_{make_id()}.{burn_format}")
    try:
        if stored_path is None:
            raw = read_upload_bytes(upload, "字幕文件")
        else:
            try:
                with stored_path.open("rb") as source:
                    raw = read_upload_bytes(FileStorage(source), "字幕文件")
            except FileNotFoundError as exc:
                raise ToolError("选中的字幕已不存在，请重新选择字幕。", "file_not_found", 404) from exc
            if stored_category == "transcriptions" and raw.decode("utf-8-sig", errors="replace").strip().splitlines() == [
                "1", "00:00:00,000 --> 00:00:01,000", "（未识别到语音内容，请确认音频中包含清晰人声。）",
            ]:
                raise ToolError("该转写没有识别到语音，无法用于字幕烧录。请选择含有效字幕的文件。", "no_speech_subtitle", 422)
        encoding = request.form.get("encoding", "auto") if has_upload else "auto"
        if encoding not in subtitles.ENCODINGS:
            raise ToolError("请选择有效的字幕编码。", "invalid_encoding", 400)
        if extension == "vtt":
            raw = subtitles.convert_webvtt(raw, encoding, "vtt")[0].text.encode("utf8")
            encoding = "utf-8"
        subtitle_path.write_text(subtitles.prepare_burn_subtitles(raw, burn_format, offset, encoding),
                                 encoding="utf-8-sig", newline="")
        video_path = storage.save_upload(video, safe_ext(video.filename, "mp4"))
    except Exception:
        storage.remove_quietly(video_path, subtitle_path)
        raise
    return video_path, subtitle_path, video.filename, subtitle_name, offset, tool_info


def _burn_file(video_path, subtitle_path, filename, subtitle_name, offset, tool_info, task_id=None):
    execute = media_tasks.monitored(task_id, run)
    out_name = f"{safe_stem(filename)}_subtitled_{make_id()}.mp4"
    out_path = storage.pending_output_path("media", out_name)
    try:
        cmd = [
            "ffmpeg", "-y", "-i", str(video_path.resolve()),
            "-map", "0:V:0", "-map", "0:a?", "-vf", f"subtitles={subtitle_path.name}",
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k", str(out_path.resolve()),
        ]
        cwd = str(subtitle_path.parent)
        if task_id:
            duration = media_duration(video_path, timeout=15, execute=execute)
            jobs.update(task_id, stage="converting", duration_seconds=duration, progress=0.0 if duration else None)
            result = media_tasks.run_with_progress(cmd, execute, task_id, duration, cwd=cwd)
        else:
            result = execute(cmd, timeout=config.TIMEOUT_FFMPEG, cwd=cwd)
        ensure_success(result, "字幕烧录")

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError(
                "字幕烧录没有生成有效输出，请确认视频可播放、字幕时间轴正确后重试。",
                "output_missing",
                500,
            )

        media_tasks.begin_publish(task_id)
        entry = storage.publish_output("media", out_path)
        meta = [
            {"label": "字幕", "value": clean_basename(subtitle_name)},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        if offset:
            meta.append({"label": "字幕偏移", "value": f"{offset:+d} ms"})
        data = storage.result_data(
            "file", files=[entry], meta=meta, preview=storage.preview_for_file(entry)
        )
        tool, tool_name = tool_info
        storage.record_history(
            tool=tool, tool_name=tool_name, title=title_for(filename, [out_name]), files=[entry], meta=meta,
        )
        return data
    finally:
        storage.remove_quietly(out_path)


@bp.post("/api/media/burn-subtitles")
@tool_route
def burn_subtitles():
    args = _burn_upload()
    try:
        return ok(_burn_file(*args), "字幕烧录完成")
    finally:
        storage.remove_quietly(*args[:2])


@bp.post("/api/media/burn-subtitles/jobs")
@tool_route
def start_burn():
    args = _burn_upload()
    params = {"offset_ms": args[4]}
    if "srt_name" in request.form:
        params.update(srt_name=args[3], srt_category=request.form["srt_category"])
    elif request.form.get("encoding", "auto") != "auto":
        params["encoding"] = request.form["encoding"]
    task_id = media_tasks.start(
        "media", partial(_burn_file, *args), *args[:2],
        tool="burn-subtitles", filename=args[2], params=params,
    )
    return ok({"task_id": task_id}, "已提交字幕烧录任务", status=202)


@bp.get("/api/media/jobs/<task_id>")
@tool_route
def media_job_status(task_id):
    return ok(media_tasks.status(task_id, "media"), "媒体任务状态")


@bp.delete("/api/media/jobs/<task_id>")
@tool_route
def cancel_media_job(task_id):
    return ok({"status": media_tasks.cancel(task_id, "media")}, "媒体任务状态")
