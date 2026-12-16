"""Receipts for files created by Toolbox. Never recurse into a directory on removal."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from . import config
from .helpers import ToolError


def plain(path):
    """Reject reparse points, including junctions on older Python versions."""
    try:
        for part in [path, *path.parents]:
            if part.is_symlink() or getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return False
        return True
    except OSError:
        return False


def identity(path):
    data = path.lstat()
    if not stat.S_ISREG(data.st_mode) or data.st_nlink != 1:
        return None
    return [data.st_dev, data.st_ino, data.st_size, data.st_mtime_ns]


def atomic_json(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    if not plain(path.parent):
        raise ToolError("数据目录包含链接，已停止写入。")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / "new"
        stage.write_text(json.dumps(value), encoding="ascii")
        stage.replace(path)


def receipt(path, group):
    key = hashlib.sha256(os.fsencode(os.path.normcase(path.absolute()))).hexdigest()
    return config.DATA_DIR / ".toolbox-owned" / group / (key + ".json")


def record(path, group, **meta):
    path = path.absolute()
    directory = path.is_dir()
    files = [p for p in path.rglob("*") if p.is_file()] if directory else [path]
    inventory = {str(p.relative_to(path)) if directory else ".": identity(p) for p in files}
    if not inventory or not all(inventory.values()) or not plain(path):
        raise ToolError("无法确认文件归属，已保留原文件。")
    atomic_json(receipt(path, group), dict(meta, path=str(path), group=group, files=inventory,
                                           directory=directory, bytes=sum(x[2] for x in inventory.values())))


def valid_root(path, group, directory):
    if not path.is_absolute() or ".." in path.parts or (os.name == "nt" and len(path.drive) != 2):
        return False
    if group == "components":
        return directory and path.parent == config.COMPONENTS_DIR / "managed"
    if group == "runtime":
        return directory and path.parent == config.COMPONENTS_DIR and path.name.startswith(("whisper-", "faster-whisper-"))
    fast = config.MODELS_DIR / "faster-whisper"
    if group == "models" and directory:
        return path.parent == fast and path.name.startswith("base-")
    if directory:
        return False
    if group == "outputs":
        return path.parent in config.OUTPUT_DIRS.values()
    cache = path.parent in (config.DEFAULT_WHISPER_DIR, config.WHISPER_CACHE_DIR) or path.parent.name == "Toolbox-Whisper"
    if group == "models":
        return cache and path.name in config.MODEL_FILENAMES.values() and path.parent != config.WHISPER_BUNDLED_DIR
    return (group == "temp" and path.match(".toolbox-*.part") and
            (cache or path.parent in (fast, config.COMPONENTS_DIR, config.COMPONENTS_DIR / "managed")))


def read(source, group):
    try:
        if not plain(source):
            return None
        data = json.loads(source.read_text("ascii"))
        path = Path(data["path"])
        if (receipt(path, group) == source and group == data["group"] and
                valid_root(path, group, data["directory"]) and isinstance(data["files"], dict)):
            return data
    except (ValueError, TypeError, KeyError, OSError):
        pass
    return None


def lookup(path, group):
    return read(receipt(path, group), group)


def records(group):
    root = config.DATA_DIR / ".toolbox-owned" / group
    if plain(root):
        for source in root.glob("*.json"):
            if data := read(source, group):
                yield data


def inspect(data):
    root = Path(data["path"])
    ready, skipped = [], []
    for rel, expected in data["files"].items():
        path = root / rel
        try:
            if not isinstance(expected, list) or len(expected) != 4 or not all(type(n) is int for n in expected):
                skipped.append(f"{path}（登记信息异常）")
                continue
            if not path.exists() and not path.is_symlink():
                continue
            actual = identity(path) if plain(path) else None
            if (data["group"] == "temp" and data.get("streaming") and actual and
                    actual[:2] == expected[:2]):
                expected = actual
            if (".." in Path(rel).parts or (path != root and root not in path.parents)
                    or actual != expected):
                if path.exists() or path.is_symlink():
                    skipped.append(f"{path}（文件已变化或为链接）")
                continue
            ready.append((path, expected))
        except OSError as exc:
            skipped.append(str(exc))
    return ready, skipped


def erase(data):
    root = Path(data["path"])
    ready, skipped = inspect(data)
    if skipped and data["directory"]:
        return 0, skipped
    freed = 0
    parents = set()
    for path, expected in ready:
        try:
            if not plain(path) or identity(path) != expected:
                skipped.append(f"{path}（文件已变化）")
                continue
            path.unlink()
            freed += expected[2]
            if data["directory"]:
                parents.update(p for p in path.parents if p == root or root in p.parents)
        except OSError as exc:
            skipped.append(str(exc))
    for folder in sorted(parents, key=lambda p: len(p.parts), reverse=True):
        try:
            folder.rmdir()
        except OSError:
            if folder == root:
                skipped.append(f"{root}（有未知文件或目录被占用，已保留）")
    if not skipped:
        receipt(root, data["group"]).unlink(missing_ok=True)
    return freed, skipped


def remove(path, group):
    data = lookup(path, group)
    if not data:
        raise ToolError("未找到 Toolbox 安装记录，已保留文件。", "unmanaged", 409)
    freed, errors = erase(data)
    if errors:
        raise ToolError("请关闭占用程序或检查文件后重试。" + "、".join(errors[:3]), "remove_failed", 409)
    return freed
