"""上传保存、输出目录、文件描述/下载、历史记录存储。"""

from __future__ import annotations

import atexit
import contextlib
import json
import logging
import os
import re
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote
from uuid import uuid4

from flask import current_app, send_file

from . import config, output_guard, ownership
from .helpers import (
    ToolError,
    clean_basename,
    format_size,
    guess_mime,
    kind_for_ext,
    make_id,
    now_iso,
    preview_type_for_ext,
    request_tool,
    safe_ext,
)

_logger = logging.getLogger(__name__)


# ── 目录 ───────────────────────────────────────────────────


def ensure_dirs() -> None:
    """启动时创建所有需要的工作目录。"""
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for path in config.OUTPUT_DIRS.values():
        path.mkdir(parents=True, exist_ok=True)
    try:  # 打包版日志目录（源码运行不强制创建）
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def category_dir(category: str) -> Path:
    """分类目录；未知分类抛 404（路径不存在语义）。"""
    directory = config.OUTPUT_DIRS.get(str(category or ""))
    if directory is None:
        raise ToolError(
            "文件分类不存在，请检查链接是否正确。",
            "invalid_category",
            404,
        )
    return directory


def output_path(category: str, filename: str) -> Path:
    """输出文件的绝对路径（文件名已去除目录部分）。"""
    return category_dir(category) / clean_basename(filename)


# Each server owns a private work directory until it exits. An OS-held lock
# distinguishes work abandoned by another process from work still in progress.
_WORK_LOCK = threading.Lock()
_OUTPUT_LOCK = threading.Lock()
_WORK_DIRS = {}
_WORKSPACE = ".toolbox-work"
_LEASE = ".lease"


def _lock_work_file(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _usable_work_directory(directory: Path) -> bool:
    return not (directory.is_symlink() or getattr(directory, "is_junction", lambda: False)()) and (
        directory.is_dir() and directory.resolve().parent == directory.parent.resolve()
    )


def _work_dir(root: Path) -> Path:
    parent = root / _WORKSPACE
    with _WORK_LOCK:
        key = (os.getpid(), parent)
        if key not in _WORK_DIRS:
            parent.mkdir(parents=True, exist_ok=True)
            if not _usable_work_directory(parent):
                raise ToolError("临时工作目录不可用，请检查数据目录。", "invalid_work_dir", 500)
            directory = parent / uuid4().hex
            directory.mkdir()
            lease = (directory / _LEASE).open("x+b")
            try:
                lease.write(b"\0")
                lease.flush()
                _lock_work_file(lease)
            except BaseException:
                lease.close()
                raise
            _WORK_DIRS[key] = (directory, lease)
        return _WORK_DIRS[key][0]


@atexit.register
def _close_work_dirs() -> None:
    for (pid, _), (directory, lease) in _WORK_DIRS.items():
        if pid != os.getpid():
            continue
        lease.close()
        _remove_empty_work_dir(directory)


def _remove_empty_work_dir(directory: Path) -> None:
    try:
        if all(child.name == _LEASE for child in directory.iterdir()):
            (directory / _LEASE).unlink(missing_ok=True)
            directory.rmdir()
    except OSError:
        pass


def _work_children(directory: Path) -> list[Path]:
    try:
        return list(directory.iterdir())
    except FileNotFoundError:
        # A concurrent cleanup or process exit may already have removed it.
        return []


def _inspect_abandoned(root: Path):
    parent = root / _WORKSPACE
    if not _usable_work_directory(parent):
        return
    for directory in _work_children(parent):
        if len(directory.name) != 32 or any(c not in "0123456789abcdef" for c in directory.name):
            continue
        if not _usable_work_directory(directory) or not any(
            child.name != _LEASE for child in _work_children(directory)
        ):
            continue
        lease_path = directory / _LEASE
        try:
            if lease_path.is_symlink() or not lease_path.is_file():
                continue
            lease = lease_path.open("r+b")
        except OSError:
            continue
        with lease:
            try:
                _lock_work_file(lease)
            except OSError:
                continue
            yield directory


def pending_output_path(category: str, filename: str) -> Path:
    """Allocate a staging path; successful files move atomically into their category."""
    target = output_path(category, filename)
    return _work_dir(config.OUTPUT_DIR) / target.name


def batch_index(form) -> int | None:
    """The batch supplies only the one-based queue position, never a download path."""
    value = form.get("batch_index")
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"(?:[1-9]|1[0-9]|20)", value):
        raise ToolError("批次序号必须为 1 到 20 的整数。", "invalid_batch_index", 400)
    return int(value)


