"""Whisper 模型管理与语音转写任务。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from flask import Blueprint, request

from .. import capabilities, components, config, fast_speech as fast, jobs, model_manager, storage, whisper_service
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



# ── 模型 ───────────────────────────────────────────────────


@bp.get("/api/components")
@tool_route
def component_list():
    return ok(model_manager.component_catalog())


@bp.post("/api/components/select")
@tool_route
def select_component():
    body = json_body()
    if body.get("confirm") is not True:
        raise ToolError("请确认要使用的本地程序。", "confirmation_required", 400)
    components.select(body.get("name"), body.get("path"))
    return ok({})


@bp.post("/api/components/prepare-cleanup")
@tool_route
def prepare_cleanup():
    with model_manager._lock, components.changing():
        model_manager._idle()
    return ok({})


@bp.get("/api/models")
@tool_route
def list_models():
    return ok(model_manager.catalog(), "模型列表")


@bp.post("/api/models/install")
@tool_route
def install_model():
    body = json_body()
    if body.get("confirm") is not True:
        raise ToolError("请确认要安装的模型或运行库。", "confirmation_required", 400)
    return ok(model_manager.start(body.get("name"), body.get("source", "download"), body.get("size")), status=202)


@bp.post("/api/models/import/<task_id>")
@tool_route
def import_chunk(task_id):
    if not request.content_length or request.content_length > model_manager.CHUNK:
        raise ToolError("分块大小无效。", "invalid_chunk", 400)
    return ok(model_manager.accept_chunk(task_id, request.args.get("offset", type=int), request.get_data()))


@bp.post("/api/models/cancel")
@tool_route
def cancel_install():
    return ok(model_manager.cancel(json_body().get("id")))


@bp.post("/api/models/migrate")
@tool_route
def migrate_models():
    body = json_body()
    if body.get("confirm") is not True:
        raise ToolError("请确认更换模型目录。", "confirmation_required", 400)
    return ok(model_manager.migrate(body.get("parent")), status=202)


@bp.post("/api/models/remove")
@tool_route
def remove_model():
    body = json_body()
    if body.get("confirm") is not True:
        raise ToolError("请确认删除。", "confirmation_required", 400)
    model_manager.remove(body.get("name"), body.get("partial", False), body.get("digest"))
    return ok({}, "已移除")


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
            "请打开模型管理查看运行库安装方式。",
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
    model_name = str(request.form.get("model") or "").strip()
    device = str(request.form.get("device") or "cpu")
    if model_name == fast.MODEL:
        fast.validate(device)
    else:
        if not whisper_service.package_available():
            raise ToolError("未检测到 Whisper 运行库，请打开模型管理查看安装方式。", "whisper_unavailable", 503)
        if model_name and model_name not in config.WHISPER_MODELS:
            raise ToolError(f"未知的 Whisper 模型「{model_name}」。", "unknown_model", 400)
        if not model_name:
            model_name = whisper_service.default_model()
        if not whisper_service.model_is_cached(model_name):
            raise ToolError(f"请先在模型管理中安装 {model_name} 模型。", "model_not_installed", 409)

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
                "device": device,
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
    if task is None or task.get("kind") is not None:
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
    """生成带时间戳的 TXT 和字幕正文。"""
    spoken = [segment for segment in segments if str(segment.get("text") or "").strip()]
    if spoken:
        return build_timed_txt(spoken) or text, build_srt(spoken), False
    if text:
        end = max(float(duration or 0.0), 0.5)
        srt = f"1\n{fmt_srt(0.0)} --> {fmt_srt(end)}\n{text}\n"
        return text, srt, False
    return "", "", True


def _run_transcription(
    *,
    task_id: str,
    upload_path: Path,
    model_name: str,
    language: str | None,
    filename: str,
    duration: float = 0.0,
    device: str = "cpu",
) -> None:
    """后台线程：加载模型 → 转写 → 写结果文件 → 写历史。"""
    started = time.perf_counter()
    written: list[Path] = []
    try:
        def on_stage(stage: str) -> None:
            jobs.update(task_id, stage=stage)

        result = whisper_service.transcribe_file(
            upload_path,
            model_name,
            language,
            stage_callback=on_stage,
            **({"device": device} if model_name == fast.MODEL else {}),
        )
        execution = {key: result[key] for key in ("engine", "device", "precision", "fallback") if key in result}
        processing_time = round(time.perf_counter() - started, 1)
        segments = result.get("segments") or []
        text = str(result.get("text") or "").strip()
        detected_language = str(result.get("language") or "")

        result_id = make_id()

        txt_name = f"{result_id}.txt"
        srt_name = f"{result_id}.srt"
        json_name = f"{result_id}.json"

        timed_text, srt_text, is_empty = _render_transcript_outputs(text, segments, duration)
        json_path = storage.pending_output_path("transcriptions", json_name)
        outputs = []
        if not is_empty:
            for name, content in ((txt_name, timed_text), (srt_name, srt_text)):
                path = storage.pending_output_path("transcriptions", name)
                written.append(path)
                path.write_text(content, encoding="utf-8")
                outputs.append(path)
        written.append(json_path)
        outputs.append(json_path)
        json_path.write_text(
            json.dumps(
                {
                    "id": result_id,
                    **execution,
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
        for path in outputs:
            entry = storage.publish_output("transcriptions", path)
            if path.suffix == ".srt" and filename:
                entry["source_name"] = filename
            files.append(entry)
            written.append(storage.output_path("transcriptions", path.name))
        meta = [
            {"label": "语言", "value": detected_language or "自动检测"},
            {"label": "模型", "value": result.get("model") or model_name},
            {"label": "耗时", "value": f"{processing_time}s"},
            {"label": "时长", "value": f"{round(float(duration or 0), 1)}s"},
        ]
        if execution:
            meta.append({"label": "引擎", "value": f"faster-whisper · {result['device'].upper()} {result['precision'].upper()}"})
            if result.get("fallback"):
                meta.append({"label": "提示", "value": "GPU 不可用或执行失败，已改用 CPU INT8"})
        if is_empty:
            meta.append({"label": "提示", "value": "未识别到语音内容"})
        result_payload = storage.result_data(
            "transcript",
            files=files,
            text=text,
            meta=meta,
            extra={
                **execution,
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
