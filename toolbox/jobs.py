"""转写任务注册表（线程安全）。

审计修复 B4：完成任务不能无限堆积。
- 终态（done/error）任务超过 TASK_TTL_SECONDS 自动回收；
- 任务表容量上限 MAX_TASKS，满时先淘汰最旧的终态任务，全部在跑则返回中文 503。
"""

from __future__ import annotations

import threading
import time
from typing import Any

from . import storage
from .helpers import ToolError

# 终态任务保留 1 小时（前端轮询通常在完成后几秒内取走）
TASK_TTL_SECONDS = 60 * 60
# 同时存在的任务上限（含处理中 + 待轮询完成的终态任务）
MAX_TASKS = 20

_TERMINAL_STATUSES = frozenset({"done", "error", "cancelled"})

_tasks: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def _timestamp(task: dict[str, Any]) -> float:
    """任务最近一次状态变化的时间（终态优先 finished_at，用于 TTL/淘汰排序）。"""
    for key in ("finished_at", "updated_at", "started_at", "created_at"):
        value = task.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return 0.0


def _purge_expired_locked(now: float | None = None) -> int:
    """回收过期终态任务（调用方必须已持 _lock）。"""
    current = time.time() if now is None else float(now)
    expired = [
        task_id
        for task_id, task in _tasks.items()
        if task.get("status") in _TERMINAL_STATUSES
        and current - _timestamp(task) > TASK_TTL_SECONDS
    ]
    for task_id in expired:
        _tasks.pop(task_id, None)
    return len(expired)


def _evict_oldest_finished_locked() -> bool:
    """淘汰一个最旧的终态任务（调用方必须已持 _lock）。"""
    finished = [
        (task_id, task)
        for task_id, task in _tasks.items()
        if task.get("status") in _TERMINAL_STATUSES
    ]
    if not finished:
        return False
    oldest_id = min(finished, key=lambda item: _timestamp(item[1]))[0]
    _tasks.pop(oldest_id, None)
    return True


def create(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """登记一个新任务；容量满且无可回收任务时抛中文 503。"""
    now = time.time()
    with _lock:
        _purge_expired_locked(now)
        if len(_tasks) >= MAX_TASKS:
            while len(_tasks) >= MAX_TASKS and _evict_oldest_finished_locked():
                pass
            if len(_tasks) >= MAX_TASKS:
                raise ToolError(
                    f"后台任务已达上限（{MAX_TASKS} 个）。"
                    "请等待现有任务完成后再试，或重启工具箱。",
                    "too_many_tasks",
                    503,
                )
        task = dict(payload)
        task.setdefault("status", "processing")
        task.setdefault("created_at", now)
        task["updated_at"] = now
        _tasks[task_id] = task
    return dict(task)


def update(task_id: str, **fields: Any) -> None:
    """更新任务字段（不新增任务）；进入终态时记录完成时间。"""
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        _update_locked(task, fields)


def _update_locked(task: dict[str, Any], fields: dict[str, Any]) -> None:
    task.update(fields)
    task["updated_at"] = time.time()
    if task.get("status") in _TERMINAL_STATUSES and not task.get("finished_at"):
        task["finished_at"] = task["updated_at"]


def transition(task_id: str, expected: str, **fields: Any) -> bool:
    """Change state only if another caller has not changed it first."""
    with _lock:
        task = _tasks.get(task_id)
        if task is None or task.get("status") != expected:
            return False
        _update_locked(task, fields)
        return True


def get(task_id: str) -> dict[str, Any] | None:
    """取任务快照（浅拷贝，避免并发读到半更新状态）；顺带回收过期终态任务。"""
    with _lock:
        _purge_expired_locked()
        task = _tasks.get(task_id)
        return dict(task) if task is not None else None


def remove(task_id: str) -> dict[str, Any] | None:
    """删除并返回任务。"""
    with _lock:
        return _tasks.pop(task_id, None)


def summaries():
    """Snapshot only public fields, without copying transcripts or file data."""
    now = time.time()
    with _lock:
        _purge_expired_locked(now)
        snapshots = []
        for key, task in reversed(_tasks.items()):
            if "tool" not in task:
                continue
            info = {field: task.get(field) for field in (
                "tool", "filename", "status", "stage", "created_at", "progress", "error",
                "processed_seconds", "duration_seconds", "estimated_seconds", "params",
            )}
            info.update(task_id=key, elapsed_seconds=round((task.get("finished_at") or now) - task["created_at"], 1))
            files = (task.get("result") or {}).get("files") or []
            snapshots.append((info, files))
    # Do not hold the registry lock during filesystem calls. A user can move,
    # delete or restore files without changing the task's execution state.
    items = []
    for info, files in snapshots:
        if info["status"] == "done" and files:
            available = sum(storage.output_available(file) for file in files)
            info["result_state"] = "available" if available == len(files) else "partial" if available else "deleted"
        params = info["params"] or {}
        if info["tool"] == "burn-subtitles" and params.get("srt_name"):
            info["subtitle_available"] = storage.output_available(
                {"category": params["srt_category"], "name": params["srt_name"]}
            )
        items.append(info)
    return items


def speech_turn(task_id):
    """The insertion order of the registry is also the speech queue order."""
    with _lock:
        for key, task in _tasks.items():
            if key == task_id:
                return True
            if task.get("tool") == "transcribe" and task["status"] == "processing":
                return False
        return False


def count(status: str | None = None) -> int:
    """当前任务数（可过滤状态）；只统计未过期的任务。"""
    with _lock:
        _purge_expired_locked()
        if status is None:
            return len(_tasks)
        return sum(1 for task in _tasks.values() if task.get("status") == status)


def clear() -> None:
    """测试用：清空任务表。"""
    with _lock:
        _tasks.clear()
