"""subprocess 封装：统一超时、错误尾行与中文错误。"""

from __future__ import annotations

import logging
import math
import subprocess
import time
from pathlib import Path
from typing import Mapping, Sequence

from . import components
from .helpers import ToolError

_logger = logging.getLogger("toolbox")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@components.using()
def run(
    cmd: Sequence[str],
    timeout: float,
    encoding: str | None = "utf-8",
    errors: str = "replace",
    cwd: str | None = None,
    *,
    check=None,
    on_tick=None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """无窗口运行后台工具，记录启动失败、超时和非零退出。"""
    program = Path(str(cmd[0])).name
    if cmd[0] in components.PROGRAMS:
        exe = components.resolve(cmd[0])
        if not exe:
            raise ToolError(f"未找到可用的 {program}，请在组件管理中检查路径。", "engine_missing", 503)
        cmd = [exe, *cmd[1:]]
    try:
        if check is not None:
            check()
            result = _run_monitored(cmd, timeout, encoding, errors, cwd, check, on_tick, env)
        else:
            result = subprocess.run(
                list(cmd),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                cwd=cwd,
                env=env,
                creationflags=_NO_WINDOW,
                **_text_options(encoding, errors),
            )
    except subprocess.TimeoutExpired:
        _logger.warning("后台工具 %s 超时（%.1f 秒）", program, timeout)
        raise ToolError(
            f"处理超时：{program} 未能在 {int(timeout)} 秒内完成，"
            "请缩小文件、截短时长或分段处理后重试。",
            "timeout",
            504,
        )
    except FileNotFoundError as exc:
        _logger.warning("后台工具 %s 未找到：%s", program, exc)
        raise ToolError(
            f"未找到 {cmd[0]} 程序，请先安装并把它加入系统 PATH 后重启工具箱。",
            "engine_missing",
            503,
        )
    except OSError as exc:
        _logger.warning("后台工具 %s 无法启动：%s", program, exc)
        raise ToolError(
            f"无法启动 {cmd[0]}：{exc}。请检查程序是否可执行。",
            "engine_error",
            500,
        )
    if result.returncode != 0:
        _logger.warning("后台工具 %s 退出码 %s：%s", program, result.returncode, stderr_tail(result))
    return result


def _text_options(encoding, errors):
    return {"encoding": encoding, "errors": errors} if encoding is not None else {}


def _run_monitored(cmd, timeout, encoding, errors, cwd, check, on_tick, env):
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        list(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=cwd, env=env, creationflags=_NO_WINDOW, **_text_options(encoding, errors),
    ) as process:
        try:
            while True:
                check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                try:
                    stdout, stderr = process.communicate(timeout=min(remaining, 0.2))
                    check()
                    return subprocess.CompletedProcess(cmd, process.returncode, stdout, stderr)
                except subprocess.TimeoutExpired:
                    if on_tick is not None:
                        on_tick()
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()


def stderr_tail(result: subprocess.CompletedProcess, lines: int = 3) -> str:
    """取 stderr（没有则 stdout）的最后几行，用于错误提示。"""
    raw = result.stderr or ""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    raw = raw.strip()
    if not raw and isinstance(result.stdout, str):
        raw = result.stdout.strip()
    if not raw:
        return "命令没有返回错误信息"
    tail = [line.strip() for line in raw.splitlines() if line.strip()][-lines:]
    return " / ".join(tail)[-2000:]


def ensure_success(result: subprocess.CompletedProcess, action: str) -> None:
    """返回码非 0 时抛出带 stderr 尾行的中文错误。"""
    if result.returncode != 0:
        raise ToolError(
            f"{action}失败：{stderr_tail(result)}。请检查输入文件的格式或内容后重试。",
            "process_failed",
            500,
        )


def media_duration(path: str | Path, timeout: float = 30, *, execute=None) -> float | None:
    """用 ffprobe 读取媒体时长；失败返回 None（调用方决定如何降级）。"""
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ]
    try:
        result = (execute or run)(cmd, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired, ToolError):
        return None
    if result.returncode != 0:
        return None
    try:
        value = float(result.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def media_sample_rate(path: str | Path, timeout: float = 30) -> int:
    """用 ffprobe 读取第一条音轨采样率；失败返回 44100。"""
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=sample_rate",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ]
    try:
        result = run(cmd, timeout=timeout)
        if result.returncode != 0:
            return 44100
        value = int(result.stdout.strip().splitlines()[0])
        if value > 0:
            return value
    except (ToolError, ValueError, IndexError):
        pass
    return 44100
