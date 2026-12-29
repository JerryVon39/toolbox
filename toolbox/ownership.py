"""Receipts for files created by Toolbox. Only remove verified inventory entries."""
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
    files = [path]
    if directory:
        files, folders = [], []
        for entry in path.rglob("*"):
            if entry.is_dir():
                folders.append(str(entry.relative_to(path)))
            else:
                files.append(entry)
        meta["folders"] = folders
        info = path.lstat()
        meta["root_id"] = [info.st_dev, info.st_ino]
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
        return directory and path.parent == config.COMPONENTS_DIR and path.name.startswith(("whisper-", "faster-whisper-", "qwen-runtime-", "qwen-cuda-"))
    fast = config.MODELS_DIR / "faster-whisper"
    if group == "models" and directory:
        return ((path.parent == fast and path.name.startswith("base-")) or
                (path.parent == config.MODELS_DIR / "qwen" and path.name.startswith(("qwen-asr-", "qwen-align-"))))
    if directory:
        return False
    if group == "outputs":
        return path.parent in config.OUTPUT_DIRS.values()
    cache = path.parent in (config.DEFAULT_WHISPER_DIR, config.WHISPER_CACHE_DIR) or path.parent.name == "Toolbox-Whisper"
    if group == "models":
        return cache and path.name in config.MODEL_FILENAMES.values() and path.parent != config.WHISPER_BUNDLED_DIR
    return (group == "temp" and path.match(".toolbox-*.part") and
            (cache or path.parent in (fast, config.MODELS_DIR / "qwen", config.COMPONENTS_DIR, config.COMPONENTS_DIR / "managed")))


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


def _inspect_tree(data, *, quick=False, check=None):
    """Read both sides of the inventory. Missing files can be cleaned up safely.

    An unknown entry, changed object or redirected directory blocks the entire
    removal. Never descend through an unregistered directory or a reparse point.
    """
    root = Path(data["path"])
    expected = data["files"]
    folders = data.get("folders")
    if folders is None:  # RC4 receipts only list files.
        folders = set()
        for rel in expected:
            parent = os.path.dirname(rel)
            while parent and parent not in folders:
                folders.add(parent)
                parent = os.path.dirname(parent)
    if not isinstance(folders, (list, set)) or not all(isinstance(f, str) for f in folders):
        return [], [f"{root}（目录登记信息异常）"], []
    folders = set(folders)
    ready, directories = [], []
    try:
        info = root.lstat()
    except FileNotFoundError:
        return [], [], []
    except OSError as exc:
        return [], [str(exc)], []
    if (not stat.S_ISDIR(info.st_mode) or not plain(root)
            or data.get("root_id", [info.st_dev, info.st_ino]) != [info.st_dev, info.st_ino]):
        return [], [f"{root}（目录已变化或为链接）"], []
    pending = [(root, "")]
    try:
        while pending:
            folder, prefix = pending.pop()
            if check:
                check()
            directories.append(folder)
            with os.scandir(folder) as entries:
                for entry in entries:
                    rel = prefix + entry.name
                    st = entry.stat(follow_symlinks=False)
                    if entry.is_symlink() or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        return [], [f"{entry.path}（链接或重定向目录）"], []
                    if stat.S_ISDIR(st.st_mode) and rel in folders:
                        pending.append((Path(entry.path), rel + os.sep))
                        continue
                    if rel not in expected:
                        return [], [f"{entry.path}（未登记的文件或目录）"], []
                    recorded = expected[rel]
                    if (not stat.S_ISREG(st.st_mode) or not isinstance(recorded, list)
                            or recorded[2:] != [st.st_size, st.st_mtime_ns]
                            or (not quick and identity(Path(entry.path)) != recorded)):
                        return [], [f"{entry.path}（文件已变化或被共享）"], []
                    # Windows directory enumeration does not supply a reliable
                    # inode or link count. Only the catalog uses the quick pass.
                    ready.append((None if quick else Path(entry.path), recorded))
    except OSError as exc:
        return [], [str(exc)], []
    return ready, [], directories


def directory_status(path, data, digest=None):
    """A cheap catalog hint. Removal and inference always recheck identities."""
    if not path.exists() and not path.is_symlink():
        return {"installed": False}
    if not data or not data.get("directory") or (digest and data.get("digest") != digest):
        return {"installed": False, "needs_repair": True, "repairable": False,
                    "repair_message": "安装目录没有匹配的登记信息。请检查并移走原目录后重新安装。"}
    files, issues, _ = _inspect_tree(data, quick=True)
    if issues:
        return {"installed": False, "needs_repair": True, "repairable": False,
                    "repair_message": issues[0] + "。已保留整个目录。请先移走额外文件或恢复原文件，再重试。"}
    if not files or len(files) != len(data["files"]):
        return {"installed": False, "needs_repair": True, "repairable": True,
                    "repair_message": "安装文件缺失。请清理登记的残留文件，再重新安装或导入。"}
    return {"installed": True}


def inspect(data, *, check=None):
    if data["directory"]:
        ready, skipped, _ = _inspect_tree(data, check=check)
        return ready, skipped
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


def _check_removable(paths):
    """Check Windows sharing violations before deleting the first package file."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    for path in paths:
        # DELETE permission, share read/write/delete, OPEN_EXISTING. Open the
        # reparse point itself and allow directory handles, without writing.
        handle = open_file(str(path), 0x10000, 7, None, 3, 0x02200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise PermissionError(f"{path}（文件或目录被占用，或无删除权限）")
        kernel.CloseHandle(handle)
        if not os.access(path, os.W_OK) and path.is_file():
            raise PermissionError(f"{path}（只读文件）")


def erase(data):
    root = Path(data["path"])
    if data["directory"]:
        ready, skipped, parents = _inspect_tree(data)
        if skipped:
            return 0, skipped
        try:
            _check_removable([*parents, *(p for p, _ in ready)])
        except OSError as exc:
            return 0, [str(exc)]
    else:
        ready, skipped = inspect(data)
        parents = []
    freed = 0
    for path, expected in ready:
        try:
            if not plain(path) or identity(path) != expected:
                skipped.append(f"{path}（文件已变化）")
                continue
            path.unlink()
            freed += expected[2]
        except OSError as exc:
            skipped.append(str(exc))
    for folder in reversed(parents):
        try:
            if not plain(folder):
                skipped.append(f"{folder}（目录已变化）")
                continue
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
