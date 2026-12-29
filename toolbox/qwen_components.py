"""Desktop Qwen components. Only explicitly installed, verified files reach the worker."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from . import config, ownership
from .helpers import ToolError

MODEL = "qwen-asr"
ALIGN = "qwen-align"
RUNTIME = "qwen-runtime"
CUDA = "qwen-cuda"
LABELS = {
    RUNTIME: "Qwen 运行库 · CPU",
    MODEL: "Qwen3-ASR · 0.6B",
    ALIGN: "字幕对齐 · 0.6B",
    CUDA: "NVIDIA 加速 · CUDA 12.8",
}


def _manifest(name):
    return json.loads(Path(__file__).with_name(name).read_text("ascii"))


def _weights(role):
    data = _manifest("qwen-assets.json")[role]
    base = f"https://huggingface.co/{data['source']}/resolve/{data['revision']}/"
    return [
        {"filename": name, "url": base + name, "unpacked": row["size"], **row}
        for name, row in data["files"].items()
    ]


PIECES = {
    RUNTIME: _manifest("qwen-runtime.json"),
    CUDA: _manifest("qwen-cuda.json"),
    MODEL: _weights("asr"),
    ALIGN: _weights("align"),
}


def interpreter():
    override = os.environ.get("TOOLBOX_QWEN_PYTHON")
    if override and not config.IS_FROZEN:
        path = Path(override)
        if path.is_absolute() and path.is_file():
            return path
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        raise ToolError(
            "Qwen 需要 Windows x64 Python 3.12，请使用自带此运行环境的 Toolbox 桌面版。", "qwen_runtime_incompatible", 409
        )
    return Path(sys.executable).with_name("python.exe")


def digest(name):
    return hashlib.sha256(
        json.dumps([(p["filename"], p["sha256"]) for p in PIECES[name]]).encode()
    ).hexdigest()


def group(name):
    return "runtime" if name in (RUNTIME, CUDA) else "models"


def location(name):
    base = config.COMPONENTS_DIR if group(name) == "runtime" else config.MODELS_DIR / "qwen"
    return base / (name + "-" + digest(name)[:16])


def asset(name):
    from .model_manager import Asset

    pieces = tuple(PIECES[name])
    size = sum(p["size"] for p in pieces)
    space = sum(p["unpacked"] for p in pieces)
    if group(name) == "runtime":
        space += max(p["size"] for p in pieces)
    return Asset(name, location(name), digest(name), pieces[0]["url"], size, space, pieces)


def _status(name):
    path = location(name)
    info = ownership.lookup(path, group(name))
    state = ownership.directory_status(path, info, digest(name))
    state["bytes"] = info["bytes"] if info else 0
    return state


def installed_bytes(name):
    state = _status(name)
    return state["bytes"] if state["installed"] else 0


def ready():
    try:
        interpreter()
    except ToolError:
        return False
    return bool(installed_bytes(RUNTIME) and installed_bytes(MODEL))


def catalog():
    from .model_manager import _size

    result = []
    try:
        interpreter()
        compatible = True
    except ToolError:
        compatible = False
    for name, label in LABELS.items():
        item = asset(name)
        result.append(
            {
                "name": name,
                "label": label,
                **_status(name),
                "directory": str(item.path),
                "size": item.size,
                "unpacked": item.unpacked,
                "partial_bytes": _size(item.part),
                "pieces": item.pieces,
                "url": item.url,
                "qwen": True,
                "compatible": compatible,
            }
        )
    return result


def verify_installed(name, check):
    """Check the exact recorded tree, including added modules and redirected folders."""
    root = location(name)
    record = ownership.lookup(root, group(name))
    error = ToolError(f"{LABELS[name]} 缺失或已更改，请检查模型管理。", "qwen_changed", 409)
    if not record or record.get("digest") != digest(name) or not ownership.plain(root):
        raise error
    files, issues = ownership.inspect(record, check=check)
    if issues or not files or len(files) != len(record["files"]):
        raise error
    return root


def _copy(source, out, size, check):
    while size:
        check()
        chunk = source.read(min(size, 1024**2))
        if not chunk:
            raise ToolError("Qwen 组件文件不完整。")
        out.write(chunk)
        size -= len(chunk)


def extract(item, stage, check):
    """Files already passed the per-piece SHA check. Never invoke pip or wheel hooks."""
    stage.mkdir()
    with item.part.open("rb") as source:
        for piece in item.pieces:
            check()
            if group(item.name) == "models":
                with (stage / piece["filename"]).open("xb") as out:
                    _copy(source, out, piece["size"], check)
                continue
            with tempfile.TemporaryFile(dir=stage.parent) as tmp:
                _copy(source, tmp, piece["size"], check)
                with ZipFile(tmp) as archive:
                    for member in archive.infolist():
                        check()
                        path = PurePosixPath(member.filename)
                        if (
                            path.is_absolute()
                            or ".." in path.parts
                            or "\\" in member.filename
                            or ":" in member.filename
                        ):
                            raise ToolError("运行库包含无效路径。")
                        if member.is_dir():
                            continue
                        dest = stage.joinpath(*path.parts)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(member) as f, dest.open("xb") as out:
                            _copy(f, out, member.file_size, check)
    if item.name == RUNTIME:
        from .qwen_speech import worker

        if worker(stage, None, "check", stage, "", "", stage.parent, check, None).returncode:
            raise ToolError(
                "Qwen 运行库启动失败，请检查 Windows x64 环境和系统运行库。", "qwen_runtime_failed", 409
            )
    elif item.name == CUDA and not (stage / "torch/lib/torch_cuda.dll").is_file():
        raise ToolError("缺少 PyTorch CUDA 运行库。")
