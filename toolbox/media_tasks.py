"""Run cancellable FFmpeg jobs with the same lifecycle across media tools."""

from __future__ import annotations

import threading
import time
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import current_app

from . import config, jobs, storage
from .helpers import ToolError


class Cancelled(Exception):
    """A media job was cancelled before publication."""


def _check_cancelled(task_id):
    task = jobs.get(task_id)
    if task is None or task["status"] == "cancelling":
        raise Cancelled()


def monitored(task_id, execute):
    return partial(execute, check=partial(_check_cancelled, task_id)) if task_id else execute


def begin_publish(task_id):
    if task_id and not jobs.transition(task_id, "processing", status="publishing", stage="publishing"):
        raise Cancelled()


def run_with_progress(cmd, execute, task_id, duration, **kwargs):
    offset = 0
    pending = b""
    seconds = 0.0
    with TemporaryDirectory(prefix="toolbox-media-progress-") as directory:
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
        result = execute(command, timeout=config.TIMEOUT_FFMPEG, on_tick=read_progress, **kwargs)
        read_progress()
        return result


def _worker(app, task_id, work, paths):
    with app.app_context():
        try:
            data = work(task_id=task_id)
        except Cancelled:
            final = {"status": "cancelled"}
        except ToolError as exc:
            final = {"status": "error", "error": exc.message, "code": exc.code}
        except Exception:
            app.logger.exception("后台媒体处理失败（%s）", task_id)
            final = {"status": "error", "error": "媒体处理失败，请检查文件或查看日志。"}
        else:
            final = {"status": "done", "progress": 1.0, "result": data}
        finally:
            storage.remove_quietly(*paths)
        if not jobs.transition(task_id, "processing", **final):
            if not jobs.transition(task_id, "cancelling", status="cancelled"):
                jobs.update(task_id, **final)


def start(kind, work, *paths):
    task_id = uuid4().hex
    try:
        jobs.create(task_id, {
            "kind": kind, "stage": "preparing", "progress": None, "processed_seconds": 0,
        })
        threading.Thread(
            target=_worker,
            args=(current_app._get_current_object(), task_id, work, paths),
            daemon=True,
        ).start()
    except Exception:
        jobs.remove(task_id)
        storage.remove_quietly(*paths)
        raise
    return task_id


def _task(task_id, kind):
    task = jobs.get(task_id)
    if task is None or task.get("kind") != kind:
        raise ToolError("媒体任务不存在，可能已过期或工具箱已重启。", "task_not_found", 404)
    return task


def status(task_id, kind):
    task = _task(task_id, kind)
    data = {key: task.get(key) for key in (
        "status", "stage", "progress", "processed_seconds", "duration_seconds", "error", "code",
    )}
    if task["status"] == "done":
        result = task["result"]
        file = result["files"][0]
        if not storage.resolve_output_file(file["category"], file["name"]).is_file():
            raise ToolError("媒体处理结果已被删除。", "file_not_found", 404)
        data["result"] = result
    data["elapsed_seconds"] = round((task.get("finished_at") or time.time()) - task["created_at"], 1)
    return data


def cancel(task_id, kind):
    _task(task_id, kind)
    jobs.transition(task_id, "processing", status="cancelling")
    return _task(task_id, kind)["status"]
