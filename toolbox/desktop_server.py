"""Windows desktop transport. WebView2 requests enter Flask through a local pipe."""

from __future__ import annotations

import ctypes
import json
import re
import secrets
import shutil
import struct
import threading
import time
from ctypes import wintypes
from multiprocessing.connection import Listener
from tempfile import SpooledTemporaryFile
from urllib.parse import urlsplit

from werkzeug.test import EnvironBuilder

from . import config, storage

ORIGIN = "https://toolbox.invalid"
CHUNK_SIZE = 64 * 1024
UPLOAD_CHUNK_LIMIT = 1024 * 1024
UPLOAD_TTL = 3600
MAX_HEADER_SIZE = 64 * 1024
MAX_OPEN_REQUESTS = 32
PIPE_NAME = re.compile(r"Toolbox-[0-9a-f]{32}")
UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
UPLOAD_ROUTE = re.compile(r"/_toolbox/upload/([0-9a-f]{32})")
_UPLOAD_LOCK = threading.Lock()
PASSED_HEADERS = {
    "accept", "content-type", "if-match", "if-modified-since", "if-none-match",
    "if-range", "if-unmodified-since", "origin", "range", "referer",
}


def _send(pipe, data: bytes):
    pipe.send_bytes(struct.pack("<I", len(data)) + data)


def _send_headers(pipe, status: str, headers):
    code, _, reason = status.partition(" ")
    encoded = json.dumps({"status": int(code), "reason": reason, "headers": list(headers)}).encode("utf-8")
    if len(encoded) > MAX_HEADER_SIZE:
        raise ValueError("desktop response headers are too large")
    _send(pipe, encoded)


def _reply(pipe, status: str, message: str, code: str):
    body = json.dumps({"ok": False, "error": message, "code": code}, ensure_ascii=False).encode("utf-8")
    _send_headers(pipe, status, [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Cache-Control", "no-store"),
        ("Content-Length", str(len(body))),
    ])
    _send(pipe, body)
    _send(pipe, b"")


def _copy_upload(pipe, target, limit: int) -> int | None:
    size = 0
    while True:
        chunk = pipe.recv_bytes(CHUNK_SIZE + 1)
        if chunk == b"\0":
            return size
        if not chunk.startswith(b"\1"):
            raise ValueError("unexpected desktop request frame")
        size += len(chunk) - 1
        if size > limit:
            return None
        target.write(memoryview(chunk)[1:])


def _upload_path(key: str):
    return storage.temporary_upload_path(f"desktop-upload-{key}.part")


def _upload_request(pipe, key, method, headers, upload, length, limit):
    if headers.get("origin", ORIGIN) != ORIGIN:
        _reply(pipe, "403 Forbidden", "拒绝跨站上传。", "cross_origin_forbidden")
        return
    path = _upload_path(key)
    with _UPLOAD_LOCK:
        if method == "DELETE":
            storage.remove_quietly(path)
        elif method == "PUT":
            try:
                offset = int(headers.get("x-toolbox-offset", ""))
            except ValueError:
                offset = -1
            if offset < 0 or not length:
                _reply(pipe, "400 Bad Request", "无效的桌面上传分块。", "invalid_upload_chunk")
                return
            if offset + length > limit:
                storage.remove_quietly(path)
                _reply(pipe, "413 Request Entity Too Large", config.UPLOAD_LIMIT_MESSAGE, "file_too_large")
                return
            try:
                if offset == 0:
                    deadline = time.time() - UPLOAD_TTL
                    for partial in path.parent.glob("desktop-upload-*.part"):
                        if partial.stat().st_mtime < deadline:
                            storage.remove_quietly(partial)
                actual = path.stat().st_size if path.is_file() else 0
                if actual != offset:
                    _reply(pipe, "409 Conflict", "桌面上传进度已变更，请重试。", "upload_offset_mismatch")
                    return
                with path.open("ab") as target:
                    shutil.copyfileobj(upload, target)
            except OSError:
                storage.remove_quietly(path)
                _reply(pipe, "507 Insufficient Storage", "无法写入桌面上传文件，请检查数据目录和可用空间。", "upload_write_failed")
                return
        else:
            _reply(pipe, "405 Method Not Allowed", "不支持此上传请求。", "method_not_allowed")
            return
    _send_headers(pipe, "204 No Content", [("Cache-Control", "no-store")])
    _send(pipe, b"")


