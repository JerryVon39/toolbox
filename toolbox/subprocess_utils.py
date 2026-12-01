"""subprocess 封装：统一超时、错误尾行与中文错误。"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Sequence

from .helpers import ToolError


def run(
    cmd: Sequence[str],
    timeout: float,
    encoding: str = "utf-8",
    errors: str = "replace",
    cwd: str | None = None,
    *,
    check=None,
    on_tick=None,
) -> subprocess.CompletedProcess:
    """运行外部命令；超时/缺失程序统一抛中文 ToolError。"""
    try:
        if check is not None:
            check()
            return _run_monitored(cmd, timeout, encoding, errors, cwd, check, on_tick)
        return subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            encoding=encoding,
            errors=errors,
            timeout=timeout,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired:
        program = Path(str(cmd[0])).name
        raise ToolError(
            f"处理超时：{program} 未能在 {int(timeout)} 秒内完成，"
            "请缩小文件、截短时长或分段处理后重试。",
            "timeout",
            504,
        )
    except FileNotFoundError:
        raise ToolError(
            f"未找到 {cmd[0]} 程序，请先安装并把它加入系统 PATH 后重启工具箱。",
            "engine_missing",
            503,
        )
    except OSError as exc:
        raise ToolError(
            f"无法启动 {cmd[0]}：{exc}。请检查程序是否可执行。",
            "engine_error",
            500,
        )


def _run_monitored(cmd, timeout, encoding, errors, cwd, check, on_tick):
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        list(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding=encoding, errors=errors, cwd=cwd,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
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
    raw = (result.stderr or "").strip() or (result.stdout or "").strip()
    if not raw:
        return "命令没有返回错误信息"
    tail = [line.strip() for line in raw.splitlines() if line.strip()][-lines:]
    return " / ".join(tail)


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
        if execute is None:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        else:
            result = execute(cmd, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired, ToolError):
        return None
    if result.returncode != 0:
        return None
    try:
        value = float(result.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return None
    if value <= 0:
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
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        value = int(result.stdout.strip().splitlines()[0])
        if value > 0:
            return value
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        pass
    return 44100
