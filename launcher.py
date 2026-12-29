"""工具箱桌面启动器（打包版入口；源码运行不受影响）。

职责：
1. 单实例：重复双击时直接打开已运行的工作台，不重复起服务；
2. 自动端口：优先 5000，被占用则随机空闲端口；
3. 生产服务器：waitress（未安装时回退 Flask 开发服务器）；
4. 桌面外壳：优先 Edge `--app` 无地址栏窗口，回退默认浏览器；
5. 托盘常驻：打开工作台 / 输出目录 / 数据目录 / 日志 / 退出；
6. 运行状态写入 <数据目录>/runtime.json，退出时清理。

用法：
    python launcher.py            # 打包版（检测到内置 runtime 时自动使用用户数据目录）
    python launcher.py --port 5000 --no-tray
"""

from __future__ import annotations

import argparse
import atexit
import ctypes
import importlib.util
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MUTEX_BASE = "Local\\ToolboxLauncher2"


def _locate_app_dir() -> Path:
    """打包版 app/ 子目录；源码运行时就是当前目录。"""
    if (BASE_DIR / "app" / "app.py").is_file():
        return BASE_DIR / "app"
    return BASE_DIR


APP_DIR = _locate_app_dir()


def _message_box(title: str, text: str) -> None:
    """Windows 消息框（启动失败类错误没有控制台可看时用）。"""
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x00000010)  # MB_ICONERROR
    except Exception:  # noqa: BLE001 - 弹窗失败不能影响主流程
        pass


# ── 基础设施 ───────────────────────────────────────────────
def _setup_environment() -> None:
    """导入应用前确定运行形态与数据目录。"""
    runtime_dir = BASE_DIR / "runtime"
    try:
        running_from_runtime = (
            runtime_dir.is_dir()
            and Path(sys.executable).resolve().parent == runtime_dir.resolve()
        )
    except OSError:
        running_from_runtime = False
    if running_from_runtime:
        os.environ.setdefault("TOOLBOX_FROZEN", "1")
    os.environ.setdefault("TOOLBOX_NO_BROWSER", "1")  # 由启动器自己开窗口
    # 不在安装目录/便携目录里生成 __pycache__（否则卸载会残留 .pyc）
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(APP_DIR))
    sys.path.insert(0, str(BASE_DIR))


