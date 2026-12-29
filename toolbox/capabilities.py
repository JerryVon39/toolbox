"""引擎探测（ffmpeg / ffprobe / pandoc / tesseract / whisper）：带超时与内存缓存。"""

from __future__ import annotations

import copy
import os
import platform
import re
import tempfile
import threading
import time
from pathlib import Path

from . import components, config, fast_speech, qwen_components, whisper_service
from .helpers import ToolError
from .subprocess_utils import run

_CACHE_TTL = 60.0
_cache_lock = threading.Lock()          # 只保护缓存快照，绝不在持锁时跑探测/加载模型
_probe_lock = threading.Lock()          # 串行化「冷缓存刷新」，避免并发请求重复 spawn
_cache: dict = {"ts": 0.0, "data": None}

_lang_lock = threading.Lock()
_lang_cache: dict = {"ts": 0.0, "languages": None}

_VERSION_RE = re.compile(r"(\d+(?:\.\d+){0,3})")


# ── 内部工具 ───────────────────────────────────────────────


def _which(*names: str) -> str | None:
    return next((exe for name in names if (exe := components.resolve(name))), None)


def _run_version(exe: str | None, args: list[str]) -> str:
    """运行 `--version` 类命令，返回匹配到的第一行第一个版本号。"""
    if not exe:
        return ""
    try:
        result = run([exe, *args], timeout=config.TIMEOUT_PROBE)
    except ToolError:
        return ""
    if result.returncode != 0:
        return ""
    output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    if not output:
        return ""
    first_line = output.splitlines()[0]
    match = _VERSION_RE.search(first_line)
    if match:
        return match.group(1)
    match = _VERSION_RE.search(output)
    return match.group(1) if match else ""


def validated_version(key: str, exe: str, flag: str) -> str:
    """Only advertise Pandoc after a real conversion, even when --version works."""
    version = _run_version(exe, [flag])
    if not version or key != "pandoc":
        return version
    try:
        with tempfile.TemporaryDirectory(prefix="toolbox-pandoc-") as directory:
            source = Path(directory) / "probe.md"
            source.write_bytes(b"# Toolbox\n")
            result = run([exe, "-f", "markdown", "-t", "html", str(source)],
                         timeout=config.TIMEOUT_PROBE, cwd=directory)
            if result.returncode == 0 and re.search(r"<h1(?:\s[^>]*)?>Toolbox</h1>", result.stdout or ""):
                return version
    except (ToolError, OSError):
        pass
    return ""


def _engine(
    engine_id: str,
    name: str,
    available: bool,
    version: str = "",
    detail: str = "",
    hint: str = "",
) -> dict:
    return {
        "id": engine_id,
        "name": name,
        "available": bool(available),
        "version": version or "",
        "detail": detail or "",
        "hint": hint or "",
    }


# ── 各引擎 ─────────────────────────────────────────────────


def _probe_program(name: str, flag: str, hint: str) -> dict:
    key = name.lower()
    exe = _which(key)
    version = validated_version(key, exe, flag) if exe else ""
    if exe and not version:
        exe, version = components.fallback(key, exe, lambda path: validated_version(key, path, flag))
    if exe and not version:
        if key == "pandoc":
            hint = "已找到 Pandoc，但启动或文档转换检查失败。请指定与本机兼容的版本后重新检测。"
        else:
            hint = f"已找到 {name}，但版本检查失败。请检查安装和运行权限后重新检测。"
    engine = _engine(key, name, bool(version), version, hint="" if version else hint)
    engine["found"] = bool(exe)
    engine["path"] = exe or components.preferences().get(key, "")
    engine["source"] = next((entry["source"] for entry in components.options(key)
                             if entry["path"] == exe), "未启用" if engine["path"] == "off" else "路径失效")
    if key == "ffmpeg":
        engine["subtitles"] = _subtitle_filter(exe) if exe and version else None
    return engine


def _subtitle_filter(exe: str) -> bool | None:
    """A failed query cannot prove that the subtitle filter is missing."""
    try:
        result = run([exe, "-hide_banner", "-filters"], timeout=config.TIMEOUT_PROBE)
    except ToolError:
        return None
    if result.returncode or "->" not in result.stdout:
        return None
    return bool(re.search(r"^\s*\S+\s+subtitles\s+V->V\b", result.stdout, re.MULTILINE))


def _probe_whisper() -> dict:
    available = whisper_service.package_available()
    model = whisper_service.current_model()
    detail = model or "模型未加载"
    if not available:
        return _engine(
            "whisper", "Whisper", False,
            detail="",
            hint="打开模型管理查看可选运行库，或使用含语音识别组件的 Windows 包。",
        )
    return _engine(
        "whisper", "Whisper", True,
        version=whisper_service.package_version(),
        detail=detail,
    )


def _whisper_block() -> dict:
    return {
        "package_available": whisper_service.package_available(),
        "current_model": whisper_service.current_model(),
        "models": whisper_service.models_info(),
    }


# ── 对外接口 ───────────────────────────────────────────────


def _refresh_live_fields(data: dict) -> dict:
    """缓存命中时刷新「当前模型」等实时字段（命令探测结果才缓存 60s）。"""
    data = copy.deepcopy(data)
    model = whisper_service.current_model()
    whisper_block = data.get("whisper")
    if isinstance(whisper_block, dict):
        whisper_block["current_model"] = model
        whisper_block["models"] = whisper_service.models_info()
    for engine in data.get("engines", []):
        if engine.get("id") == "whisper":
            engine["detail"] = model or "模型未加载"
    return data


