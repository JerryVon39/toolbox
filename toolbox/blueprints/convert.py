"""ffmpeg 音视频格式转换。"""

from __future__ import annotations

import time
from functools import partial

from flask import Blueprint, request

from .. import (
    capabilities,
    config,
    conversion_plan,
    jobs,
    media_tasks,
    preflight_cache,
    storage,
)
from ..helpers import (
    ToolError,
    format_size,
    json_body,
    make_id,
    ok,
    request_tool,
    safe_ext,
    safe_stem,
    title_for,
    tool_route,
)
from ..media_tasks import run_with_progress as _run_with_progress
from ..subprocess_utils import ensure_success, media_duration, run

bp = Blueprint("convert", __name__)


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


def _inspect_upload(upload):
    if not upload or not upload.filename:
        raise ToolError("请选择音视频文件。", "missing_file", 400)
    path = preflight_cache.save_upload(upload)
    try:
        metadata = conversion_plan.probe(path, run)
        if metadata is None:
            raise ToolError("需要 FFprobe 读取媒体轨道。", "engine_missing", 503)
        return path, metadata
    except BaseException:
        storage.remove_quietly(path)
        raise


@bp.post("/api/ffmpeg/tracks")
@tool_route
def list_tracks():
    path, metadata = _inspect_upload(request.files.get("file"))
    try:
        return ok({"audio": [
            {key: row[key] for key in ("codec", "language", "title")}
            for row in metadata["streams"] if row["type"] == "audio"
        ]})
    finally:
        storage.remove_quietly(path)


