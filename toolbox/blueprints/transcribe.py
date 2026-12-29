"""Whisper 模型管理与语音转写任务。"""

from __future__ import annotations

import json
import re
import shutil
from zipfile import ZipFile, ZIP_DEFLATED
import threading
import time
from pathlib import Path

from flask import Blueprint, request

from .. import capabilities, components, config, fast_speech as fast, jobs, media_tasks, model_manager, storage, whisper_service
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
from ..speech_timing import on_media_clock
from .. import qwen_components as qwen, qwen_speech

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
    return ok(model_manager.catalog(progress=request.args.get("progress") == "1"), "模型列表")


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
    model_manager.remove(body.get("name"), body.get("partial", False), body.get("digest"),
                         remnants=body.get("remnants") is True)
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
    batch_index = storage.batch_index(request.form)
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
    language = str(request.form.get("language") or "").strip() or None
    if language and language.lower() in ("auto", "detect", "自动"):
        language = None
    qwen_output = request.form.get("qwen_output", "text")
    if not model_name:
        model_name = model_manager.recommended_model(language)
    if model_name == qwen.MODEL:
        qwen_speech.validate(device, qwen_output, language)
    elif model_name == fast.MODEL:
        fast.validate(device)
    else:
        if not whisper_service.package_available():
            raise ToolError("未检测到 Whisper 运行库，请打开模型管理查看安装方式。", "whisper_unavailable", 503)
        if model_name and model_name not in config.WHISPER_MODELS:
            raise ToolError(f"未知的 Whisper 模型「{model_name}」。", "unknown_model", 400)
        if not whisper_service.model_is_cached(model_name):
            raise ToolError(f"请先在模型管理中安装 {model_name} 模型。", "model_not_installed", 409)

    segmentation = request.form.get("segmentation", "whole")
    if segmentation not in ("whole", "pauses"):
        raise ToolError("请选择整段识别或按停顿分段。", "invalid_segmentation", 400)

    if model_name == qwen.MODEL and qwen_output == "subtitles":
        segmentation = "pauses"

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
                "stage": "queued",
                "tool": "transcribe",
                "params": dict(model=model_name, device=device, language=language or "auto", segmentation=segmentation,
                               **({"batch_index": batch_index} if batch_index is not None else {}),
                               **({"qwen_output": qwen_output} if model_name == qwen.MODEL else {})),
                "duration_seconds": duration,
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
                "segmentation": segmentation,
                "qwen_output": qwen_output,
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


@bp.post("/api/transcribe/archive")
@tool_route
def archive_transcripts():
    items = json_body().get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 20:
        raise ToolError("每批请提交 1 至 20 条转写结果。", "invalid_batch", 400)
    entries, notes = [], []
    for index, row in enumerate(items, 1):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ToolError("批次项目格式无效。", "invalid_batch", 400)
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(clean_basename(row["name"])).stem)[:80].strip(" .")
        folder = f"{index:02d}-{stem or 'audio'}"
        names = row.get("files")
        if not isinstance(names, list) or len(names) > 3:
            raise ToolError("转写文件列表无效。", "invalid_batch", 400)
        if not names:
            notes.append(f"{folder} · 未完成或没有可用结果")
            continue
        if not all(isinstance(n, str) and re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{8}\.(txt|json|srt)", n)
                   for n in names) or len(set(names)) != len(names) or len({n.split(".")[0] for n in names}) != 1:
            raise ToolError("请选择同一条转写的成品。", "invalid_batch", 400)
        for name in names:
            path = storage.resolve_output_file("transcriptions", name)
            if not path.is_file():
                notes.append(f"{folder} · 文件已删除 {name}")
                continue
            entries.append((path, f"{folder}/transcript{path.suffix}", path.stat().st_size))
    if not entries:
        raise ToolError("没有可打包的转写成品。", "no_results", 404)
    target = storage.pending_output_path("transcriptions", f"transcripts_{make_id()}.zip")
    total = sum(size for _, _, size in entries)
    if shutil.disk_usage(target.parent).free < total + total // 100 + 1024**2:
        raise ToolError("磁盘空间不足，请逐项下载。", "archive_space", 507)
    try:
        with ZipFile(target, "x", ZIP_DEFLATED) as archive:
            for path, member, _ in entries:
                archive.write(path, member)
            if notes:
                archive.writestr("未收录.txt", "\n".join(notes))
        entry = storage.publish_output("transcriptions", target)
    finally:
        storage.remove_quietly(target)
    data = storage.result_data("file", files=[entry], extra={"warnings": notes})
    storage.record_history(tool="transcribe", tool_name="批量转写", title="转写结果 ZIP", files=[entry])
    return ok(data, "转写文件已打包")