def _dispatch(app, pipe, token):
    request = json.loads(pipe.recv_bytes(MAX_HEADER_SIZE))
    proof = request.get("token")
    if not isinstance(proof, str) or not secrets.compare_digest(token, proof):
        return
    path = request["path"]
    relative = urlsplit(path)
    if not path.startswith("/") or relative.scheme or relative.netloc or relative.fragment:
        _reply(pipe, "400 Bad Request", "无效的桌面工作台地址。", "invalid_desktop_address")
        return
    headers = {name.lower(): value for name, value in request["headers"]}
    method = request["method"]
    chunk_route = UPLOAD_ROUTE.fullmatch(relative.path)
    limit = app.config["MAX_CONTENT_LENGTH"]
    if chunk_route or headers.get("content-type", "").partition(";")[0].strip().lower() == "multipart/form-data":
        limit += config.MULTIPART_OVERHEAD
    with SpooledTemporaryFile(max_size=UPLOAD_CHUNK_LIMIT, dir=config.UPLOAD_DIR) as upload:
        length = _copy_upload(pipe, upload, UPLOAD_CHUNK_LIMIT if chunk_route else limit)
        if length is None:
            _reply(pipe, "413 Request Entity Too Large", config.UPLOAD_LIMIT_MESSAGE, "file_too_large")
            return
        upload.seek(0)
        if chunk_route:
            _upload_request(pipe, chunk_route[1], method, headers, upload, length, limit)
            return
        passed_headers = {name: value for name, value in headers.items() if name in PASSED_HEADERS}
        key = headers.get("x-toolbox-upload")
        if key is None:
            _run_wsgi(app, pipe, path, method, passed_headers, upload)
            return
        if (length or method != "POST" or not UPLOAD_ID.fullmatch(key)
                or headers.get("origin", ORIGIN) != ORIGIN
                or not headers.get("content-type", "").startswith("multipart/form-data;")):
            _reply(pipe, "400 Bad Request", "无效的桌面上传请求。", "invalid_desktop_upload")
            return
        pending = _upload_path(key)
        claimed = pending.with_suffix(".ready")
        try:
            with _UPLOAD_LOCK:
                if str(pending.stat().st_size) != headers.get("x-toolbox-upload-length"):
                    storage.remove_quietly(pending)
                    _reply(pipe, "409 Conflict", "桌面上传文件不完整，请重新提交。", "desktop_upload_incomplete")
                    return
                pending.rename(claimed)
        except FileNotFoundError:
            _reply(pipe, "404 Not Found", "桌面上传已失效，请重新提交文件。", "desktop_upload_missing")
        else:
            try:
                with claimed.open("rb") as source:
                    _run_wsgi(app, pipe, path, method, passed_headers, source)
            finally:
                storage.remove_quietly(claimed)


def _run_wsgi(app, pipe, path, method, headers, upload):
    # Supplying the original stream preserves its multipart boundary.
    builder = EnvironBuilder(path=path, base_url=ORIGIN, method=method,
                             headers=headers, input_stream=upload, multithread=True)
    try:
        environ = builder.get_environ()
        pending_headers = None

        def write(data):
            nonlocal pending_headers
            if pending_headers is not None:
                _send_headers(pipe, *pending_headers)
                pending_headers = None
            for offset in range(0, len(data), CHUNK_SIZE):
                _send(pipe, data[offset:offset + CHUNK_SIZE])

        def start_response(status, response_headers, exc_info=None):
            nonlocal pending_headers
            if exc_info is not None and pending_headers is None:
                raise exc_info[1].with_traceback(exc_info[2])
            pending_headers = (status, response_headers)
            return write

        response = app(environ, start_response)
        try:
            for data in response:
                write(data)
            write(b"")
            _send(pipe, b"")
        finally:
            if hasattr(response, "close"):
                response.close()
    finally:
        builder.close()


def serve(app, pipe_name: str, token: str, parent_pid: int, parent_alive) -> None:
    if not PIPE_NAME.fullmatch(pipe_name) or len(token) != 64:
        raise ValueError("invalid desktop pipe credentials")

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    client_pid = kernel.GetNamedPipeClientProcessId
    client_pid.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG))
    client_pid.restype = wintypes.BOOL
    slots = threading.BoundedSemaphore(MAX_OPEN_REQUESTS)
    with Listener("\\\\.\\pipe\\" + pipe_name, family="AF_PIPE") as listener:
        def handle(pipe):
            try:
                with pipe:
                    _dispatch(app, pipe, token)
            except (EOFError, OSError):
                # WebView2 may abandon a fetch when the user changes tools.
                pass
            except Exception:
                app.logger.exception("桌面工作台请求失败")
            finally:
                slots.release()

        def accept():
            while parent_alive():
                slots.acquire()
                try:
                    pipe = listener.accept()
                except (OSError, EOFError):
                    slots.release()
                    return
                pid = wintypes.ULONG()
                if not client_pid(pipe.fileno(), ctypes.byref(pid)) or pid.value != parent_pid:
                    pipe.close()
                    slots.release()
                    continue
                threading.Thread(target=handle, args=(pipe,), daemon=True).start()

        thread = threading.Thread(target=accept, name="desktop-pipe", daemon=True)
        thread.start()
        while parent_alive() and thread.is_alive():
            thread.join(0.25)
