"""工具箱 2.0 应用工厂。

- 顶层绝不 import whisper / torch / pdfplumber / pandas 等重依赖
- 启动时只做目录创建、蓝图注册、错误处理注册，不加载 Whisper 模型
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from urllib.parse import urlsplit

from flask import Flask, Request, jsonify, request
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from . import config, storage

# 需要校验来源的写操作（GET/HEAD/OPTIONS 不属于 CSRF 目标）
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_ERROR_MESSAGES: dict[int, tuple[str, str]] = {
    400: ("请求参数有误，请检查输入后重试。", "bad_request"),
    404: ("接口或页面不存在，请检查地址是否正确。", "not_found"),
    405: ("该地址不支持此请求方法，请使用正确的请求方法。", "method_not_allowed"),
    413: (config.UPLOAD_LIMIT_MESSAGE, "file_too_large"),
    415: ("不支持的请求内容类型，请检查上传方式。", "unsupported_media_type"),
    422: ("请求内容无法处理，请检查参数后重试。", "unprocessable_entity"),
    500: ("服务器内部错误，请稍后重试或查看终端日志。", "internal_error"),
}


class _UploadRequest(Request):
    @property
    def max_content_length(self):
        # Werkzeug limits the entire encoded body, including all boundaries.
        limit = super().max_content_length
        if limit is not None and self.mimetype == "multipart/form-data":
            return limit + config.MULTIPART_OVERHEAD
        return limit


def _register_upload_guard(app: Flask) -> None:
    @app.before_request
    def _check_upload_size():
        limit = app.config["MAX_CONTENT_LENGTH"]
        length = request.content_length
        if limit is None or (length is not None and length <= limit):
            return
        if length is not None and length > request.max_content_length:
            raise RequestEntityTooLarge()
        if request.mimetype != "multipart/form-data":
            return
        # Only near the limit (or without a declared length) is a second
        # check necessary. Use the actual seekable streams, including repeated
        # form keys. Client-supplied per-part Content-Length is optional.
        total = 0
        for _, upload in request.files.items(multi=True):
            total += upload.stream.seek(0, os.SEEK_END)
            upload.stream.seek(0)
            if total > limit:
                raise RequestEntityTooLarge()


def _json_error(message: str, code: str | None = None, status: int = 400):
    payload: dict = {"ok": False, "error": message}
    if code:
        payload["code"] = code
    response = jsonify(payload)
    response.status_code = status
    return response


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(404)
    def handle_not_found(error):  # noqa: ARG001
        message, code = _ERROR_MESSAGES[404]
        if request.path.startswith("/api/"):
            message = f"接口不存在：{request.path}。请检查地址是否正确。"
        return _json_error(message, code, 404)

    @app.errorhandler(405)
    def handle_method_not_allowed(error):  # noqa: ARG001
        message, code = _ERROR_MESSAGES[405]
        return _json_error(message, code, 405)

    @app.errorhandler(413)
    def handle_too_large(error):  # noqa: ARG001
        message, code = _ERROR_MESSAGES[413]
        return _json_error(message, code, 413)

    @app.errorhandler(HTTPException)
    def handle_http_exception(error: HTTPException):
        message, code = _ERROR_MESSAGES.get(
            int(error.code or 500),
            (f"请求处理失败（{error.code}），请稍后重试。", "http_error"),
        )
        return _json_error(message, code, int(error.code or 500))

    @app.errorhandler(500)
    def handle_internal_error(error):  # noqa: ARG001
        message, code = _ERROR_MESSAGES[500]
        return _json_error(message, code, 500)

    @app.errorhandler(Exception)
    def handle_uncaught(error: Exception):
        try:
            app.logger.exception("未捕获异常：%s", request.path)
        except Exception:  # pragma: no cover
            pass
        return _json_error(
            f"服务器内部错误：{type(error).__name__}。"
            "请稍后重试；如果持续失败，请查看终端日志。",
            "internal_error",
            500,
        )


def _register_origin_guard(app: Flask) -> None:
    """审计 S2：拒绝跨站写请求。

    浏览器发起的跨站 POST/PUT/DELETE 会带 Origin（或至少 Referer），且该值由
    浏览器填写、脚本无法伪造；与当前 Host 不一致时返回 403。命令行/测试等不带
    Origin/Referer 的请求放行，保持既有 API 兼容。
    """

    @app.before_request
    def _reject_cross_origin_write():
        if request.method not in _UNSAFE_METHODS:
            return None
        source = (
            request.headers.get("Origin")
            or request.headers.get("Referer")
            or ""
        ).strip()
        if not source:
            return None
        if source.lower() == "null":
            return _json_error(
                "拒绝跨站请求：请求来源无效（Origin: null）。请从工具箱页面内操作。",
                "cross_origin_forbidden",
                403,
            )
        try:
            netloc = urlsplit(source).netloc
        except ValueError:
            netloc = ""
        if not netloc or netloc.lower() != (request.host or "").lower():
            return _json_error(
                "拒绝跨站请求：请求来源与本站地址不一致。请确认从工具箱页面内发起操作。",
                "cross_origin_forbidden",
                403,
            )
        return None


def _configure_environment() -> None:
    """Use the same engine directories for discovery and subprocess calls."""
    bin_dirs = [str(path) for path in config.BIN_DIRS if path.is_dir()]
    if bin_dirs:
        bin_keys = {os.path.normcase(os.path.normpath(path)) for path in bin_dirs}
        system_dirs = [
            path for path in os.environ.get("PATH", "").split(os.pathsep)
            if path and os.path.normcase(os.path.normpath(path)) not in bin_keys
        ]
        # Background tools resolve their engines from the same bundled paths.
        os.environ["PATH"] = os.pathsep.join(bin_dirs + system_dirs)

    # An explicit override wins over the configured bundled language data.
    if os.environ.get("TESSDATA_PREFIX"):
        return
    tessdata = config.TESSDATA_DIR
    if tessdata is None:
        return
    os.environ["TESSDATA_PREFIX"] = str(tessdata)


def _configure_packaged_logging(app: Flask) -> None:
    """打包运行：日志写入用户数据目录，便于用户导出诊断信息。"""
    if not config.IS_PACKAGED:
        return
    try:
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(config.LOG_DIR / "toolbox.log", encoding="utf-8")
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        app.logger.addHandler(handler)
        app.logger.setLevel(logging.INFO)
    except OSError:  # 日志失败绝不影响启动
        pass


def create_app(overrides: dict | None = None) -> Flask:
    """创建 Flask 应用（供 app.py / flask --app / 启动器使用）。"""
    app = Flask(
        __name__,
        template_folder=str(config.BASE_DIR / "templates"),
        static_folder=str(config.BASE_DIR / "static"),
    )
    app.request_class = _UploadRequest
    app.config.update(
        SECRET_KEY=secrets.token_hex(32),
        MAX_CONTENT_LENGTH=config.MAX_CONTENT_LENGTH,
        START_TIME=time.time(),
        JSON_SORT_KEYS=False,
    )
    if overrides:
        app.config.update(overrides)

    from .model_manager import activate_runtime
    activate_runtime()
    _configure_environment()
    _configure_packaged_logging(app)

    # 保证中文 JSON 原样输出（便于前端直接展示）
    try:
        app.json.ensure_ascii = False
    except Exception:  # pragma: no cover - 兼容旧 Flask
        pass

    storage.ensure_dirs()
    from . import preflight_cleanup
    preflight_cleanup.startup()

    from .blueprints import BLUEPRINTS  # 延迟导入，避免包初始化循环

    for blueprint in BLUEPRINTS:
        app.register_blueprint(blueprint)
    _register_origin_guard(app)
    _register_upload_guard(app)
    _register_error_handlers(app)
    return app
