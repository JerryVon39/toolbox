"""Whisper 模型管理与语音转写任务。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from flask import Blueprint, request

from .. import capabilities, config, jobs, storage, whisper_service
from ..helpers import (
    ToolError,
    build_srt,
    build_timed_txt,
    clean_basename,
    fail,
    fmt_srt,
    json_body,
    make_id,
    ok,
    safe_ext,
    tool_route,
)
from ..subprocess_utils import media_duration

bp = Blueprint("transcribe", __name__)

_EMPTY_NOTICE = "（未识别到语音内容，请确认音频中包含清晰人声。）"


# ── 模型 ───────────────────────────────────────────────────


@bp.get("/api/models")
@tool_route
def list_models():
    return ok(
        {
            "models": whisper_service.models_info(),
            "current": whisper_service.current_model(),
            "package_available": whisper_service.package_available(),
            "cache_directory": str(config.WHISPER_CACHE_DIR),
            "free_bytes": whisper_service.cache_free_bytes(),
        },
        "模型列表",
    )


@bp.post("/api/model")
@tool_route
def switch_model():
    body = json_body()
    name = str(body.get("model") or request.form.get("model") or "").strip()
    if not name:
        raise ToolError("请选择要切换的模型。", "missing_field", 400)
    if not whisper_service.package_available():
        raise ToolError(
            "未检测到 Whisper 运行库，无法切换模型。"
            "请使用含语音识别组件的 Windows 包，或在源码环境安装 requirements-whisper.txt。",
            "whisper_unavailable",
            503,
        )
    result = whisper_service.switch_model(name)
    return ok(result, f"已切换到 {name} 模型")


# ── 转写 ───────────────────────────────────────────────────


def _wave_duration(path: Path) -> float | None:
    """仅用标准库读取 wav 时长，作为 ffprobe 失败时的兜底。"""
    try:
        import wave

        with wave.open(str(path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate()
            if rate:
                return round(frames / float(rate), 2)
    except Exception:  # noqa: BLE001 - 非 wav/损坏文件直接放弃
        return None
    return None


def _probe_duration(path: Path) -> float | None:
    duration = media_duration(path)
    if not duration:
        duration = _wave_duration(path)
    if not duration:
        return None
    return round(float(duration), 2)


@bp.post("/api/transcribe")
@tool_route
def transcribe():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要转写的音频或视频文件。", "missing_file", 400)

    ext = safe_ext(upload.filename, "")
    if ext not in config.TRANSCRIBE_EXTENSIONS:
        raise ToolError(
            f"不支持的文件类型「.{ext or '未知'}」，"
            "请上传音频（MP3/WAV/M4A/FLAC/OGG 等）或视频（MP4/MKV/MOV 等）文件。",
            "unsupported_format",
            400,
        )
    if not whisper_service.package_available():
        raise ToolError(
            "未检测到 Whisper 运行库，语音识别暂不可用。"
            "请使用含语音识别组件的 Windows 包，或在源码环境安装 requirements-whisper.txt。",
            "whisper_unavailable",
            503,
        )

    model_name = str(request.form.get("model") or "").strip()
    if model_name and model_name not in config.WHISPER_MODELS:
        raise ToolError(
            f"未知的 Whisper 模型「{model_name}」。可选模型："
            + "、".join(config.WHISPER_MODELS)
            + "。",
            "unknown_model",
            400,
        )
    if not model_name:
        model_name = whisper_service.current_model() or "base"

    language = str(request.form.get("language") or "").strip() or None
    if language and language.lower() in ("auto", "detect", "自动"):
        language = None

    filename = clean_basename(upload.filename)
    upload_path = storage.save_upload(upload, ext or "bin")
    task_id = make_id()
    try:
        duration = _probe_duration(upload_path)
        if not duration:
            if capabilities.ffprobe_executable() is None:
                raise ToolError(
                    "未找到 ffprobe，无法读取音频/视频时长。"
                    "请安装完整的 FFmpeg（含 ffprobe）后重试。",
                    "engine_missing",
                    503,
                )
            raise ToolError(
                "无法读取该音频/视频：文件可能已损坏或格式不受支持。"
                "请换一个文件重试。",
                "invalid_audio",
                400,
            )

        estimated = round(duration * float(config.MODEL_SPEED.get(model_name, 4)), 1)
        jobs.create(
            task_id,
            {
                "status": "processing",
                "stage": "loading_model",
                "progress": 0.0,
                "started_at": time.time(),
                "duration": duration,
                "model": model_name,
                "language": language,
                "filename": filename,
                "estimated_seconds": estimated,
            },
        )
        threading.Thread(
            target=_run_transcription,
            kwargs={
                "task_id": task_id,
                "upload_path": upload_path,
                "model_name": model_name,
                "language": language,
                "filename": filename,
                "duration": duration,
            },
            daemon=True,
            name=f"transcribe-{task_id}",
        ).start()
    except Exception:
        jobs.remove(task_id)
        storage.remove_quietly(upload_path)
        raise

    return ok(
        {
            "task_id": task_id,
            "duration_seconds": duration,
            "estimated_seconds": estimated,
            "model": model_name,
            "filename": filename,
        },
        "转写任务已开始",
    )


@bp.get("/api/transcribe/<task_id>")
@tool_route
def transcribe_status(task_id: str):
    task = jobs.get(task_id)
    if task is None or task.get("kind") == "conversion":
        raise ToolError(
            "任务不存在，可能已完成或已被清理。",
            "task_not_found",
            404,
        )

    status = task.get("status")
    if status == "done":
        # 审计 A4：完成任务保留在注册表里，交由 jobs TTL 回收（API.md：完成后保留 1 小时）；
        # 首次轮询就 remove 会让前端第二次轮询 404。
        result = task.get("result") or {}
        return ok({"status": "done", "result": result}, "转写完成")

    if status == "error":
        jobs.remove(task_id)
        return fail(
            str(task.get("error") or "转写失败：未知错误，请重试。"),
            "transcribe_failed",
            500,
        )

    started = float(task.get("started_at") or time.time())
    elapsed = round(time.time() - started, 1)
    estimated = float(task.get("estimated_seconds") or 1.0)
    stage = str(task.get("stage") or "loading_model")
    progress = 0.0
    if stage == "transcribing":
        progress = round(min(0.98, elapsed / max(estimated, 1.0)), 2)
    return ok(
        {
            "status": "processing",
            "stage": stage,
            "progress": progress,
            "elapsed_seconds": elapsed,
            "estimated_seconds": estimated,
            "model": task.get("model"),
            "duration_seconds": task.get("duration"),
            "download_bytes": task.get("download_bytes"),
            "download_total_bytes": task.get("download_total_bytes"),
        },
        "转写进行中",
    )


def _render_transcript_outputs(
    text: str, segments: list[dict], duration: float
) -> tuple[str, str, bool]:
    """生成 TXT（带时间戳）与 SRT；空转写也保证文件非空、SRT 合法。

    返回 (txt_content, srt_content, is_empty)。
    """
    if segments:
        timed = build_timed_txt(segments)
        srt = build_srt(segments)
        return (timed or text), srt, not text
    if text:
        end = max(float(duration or 0.0), 0.5)
        srt = f"1\n{fmt_srt(0.0)} --> {fmt_srt(end)}\n{text}\n"
        return text, srt, False
    end = max(float(duration or 0.0), 1.0)
    txt = _EMPTY_NOTICE + "\n"
    srt = f"1\n{fmt_srt(0.0)} --> {fmt_srt(min(end, 1.0))}\n{_EMPTY_NOTICE}\n"
    return txt, srt, True


def _run_transcription(
    *,
    task_id: str,
    upload_path: Path,
    model_name: str,
    language: str | None,
    filename: str,
    duration: float = 0.0,
) -> None:
    """后台线程：加载模型 → 转写 → 写结果文件 → 写历史。"""
    started = time.perf_counter()
    written: list[Path] = []
    try:
        def on_stage(stage: str) -> None:
            jobs.update(task_id, stage=stage)

        def on_download(downloaded: int, total: int | None) -> None:
            jobs.update(task_id, download_bytes=downloaded, download_total_bytes=total)

        result = whisper_service.transcribe_file(
            upload_path,
            model_name,
            language,
            stage_callback=on_stage,
            download_callback=on_download,
        )
        processing_time = round(time.perf_counter() - started, 1)
        segments = result.get("segments") or []
        text = str(result.get("text") or "")
        detected_language = str(result.get("language") or "")

        result_id = make_id()

        txt_name = f"{result_id}.txt"
        srt_name = f"{result_id}.srt"
        json_name = f"{result_id}.json"

        timed_text, srt_text, is_empty = _render_transcript_outputs(text, segments, duration)
        txt_path = storage.pending_output_path("transcriptions", txt_name)
        srt_path = storage.pending_output_path("transcriptions", srt_name)
        json_path = storage.pending_output_path("transcriptions", json_name)
        written.extend([txt_path, srt_path, json_path])
        txt_path.write_text(timed_text, encoding="utf-8")
        srt_path.write_text(srt_text, encoding="utf-8")
        json_path.write_text(
            json.dumps(
                {
                    "id": result_id,
                    "filename": filename,
                    "language": detected_language,
                    "model": result.get("model") or model_name,
                    "processing_time_seconds": processing_time,
                    "text": text,
                    "segments": segments,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        files = []
        for path in (txt_path, srt_path, json_path):
            entry = storage.publish_output("transcriptions", path)
            if path == srt_path and filename:
                entry["source_name"] = filename
            files.append(entry)
            written.append(storage.output_path("transcriptions", path.name))
        meta = [
            {"label": "语言", "value": detected_language or "自动检测"},
            {"label": "模型", "value": result.get("model") or model_name},
            {"label": "耗时", "value": f"{processing_time}s"},
            {"label": "时长", "value": f"{round(float(duration or 0), 1)}s"},
        ]
        if is_empty:
            meta.append({"label": "提示", "value": "未识别到语音内容"})
        result_payload = storage.result_data(
            "transcript",
            files=files,
            text=text,
            meta=meta,
            extra={
                "segments": segments,
                "language": detected_language,
                "model": result.get("model") or model_name,
                "filename": filename,
                "duration_seconds": round(float(duration or 0), 2),
                "processing_time_seconds": processing_time,
                "empty": is_empty,
            },
        )

        storage.record_history(
            tool="transcribe",
            tool_name="语音识别",
            title=filename or "转写结果",
            files=files,
            meta=meta,
            preview_type="text",
        )

        jobs.update(task_id, status="done", result=result_payload, progress=1.0)
    except ToolError as exc:
        # 审计 D1：失败时清掉已写出的半成品结果文件
        storage.cleanup_paths(*written)
        jobs.update(task_id, status="error", error=exc.message)
    except Exception as exc:  # noqa: BLE001
        storage.cleanup_paths(*written)
        jobs.update(
            task_id,
            status="error",
            error=f"转写失败：{exc}。请重试或换一个文件。",
        )
    finally:
        storage.remove_quietly(upload_path)