def _download_label(source, suffix, index=None):
    # Keep international names but discard path components, control characters,
    # directional overrides, Windows device names and trailing dots/spaces.
    stem = Path(clean_basename(source)).stem
    stem = "".join(
        "_" if c in '<>:"/\\|?*' or unicodedata.category(c) in {"Cc", "Cf", "Cs"} else c
        for c in unicodedata.normalize("NFC", stem)
    )
    stem = stem.strip(" .") or "file"
    if index is not None:
        stem = f"{index:02d}-{stem}"
    elif re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])", stem.split(".")[0].rstrip()):
        stem = "_" + stem
    return stem.encode("utf-8")[:160].decode("utf-8", "ignore").rstrip(" .") + suffix


def publish_output(category: str, path: Path, *, source_name=None, batch_index=None) -> dict[str, Any]:
    target = output_path(category, path.name)
    entry = _file_entry(category, path)
    label = None
    if source_name and (batch_index is not None or (category == "transcriptions" and target.suffix == ".srt")):
        label = _download_label(source_name, target.suffix, batch_index)
        entry["download_name"] = label
    with _OUTPUT_LOCK:
        path.replace(target)
        if target.parent in config.OUTPUT_DIRS.values() and config.DATA_DIR in target.parents:
            try:
                ownership.record(target, "outputs", **({"download_name": label} if label else {}))
            except (OSError, ToolError):
                _logger.warning("无法记录输出归属，卸载时将保留该文件。")
    return entry


def temporary_upload_path(filename: str) -> Path:
    return _work_dir(config.UPLOAD_DIR) / clean_basename(filename)


# ── 上传 ───────────────────────────────────────────────────


def save_upload(storage, default_ext: str = "bin") -> Path:
    """保存上传文件到 uploads/，返回路径；文件名只用安全扩展名。"""
    if storage is None or not getattr(storage, "filename", ""):
        raise ToolError("没有收到文件，请先选择要处理的文件后重试。", "missing_file", 400)
    ext = safe_ext(getattr(storage, "filename", ""), default_ext)
    path = temporary_upload_path(f"upload_{make_id()}.{ext}")
    try:
        storage.save(str(path))
    except BaseException:
        remove_quietly(path)
        raise
    return path


def remove_quietly(*paths: Path | None) -> None:
    """尽力删除临时文件/目录，绝不影响主流程。"""
    for path in paths:
        if path is None:
            continue
        try:
            target = Path(path)
            if target.is_file() or target.is_symlink():
                target.unlink()
            elif target.is_dir():
                for child in target.iterdir():
                    remove_quietly(child)
                target.rmdir()
        except OSError:
            try:
                current_app.logger.warning("无法清理临时路径：%s", path)
            except Exception:  # pragma: no cover
                pass


# ── 结果文件描述 ───────────────────────────────────────────


def cleanup_paths(*paths: Path | None) -> None:
    """失败清理助手：删除本次请求已写出的半成品文件（审计 D1）。

    与 remove_quietly 行为一致，但语义明确用于「输出文件」清理，
    方便各蓝图在 except 分支统一调用。
    """
    remove_quietly(*paths)


def file_entry(category: str, filename: str) -> dict[str, Any]:
    """构造前端契约里的 files[] 条目。"""
    return _file_entry(category, output_path(category, filename))


def _file_entry(category: str, path: Path) -> dict[str, Any]:
    name = path.name
    if not path.is_file():
        raise ToolError(
            "生成结果文件失败：输出文件不存在，请重试。",
            "output_missing",
            500,
        )
    mime = guess_mime(name)
    ext = path.suffix.lower().lstrip(".")
    quoted = quote(name)
    return {
        "name": name,
        "url": f"/api/files/{category}/{quoted}?download=1",
        "inline_url": f"/api/files/{category}/{quoted}",
        "size_bytes": path.stat().st_size,
        "mime": mime,
        "kind": kind_for_ext(ext),
        "category": category,
    }


def preview_for_file(entry: dict[str, Any]) -> dict[str, Any] | None:
    """根据已生成的文件条目给出 preview 对象。"""
    ptype = preview_type_for_ext(Path(str(entry.get("name", ""))).suffix)
    if ptype == "none":
        return None
    return {"type": ptype, "url": entry.get("inline_url", "")}


def output_available(entry) -> bool:
    """Use the same existence check for live tasks, detail pages and history."""
    if not isinstance(entry, dict):
        return False
    if not entry.get("category"):
        return entry.get("available") is not False  # Legacy entries without a local category.
    try:
        return resolve_output_file(entry["category"], entry.get("name")).is_file()
    except (OSError, ToolError):
        return False