@bp.delete("/api/transcribe/<task_id>")
@tool_route
def cancel_transcription(task_id):
    task = jobs.get(task_id)
    if not task or task.get("tool") != "transcribe":
        raise ToolError("转写任务不存在或已过期。", "task_not_found", 404)
    jobs.transition(task_id, "processing", status="cancelling")
    return ok({"status": (jobs.get(task_id) or task)["status"]})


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
        result = storage.available_result(task.get("result") or {}, "转写结果已删除。")
        return ok({"status": "done", "result": result}, "转写完成")

    if status == "cancelled":
        return ok({"status": status}, "转写已取消")
    if status == "error":
        return fail(
            str(task.get("error") or "转写失败：未知错误，请重试。"),
            "transcribe_failed",
            500,
        )

    started = float(task.get("started_at") or time.time())
    elapsed = round(time.time() - started, 1)
    estimated = float(task.get("estimated_seconds") or 1.0)
    stage = str(task.get("stage") or "loading_model")
    progress = task.get("progress") or 0.0
    return ok(
        {
            "status": status,
            "stage": stage,
            "measured": bool(task.get("processed_seconds")),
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
    segmentation: str = "whole",
    qwen_output: str = "text",
) -> None:
    """后台线程：加载模型 → 转写 → 写结果文件 → 写历史。"""
    written: list[Path] = []

    def check():
        if (jobs.get(task_id) or {}).get("status") != "processing":
            raise media_tasks.Cancelled()

    def on_stage(stage):
        if model_name == qwen.MODEL and (jobs.get(task_id) or {}).get("stage") == stage:
            return
        jobs.update(task_id, stage=stage, progress=0.0, processed_seconds=0)

    def on_progress(seconds):
        jobs.update(task_id, processed_seconds=seconds, progress=min(0.99, seconds / duration) if duration else 0)

    try:
        while not jobs.speech_turn(task_id):
            check()
            time.sleep(.08)
        check()

        started = time.perf_counter()
        result = whisper_service.transcribe_file(
            upload_path,
            model_name,
            language,
            stage_callback=on_stage, check=check, progress=on_progress,
            split=segmentation == "pauses",
            **({"device": device, "qwen_output": qwen_output, "duration": duration}
               if model_name == qwen.MODEL else {"device": device} if model_name == fast.MODEL else {}),
        )
        check()
        segments, timing_notes = on_media_clock(upload_path, result.get("segments") or [], check)
        media_tasks.begin_publish(task_id)
        execution = {key: result[key] for key in ("engine", "device", "precision", "fallback", "alignment_device", "qwen_output", "warnings") if key in result}
        execution["segmentation"] = segmentation
        if result.get("timing_adjusted"):
            execution["timing_adjusted"] = True
            timing_notes.append("部分语句缺少有效时间戳，已合并相邻字幕或使用整段时间。请核对字幕时间轴。")
        if timing_notes:
            execution["warnings"] = [*execution.get("warnings", []), *timing_notes]
        processing_time = round(time.perf_counter() - started, 1)
        text = str(result.get("text") or "").strip()
        detected_language = str(result.get("language") or "")

        result_id = make_id()

        txt_name = f"{result_id}.txt"
        srt_name = f"{result_id}.srt"
        json_name = f"{result_id}.json"

        if model_name == qwen.MODEL:
            timed_text, srt_text, is_empty = text, build_srt(segments) if segments else "", not text
        else:
            timed_text, srt_text, is_empty = _render_transcript_outputs(text, segments, duration)
        json_path = storage.pending_output_path("transcriptions", json_name)
        outputs = []
        if not is_empty:
            for name, content in ((txt_name, timed_text), (srt_name, srt_text)):
                if not content:
                    continue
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
        batch_index = (jobs.get(task_id) or {}).get("params", {}).get("batch_index")
        for path in outputs:
            entry = storage.publish_output("transcriptions", path, source_name=filename, batch_index=batch_index)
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
        if segmentation == "pauses":
            meta.append({"label": "识别方式", "value": "按停顿分段"})
        if model_name == fast.MODEL:
            meta.append({"label": "引擎", "value": f"faster-whisper · {result['device'].upper()} {result['precision'].upper()}"})
            if result.get("fallback"):
                meta.append({"label": "提示", "value": "GPU 不可用或执行失败，已改用 CPU INT8"})
        if model_name == qwen.MODEL:
            meta.append({"label": "引擎", "value": f"Qwen3-ASR 0.6B · {result['device'].upper()} BF16"})
            if result.get("alignment_device"):
                meta.append({"label": "字幕对齐", "value": result["alignment_device"].upper()})
            elif text:
                meta.append({"label": "输出", "value": "纯文本"})
            for warning in result.get("warnings", []):
                meta.append({"label": "提示", "value": warning})
        for note in timing_notes:
            meta.append({"label": "提示", "value": note})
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
            warnings=execution.get("warnings"),
            preview_type="text",
        )

        final = dict(status="done", result=result_payload, progress=1.0)
    except media_tasks.Cancelled:
        final = dict(status="cancelled")
    except ToolError as exc:
        # 审计 D1：失败时清掉已写出的半成品结果文件
        storage.cleanup_paths(*written)
        final = dict(status="error", error=exc.message, code=exc.code)
    except Exception as exc:  # noqa: BLE001
        storage.cleanup_paths(*written)
        final = dict(
            status="error",
            error=f"转写失败：{exc}。请重试或换一个文件。",
        )
    finally:
        storage.remove_quietly(upload_path)
    if not jobs.transition(task_id, "processing", **final):
        if not jobs.transition(task_id, "cancelling", status="cancelled"):
            jobs.update(task_id, **final)
