"""Optional, isolated CTranslate2 backend. Discovery never imports GPU libraries."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import components, config, ownership
from .helpers import ToolError
from .subprocess_utils import run

RUNTIME = "faster-runtime"
MODEL = "faster-base"
LABELS = {RUNTIME: "faster-whisper 运行库", MODEL: "faster-whisper · base"}
_manifest = Path(__file__).with_name("fast-assets.json")
if not config.IS_PACKAGED and os.getenv("TOOLBOX_FAST_BUNDLE"):
    _manifest = Path(os.environ["TOOLBOX_FAST_BUNDLE"]) / "fast-assets.json"
ASSETS = json.loads(_manifest.read_text("ascii")) if _manifest.is_file() else {}


def group(name):
    return "runtime" if name == RUNTIME else "models"


def location(name):
    suffix = ASSETS[name]["sha256"][:16]
    if name == RUNTIME:
        return config.COMPONENTS_DIR / ("faster-whisper-" + suffix)
    return config.MODELS_DIR / "faster-whisper" / ("base-" + suffix)


def installed(name):
    if name not in ASSETS:
        return False
    path = location(name)
    receipt = ownership.lookup(path, group(name))
    return bool(receipt and receipt.get("digest") == ASSETS[name]["sha256"] and ownership.plain(path))


def ready():
    return installed(RUNTIME) and installed(MODEL)


def worker(runtime, audio="", language="", device="check", model=""):
    # pythonw can omit console streams. Use the paired interpreter with CREATE_NO_WINDOW.
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        exe = exe.with_name("python.exe")
    script = Path(__file__).with_name("fast_worker.py")
    env = None
    if device == "cuda" and (directory := components.preferences().get("cuda")):
        env = os.environ.copy()
        env["TOOLBOX_CUDA_DIR"] = os.pathsep.join([directory, env.get("TOOLBOX_CUDA_DIR", "")])
    return run([str(exe), "-I", "-B", str(script), str(runtime), str(model), str(audio),
                language or "", device], env=env, timeout=60 if device == "check" else 6 * 3600)


def verify(stage, name):
    if name == RUNTIME:
        if worker(stage).returncode:
            raise ToolError("加速运行库启动失败，请检查 Python 3.12 x64 和系统运行库。", "fast_runtime_failed", 409)
    elif not all((stage / f).is_file() for f in ("model.bin", "tokenizer.json", "config.json", "vocabulary.txt")):
        raise ToolError("加速模型文件不完整。", "fast_model_failed", 409)


def validate(device):
    if device not in ("cpu", "cuda"):
        raise ToolError("请选择 CPU 或 NVIDIA GPU。", "invalid_device", 400)
    if not ready():
        raise ToolError("请先在模型管理中安装 faster-whisper 运行库和 base 模型。", "model_not_installed", 409)


def transcribe(path, language, device, stage):
    validate(device)
    stage("loading_model")
    runtime, model = location(RUNTIME), location(MODEL)
    for name in (RUNTIME, MODEL):
        info = ownership.lookup(location(name), group(name))
        if not info:
            raise ToolError("找不到加速组件安装记录，请重新安装。")
        files, errors = ownership.inspect(info)
        if errors or len(files) != len(info["files"]):
            raise ToolError("加速组件缺失或已更改，请检查安装目录。", "fast_asset_changed", 409)

    stage("transcribing")
    fallback = False
    for target in (["cuda", "cpu"] if device == "cuda" else ["cpu"]):
        result = worker(runtime, path, language, target, model)
        if result.returncode == 0:
            data = json.loads(result.stdout)
            data["fallback"] = fallback
            return data
        if target == "cuda":
            fallback = True
            stage("cpu_fallback")
    raise ToolError("faster-whisper 转写失败，请检查录音、语言和运行库，或切换到原版 Whisper。",
                    "transcribe_failed", 500)
