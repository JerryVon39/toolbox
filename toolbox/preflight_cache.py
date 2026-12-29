"""Short-lived upload leases for local media inspection and one conversion."""
from __future__ import annotations

import atexit
import json
import re
import threading
import time
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from . import output_guard, ownership, storage
from .helpers import ToolError, clean_basename, safe_ext

TTL_SECONDS = 600
MAX_ENTRIES = 4
MAX_BYTES = 1024**3
MAX_SUMMARIES = 64
MAX_SUMMARY_BYTES = 16 * 1024**2


@dataclass
class _Entry:
    path: Path
    name: str
    probe: dict
    identity: tuple
    expires: float
    timer: threading.Timer | None = None


@dataclass
class _Summary:
    """Metadata only. Keep serialized bytes so the cache has a measurable limit."""
    extension: str
    metadata: bytes
    expires: float


_entries: OrderedDict[str, _Entry] = OrderedDict()
_pending: dict[str, _Entry] = {}
_summaries: OrderedDict[str, _Summary] = OrderedDict()
_summary_timer: threading.Timer | None = None
_lock = threading.Lock()
_RETRY_DELAYS = (1, 4, 15, 60)


def save_upload(upload):
    """Use the private recovery prefix even while copying and probing."""
    path = storage.temporary_upload_path(f"preflight_{uuid4().hex}.{safe_ext(upload.filename)}")
    try:
        with path.open("xb") as stream:
            upload.save(stream)
    except FileExistsError:
        raise
    except BaseException:
        storage.remove_quietly(path)
        raise
    return path


def _remove(entry):
    return (not entry.path.exists() or
            (ownership.plain(entry.path) and output_guard.delete_confirmed(entry.path, entry.identity)))


def _retire(key, entry, attempt=0):
    if _remove(entry):
        _pending.pop(key, None)
        return True
    # A reader may still hold this file. Invalidate the ID immediately, but
    # continue charging the file to the budget until removed or handed off.
    _pending[key] = entry
    if attempt < len(_RETRY_DELAYS):
        timer = threading.Timer(_RETRY_DELAYS[attempt], _retry, (key, attempt + 1))
        timer.daemon = True
        try:
            timer.start()
            entry.timer = timer
        except RuntimeError:
            pass
    return False


def _retry(key, attempt):
    with _lock:
        if key in _pending:
            _retire(key, _pending[key], attempt)


def _drop(key):
    entry = _entries.pop(key)
    if entry.timer:
        entry.timer.cancel()
    return _retire(key, entry)


def _schedule(key, entry, seconds):
    # A slider update extends the deadline without starting another timer.
    timer = threading.Timer(seconds, _expire, (key,))
    timer.daemon = True
    timer.start()
    entry.timer = timer


def _expire(key):
    with _lock:
        entry = _entries.get(key)
        if not entry:
            return
        remaining = entry.expires - time.monotonic()
        if remaining > 0:
            try:
                _schedule(key, entry, remaining)
                return
            except RuntimeError:
                pass
        _drop(key)


def put(path, filename, probe):
    """Take custody only of a private upload, never a caller-specified path."""
    path = Path(path)
    key = uuid4().hex
    if (path.parent != storage.temporary_upload_path("probe").parent
            or not re.fullmatch(r"preflight_[0-9a-f]{32}\.[a-z0-9]{1,10}", path.name)
            or not ownership.plain(path)):
        raise ToolError("无法确认预检临时文件，请重新选择媒体。", "preflight_storage", 409)
    identity = output_guard.fingerprint(path)
    if identity[-1] is None or identity[2] > MAX_BYTES:
        raise ToolError("无法安全保留预检文件，请重新选择或直接转换。", "preflight_storage", 409)
    entry = _Entry(path, clean_basename(filename), probe, identity, time.monotonic() + TTL_SECONDS)
    with _lock:
        for pending_key, item in list(_pending.items()):
            if _remove(item):
                item.timer.cancel()
                _pending.pop(pending_key)
        while (len(_entries) + len(_pending) >= MAX_ENTRIES
               or sum(it.identity[2] for it in (*_entries.values(), *_pending.values())) + identity[2] > MAX_BYTES):
            if not _entries or not _drop(next(iter(_entries))):
                raise ToolError("预检临时文件正被占用，请稍后重试或直接转换。", "preflight_busy", 409)
        _schedule(key, entry, TTL_SECONDS)
        _entries[key] = entry
    return key