@bp.after_request
def _no_store_preflight(response):
    if request.path.startswith("/api/ffmpeg/preflight"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _input(*, inspection=False):
    form = json_body() if request.is_json else request.form
    has_file = bool(request.files) or "file" in form
    references = int("probe_id" in form) + int("summary_id" in form)
    if (references + int(has_file) > 1 or ("summary_only" in form and references)
            or any(key in request.files or len(request.form.getlist(key)) > 1
                   for key in ("probe_id", "summary_id", "summary_only"))):
        raise ToolError("原文件、预检文件和摘要不能混合提交。", "ambiguous_source", 400)
    if not inspection and ("summary_id" in form or "summary_only" in form):
        raise ToolError("预检摘要不含源文件，请重新提交原文件。", "summary_not_convertible", 400)
    if "summary_only" in form and form["summary_only"] != "1":
        raise ToolError("仅保留摘要时请将 summary_only 设为 1。", "invalid_summary_mode", 400)
    if len(request.files.getlist("file")) > 1:
        raise ToolError("单次只能处理一个文件。", "multiple_files", 400)
    if request.is_json and type(form.get("batch_index")) is int:
        form = {**form, "batch_index": str(form["batch_index"])}
    return form, request.files.get("file")


@bp.post("/api/ffmpeg/preflight")
@tool_route
def preflight():
    form, upload = _input(inspection=True)
    summary = "summary_only" in form or "summary_id" in form
    field = "summary_id" if summary else "probe_id"
    if field in form:
        key = form[field]
        filename, metadata = preflight_cache.get_summary(key) if summary else preflight_cache.get(key)
        data = conversion_plan.preview(metadata, filename, form)
    else:
        path, metadata = _inspect_upload(upload)
        try:
            if summary:
                # Never acknowledge a metadata-only preview while retaining
                # the source, even if the cache rejects this particular item.
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    raise ToolError("无法释放预检文件，请检查文件占用后重试。", "preflight_busy", 409) from exc
            data = conversion_plan.preview(metadata, upload.filename, form)
            key = (preflight_cache.put_summary(upload.filename, metadata) if summary else
                   preflight_cache.put(path, upload.filename, metadata))
        except BaseException:
            storage.remove_quietly(path)
            raise
    data[field] = key
    data["expires_in"] = preflight_cache.TTL_SECONDS
    return ok(data, "媒体预检")


@bp.delete("/api/ffmpeg/preflight/<probe_id>")
@tool_route
def discard_preflight(probe_id):
    released = preflight_cache.discard(probe_id)
    return ok({"pending": not released}, "已释放预检文件" if released else "预检引用已关闭，临时文件待清理。")


def _conversion_upload(form, upload):
    if "probe_id" in form:
        filename, metadata = preflight_cache.get(form["probe_id"])
    else:
        if not upload or not upload.filename:
            raise ToolError("请选择要转换的音视频文件。", "missing_file", 400)
        filename, metadata = upload.filename, None
    target, params = conversion_plan.options(form, filename)
    if metadata is not None:
        conversion_plan.build(metadata, filename, target, params).require_valid()
    capabilities.require_engine("ffmpeg", "未检测到 FFmpeg，无法转换音视频。")
    if params and not capabilities.ffprobe_executable():
        raise ToolError("裁剪、压缩和选择音轨需要 FFprobe。", "engine_missing", 503)
    if any(key in form and not isinstance(form[key], str) for key in ("tool", "tool_name")):
        raise ToolError("工具名称格式无效。", "invalid_field", 400)
    tool_info = request_tool("convert", "格式转换")
    if metadata is not None:
        # Only consume a live, unchanged file after validating all options.
        filename, path, metadata = preflight_cache.take(form["probe_id"])
    else:
        path = storage.save_upload(upload, safe_ext(filename, "bin"))
    return filename, target, path, tool_info, params, metadata


def _convert_file(upload_path, filename, target, tool_info, params, task_id=None, *, metadata=None, batch_index=None):
    execute = media_tasks.monitored(task_id, run)
    out_name = f"{safe_stem(filename)}_convert_{make_id()}.{target}"
    out_path = storage.pending_output_path("conversions", out_name)
    scratch = []
    try:
        started = time.perf_counter()
        if metadata is None:
            metadata = conversion_plan.probe(upload_path, execute)
        if metadata is None:
            if params:
                raise ToolError("裁剪、压缩和选择音轨需要 FFprobe。", "engine_missing", 503)
            cmd, warnings = conversion_plan.without_probe(upload_path, target)
            duration = None
        else:
            plan = conversion_plan.build(metadata, filename, target, params)
            cmd = conversion_plan.command(plan, upload_path, params, execute, scratch)
            duration = plan.output["duration_seconds"]
            warnings = plan.warnings
        cmd.append(str(out_path))

        if task_id:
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

        actual = media_duration(out_path, timeout=15, execute=execute) if params else None
        elapsed = round(time.perf_counter() - started, 1)
        media_tasks.begin_publish(task_id)
        label = {"source_name": filename, "batch_index": batch_index} if batch_index is not None else {}
        entry = storage.publish_output("conversions", out_path, **label)
        meta = [
            {"label": "格式", "value": target.upper()},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
            {"label": "耗时", "value": f"{elapsed}s"},
        ]
        extra = {}
        if params:
            original = upload_path.stat().st_size
            delta = round(actual - duration, 3) if actual and duration else None
            extra.update(duration_seconds=actual, requested_duration_seconds=duration,
                         duration_delta_seconds=delta, original_bytes=original)
            if actual:
                meta.append({"label": "实际时长", "value": f"{actual:.3f} 秒"})
            if delta is not None and params.get("trim"):
                meta.append({"label": "时长偏差", "value": f"{delta:+.3f} 秒"})
            if original:
                meta.append({"label": "体积变化", "value": f"{entry['size_bytes']/original-1:+.1%}"})
        if warnings:
            extra["warnings"] = warnings
        data = storage.result_data(
            "file",
            files=[entry],
            meta=meta,
            preview=storage.preview_for_file(entry),
            extra=extra,
        )
        tool, tool_name = tool_info
        storage.record_history(
            tool=tool, tool_name=tool_name, title=title_for(filename, [entry.get("download_name", out_name)]),
            files=[entry], meta=meta, warnings=warnings,
        )
        return data
    finally:
        storage.cleanup_paths(out_path, *scratch)


@bp.post("/api/ffmpeg/convert")
@tool_route
def convert():
    form, upload = _input()
    batch_index = storage.batch_index(form)
    filename, target, upload_path, tool_info, params, metadata = _conversion_upload(form, upload)
    try:
        return ok(_convert_file(upload_path, filename, target, tool_info, params,
                                metadata=metadata, batch_index=batch_index), "转换完成")
    finally:
        storage.remove_quietly(upload_path)


@bp.post("/api/ffmpeg/convert/jobs")
@tool_route
def start_conversion():
    form, upload = _input()
    batch_index = storage.batch_index(form)
    filename, target, upload_path, tool_info, params, metadata = _conversion_upload(form, upload)
    retry_params = {"format": target, **params}
    if batch_index is not None:
        retry_params["batch_index"] = batch_index
    task_id = media_tasks.start(
        "conversion", partial(_convert_file, upload_path, filename, target, tool_info, params,
                              metadata=metadata, batch_index=batch_index),
        upload_path, tool="convert", filename=filename, params=retry_params,
    )
    return ok({"task_id": task_id}, "已提交转换任务", status=202)


@bp.get("/api/ffmpeg/convert/jobs/<task_id>")
@tool_route
def conversion_status(task_id):
    return ok(media_tasks.status(task_id, "conversion"), "转换任务状态")


@bp.delete("/api/ffmpeg/convert/jobs/<task_id>")
@tool_route
def cancel_conversion(task_id):
    return ok({"status": media_tasks.cancel(task_id, "conversion")}, "转换任务状态")