def _collect_probe_data() -> dict:
    """实际执行全部引擎探测（可能 spawn 子进程，绝不在持 _cache_lock 时调用）。"""
    ocr = _probe_program("Tesseract", "--version", "安装 Tesseract 和所需的语言包。")
    if ocr["available"]:
        ocr["languages"] = tesseract_languages(force=True)
    else:
        # Keep /api/ocr/languages consistent when an engine has just disappeared.
        with _lang_lock:
            _lang_cache.update(ts=time.time(), languages=[])
        ocr["languages"] = []
    return {
        "engines": [
            _probe_whisper(),
            _probe_program("FFmpeg", "-version", "安装包含 FFmpeg 和 FFprobe 的发行版。"),
            _probe_program("FFprobe", "-version", "将 FFprobe 与 FFmpeg 放入同一可执行目录。"),
            _probe_program("Pandoc", "--version", "安装 Pandoc 后可转换文档。"),
            ocr,
        ],
        "whisper": _whisper_block(),
        "fast_ready": fast_speech.ready(),
        "qwen_ready": qwen_components.ready(),
        "app": {
            "version": config.VERSION,
            "python": platform.python_version(),
        },
    }


def _cached_snapshot() -> dict | None:
    """短锁读取缓存快照（不刷新实时字段）。"""
    with _cache_lock:
        data = _cache.get("data")
        ts = float(_cache.get("ts") or 0)
    if data is None or time.time() - ts >= _CACHE_TTL:
        return None
    return data


def probe(force: bool = False) -> dict:
    """返回 /api/capabilities 的完整 data（命令探测缓存 60s）。

    修复 B2：探测/模型状态读取全部在锁外执行，缓存只在短临界区读写；
    因此 Whisper 正在加载大模型（ensure_model 持 _state_lock 数分钟）时，
    /api/capabilities 仍能立即返回缓存快照。
    """
    if not force:
        cached = _cached_snapshot()
        if cached is not None:
            return _refresh_live_fields(cached)

    if force:
        components.reset_discovery()
    # 冷缓存/强制刷新：串行化探测，避免并发请求重复 spawn 引擎探测进程
    with _probe_lock:
        if not force:
            cached = _cached_snapshot()
            if cached is not None:
                return _refresh_live_fields(cached)
        data = _collect_probe_data()
        with _cache_lock:
            _cache["data"] = data
            _cache["ts"] = time.time()
        return _refresh_live_fields(data)


def get_engine(engine_id: str, force: bool = False) -> dict | None:
    """取单个引擎信息。"""
    for engine in probe(force=force).get("engines", []):
        if engine.get("id") == engine_id:
            return engine
    return None


def require_engine(engine_id: str, message: str, code: str = "engine_missing") -> None:
    """引擎不可用时抛出中文 503。"""
    engine = get_engine(engine_id)
    if engine is None or not engine.get("available"):
        hint = (engine or {}).get("hint") or ""
        raise ToolError(f"{message}{(' ' + hint) if hint else ''}", code, 503)


def invalidate() -> None:
    """清空探测缓存（测试/切换环境时使用）。"""
    components.reset_discovery()
    from .blueprints import documents
    with documents._formats_lock:
        documents._formats_cache.update(ts=0, data=None)
    with _cache_lock:
        _cache["ts"] = 0.0
        _cache["data"] = None
    with _lang_lock:
        _lang_cache["ts"] = 0.0
        _lang_cache["languages"] = None


def tesseract_languages(force: bool = False) -> list[str]:
    """列出 Tesseract 已安装语言（缓存 60s）。"""
    now = time.time()
    with _lang_lock:
        cached = _lang_cache.get("languages")
        if not force and cached is not None and now - float(_lang_cache.get("ts") or 0) < _CACHE_TTL:
            return list(cached)
        exe = _which("tesseract")
        languages: list[str] = []
        if exe:
            # 打包模式下 _configure_environment() 会写 TESSDATA_PREFIX；这里再兜底一次，
            # 保证直接调用 capabilities（测试/脚本/未经过 create_app 的场景）也能列出
            # 数据目录或内置目录中的语言包。缓存机制不变。
            env = None
            tessdata = config.TESSDATA_DIR
            if tessdata is not None and not os.environ.get("TESSDATA_PREFIX"):
                env = dict(os.environ)
                env["TESSDATA_PREFIX"] = str(tessdata)
            try:
                result = run([exe, "--list-langs"], timeout=config.TIMEOUT_PROBE, env=env)
                output = "\n".join(part for part in (result.stdout, result.stderr) if part) if result.returncode == 0 else ""
                for line in output.splitlines():
                    line = line.strip()
                    if not line or line.lower().startswith("list of available"):
                        continue
                    if re.fullmatch(r"(?:script/)?[A-Za-z][A-Za-z0-9_\-]{1,40}", line):
                        languages.append(line)
            except ToolError:
                languages = []
        if exe and os.path.isabs(exe):
            languages.extend(code for code in components.languages()
                             if re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-]{1,40}", code))
        languages = sorted(set(languages) - {"osd", "equ"})
        _lang_cache["languages"] = languages
        _lang_cache["ts"] = now
        return list(languages)


def ffprobe_executable() -> str | None:
    """返回 ffprobe 可执行文件路径（找不到时 None）。"""
    return _which("ffprobe")