def _access(key, *, consume):
    with _lock:
        entry = _entries.get(key) if isinstance(key, str) else None
        if entry:
            try:
                valid = (entry.expires > time.monotonic() and ownership.plain(entry.path)
                         and output_guard.fingerprint(entry.path) == entry.identity)
            except OSError:
                valid = False
            if valid:
                if consume:
                    # Ownership transfers atomically to the sync route or job.
                    # Late DELETE/expiry must never remove a live job's input.
                    _entries.pop(key)
                    entry.timer.cancel()
                    return entry.name, entry.path, entry.probe
                _entries.move_to_end(key)
                entry.expires = time.monotonic() + TTL_SECONDS
                return entry.name, deepcopy(entry.probe)
            _drop(key)
    raise ToolError("预检文件已失效，请重新预检或使用原文件直接转换。", "preflight_expired", 410)


def get(probe_id):
    return _access(probe_id, consume=False)


def take(probe_id):
    return _access(probe_id, consume=True)


def _prune_summaries(now):
    # Access moves an item to the end, so expiry order is also LRU order.
    while _summaries and next(iter(_summaries.values())).expires <= now:
        _summaries.popitem(last=False)


def _schedule_summaries():
    global _summary_timer
    if not _summaries or _summary_timer is not None:
        return
    delay = next(iter(_summaries.values())).expires - time.monotonic()
    timer = threading.Timer(max(0, delay), _expire_summaries)
    timer.daemon = True
    try:
        timer.start()
    except RuntimeError as exc:
        raise ToolError("无法启动预检摘要回收，请稍后重试。", "preflight_busy", 503) from exc
    _summary_timer = timer


def _expire_summaries():
    global _summary_timer
    with _lock:
        if _summary_timer is not threading.current_thread():
            return
        _summary_timer = None
        _prune_summaries(time.monotonic())
        try:
            _schedule_summaries()
        except ToolError:
            _summaries.clear()


def put_summary(filename, probe):
    """A separate ID namespace and capacity prevent a batch evicting live uploads."""
    payload = json.dumps(probe, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(payload) > MAX_SUMMARY_BYTES:
        raise ToolError("媒体轨道信息过大，请使用单文件预检。", "preflight_summary_large", 413)
    key = "summary_" + uuid4().hex
    with _lock:
        now = time.monotonic()
        _prune_summaries(now)
        total = sum(len(item.metadata) for item in _summaries.values()) + len(payload)
        while len(_summaries) >= MAX_SUMMARIES or total > MAX_SUMMARY_BYTES:
            _, oldest = _summaries.popitem(last=False)
            total -= len(oldest.metadata)
        _summaries[key] = _Summary(safe_ext(filename), payload, now + TTL_SECONDS)
        try:
            _schedule_summaries()
        except ToolError:
            _summaries.pop(key)
            raise
    return key


def get_summary(key):
    with _lock:
        now = time.monotonic()
        _prune_summaries(now)
        item = _summaries.get(key) if isinstance(key, str) else None
        if not item:
            raise ToolError("预检摘要已失效，请重新预检。", "preflight_expired", 410)
        _summaries.move_to_end(key)
        item.expires = now + TTL_SECONDS
    return "file." + item.extension, json.loads(item.metadata)


def discard(probe_id):
    with _lock:
        if not isinstance(probe_id, str):
            return True
        if probe_id in _summaries:
            _summaries.pop(probe_id)
            return True
        if probe_id in _entries:
            return _drop(probe_id)
        return probe_id not in _pending


@atexit.register
def close():
    global _summary_timer
    with _lock:
        if _summary_timer is not None:
            _summary_timer.cancel()
            _summary_timer = None
        _summaries.clear()
        for entries in (_entries, _pending):
            while entries:
                _, entry = entries.popitem()
                if entry.timer:
                    entry.timer.cancel()
                _remove(entry)
