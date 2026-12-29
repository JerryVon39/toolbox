"""Whisper 惰性模型加载/切换/缓存检测。

顶层绝不 import whisper（或 torch）：所有重依赖都在函数内部导入，
缺库时返回「能力不可用」而不是启动崩溃。
"""

from __future__ import annotations

import hashlib
import shutil
from contextlib import ExitStack, contextmanager
import threading
import time
from pathlib import Path

from . import config
from .helpers import ToolError
from .subprocess_utils import ensure_success, run


_state_lock = threading.RLock()
_use_lock = threading.RLock()  # 序列化「模型加载 + 转写」，切换模型时非阻塞获取失败 → 409
# 只保护「当前模型名」快照：加载进程/线程数分钟内持 _state_lock 时，
# capabilities 的 current_model() 仍能立即返回（审计修复 B2）。
_name_lock = threading.Lock()

_model = None
_model_name: str | None = None
_current_name: str | None = None


# ── 包探测（不 import whisper）─────────────────────────────


def package_available() -> bool:
    try:
        from importlib import metadata

        metadata.version("openai-whisper")
        return True
    except Exception:  # noqa: BLE001 - 包缺失/元数据损坏都算不可用
        return False


def package_version() -> str:
    try:
        from importlib import metadata

        return metadata.version("openai-whisper")
    except Exception:  # noqa: BLE001
        return ""


def _import_whisper():
    """惰性导入 whisper；失败抛中文 503。"""
    try:
        import whisper  # noqa: PLC0415 - 必须惰性导入，避免拖慢启动
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            "未检测到 Whisper 运行库，语音识别暂不可用。"
            "请使用含语音识别组件的 Windows 包，或在源码环境安装 requirements-whisper.txt。",
            "whisper_unavailable",
            503,
        ) from exc
    return whisper


def _model_paths(name: str) -> tuple[Path, ...]:
    filename = config.MODEL_FILENAMES.get(str(name or ""))
    if not filename:
        return ()
    return tuple(dict.fromkeys((
        config.WHISPER_CACHE_DIR / filename, config.WHISPER_BUNDLED_DIR / filename,
    )))


def model_is_cached(name: str) -> bool:
    """检查模型文件是否存在（使用前会验证完整性）。"""
    try:
        return any(path.is_file() for path in _model_paths(name))
    except OSError:
        return False


def default_model() -> str:
    current = current_model()
    for name in (current, "base", "tiny", "small", "medium", "turbo", "large-v3"):
        if name and model_is_cached(name):
            return name
    return "base"


def cache_free_bytes() -> int | None:
    directory = config.WHISPER_CACHE_DIR.resolve()
    for ancestor in (directory, *directory.parents):
        if ancestor.is_dir():
            try:
                return shutil.disk_usage(ancestor).free
            except OSError:
                break
    return None


def models_info() -> list[dict]:
    """模型列表：{name, cached, size_mb}"""
    return [
        {
            "name": name,
            "cached": model_is_cached(name),
            "size_mb": config.MODEL_SIZES_MB.get(name, 0),
        }
        for name in config.WHISPER_MODELS
    ]


def _publish_current_name(name: str | None) -> None:
    """更新「当前模型名」快照（独立短锁，不参与模型加载锁）。"""
    global _current_name
    with _name_lock:
        _current_name = name


def current_model() -> str | None:
    """当前已加载模型名；只读独立快照，绝不等待模型加载。"""
    with _name_lock:
        return _current_name


def is_loaded(name: str) -> bool:
    with _state_lock:
        return _model is not None and _model_name == name


# ── 加载 / 切换 ────────────────────────────────────────────


def _get_checkpoint(name: str) -> Path:
    """Read local bytes only. Missing or corrupt weights never trigger a download."""
    found = False
    for path in _model_paths(name):
        try:
            if not path.is_file():
                continue
            found = True
            with path.open("rb") as stream:
                checksum = hashlib.sha256()
                while chunk := stream.read(1024 * 1024):
                    checksum.update(chunk)
            if checksum.hexdigest() == config.MODEL_SHA256[name]:
                return path
        except OSError:
            continue
    if found:
        raise ToolError("本地模型校验失败，请在模型管理中重新安装。", "model_checksum", 409)
    raise ToolError(f"请先在模型管理中安装 {name} 模型。", "model_not_installed", 409)


def remove_checkpoint(name: str) -> None:
    """Only remove a user-cache file. Never modify the bundled copy."""
    global _model, _model_name
    if not _use_lock.acquire(blocking=False):
        raise ToolError("模型正在使用中，请在转写结束后重试。", "model_busy", 409)
    try:
        path = _model_paths(name)[0]
        if (not path.is_file() or path.is_symlink()
                or path.resolve().parent == config.WHISPER_BUNDLED_DIR.resolve()):
            raise ToolError("没有可移除的用户模型。", "model_readonly", 409)
        from . import ownership
        ownership.remove(path, "models")
        with _state_lock:
            if _model_name == name:
                _model = _model_name = None
                _publish_current_name(None)
    finally:
        _use_lock.release()


