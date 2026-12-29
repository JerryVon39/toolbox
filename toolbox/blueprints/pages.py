"""页面、健康检查、能力探测、历史记录、统一文件服务。"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote

from flask import Blueprint, current_app, render_template, request

from .. import capabilities, config, jobs, preferences, storage, subtitles
from ..helpers import ToolError, json_body, ok, title_for, tool_route

bp = Blueprint("pages", __name__)


@bp.get("/")
def index():
    """渲染单页应用外壳（前端由 static/js 接管路由）。"""
    return render_template("index.html", preferences=preferences.read())


@bp.route("/api/preferences/<key>", methods=["PUT", "POST"])
@tool_route
def save_preference(key):
    # Limit this endpoint separately from the large file upload routes.
    if request.content_length is not None and request.content_length > 192 * 1024:
        raise ToolError("工作台偏好数据过大。", "invalid_preference", 400)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not preferences.valid(key, payload.get("value")):
        raise ToolError("工作台偏好格式无效。", "invalid_preference", 400)
    try:
        revision = preferences.save(key, payload["value"], only_if_missing=request.method == "POST",
                                    revision=payload.get("revision"))
    except preferences.DraftConflict as exc:
        raise ToolError("其他窗口已更新或清除正文，请复制当前输入后刷新页面。", "draft_conflict", 409) from exc
    except ValueError as exc:
        raise ToolError("工作台偏好项目数超出限制。", "invalid_preference", 400) from exc
    return ok({"revision": revision} if revision else {}, "工作台偏好已保存")


@bp.get("/api/health")
@tool_route
def health():
    started = float(current_app.config.get("START_TIME") or time.time())
    return ok(
        {
            "status": "up",
            "version": config.VERSION,
            "uptime_seconds": round(time.time() - started, 1),
            # 启动器 stop 时用它校验「记录中的 pid == 实际服务进程」，避免误杀
            "pid": os.getpid(),
        },
        "服务正常",
    )


@bp.get("/api/capabilities")
@tool_route
def capabilities_view():
    return ok(capabilities.probe(force=request.args.get("refresh") == "1"), "能力探测完成")


# ── 历史记录 ───────────────────────────────────────────────


@bp.get("/api/tasks")
@tool_route
def tasks():
    response, status = ok({"items": jobs.summaries()})
    response.headers["Cache-Control"] = "no-store"
    return response, status


@bp.get("/api/history")
@tool_route
def history_list():
    raw_limit = request.args.get("limit", "30")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        limit = 30
    history = storage.history_store.list(limit)
    for item in history["items"]:
        files = item.get("files")
        if not isinstance(files, list):
            continue
        for file in files:
            if not isinstance(file, dict) or not file.get("category") or not file.get("name"):
                continue
            if not storage.output_available(file):
                file["available"] = False
        if item.get("tool") != "subtitle-convert":
            continue
        converted = [
            file for file in item["files"]
            if isinstance(file, dict) and file.get("category") == "media"
            and isinstance(file.get("inline_url"), str)
        ]
        for file in converted:
            subtitles.set_download_name(file)
        if len(converted) == len(item["files"]) == 1 and converted[0].get("download_name"):
            file = converted[0]
            item["title"] = title_for(file["source_name"], [file["download_name"]])
    return ok(history, "历史记录")


@bp.delete("/api/history")
@tool_route
def history_clear():
    cleared = storage.history_store.clear()
    return ok({"cleared": cleared}, f"已清空 {cleared} 条历史记录")


@bp.delete("/api/history/<history_id>")
@tool_route
def history_delete(history_id: str):
    if not storage.history_store.delete(history_id):
        raise ToolError("历史记录不存在，可能已被删除。", "not_found", 404)
    return ok({"deleted": history_id}, "历史记录已删除")


# ── 存储统计 / 清理（WP4 输出管理）─────────────────────────


@bp.get("/api/storage")
@tool_route
def storage_overview():
    return ok(storage.storage_summary(), "存储统计")


@bp.post("/api/storage/clean")
@tool_route
def storage_clean():
    # 审计 A2：破坏性端点必须显式传 targets；请求体解析失败/为空时绝不隐式按「全部」清理
    raw = request.get_data(cache=True)
    payload = request.get_json(silent=True)
    if payload is None:
        if raw and raw.strip():
            raise ToolError(
                "请求格式不正确：请提交 JSON 对象并显式指定 targets，"
                '例如 {"targets": ["uploads"]}。',
                "invalid_body",
                400,
            )
        raise ToolError(
            "请显式指定要清理的目标 targets，例如 "
            '{"targets": ["uploads"]}；支持：'
            + "、".join(storage.CLEAN_TARGETS)
            + "。",
            "missing_targets",
            400,
        )
    if not isinstance(payload, dict):
        raise ToolError("请求格式不正确，请提交 JSON 对象。", "invalid_body", 400)
    if "targets" not in payload:
        raise ToolError(
            "请显式指定要清理的目标 targets，例如 "
            '{"targets": ["uploads"]}；支持：'
            + "、".join(storage.CLEAN_TARGETS)
            + "。",
            "missing_targets",
            400,
        )
    options = {"preview_id": payload["preview_id"]} if "preview_id" in payload else {}
    return ok(storage.clean_storage(payload["targets"], payload.get("orphan_ids"), **options), "已清理")


# ── 统一文件服务 ───────────────────────────────────────────


@bp.get("/api/files/<category>/<path:name>")
@tool_route
def files(category: str, name: str):
    download = str(request.args.get("download", "")).lower() in ("1", "true", "yes", "on")
    suggested = request.args.get("download_name", "")
    download_name = None
    extension = Path(name).suffix.lower().lstrip(".")
    if download and category == "media" and extension in {"srt", "ass", "vtt"}:
        if subtitles.valid_download_name(suggested, extension):
            download_name = suggested
    return storage.file_response(category, name, download=download, download_name=download_name)


@bp.delete("/api/files/<category>/<path:name>")
@tool_route
def files_delete(category: str, name: str):
    return ok(storage.delete_output_file(category, name), "已删除")


# 旧下载链接兼容
@bp.get("/api/doc/download/<path:name>")
@tool_route
def legacy_doc_download(name: str):
    return storage.compat_file_response(name, ("documents", "media", "conversions"))


@bp.get("/api/ffmpeg/download/<path:name>")
@tool_route
def legacy_ffmpeg_download(name: str):
    return storage.compat_file_response(name, ("conversions",))


@bp.get("/api/media/download/<path:name>")
@tool_route
def legacy_media_download(name: str):
    return storage.compat_file_response(name, ("media",))


# ── 在资源管理器中定位输出文件 ─────────────────────────────


def _resolve_output_path(raw: str) -> Path:
    """把 /api/files 链接或路径解析为 output/ 内的真实文件。"""
    value = unquote(str(raw or "").strip())
    if not value:
        raise ToolError("请提供要打开的文件路径。", "missing_field", 400)

    output_root = config.OUTPUT_DIR.resolve()
    if value.startswith("/api/files/"):
        parts = value[len("/api/files/"):].split("/", 1)
        if len(parts) != 2 or parts[0] not in config.OUTPUT_DIRS:
            raise ToolError("文件链接无效，无法定位文件。", "invalid_path", 400)
        candidate = (config.OUTPUT_DIRS[parts[0]] / parts[1]).resolve()
    else:
        path = Path(value)
        candidate = path.resolve() if path.is_absolute() else (config.BASE_DIR / path).resolve()

    try:
        candidate.relative_to(output_root)
    except ValueError:
        raise ToolError("只能打开工具箱 output 目录内的文件。", "invalid_path", 400)
    if not candidate.is_file():
        raise ToolError("文件不存在，可能已被清理。", "file_not_found", 404)
    return candidate


@bp.post("/api/reveal")
@tool_route
def reveal():
    body = json_body()
    raw = body.get("path") or body.get("url") or request.form.get("path") or ""
    target = _resolve_output_path(str(raw))
    if os.name != "nt":
        raise ToolError("只有 Windows 支持在资源管理器中定位文件。", "unsupported_platform", 400)
    try:
        subprocess.Popen(["explorer", "/select,", str(target)])
    except OSError as exc:
        raise ToolError(f"无法打开资源管理器：{exc}。", "reveal_failed", 400)
    return ok({"url": str(target)}, "已在资源管理器中定位该文件")
