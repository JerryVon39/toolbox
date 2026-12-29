"""Run local recognition and optional alignment in separate, cancellable processes."""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
from pathlib import Path

from . import components, qwen_timeline, storage
from . import qwen_components as assets
from .helpers import ToolError
from .subprocess_utils import run

LANGUAGES = {
    "zh": "Chinese",
    "yue": "Cantonese",
    "en": "English",
    "fr": "French",
    "de": "German",
    "ja": "Japanese",
    "ko": "Korean",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "ru": "Russian",
}


def validate(device, output, language):
    assets.interpreter()
    if device not in ("cpu", "cuda") or output not in ("text", "subtitles"):
        raise ToolError("请选择有效的 Qwen 设备和输出模式。", "invalid_qwen_options", 400)
    if language and language not in LANGUAGES:
        raise ToolError("此语言请使用自动检测。", "invalid_language", 400)
    if not assets.ready():
        raise ToolError("请在模型管理中安装 Qwen 运行库和识别模型。", "model_not_installed", 409)
    if output == "subtitles" and not assets.installed_bytes(assets.ALIGN):
        raise ToolError("请先安装 Qwen 字幕对齐模型，或选择纯文本。", "alignment_missing", 409)
    if not components.resolve("ffmpeg"):
        raise ToolError("Qwen 需要 FFmpeg 解码音频，请先在组件管理中安装。", "engine_missing", 503)


def worker(base, overlay, action, folder, language, mode, work, check, progress):
    marker = work / "seconds"
    marker.unlink(missing_ok=True)

    def tick():
        if progress:
            try:
                value = float(marker.read_text("ascii"))
            except (OSError, ValueError):
                return
            progress(value)

    # The worker sees only the standard library and our verified wheel directories.
    return run(
        [
            str(assets.interpreter()),
            "-I",
            "-B",
            "-S",
            str(Path(__file__).with_name("qwen_worker.py")),
            str(base),
            str(overlay or ""),
            action,
            str(folder),
            language,
            mode,
            str(work),
        ],
        timeout=150 if action == "check" else 21600,
        check=check,
        on_tick=tick,
        cwd=str(work),
    )


def _decode(path, work, check, filtering=False):
    source = work / "audio.pcm"
    pcm = ["-f", "f32le", "-ar", "16000", "-ac", "1"]
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    if filtering:
        cmd.extend([*pcm, "-i", str(source), "-af", qwen_timeline.AUDIO_FILTER])
    else:
        cmd.extend(["-i", str(path), "-map", "0:a:0", "-vn"])
    destination = work / "filtered.pcm" if filtering else source
    result = run([*cmd, *pcm, str(destination)], timeout=600, check=check)
    if result.returncode or not destination.is_file() or not destination.stat().st_size:
        raise ToolError("Qwen 无法读取音频，请检查音轨和 FFmpeg。", "qwen_decode_failed", 400)
    if filtering and destination.stat().st_size != source.stat().st_size:
        raise ToolError("滤波后音频时长发生变化。", "qwen_alignment_failed", 409)


@components.using()
def transcribe(path, language, device, output, split, stage, check, progress, duration):
    validate(device, output, language)
    subtitles = output == "subtitles"
    stage("preparing")
    base = assets.verify_installed(assets.RUNTIME, check)
    model = assets.verify_installed(assets.MODEL, check)
    warnings = []
    overlay = None
    if device == "cuda":
        if assets.installed_bytes(assets.CUDA):
            try:
                overlay = assets.verify_installed(assets.CUDA, check)
            except ToolError:
                warnings.append("NVIDIA 加速组件校验失败，已改用 CPU。")
        else:
            warnings.append("未安装 Qwen NVIDIA 加速组件，已使用 CPU。")
    with tempfile.TemporaryDirectory(dir=storage.temporary_upload_path("session").parent, prefix="qwen-") as temp:
        work = Path(temp)
        if shutil.disk_usage(work).free < duration * 64000 * (2 if subtitles else 1) + 1024**2:
            raise ToolError("音频解码所需磁盘空间不足。", "qwen_disk_space", 507)
        _decode(path, work, check)
        seconds = (work / "audio.pcm").stat().st_size / 64000

        def execute(action, folder):
            nonlocal overlay
            alignment = action == "align"
            stage("aligning" if alignment else "loading_model")

            def tick(value):
                if not alignment:
                    stage("transcribing")
                progress((seconds + value) / 2 if alignment else value / 2 if subtitles else value)

            mode = "subtitles" if subtitles else "pauses" if split else "whole"
            args = (action, folder, LANGUAGES.get(language, ""), mode, work, check, tick)
            check()
            proc = worker(base, overlay, *args)
            check()
            if proc.returncode and overlay:
                overlay = None
                warnings.append("GPU 不可用、显存不足或执行失败，已改用 CPU。")
                stage("cpu_fallback")
                proc = worker(base, None, *args)
                check()
            if proc.returncode:
                raise ToolError("Qwen 识别失败，请检查运行库、模型和可用内存。", "qwen_failed", 500)
            return json.loads((work / (action + ".json")).read_text("utf8"))

        result = execute("asr", model)
        text = result["text"]
        data = {
            "text": text,
            "segments": [],
            "language": result["language"],
            "device": result["device"],
            "engine": "Qwen3-ASR",
            "model": assets.MODEL,
            "precision": "bf16",
            "qwen_output": output,
        }
        if subtitles and text:
            try:
                stage("aligning")
                check()
                align = assets.verify_installed(assets.ALIGN, check)
                _decode(path, work, check, filtering=True)
                aligned = execute("align", align)
                qwen_timeline.validate(aligned["segments"], text, int(seconds * 1000 + 0.00001))
                data.update(segments=aligned["segments"], alignment_device=aligned["device"])
            except (ToolError, ValueError, OSError, KeyError, TypeError) as exc:
                check()
                logging.getLogger("toolbox").warning("Qwen 对齐阶段失败：%s", type(exc).__name__)
                warnings.append(
                    "字幕对齐失败或时间轴未通过检查，已保留正文。请检查语言、对齐模型和 FFmpeg 后重试。"
                )
        check()
        data.update(fallback=device == "cuda" and not overlay, warnings=warnings)
        return data