def ensure_model(name: str, stage=lambda _: None):
    """确保指定模型已加载并返回模型对象（调用方应持有 _use_lock）。"""
    with _state_lock:
        if _model is not None and _model_name == name:
            return _model
        if name not in config.WHISPER_MODELS:
            raise ToolError(
                f"未知的 Whisper 模型「{name}」。可选模型："
                + "、".join(config.WHISPER_MODELS)
                + "。",
                "unknown_model",
                400,
            )
        checkpoint = _get_checkpoint(name)
        whisper = _import_whisper()
        try:
            stage("loading_model")
            model = whisper.load_model(str(checkpoint))
            model.set_alignment_heads(whisper._ALIGNMENT_HEADS[name])
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError(
                f"加载 Whisper 模型「{name}」失败：{exc}。"
                "请检查本地模型和运行库后重试。",
                "model_load_failed",
                500,
            ) from exc
        globals()["_model"] = model
        globals()["_model_name"] = name
        _publish_current_name(name)
        return model


def switch_model(name: str) -> dict:
    """同步加载/切换模型；正在转写时返回 409 model_busy。"""
    name = str(name or "").strip()
    if not name:
        raise ToolError("请提供要切换的模型名称。", "missing_field", 400)
    if name not in config.WHISPER_MODELS:
        raise ToolError(
            f"未知的 Whisper 模型「{name}」。可选模型："
            + "、".join(config.WHISPER_MODELS)
            + "。",
            "unknown_model",
            400,
        )
    if not _use_lock.acquire(blocking=False):
        raise ToolError(
            "模型正在使用中，请等待当前转写完成后再切换。",
            "model_busy",
            409,
        )
    try:
        already = is_loaded(name)
        started = time.perf_counter()
        ensure_model(name)
        elapsed = 0.0 if already else round(time.perf_counter() - started, 2)
        return {
            "model": name,
            "cached": model_is_cached(name),
            "load_seconds": elapsed,
        }
    finally:
        _use_lock.release()


# ── 转写 ───────────────────────────────────────────────────


@contextmanager
def _model_slot(check):
    if check is None:
        with _use_lock:
            yield
        return
    while not _use_lock.acquire(timeout=.1):
        check()
    try:
        check()
        yield
    finally:
        _use_lock.release()


def transcribe_file(
    audio_path,
    model_name: str,
    language: str | None = None,
    stage_callback=None,
    device="cpu",
    split=False,
    check=None,
    progress=None,
    qwen_output="text",
    duration=0,
) -> dict:
    """执行一次转写（串行使用全局模型）；返回 text/language/segments/model。"""
    from . import fast_speech as fast
    from .speech_segments import recognize
    from . import qwen_components as qwen, qwen_speech
    if model_name not in (fast.MODEL, qwen.MODEL) and model_name not in config.WHISPER_MODELS:
        model_name = config.WHISPER_MODELS[1]  # base

    def stage(value: str) -> None:
        if stage_callback is not None:
            try:
                stage_callback(value)
            except Exception:  # noqa: BLE001 - 进度回调失败不影响转写
                pass

    with _model_slot(check):
        if model_name == qwen.MODEL:
            return qwen_speech.transcribe(audio_path, language, device, qwen_output, split, stage,
                                          check or (lambda: None), progress or (lambda _: None), duration)
        if model_name == fast.MODEL:
            return fast.transcribe(audio_path, language, device, stage, split=split, check=check, progress=progress)
        stage("loading_model")
        model = ensure_model(model_name, stage)
        if check:
            check()
        stage("transcribing")
        whisper = _import_whisper()
        sample_rate = whisper.audio.SAMPLE_RATE

        # False enables Whisper's tqdm progress bar. pythonw has no stderr.
        kwargs: dict = {"verbose": None}
        cleaned_language = str(language or "").strip()
        if cleaned_language and cleaned_language.lower() not in ("auto", "detect", "自动"):
            kwargs["language"] = cleaned_language

        try:
            import numpy as np

            decoded = run(
                ["ffmpeg", "-nostdin", "-v", "error", "-threads", "0", "-i", str(audio_path), "-map", "0:a:0",
                 "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", str(sample_rate), "-"],
                timeout=config.TIMEOUT_FFMPEG,
                encoding=None, check=check,
            )
            ensure_success(decoded, "解码转写音频")
            audio = np.frombuffer(decoded.stdout, dtype="<i2").astype(np.float32)
            del decoded  # Release the PCM buffer before inference.
            audio /= 32768.0
            # Only one inference holds _use_lock. Check at encoder windows and
            # decoder tokens, and always detach hooks before reusing the model.
            with ExitStack() as hooks:
                if check:
                    check()
                    for module in (model.encoder, model.decoder):
                        handle = module.register_forward_pre_hook(lambda *_: check())
                        hooks.callback(handle.remove)
                result = recognize(audio, lambda part: model.transcribe(part, **kwargs),
                                   kwargs.get("language"), split, progress=progress)
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError(
                f"转写失败：{exc}。请确认文件是有效的音频/视频，或换一个文件重试。",
                "transcribe_failed",
                500,
            ) from exc

        segments = []
        for segment in result.get("segments", []) or []:
            try:
                segments.append(
                    {
                        "start": round(float(segment.get("start", 0.0)), 2),
                        "end": round(float(segment.get("end", 0.0)), 2),
                        "text": str(segment.get("text", "")).strip(),
                    }
                )
            except (TypeError, ValueError):
                continue

        return {
            "text": str(result.get("text", "")).strip(),
            "language": str(result.get("language", "") or ""),
            "segments": segments,
            "model": model_name,
            "sample_rate": sample_rate,
            "timing_adjusted": bool(result.get("timing_adjusted")),
        }