def _load_config_module():
    """不经过 toolbox/__init__ 直接加载 config.py，便于数据目录失败时重算路径。"""
    entry = APP_DIR / "toolbox" / "config.py"
    spec = importlib.util.spec_from_file_location("toolbox_config_probe", entry)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载配置文件：{entry}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ensure_writable_dir(path: Path) -> None:
    """确认目录可创建、可写；失败抛 OSError。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".toolbox-probe-") as probe:
            probe.write(b"ok")
            probe.flush()
    except OSError as exc:
        raise OSError(f"数据目录不可写：{path}（{exc}）") from exc


def _acquire_single_instance(data_dir: Path) -> bool:
    """Windows 命名互斥量；已存在则返回 False。非 Windows 恒为 True。

    互斥量按数据目录区分：不同数据目录可并行运行（与 runtime.json 作用域一致）。
    """
    if os.name != "nt":
        return True
    try:
        digest = __import__("hashlib").md5(
            str(Path(data_dir).resolve()).lower().encode("utf-8")
        ).hexdigest()[:10]
    except OSError:
        digest = "default"
    name = f"{MUTEX_BASE}_{digest}"
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW(None, False, name)
    already = kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
    if already:
        return False
    # 句柄不主动释放：退出时由系统回收，避免立刻重复启动
    return True


def _free_port(preferred: int = 5000) -> int:
    """探测端口是否可用。

    注意：Windows 上 SO_REUSEADDR 会允许绑定已被监听的端口（假成功），
    因此这里用独占式探测（SO_EXCLUSIVEADDRUSE），失败再回退随机端口。
    """
    probe_options = [(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)]
    if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        probe_options = [(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        for opt in probe_options:
            try:
                sock.setsockopt(*opt)
            except OSError:
                pass
        try:
            sock.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_ready(url: str, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=0.6) as response:
                if response.status == 200:
                    return True
        except OSError:
            time.sleep(0.25)
    return False


def _open_window(url: str, mode: str = "app") -> None:
    """优先用 Edge/Chrome 应用窗口打开，回退系统默认浏览器。"""
    if mode != "app":
        webbrowser.open(url)
        return
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for exe in candidates:
        if exe.is_file():
            try:
                subprocess.Popen(
                    [str(exe), f"--app={url}", "--window-size=1280,900", "--no-first-run"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except OSError:
                break
    webbrowser.open(url)


def _remove_state(state_file: Path) -> None:
    try:
        state_file.unlink(missing_ok=True)
    except OSError:
        pass


def _open_existing(state_file: Path, open_window: bool = True) -> bool:
    """已有实例在运行：打开它的工作台。"""
    try:
        info = json.loads(state_file.read_text(encoding="utf-8"))
        url = str(info["url"])
    except (OSError, ValueError, KeyError):
        return False
    if not _wait_ready(url, timeout=3.0):
        return False
    if open_window:
        _open_window(url)
    return True


def _health_status(url: str) -> dict:
    """读取 /api/health 的 data（用于确认实例身份）。"""
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=2.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _stop_instance(state_file: Path, logger: logging.Logger) -> int:
    """停止本数据目录下由启动器启动的实例（校验 pid 与服务健康信息一致）。"""
    try:
        info = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("没有找到运行中的工具箱实例（runtime.json 不存在或已损坏）。")
        return 1
    url = str(info.get("url") or "")
    pid = int(info.get("pid") or 0)
    if not url or not pid:
        print("runtime.json 缺少 url/pid，无法安全停止。")
        return 1
    health = _health_status(url)
    if int(health.get("pid") or 0) != pid:
        print("记录中的进程与服务不匹配（可能已经退出），未停止任何进程。")
        _remove_state(state_file)
        return 1
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if not handle:
            print("无法打开目标进程，可能已退出。")
            _remove_state(state_file)
            return 1
        try:
            kernel32.TerminateProcess(handle, 0)
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            print("目标进程已退出。")
    _remove_state(state_file)
    logger.info("已停止工具箱实例 pid=%s url=%s", pid, url)
    print(f"已停止工具箱（pid {pid}）。")
    return 0


class Tray:
    """托盘图标（pystray 可选依赖；缺失时退化为无托盘常驻）。"""

    def __init__(self, url: str, config_module, on_quit) -> None:
        self.url = url
        self.config = config_module
        self.on_quit = on_quit
        self.icon = None

    def _menu(self):
        from pystray import Menu, MenuItem

        return Menu(
            MenuItem("打开工作台", lambda: _open_window(self.url), default=True),
            MenuItem("打开输出目录", lambda: self._open_path(self.config.OUTPUT_DIR)),
            MenuItem("打开数据目录", lambda: self._open_path(self.config.DATA_DIR)),
            MenuItem("打开日志", lambda: self._open_path(self.config.LOG_DIR)),
            Menu.SEPARATOR,
            MenuItem("退出", self._quit),
        )

    @staticmethod
    def _open_path(path: Path) -> None:
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except OSError:
            pass

    def _icon_image(self):
        from PIL import Image, ImageDraw

        size = 64
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((2, 2, size - 2, size - 2), radius=14, fill=(232, 93, 38, 255))
        draw.rectangle((16, 20, 48, 28), fill=(255, 255, 255, 255))
        draw.rectangle((16, 34, 40, 42), fill=(255, 255, 255, 255))
        return image

    def start(self) -> bool:
        try:
            import pystray
        except ImportError:
            return False
        try:
            self.icon = pystray.Icon(
                "toolbox", self._icon_image(), "多媒体工具箱", self._menu()
            )
            threading.Thread(target=self.icon.run, daemon=True, name="tray").start()
            return True
        except Exception:  # noqa: BLE001 - 托盘失败不影响主功能
            return False

    def _quit(self) -> None:
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:  # noqa: BLE001
                pass
        self.on_quit()


def _start_server(flask_app, host: str, port: int, logger: logging.Logger) -> None:
    """在后台线程启动 waitress（缺失时回退 Flask）。"""
    try:
        from waitress import serve
    except ImportError:
        logger.warning("未安装 waitress，回退 Flask 开发服务器")

        def _flask() -> None:
            flask_app.run(host=host, port=port, threaded=True, use_reloader=False)

        threading.Thread(target=_flask, daemon=True, name="flask-server").start()
        return

    threading.Thread(
        target=serve,
        args=(flask_app,),
        kwargs={"host": host, "port": port, "threads": 8},
        daemon=True,
        name="waitress",
    ).start()


def _setup_logging(log_dir: Path) -> logging.Logger:
    logger = logging.getLogger("toolbox.launcher")
    logger.setLevel(logging.INFO)
    candidates = [log_dir]
    try:
        candidates.append(Path(tempfile.gettempdir()) / "Toolbox-logs")
    except OSError:
        pass
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(candidate / "launcher.log", encoding="utf-8")
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(message)s")
            )
            logger.addHandler(handler)
            return logger
        except OSError:
            continue
    return logger


def reload_app_entry():
    """导入 app.py 的 Flask 应用对象（不执行其 CLI 入口）。"""
    import importlib.util

    entry = APP_DIR / "app.py"
    spec = importlib.util.spec_from_file_location("toolbox_app_entry", entry)
    if spec is None or spec.loader is None:  # pragma: no cover - 打包异常
        raise RuntimeError(f"无法加载应用入口：{entry}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.app


# ── 主流程 ─────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="多媒体工具箱桌面启动器")
    parser.add_argument("--port", help="HTTP 监听端口（默认 5000）")
    parser.add_argument("--data-dir", default=None, help="数据目录（默认用户数据目录/项目目录）")
    parser.add_argument("--window", choices=("app", "browser", "none"), default="app")
    parser.add_argument("--tray", dest="tray", action="store_true", default=True)
    parser.add_argument("--no-tray", dest="tray", action="store_false")
    parser.add_argument("--no-window", action="store_true", help="不打开窗口（调试/服务器模式）")
    parser.add_argument("--open-output", action="store_true", help="启动后打开输出目录")
    parser.add_argument("--stop", action="store_true", help="停止当前数据目录下运行中的实例")
    parser.add_argument("--desktop-parent", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--desktop-pipe", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    parent_handle = None
    if args.desktop_parent and os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        parent_handle = kernel.OpenProcess(0x00100000, False, args.desktop_parent)  # SYNCHRONIZE
        if not parent_handle:
            return 1
        atexit.register(kernel.CloseHandle, parent_handle)

    if args.data_dir:
        os.environ["TOOLBOX_DATA_DIR"] = args.data_dir
    _setup_environment()

    # 数据目录不可写时回退到临时目录（打包版双击无控制台，必须给弹窗提示）
    try:
        config = _load_config_module()
        _ensure_writable_dir(config.DATA_DIR)
    except (OSError, RuntimeError, AttributeError) as exc:
        fallback = Path(tempfile.gettempdir()) / "Toolbox-data"
        os.environ["TOOLBOX_DATA_DIR"] = str(fallback)
        try:
            config = _load_config_module()
            _ensure_writable_dir(config.DATA_DIR)
        except (OSError, RuntimeError, AttributeError):
            _message_box(
                "多媒体工具箱",
                "无法创建数据目录，程序无法启动。" "请检查磁盘空间，或把 TOOLBOX_DATA_DIR 指向可写目录。",
            )
            return 1
        _message_box(
            "多媒体工具箱",
            f"默认数据目录不可写（{exc}）。" f"本次已改用临时目录：{fallback}",
        )

    if not args.desktop_pipe and not args.stop:
        try:
            args.port = config.http_port(args.port)
        except ValueError as exc:
            parser.error(str(exc))

    logger = _setup_logging(config.LOG_DIR)
    state_file = config.DATA_DIR / "runtime.json"

    if args.stop:
        return _stop_instance(state_file, logger)

    if not _acquire_single_instance(config.DATA_DIR):
        if _open_existing(
            state_file, open_window=not args.no_window and args.window != "none"
        ):
            logger.info("已有实例在运行，已打开其工作台")
            return 0
        if args.desktop_parent:
            # 桌面窗口会等待现有实例就绪，避免两个后端同时写同一数据目录。
            return 1
        logger.warning("检测到同一数据目录的运行标记，但服务不可达，继续启动新实例")

    try:
        flask_app = reload_app_entry()
    except Exception:  # noqa: BLE001
        logger.exception("应用加载失败")
        _message_box("多媒体工具箱", "应用加载失败，请查看日志：logs\\toolbox.log")
        return 1

    if args.desktop_pipe:
        if parent_handle is None:
            logger.error("桌面命名管道需要有效的 Windows 宿主进程。")
            return 2
        from toolbox.desktop_server import serve

        try:
            serve(flask_app, args.desktop_pipe, os.environ.pop("TOOLBOX_DESKTOP_TOKEN", ""),
                  args.desktop_parent, lambda: kernel.WaitForSingleObject(parent_handle, 0) != 0)
        except Exception:
            logger.exception("桌面后端命名管道启动失败。")
            return 2
        return 0

    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    _start_server(flask_app, "127.0.0.1", port, logger)

    if not _wait_ready(url):
        logger.error("服务在 20 秒内未就绪（端口 %s），请查看 logs/toolbox.log", port)
        _remove_state(state_file)
        _message_box(
            "多媒体工具箱",
            f"服务启动失败（端口 {port} 未在 20 秒内就绪）。" f"请查看日志：{config.LOG_DIR}",
        )
        return 2

    try:
        state_file.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "port": port,
                    "url": url,
                    "version": config.VERSION,
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        logger.warning("无法写入 runtime.json")

    quit_event = threading.Event()

    def _quit() -> None:
        _remove_state(state_file)
        quit_event.set()

    atexit.register(_remove_state, state_file)

    if args.tray:
        Tray(url, config, _quit).start()

    if args.window != "none" and not args.no_window:
        _open_window(url, args.window)
    if args.open_output:
        try:
            os.startfile(str(config.OUTPUT_DIR))  # type: ignore[attr-defined]
        except OSError:
            pass

    logger.info("工具箱已启动：%s（数据目录 %s）", url, config.DATA_DIR)
    try:
        while not quit_event.wait(0.5):
            if parent_handle and kernel.WaitForSingleObject(parent_handle, 0) == 0:
                break
    except KeyboardInterrupt:
        pass
    finally:
        _remove_state(state_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