def available_result(result, missing_message):
    """Never mutate the registered task. Re-check the current files on each poll."""
    files = result.get("files") or []
    available = [entry for entry in files if output_available(entry)]
    if len(available) == len(files):
        return result
    if not available:
        raise ToolError(missing_message, "file_not_found", 404)
    visible = {f.get("inline_url") for f in available}
    result = dict(result, files=available)
    if result.get("preview") and result["preview"].get("url") not in visible:
        result["preview"] = preview_for_file(available[0])
    return result


def result_data(
    kind: str,
    *,
    files: list[dict[str, Any]] | None = None,
    text: str | None = None,
    html: str | None = None,
    fields: list[dict[str, Any]] | None = None,
    meta: list[dict[str, Any]] | None = None,
    preview: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一 data 结构；按 kind 填必填字段，其余置 null。"""
    data: dict[str, Any] = {
        "kind": kind,
        "files": files or [],
        "text": text,
        "html": html,
        "fields": fields,
        "meta": meta or [],
        "preview": preview,
    }
    if extra:
        data.update(extra)
    return data


# ── 文件下载 ───────────────────────────────────────────────

_TEXT_MIME_PREFIX = ("text/",)
_TEXT_MIMES = {"application/json", "application/xml", "application/javascript"}


def file_response(category: str, name: str, download: bool = False, *, download_name: str | None = None):
    """安全地发送 output/<category>/<name>（校验目录穿越、补 MIME）。"""
    directory = category_dir(category).resolve()
    candidate = (directory / clean_basename(name)).resolve()
    try:
        candidate.relative_to(directory)
    except ValueError:
        raise ToolError("非法的文件路径，无法访问。", "invalid_path", 400)
    if not candidate.is_file():
        raise ToolError("文件不存在，可能已被清理。", "file_not_found", 404)

    if download and category in {"conversions", "transcriptions"}:
        # The receipt outlives both the one-hour task and 100-entry history.
        # Only apply its label to the exact published file and extension.
        record = ownership.lookup(candidate, "outputs")
        label = record.get("download_name") if record else None
        if (isinstance(label, str) and label == _download_label(label, candidate.suffix)
                and record["files"].get(".") and record["files"]["."] == ownership.identity(candidate)):
            download_name = label
    mime = guess_mime(candidate.name)
    response = send_file(
        str(candidate),
        mimetype=mime,
        as_attachment=download,
        download_name=download_name or candidate.name,
        conditional=True,
    )
    if mime.startswith(_TEXT_MIME_PREFIX) or mime in _TEXT_MIMES:
        response.headers["Content-Type"] = f"{mime}; charset=utf-8"
    # 审计 S1/S2：HTML 结果（Markdown 预览导出、Pandoc standalone）以 sandbox 隔离，
    # 即使清洗遗漏也不允许执行脚本/加载外部资源。
    if candidate.suffix.lower() in (".html", ".htm"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
            "font-src data:; sandbox"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def compat_file_response(name: str, categories: Iterable[str], download: bool = True):
    """旧下载路径兼容：在若干分类目录里找同名文件。"""
    for category in categories:
        path = output_path(category, name)
        if path.is_file():
            return file_response(category, name, download=download)
    raise ToolError("文件不存在，可能已被清理。", "file_not_found", 404)


# ── 历史记录 ───────────────────────────────────────────────


class HistoryStore:
    """output/.history.json：线程锁 + 跨进程文件锁 + 原子写，最多保留 100 条。

    多实例（例如 5080 私有联调 + 5000 总联调）可能同时写同一个历史文件，
    因此除进程内 threading.Lock 外，还使用平台文件锁避免丢失更新。
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.lock_path = self.path.with_name(self.path.name + ".lock")

    # -- 拿不到跨进程锁时禁止无锁读改写，成品仍可独立保存。 --
    @contextlib.contextmanager
    def _file_guard(self):
        handle = None
        locked = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.lock_path, "a+b")
            try:
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                if os.name == "nt":
                    import msvcrt

                    for _ in range(300):  # 最多等约 6 秒
                        try:
                            handle.seek(0)
                            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                            locked = True
                            break
                        except OSError:
                            time.sleep(0.02)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                    locked = True
            except OSError:
                locked = False
        except OSError:
            handle = None
        try:
            if not locked:
                raise ToolError("历史记录暂时无法加锁，请稍后重试。", "history_unavailable", 503)
            yield
        finally:
            if handle is not None:
                try:
                    if locked:
                        if os.name == "nt":
                            import msvcrt

                            handle.seek(0)
                            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl

                            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    handle.close()
                except OSError:
                    pass

    # -- 内部读写（调用方负责加锁） --
    def _log_warning(self, message: str, *args: Any) -> None:
        """优先写应用日志；脱离 Flask 应用上下文时退回标准 logging。"""
        try:
            current_app.logger.warning(message, *args)
        except Exception:  # pragma: no cover - 无应用上下文时
            _logger.warning(message, *args)

    def _backup_corrupt(self, reason: str) -> Path:
        """把无法解析的历史文件重命名备份（审计 B6），绝不静默覆盖旧数据。"""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = self.path.with_name(f"{self.path.stem}.corrupt-{stamp}.json")
        index = 2
        while backup.exists():
            backup = self.path.with_name(
                f"{self.path.stem}.corrupt-{stamp}-{index}.json"
            )
            index += 1
        try:
            os.replace(self.path, backup)
        except OSError as exc:
            self._log_warning("历史记录文件损坏且无法备份（%s）：%s", reason, exc)
            raise ToolError("无法备份损坏的历史记录，已停止重建。请检查目录权限。", "history_backup_failed", 503) from exc
        self._log_warning(
            "历史记录文件无法读取（%s），已备份为 %s，将重建新历史。",
            reason,
            backup.name,
        )
        return backup

    def _read(self) -> list[dict[str, Any]]:
        try:
            raw_bytes = self.path.read_bytes()
        except FileNotFoundError:
            return []
        except OSError as exc:
            self._log_warning("历史记录暂时无法读取：%s", exc)
            raise ToolError("暂时无法读取历史记录，请检查文件占用或目录权限后重试。", "history_unavailable", 503) from exc
        try:
            raw = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            # 审计 H1：非法 UTF-8 与 JSON 损坏等价处理——先备份坏文件再重建，
            # 绝不静默返回 [] 后覆盖（那等于销毁历史）。
            self._backup_corrupt("编码不合法（非 UTF-8）")
            return []
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            self._backup_corrupt("JSON 解析失败")
            return []
        if not isinstance(payload, dict):
            self._backup_corrupt("结构不合法（顶层不是对象）")
            return []
        items = payload.get("items")
        if not isinstance(items, list):
            self._backup_corrupt("结构不合法（items 不是数组）")
            return []
        # 单条脏数据只过滤，不让整库历史失效。
        return [item for item in items if isinstance(item, dict)]

    def _write(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{make_id()}.tmp")
        try:
            tmp.write_text(
                json.dumps(
                    {"version": config.HISTORY_VERSION, "items": items},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    # -- 对外接口 --
    def list(self, limit: int = 30) -> dict[str, Any]:
        with self.lock, self._file_guard():
            items = self._read()
        total = len(items)
        limit = max(1, min(int(limit), config.HISTORY_LIMIT))
        return {"items": items[:limit], "total": total}

    def append(self, entry: dict[str, Any]) -> dict[str, Any]:
        with self.lock, self._file_guard():
            items = self._read()
            items.insert(0, entry)
            self._write(items[: config.HISTORY_LIMIT])
        return entry

    def clear(self) -> int:
        with self.lock, self._file_guard():
            count = len(self._read())
            self._write([])
        return count

    def delete(self, history_id: str) -> bool:
        with self.lock, self._file_guard():
            items = self._read()
            remaining = [item for item in items if item.get("id") != history_id]
            if len(remaining) == len(items):
                return False
            self._write(remaining)
        return True

    @staticmethod
    def _entry_matches_file(entry: Any, category: str, filename: str) -> bool:
        """历史条目里的 files[] 项是否指向 category/filename。"""
        if not isinstance(entry, dict):
            return False
        if clean_basename(entry.get("name", "")) != filename:
            return False
        entry_category = entry.get("category")
        return not entry_category or str(entry_category) == category

    def remove_file_reference(
        self, category: str, filename: str
    ) -> list[dict[str, Any] | None]:
        """从历史记录中移除对某个输出文件的引用（WP4 单文件删除）。

        返回值逐项对应被修正的条目：修正后仍有文件的条目返回新内容；
        删除该文件后 files 变空、整条被删除的条目返回 None。
        """
        target = clean_basename(filename)
        updated: list[dict[str, Any] | None] = []
        if not target:
            return updated
        with self.lock, self._file_guard():
            items = self._read()
            remaining: list[dict[str, Any]] = []
            changed = False
            for item in items:
                files = item.get("files")
                if not isinstance(files, list):
                    remaining.append(item)
                    continue
                kept = [
                    entry
                    for entry in files
                    if not self._entry_matches_file(entry, category, target)
                ]
                if len(kept) == len(files):
                    remaining.append(item)
                    continue
                changed = True
                if kept:
                    new_item = dict(item)
                    new_item["files"] = kept
                    updated.append(new_item)
                    remaining.append(new_item)
                else:
                    updated.append(None)
            if changed:
                self._write(remaining)
        return updated


history_store = HistoryStore(config.HISTORY_FILE)


def record_history(
    *,
    tool: str,
    tool_name: str,
    title: str,
    files: list[dict[str, Any]] | None = None,
    meta: list[dict[str, Any]] | None = None,
    preview_type: str | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """追加一条历史记录（失败只记日志，不影响接口成功）。"""
    files = files or []
    meta = meta or []
    if preview_type is None:
        preview_type = "none"
        for entry in files:
            candidate = preview_type_for_ext(Path(str(entry.get("name", ""))).suffix)
            if candidate != "none":
                preview_type = candidate
                break
    entry = {
        "id": make_id(),
        "tool": tool or "",
        "tool_name": tool_name or "",
        "title": title or "",
        "created_at": now_iso(),
        "files": files,
        "meta": meta,
        "preview_type": preview_type,
    }
    if warnings:
        entry["warnings"] = list(warnings)
    try:
        return history_store.append(entry)
    except Exception:  # noqa: BLE001 - 历史失败不能影响主流程
        try:
            current_app.logger.warning("写入历史记录失败", exc_info=True)
        except Exception:  # pragma: no cover
            pass
        return entry


def record_tool_history(
    data: dict[str, Any],
    title: str,
    default_id: str | None = None,
    default_name: str | None = None,
    preview_type: str | None = None,
) -> dict[str, Any]:
    """从接口 data 自动提取 files/meta 写历史。"""
    tool, tool_name = request_tool(default_id, default_name)
    preview = data.get("preview") if isinstance(data, dict) else None
    if preview_type is None and isinstance(preview, dict):
        preview_type = preview.get("type")
    return record_history(
        tool=tool,
        tool_name=tool_name,
        title=title,
        files=list(data.get("files") or []),
        meta=list(data.get("meta") or data.get("fields") or []),
        preview_type=preview_type,
    )


# ── 存储统计 / 清理 / 单文件删除（WP4 输出管理）────────────

CATEGORY_LABELS = {
    "documents": "文档",
    "conversions": "格式转换",
    "transcriptions": "语音转写",
    "media": "音视频",
}

_STORAGE_CATEGORY_ORDER = ("documents", "conversions", "transcriptions", "media")
CLEAN_TARGETS = (*_STORAGE_CATEGORY_ORDER, "uploads", "history", "orphans")
_HISTORY_FILENAME = ".history.json"


def _human_size(num_bytes: int | float) -> str:
    """B/KB/MB/GB 人类可读大小（与 helpers.format_size 一致，1 位小数）。"""
    return format_size(num_bytes)


def _checked_category_dir(category: str) -> Path | None:
    """返回已校验的分类目录：白名单 + 必须位于 output/ 内（防穿越/符号链接逃逸）。"""
    directory = config.OUTPUT_DIRS.get(str(category or ""))
    if directory is None:
        return None
    try:
        root = config.OUTPUT_DIR.resolve()
        resolved = Path(directory).resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    return resolved


def _iter_category_entries(category: str) -> list[Path]:
    """分类目录下的普通文件（跳过符号链接、历史文件与锁文件）。"""
    directory = _checked_category_dir(category)
    if directory is None or not directory.is_dir():
        return []
    entries: list[Path] = []
    try:
        for child in directory.iterdir():
            try:
                if child.is_symlink() or not child.is_file():
                    continue
            except OSError:
                continue
            if child.name == _HISTORY_FILENAME or child.name.endswith(".lock"):
                continue
            entries.append(child)
    except OSError:
        return []
    return entries


# Each window confirms its own immutable selection. Never use "the most recent"
# preview across windows, or fall back to deleting the current directory.
_PREVIEW_LOCK = threading.Lock()
_PREVIEWS = {}
_PREVIEW_TTL = 15 * 60


def _scan_category(category: str):
    snapshot = {}
    for path in _iter_category_entries(category):
        try:
            snapshot[path] = output_guard.fingerprint(path)
        except OSError:
            continue
    return snapshot


def _save_preview(snapshot):
    key = uuid4().hex
    now = time.monotonic()
    with _PREVIEW_LOCK:
        while _PREVIEWS:
            first = next(iter(_PREVIEWS))
            if len(_PREVIEWS) < 16 and _PREVIEWS[first][0] > now:
                break
            _PREVIEWS.pop(first)
        _PREVIEWS[key] = (now + _PREVIEW_TTL, snapshot)
    return key


def _take_preview(key):
    with _PREVIEW_LOCK:
        saved = _PREVIEWS.pop(key, None) if isinstance(key, str) else None
    if not saved or saved[0] <= time.monotonic():
        raise ToolError("清理清单已失效，请刷新存储管理并重新确认。", "preview_expired", 409)
    return saved[1]


def _scan_plain_files(directory: Path) -> tuple[int, int]:
    """递归统计目录中的普通文件数与字节数（跳过符号链接，避免逃逸/重复）。"""
    files = 0
    total = 0
    if not directory.is_dir():
        return 0, 0
    stack = [Path(directory)]
    while stack:
        current = stack.pop()
        try:
            children = list(current.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if child.is_symlink() or child.name == _LEASE:
                    continue
                if _usable_work_directory(child):
                    stack.append(child)
                elif child.is_file():
                    files += 1
                    total += child.stat().st_size
            except OSError:
                continue
    return files, total


def _history_items() -> list[dict[str, Any]]:
    """读取全部历史条目（最多 HISTORY_LIMIT 条）；失败时返回空列表。"""
    try:
        payload = history_store.list(config.HISTORY_LIMIT)
    except Exception:  # noqa: BLE001 - 统计不能因历史异常失败
        return []
    items = payload.get("items") if isinstance(payload, dict) else None
    return [item for item in (items or []) if isinstance(item, dict)]


def _history_file_paths(items: Iterable[dict[str, Any]]) -> list[Path]:
    """历史条目中引用到的输出文件路径（解析失败/未知分类的引用跳过）。"""
    paths: list[Path] = []
    for item in items:
        entries = item.get("files") if isinstance(item, dict) else None
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            category = str(entry.get("category") or "")
            name = clean_basename(entry.get("name", ""))
            if not name or category not in config.OUTPUT_DIRS:
                continue
            paths.append(config.OUTPUT_DIRS[category] / name)
    return paths


def _history_missing_count(items: Iterable[dict[str, Any]]) -> int:
    """历史引用但磁盘已不存在的文件数（审计线索：missing）。"""
    missing = 0
    for path in _history_file_paths(items):
        try:
            if not path.is_file():
                missing += 1
        except OSError:
            missing += 1
    return missing


def storage_summary() -> dict[str, Any]:
    """GET /api/storage：分类占用、历史计数、临时上传与总占用。"""
    categories: list[dict[str, Any]] = []
    total_files = 0
    total_bytes = 0
    snapshot = {}
    for category in _STORAGE_CATEGORY_ORDER:
        entries = snapshot[category] = _scan_category(category)
        files, bytes_ = len(entries), sum(item[2] for item in entries.values())
        total_files += files
        total_bytes += bytes_
        categories.append(
            {
                "id": category,
                "label": CATEGORY_LABELS.get(category, category),
                "files": files,
                "bytes": bytes_,
                "human": _human_size(bytes_),
            }
        )

    upload_files, upload_bytes = _scan_plain_files(config.UPLOAD_DIR)
    items = _history_items()
    history_count = len(items)
    fields = [
        {"label": "输出文件", "value": f"{total_files} 个"},
        {"label": "占用空间", "value": _human_size(total_bytes)},
        {"label": "历史记录", "value": f"{history_count} 条"},
        {"label": "临时上传", "value": _human_size(upload_bytes)},
    ]
    return result_data(
        "fields",
        fields=fields,
        extra={
            "categories": categories,
            "preview_id": _save_preview(snapshot),
            "history": {"count": history_count, "missing": _history_missing_count(items)},
            "uploads": {
                "files": upload_files,
                "bytes": upload_bytes,
                "human": _human_size(upload_bytes),
            },
            "orphans": orphan_candidates(),
            "total": {
                "files": total_files,
                "bytes": total_bytes,
                "human": _human_size(total_bytes),
            },
        },
    )


def _delete_plain_file(path: Path) -> tuple[int, int]:
    """删除一个普通文件，返回 (删除数, 字节数)；失败或非普通文件返回 (0, 0)。"""
    try:
        if path.is_symlink() or not path.is_file():
            return 0, 0
        size = path.stat().st_size
        path.unlink()
        return 1, size
    except OSError:
        return 0, 0


def _clear_category(category: str, confirmed) -> tuple[list[str], int, int]:
    """Only unlink previously shown, unchanged, unshared regular files."""
    deleted_names = []
    deleted_bytes = 0
    for path, expected in confirmed.items():
        with _OUTPUT_LOCK:
            try:
                if (path.parent != _checked_category_dir(category)
                        or not ownership.plain(config.OUTPUT_DIRS[category])
                        or not ownership.plain(path)
                        or not output_guard.delete_confirmed(path, expected)):
                    continue
            except OSError:
                continue
            deleted_names.append(path.name)
            deleted_bytes += expected[2]
            try:
                receipt = ownership.receipt(path, "outputs")
                if ownership.plain(receipt):
                    receipt.unlink()
            except OSError:
                _logger.warning("无法移除已删除成品的登记信息。")
    return deleted_names, deleted_bytes, len(confirmed) - len(deleted_names)


def _clear_temporary_files(directory: Path, *, ignore: set[str]) -> tuple[int, int]:
    """Count only regular files actually removed, without following links."""
    if not _usable_work_directory(directory):
        return 0, 0
    deleted_files = deleted_bytes = 0
    for child in _work_children(directory):
        if child.name in ignore or child.is_symlink():
            continue
        if _usable_work_directory(child):
            files, size = _clear_temporary_files(child, ignore=set())
            try:
                child.rmdir()
            except OSError:
                pass
        else:
            files, size = _delete_plain_file(child)
        deleted_files += files
        deleted_bytes += size
    return deleted_files, deleted_bytes


def _clear_uploads() -> tuple[int, int]:
    """Keep active work, clear legacy uploads and abandoned workspaces."""
    deleted_files, deleted_bytes = _clear_temporary_files(config.UPLOAD_DIR, ignore={_WORKSPACE})
    collected = []
    for directory in _inspect_abandoned(config.UPLOAD_DIR):
        files, size = _clear_temporary_files(directory, ignore={_LEASE})
        deleted_files += files
        deleted_bytes += size
        collected.append(directory)
    for directory in collected:
        _remove_empty_work_dir(directory)
    return deleted_files, deleted_bytes


def orphan_candidates() -> list[dict[str, str | int]]:
    """Only staged outputs from stopped processes qualify for automatic cleanup."""
    candidates = []
    for directory in _inspect_abandoned(config.OUTPUT_DIR):
        for path in _work_children(directory):
            if path.name != _LEASE and not path.is_symlink() and path.is_file():
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                candidates.append({
                    "id": f"{directory.name}/{path.name}", "name": path.name, "size_bytes": size,
                })
    return sorted(candidates, key=lambda entry: entry["id"])


def _clean_orphans(selected: set[str]) -> tuple[int, int]:
    deleted_files = deleted_bytes = 0
    collected = []
    for directory in _inspect_abandoned(config.OUTPUT_DIR):
        for path in _work_children(directory):
            if path.name != _LEASE and f"{directory.name}/{path.name}" in selected:
                files, size = _delete_plain_file(path)
                deleted_files += files
                deleted_bytes += size
        collected.append(directory)
    for directory in collected:
        _remove_empty_work_dir(directory)
    return deleted_files, deleted_bytes


def _normalize_clean_targets(targets: Any) -> list[str]:
    """校验并去重显式提交的清理目标。"""
    if not isinstance(targets, (list, tuple)):
        raise ToolError(
            "请求格式不正确：targets 应为字符串数组。", "invalid_targets", 400
        )
    if not targets:
        raise ToolError("请至少选择一个要清理的目标。", "invalid_targets", 400)
    normalized: list[str] = []
    for raw in targets:
        if not isinstance(raw, str):
            raise ToolError("清理目标必须是字符串。", "invalid_targets", 400)
        target = raw.strip()
        if target not in CLEAN_TARGETS:
            raise ToolError(
                "未知的清理目标「%s」。可选：%s。"
                % (target, "、".join(CLEAN_TARGETS)),
                "invalid_target",
                400,
            )
        if target not in normalized:
            normalized.append(target)
    return normalized


def clean_storage(targets: Any, orphan_ids: Any = None, *, preview_id=None) -> dict[str, Any]:
    """POST /api/storage/clean：按目标清理输出/上传/历史/孤儿文件。"""
    selected = _normalize_clean_targets(targets)
    if orphan_ids is not None and (
        not isinstance(orphan_ids, list) or any(not isinstance(item, str) for item in orphan_ids)
    ):
        raise ToolError("待清理文件标识必须是字符串数组。", "invalid_candidates", 400)
    candidates = set(orphan_ids or ())
    if "orphans" in selected and orphan_ids is None:
        candidates = {entry["id"] for entry in orphan_candidates()}
    preview = _take_preview(preview_id) if any(t in _STORAGE_CATEGORY_ORDER for t in selected) else {}
    skipped = 0
    deleted_files = 0
    deleted_bytes = 0
    deleted_outputs = []
    if "history" in selected:
        try:
            history_store.clear()
        except OSError as exc:
            raise ToolError(
                "无法清空历史记录。请关闭正在使用历史文件的程序或检查目录权限后重试。",
                "history_clear_failed",
                409,
            ) from exc
    for target in selected:
        if target in _STORAGE_CATEGORY_ORDER:
            names, bytes_, kept = _clear_category(target, preview[target])
            skipped += kept
            files = len(names)
            deleted_outputs.extend({"category": target, "name": name} for name in names)
        elif target == "uploads":
            files, bytes_ = _clear_uploads()
        elif target == "history":
            files, bytes_ = 0, 0
        else:  # orphans
            files, bytes_ = _clean_orphans(candidates)
        deleted_files += files
        deleted_bytes += bytes_

    remaining = len(_history_items())
    try:
        current_app.logger.info(
            "存储清理 targets=%s deleted_files=%d deleted_bytes=%d",
            ",".join(selected),
            deleted_files,
            deleted_bytes,
        )
    except Exception:  # pragma: no cover - 无应用上下文时
        pass
    fields = [
        {"label": "删除文件", "value": str(deleted_files)},
        {"label": "释放空间", "value": _human_size(deleted_bytes)},
        {"label": "保留历史", "value": f"{remaining} 条"},
    ]
    return result_data("fields", fields=fields, extra={
        "categories": [], "deleted_outputs": deleted_outputs, "skipped_outputs": skipped,
    })


def resolve_output_file(category: str, name: str) -> Path:
    """校验输出分类和文件名，返回分类内的路径。"""
    directory = config.OUTPUT_DIRS.get(str(category or ""))
    if directory is None:
        raise ToolError("文件分类不存在，请检查链接是否正确。", "invalid_category", 400)
    raw = str(name or "").strip()
    if not raw or raw in (".", "..") or any(char in raw for char in ("/", "\\", ":", "\0")):
        raise ToolError("文件名不合法：不能包含路径分隔符。", "invalid_name", 400)
    try:
        root = config.OUTPUT_DIR.resolve()
        resolved_dir = Path(directory).resolve()
        resolved_dir.relative_to(root)
    except (OSError, ValueError):
        raise ToolError("非法的文件路径，无法操作。", "invalid_path", 400)
    try:
        candidate = (resolved_dir / raw).resolve()
        candidate.relative_to(resolved_dir)
    except (OSError, ValueError):
        raise ToolError("非法的文件路径，无法操作。", "invalid_path", 400)
    return candidate


def delete_output_file(category: str, name: str) -> dict[str, Any]:
    """DELETE /api/files/<category>/<name>：删除输出文件并修正历史引用。"""
    path = resolve_output_file(category, name)
    if not path.is_file():
        raise ToolError("文件不存在，可能已被清理。", "file_not_found", 404)

    # 审计 A5：先删文件，成功后再修正历史；历史修正失败只记 warning，
    # 避免 Windows 上文件被占用时「历史引用已丢失、文件仍在」的数据不一致。
    try:
        path.unlink()
    except FileNotFoundError:
        raise ToolError("文件不存在，可能已被清理。", "file_not_found", 404)
    except OSError as exc:
        raise ToolError(
            "无法删除该文件：%s。请关闭正在占用该文件的程序后重试。" % exc,
            "delete_failed",
            500,
        )

    updated: list[dict[str, Any] | None] = []
    try:
        updated = history_store.remove_file_reference(category, path.name)
    except Exception:  # noqa: BLE001 - 历史读不到时只删文件，不让接口失败
        try:
            current_app.logger.warning("删除文件时修正历史记录失败", exc_info=True)
        except Exception:  # pragma: no cover
            pass

    try:
        current_app.logger.info("已删除输出文件：%s/%s", category, path.name)
    except Exception:  # pragma: no cover - 无应用上下文时
        pass
    return result_data("data", files=updated if updated else [None])
