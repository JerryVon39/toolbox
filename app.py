"""多媒体工具箱 2.0 — 薄入口。

用法：
    py app.py                       # http://127.0.0.1:5000
    py app.py --port 5055 --no-browser
    py app.py --host 0.0.0.0 --port 5000
    flask --app app run             # 兼容 Flask CLI

真正的实现位于 toolbox/ 包（应用工厂 + 蓝图 + 服务层）。
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser


def _apply_early_env(argv: list[str]) -> None:
    """在导入 toolbox 之前处理与路径相关的参数（data-dir / frozen 标记）。

    这样 `py app.py --data-dir D:/ToolboxData` 也能生效，且不影响
    `flask --app app run` 与传统 `py app.py` 的用法。
    """
    for index, arg in enumerate(argv):
        if arg == "--data-dir" and index + 1 < len(argv):
            os.environ["TOOLBOX_DATA_DIR"] = argv[index + 1]
        elif arg.startswith("--data-dir="):
            os.environ["TOOLBOX_DATA_DIR"] = arg.split("=", 1)[1]


_apply_early_env(sys.argv[1:])

from toolbox import capabilities, config, create_app  # noqa: E402

app = create_app()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="app.py",
        description=f"{config.APP_NAME} {config.VERSION}（本地 Web 应用）",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("TOOLBOX_HOST", "127.0.0.1"),
        help="监听地址（默认 127.0.0.1，仅本机可访问）",
    )
    parser.add_argument(
        "--port",
        help="监听端口（默认 5000）",
    )
    parser.add_argument("--debug", action="store_true", help="开启 Flask 调试模式")
    parser.add_argument(
        "--server",
        choices=("flask", "waitress"),
        default=os.environ.get("TOOLBOX_SERVER", "flask"),
        help="服务器：flask（开发默认）或 waitress（打包/长期运行）",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="数据目录（输出/上传/历史/模型）；默认源码运行用项目目录，打包版用用户数据目录",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="启动后不自动打开浏览器（也可设置 TOOLBOX_NO_BROWSER=1）",
    )
    args = parser.parse_args(argv)
    try:
        args.port = config.http_port(args.port)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def _display_url(host: str, port: int) -> str:
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    return f"http://{display_host}:{port}"


def _safe_print(text: str) -> None:
    """在 Windows GBK 控制台下安全打印（无法编码的字符替换掉，绝不崩溃）。"""
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        try:
            print(text.encode(encoding, errors="replace").decode(encoding, errors="replace"), flush=True)
        except Exception:  # noqa: BLE001 - 控制台问题绝不能影响服务
            pass
    except Exception:  # noqa: BLE001
        pass


def _probe_engines_in_background() -> None:
    """后台探测引擎状态，避免拖慢启动（不阻塞 /api/health）。"""

    def worker() -> None:
        try:
            data = capabilities.probe(force=True)
        except Exception as exc:  # noqa: BLE001
            _safe_print(f"  [引擎探测失败] {exc}")
            return
        try:
            for engine in data.get("engines", []):
                state = "[OK] 就绪" if engine.get("available") else "[--] 未安装"
                version = f" ({engine.get('version')})" if engine.get("version") else ""
                _safe_print(f"  [{engine.get('name')}] {state}{version}")
            whisper_info = data.get("whisper") or {}
            if whisper_info.get("package_available"):
                current = whisper_info.get("current_model") or "未加载（首次转写时自动加载）"
                _safe_print(f"  [Whisper 模型] {current}")
        except Exception as exc:  # noqa: BLE001
            _safe_print(f"  [引擎状态打印失败] {exc}")

    threading.Thread(target=worker, daemon=True, name="engine-probe").start()


def _run_waitress(host: str, port: int) -> bool:
    """用 waitress 生产服务器运行（打包版默认）；不可用时返回 False 由调用方回退。"""
    try:
        from waitress import serve
    except ImportError:
        _safe_print("  [WARN] 未安装 waitress，回退 Flask 开发服务器（py -m pip install waitress）")
        return False
    _safe_print("  服务器    : waitress（多线程）")
    serve(app, host=host, port=port, threads=8)
    return True


def _print_banner(url: str) -> None:
    line = "=" * 62
    _safe_print(line)
    _safe_print(f"  {config.APP_NAME} {config.VERSION}")
    _safe_print(line)
    _safe_print(f"  地址      : {url}")
    _safe_print(f"  数据目录  : {config.DATA_DIR}")
    _safe_print(f"  输出目录  : {config.OUTPUT_DIR}")
    _safe_print(f"  上传目录  : {config.UPLOAD_DIR}")
    if config.IS_PACKAGED:
        _safe_print(f"  日志目录  : {config.LOG_DIR}")
    _safe_print("-" * 62)
    _probe_engines_in_background()
    _safe_print(line)
    _safe_print("  按 Ctrl+C 停止服务")
    _safe_print("")


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    no_browser = args.no_browser or os.environ.get("TOOLBOX_NO_BROWSER") == "1"
    url = _display_url(args.host, args.port)
    _print_banner(url)

    if not no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    try:
        if args.server == "waitress" and _run_waitress(args.host, args.port):
            return 0
        app.run(
            host=args.host,
            port=args.port,
            debug=bool(args.debug),
            threaded=True,
            use_reloader=False,
        )
    except OSError as exc:
        _safe_print(f"  [FAIL] 无法启动服务：{exc}")
        _safe_print(f"  端口 {args.port} 可能已被占用，可加 --port 5080 换一个端口。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
