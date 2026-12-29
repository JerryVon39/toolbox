"""Explicit, single-flight installation of verified local speech components."""
from __future__ import annotations

import hashlib
import io
import importlib
import logging
import json
import math
import os
import re
import secrets
import shutil
import ssl
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPResponse, IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile

from . import capabilities, components, config, fast_speech as fast, ownership, whisper_service as speech
from .component_catalog import PACKAGES
from . import qwen_components as qwen
from .helpers import ToolError

CHUNK = 4 * 1024 * 1024
_RETRY_DELAYS = (1, 3, 6)
_RETRY_CODES = {408, 429, 500, 502, 503, 504}
_SLOW_SECONDS = 15
_SLOW_RATE = 64 * 1024
_RANGE_MIN = 8 * 1024**2
_RANGE_BLOCK = 1024**2
_RANGE_WORKERS = 4
_RUNTIME = "whisper-runtime"
_manifest = Path(__file__).with_name("speech-runtime.json")
_runtime = json.loads(_manifest.read_text("ascii")) if _manifest.is_file() else None
_lock = threading.RLock()
_job: dict = {}
_stop = threading.Event()


@dataclass(frozen=True)
class Asset:
    name: str
    path: Path
    digest: str
    url: str
    size: int
    unpacked: int = 0
    pieces: tuple = ()

    @property
    def part(self):
        return self.path.with_name(f".toolbox-{self.path.name}.part")


def _asset(name) -> Asset:
    if isinstance(name, str) and name in qwen.LABELS:
        return qwen.asset(name)
    if isinstance(name, str) and name in fast.ASSETS:
        spec = fast.ASSETS[name]
        release = f"https://github.com/JerryVon39/toolbox/releases/download/v{config.VERSION}"
        url = release + "/" + spec["filename"]
        pieces = ()
        if spec.get("wheels"):
            pieces = (dict(url=url, size=spec["size"], sha256=spec["sha256"], filename=spec["filename"]),
                      *spec["wheels"])
        return Asset(name, fast.location(name), spec["sha256"], url,
                     sum(part["size"] for part in pieces) or spec["size"], spec["unpacked"], pieces)
    if isinstance(name, str) and name in PACKAGES:
        data = PACKAGES[name]
        return Asset(name, components.package_path(name), data["sha"], data["url"], data["size"], data["unpacked"])
    if name == _RUNTIME and _runtime:
        path = config.COMPONENTS_DIR / ("whisper-" + _runtime["sha256"][:16])
        release = f"https://github.com/JerryVon39/toolbox/releases/download/v{config.VERSION}"
        return Asset(name, path, _runtime["sha256"],
                     f"{release}/Toolbox-{config.VERSION}-Whisper-runtime-x64.zip",
                     _runtime["size"], _runtime["unpacked"])
    if not isinstance(name, str) or name not in config.WHISPER_MODELS:
        raise ToolError("未知的模型或组件。", "unknown_model", 400)
    digest = config.MODEL_SHA256[name]
    path = config.WHISPER_CACHE_DIR / config.MODEL_FILENAMES[name]
    url = f"https://openaipublic.azureedge.net/main/whisper/models/{digest}/{path.name}"
    return Asset(name, path, digest, url, config.MODEL_SIZES_MB[name] * 1024**2)


def activate_runtime():
    if _runtime:
        item = _asset(_RUNTIME)
        path = item.path
        if str(path) in sys.path or not (path / "whisper/__init__.py").is_file():
            return
        data = ownership.lookup(path, "runtime")
        if not data or data.get("digest") != item.digest:
            return
        files, issues = ownership.inspect(data)
        if issues or not files or len(files) != len(data["files"]):
            return
        sys.path.append(str(path))
        importlib.invalidate_caches()


def _size(path):
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _readonly(asset):
    return asset.path.is_symlink() or asset.path.resolve().parent == config.WHISPER_BUNDLED_DIR.resolve()


def _owned(path, group):
    receipt = ownership.lookup(path, group)
    if not receipt:
        return False
    ready, skipped = ownership.inspect(receipt)
    return bool(ready) and not skipped


def component_catalog():
    packages = []
    versions = list(ownership.records("components"))
    for name, spec in PACKAGES.items():
        item = _asset(name)
        current = ownership.lookup(item.path, "components")
        state = ownership.directory_status(item.path, current, item.digest)
        packages.append(dict(spec, name=name, directory=str(item.path), partial_bytes=_size(item.part),
                             installed=current if state.pop("installed") else None,
                             bytes=current["bytes"] if current else 0, **state,
                             older=[v for v in versions if v.get("name") == name and
                                    Path(v["path"]) != item.path and Path(v["path"]).is_dir()]))
    for row in packages:
        for entry in [row["installed"], *row["older"]]:
            if entry:
                entry.pop("files", None)
                entry.pop("folders", None)
    return dict(packages=packages, choices=components.preferences(),
                paths={name: list(components.options(name)) for name in components.PROGRAMS},
                languages={k: str(v) for k, v in components.languages().items()})


def _fast_catalog():
    result = []
    for name in (fast.RUNTIME, fast.MODEL):
        if name not in fast.ASSETS:
            continue
        item = _asset(name)
        receipt = ownership.lookup(item.path, fast.group(name))
        result.append(dict(name=name, label=fast.LABELS[name], directory=str(item.path),
                           size=item.size, unpacked=item.unpacked, url=item.url, fast=True, pieces=item.pieces,
                           bytes=receipt["bytes"] if receipt else 0,
                           **ownership.directory_status(item.path, receipt, item.digest),
                           partial_bytes=_size(item.part)))
    return result


def recommended_model(language=None, *, ready=None):
    """Resolve automatic selection without loading a model or downloading files."""
    if language == "yue":
        return qwen.MODEL  # Only Qwen offers an explicit Cantonese option.
    original = speech.default_model()
    if speech.package_available() and speech.model_is_cached(original) and components.resolve("ffmpeg"):
        return original
    fast_ready = fast.ready() if ready is None else {fast.RUNTIME, fast.MODEL} <= ready
    if fast_ready:
        return fast.MODEL
    qwen_ready = qwen.ready() if ready is None else {qwen.RUNTIME, qwen.MODEL} <= ready
    if qwen_ready:
        return qwen.MODEL
    return original


def catalog(*, progress=False):
    job = _job_snapshot()
    if progress and job.get("status") in _ACTIVE_STATES:
        # The progress dialog needs no directory scans while an install runs.
        return {"job": job}
    rows = speech.models_info()
    for row in rows:
        item = _asset(row["name"])
        row.update(bytes=_size(item.path), partial_bytes=_size(item.part),
                   bundled=(config.WHISPER_BUNDLED_DIR / item.path.name).is_file(),
                   removable=item.path.is_file() and not _readonly(item) and _owned(item.path, "models"),
                   origin=(ownership.lookup(item.path, "models") or {}).get("source"))
    runtime = None
    if _runtime:
        item = _asset(_RUNTIME)
        runtime = dict(name=item.name, bytes=item.size, unpacked=item.unpacked,
                       partial_bytes=_size(item.part), directory=str(item.path),
                       **ownership.directory_status(item.path, ownership.lookup(item.path, "runtime"), item.digest))
    qwen_rows, fast_rows = qwen.catalog(), _fast_catalog()
    ready = {r["name"] for r in qwen_rows + fast_rows if r["installed"] and r.get("compatible", True)}
    return {
        "models": rows, "qwen": qwen_rows, "qwen_ready": {qwen.RUNTIME, qwen.MODEL} <= ready,
        "fast": fast_rows, "fast_ready": {fast.RUNTIME, fast.MODEL} <= ready,
        "default": recommended_model(ready=ready), "current": speech.current_model(),
        "package_available": speech.package_available(),
        "free_bytes": speech.cache_free_bytes(), "cache_directory": str(config.WHISPER_CACHE_DIR),
        "runtime": runtime, "job": job or None,
        "directory_locked": bool(os.environ.get("TOOLBOX_WHISPER_DIR")),
    }


_ACTIVE_STATES = {"downloading", "importing", "verifying", "extracting", "migrating", "cancelling"}


def _job_snapshot():
    with _lock:
        job = _job.copy()
    retry_at = job.pop("_retry_at", None)
    started = job.pop("_started", None)
    baseline = job.pop("_baseline", 0)
    if job.get("status") == "downloading":
        now = time.monotonic()
        if retry_at is not None:
            job["retry_in"] = max(0, math.ceil(retry_at - now))
        elif started is not None and now - started >= 1:
            speed = int((job["done"] - baseline) / (now - started))
            job.update(bytes_per_second=speed, slow=now - started >= _SLOW_SECONDS and speed < _SLOW_RATE)
    return job


def _busy():
    return _job.get("status") in _ACTIVE_STATES


def _idle():
    if _busy():
        raise ToolError("请等待当前安装结束或先取消。", "model_busy", 409)


def _update(**changes):
    with _lock:
        _job.update(changes)


def _check_cancel():
    if _stop.is_set():
        raise ToolError("已取消。", "cancelled", 409)


def _check_space(item, amount):
    if shutil.disk_usage(item.path.parent).free < amount + item.unpacked:
        raise ToolError("目标目录空间不足，请清理磁盘后重试。", "model_disk_space", 507)


def _check_part(item, *, creating=False):
    if creating and item.part.exists() and not _owned(item.part, "temp"):
        raise ToolError("临时文件未登记或已修改，已保留。请先检查目录。", "invalid_partial", 409)
    if item.part.is_symlink() or (item.part.exists() and
                                 (not item.part.is_file() or item.part.stat().st_nlink != 1)):
        raise ToolError("临时文件路径不可用。", "invalid_partial", 409)


def _download(item):
    # One resumable partial, with byte ranges relative to each upstream file.
    start = 0
    pieces = item.pieces or ({"url": item.url, "size": None},)
    for index, piece in enumerate(pieces, 1):
        _check_cancel()
        if not item.pieces or _size(item.part) < start + piece["size"]:
            url = urlsplit(piece["url"])
            _update(host=url.hostname, filename=piece.get("filename") or unquote(url.path.rsplit("/", 1)[-1]),
                    file_index=index, file_count=len(pieces), retry_limit=len(_RETRY_DELAYS),
                    total=item.size if item.pieces else None)
            _download_with_retries(item, piece["url"], start, piece["size"])
        start += piece["size"] or 0


def _retry_after(value):
    if not value:
        return 0
    try:
        if value.isdigit():
            return int(value)
        return max(0, math.ceil(parsedate_to_datetime(value).timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def _download_with_retries(item, url, start, expected):
    for attempt in range(len(_RETRY_DELAYS) + 1):
        _check_cancel()
        _check_part(item)
        done = _size(item.part)
        _update(done=done, _baseline=done, _started=time.monotonic(), _retry_at=None, retry=attempt,
                parallel=False)
        delay = 0
        try:
            return _download_file(item, url, start, expected, allow_parallel=attempt == 0)
        except HTTPError as error:
            error.close()
            if error.code not in _RETRY_CODES:
                raise ToolError(f"下载请求失败（HTTP {error.code}），请检查来源或离线导入。", "download_failed", 502)
            delay = _retry_after((error.headers or {}).get("Retry-After"))
        except URLError as error:
            if isinstance(error.reason, ssl.SSLCertVerificationError):
                raise ToolError("无法验证下载站点的证书，请检查网络或离线导入。", "download_certificate", 502)
        except (TimeoutError, ConnectionError, IncompleteRead):
            pass
        except ToolError as error:
            if error.code != "download_incomplete":
                raise
        _check_cancel()
        if delay > 60 or attempt == len(_RETRY_DELAYS):
            hint = f"请至少等待 {delay} 秒再试" if delay else "请检查网络后重试"
            raise ToolError(f"下载暂时中断，{hint}，也可离线导入。", "download_interrupted", 502)
        delay = max(delay, _RETRY_DELAYS[attempt])
        _update(retry=attempt + 1, _retry_at=time.monotonic() + delay)
        _stop.wait(delay)


def _open_range(url, begin, end, total):
    """Request [begin, end) within a single upstream file. Never trust a 200 as a slice."""
    _check_cancel()
    try:
        response = urlopen(Request(url, headers={"Range": f"bytes={begin}-{end - 1}"}), timeout=20)
    except HTTPError as error:
        # Only the additional bounded request was refused. Initial downloads
        # and ordinary resume requests still report HTTP 403 to the user.
        if error.code not in (400, 403, 416):
            raise
        error.close()
        return None
    length = response.headers.get("Content-Length")
    if (response.status != 206 or response.headers.get("Content-Range") != f"bytes {begin}-{end - 1}/{total}"
            or (length is not None and length != str(end - begin))):
        response.close()
        return None
    return response


def _read_range(response, size, abort):
    data = bytearray()
    read = response.read1 if isinstance(response, HTTPResponse) else response.read
    while not abort.is_set():
        _check_cancel()
        chunk = read(min(128 * 1024, size + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > size:
            break
    if len(data) != size:
        raise ToolError("分段长度不符，将以单连接重试。", "download_incomplete", 502)
    return data


def _parallel_tail(response, url, out, start, offset, total):
    # Keep the original stream usable if the first bounded range is ignored.
    first_end = min(offset + _RANGE_BLOCK, total)
    first = _open_range(url, offset, first_end, total)
    if first is None:
        return False
    abort = threading.Event()

    def fetch(begin):
        end = min(begin + _RANGE_BLOCK, total)
        part = _open_range(url, begin, end, total)
        if part is None:
            raise ToolError("服务器未返回所需分段，将以单连接重试。", "download_incomplete", 502)
        with part:
            return _read_range(part, end - begin, abort)

    def append(data):
        _check_cancel()
        out.write(data)
        _update(done=out.tell())

    with first, ThreadPoolExecutor(max_workers=_RANGE_WORKERS) as pool:
        response.close()
        _update(parallel=True)
        # Only the coordinator writes. Limit outstanding buffers even if the first range stalls.
        blocks = iter(range(first_end, total, _RANGE_BLOCK))
        pending = deque()
        try:
            for _ in range(_RANGE_WORKERS - 1):
                begin = next(blocks, None)
                if begin is not None:
                    pending.append(pool.submit(fetch, begin))
            append(_read_range(first, first_end - offset, abort))
            while pending:
                _check_cancel()
                begin = next(blocks, None)
                if begin is not None:
                    pending.append(pool.submit(fetch, begin))
                append(pending.popleft().result())
        finally:
            abort.set()
            for task in pending:
                task.cancel()
    if out.tell() != start + total:
        raise ToolError("下载中断，可继续下载。", "download_incomplete", 502)
    return True


def _download_file(item, url, start=0, expected=None, *, allow_parallel=True):
    """Resume only if the server acknowledges the exact range. Verify the whole file afterwards."""
    offset = _size(item.part) - start
    request = Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
    try:
        response = urlopen(request, timeout=20)
    except HTTPError as error:
        if error.code == 404 and (item.name == _RUNTIME or item.name in fast.ASSETS):
            error.close()
            raise ToolError("尚未找到此版本的附件，请导入同次构建的对应 ZIP。")
        if error.code != 416 or not offset:
            raise
        error.close()
        _check_cancel()
        offset = 0
        response = urlopen(url, timeout=20)
    with response:
        _check_cancel()
        if response.status == 206:
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
            if (not match or int(match[1]) != offset or int(match[2]) < offset
                    or int(match[2]) + 1 != int(match[3])):
                raise ToolError("服务器返回的下载范围无效，请稍后重试。", "bad_range", 502)
            total = int(match[3])
        elif response.status == 200:
            offset = 0
            length = response.headers.get("Content-Length", "")
            total = int(length) if length.isdigit() else None
        else:
            raise ToolError("下载服务暂时不可用。", "download_failed", 502)
        if expected is not None:
            if total is not None and total != expected:
                raise ToolError("上游返回的文件长度与清单不符。", "invalid_size", 502)
            total = expected
        limit = item.size + 64 * 1024**2
        if total and total > limit:
            raise ToolError("文件大小超出预期。", "invalid_size", 502)
        whole = item.size if expected else total
        _check_space(item, (whole or item.size) - start - offset)
        began = time.monotonic()
        baseline = offset
        supports_ranges = response.status == 206 or response.headers.get("Accept-Ranges", "").lower() == "bytes"
        can_split = allow_parallel and bool(total) and supports_ranges
        _update(done=start + offset, total=whole, _baseline=start + offset, _started=began)
        with item.part.open("r+b" if item.part.exists() else "xb") as out:
            out.seek(start + offset)
            out.truncate()
            ownership.record(item.part, "temp", name=item.name, streaming=True)
            # A slow proxy may take minutes to fill a 512 KiB read. Report each available block.
            read = response.read1 if isinstance(response, HTTPResponse) else response.read
            while True:
                _check_cancel()
                chunk = read(512 * 1024)
                _check_cancel()
                if not chunk:
                    break
                offset += len(chunk)
                if offset > (total or limit):
                    raise ToolError("下载内容超过预期长度。", "invalid_size", 502)
                out.write(chunk)
                _update(done=start + offset)
                if can_split and total - offset >= _RANGE_MIN:
                    elapsed = time.monotonic() - began
                    if elapsed >= _SLOW_SECONDS and offset - baseline < elapsed * _SLOW_RATE:
                        can_split = False
                        if _parallel_tail(response, url, out, start, offset, total):
                            return
        if total and offset != total:
            raise ToolError("下载中断，可继续下载。", "download_incomplete", 502)


def _verify_partial(item):
    # Offline multi-file imports and online downloads share this format.
    with item.part.open("rb") as stream:
        for piece in item.pieces or ({"size": _size(item.part), "sha256": item.digest},):
            digest = hashlib.sha256()
            remaining = piece["size"]
            while remaining:
                _check_cancel()
                chunk = stream.read(min(CHUNK, remaining))
                if not chunk:
                    return False
                remaining -= len(chunk)
                digest.update(chunk)
            if digest.hexdigest() != piece["sha256"]:
                return False
        return not stream.read(1)


def _unpack(item, stage):
    with item.part.open("rb") as source:
        for piece in item.pieces or (None,):
            _check_cancel()
            # Wheel files are ZIP archives. Never invoke pip or a setup script.
            data = io.BytesIO(source.read(piece["size"])) if piece else source
            with ZipFile(data) as archive:
                for member in archive.infolist():
                    _check_cancel()
                    archive.extract(member, stage)


def _publish(item, dependency=False):
    _update(status="verifying")
    if not _verify_partial(item):
        item.part.unlink(missing_ok=True)
        raise ToolError("SHA-256 校验失败，已丢弃不完整的文件。请核对版本后重试。", "model_checksum", 502)
    if item.name == _RUNTIME or item.name in PACKAGES or item.name in fast.ASSETS or item.name in qwen.LABELS:
        _update(status="extracting")
        runtime = item.name == _RUNTIME
        accelerated = item.name in fast.ASSETS
        is_qwen = item.name in qwen.LABELS
        group = (qwen.group(item.name) if is_qwen else fast.group(item.name) if accelerated
                 else "runtime" if runtime else "components")
        with tempfile.TemporaryDirectory(dir=item.path.parent) as tmp:
            stage = Path(tmp) / "packages"
            if is_qwen:
                qwen.extract(item, stage, _check_cancel)
            elif runtime or accelerated:
                _unpack(item, stage)
                if accelerated:
                    fast.verify(stage, item.name)
            else:
                components.extract(item, stage, _check_cancel)
            with _lock:
                _check_cancel()
                if item.path.exists():
                    raise ToolError("目标目录已存在，未覆盖。")
                # Windows may hold the freshly probed executable briefly.
                for attempt in range(6):
                    _check_cancel()
                    try:
                        stage.rename(item.path)
                        break
                    except PermissionError:
                        if attempt == 5:
                            raise
                        time.sleep(0.15)
                try:
                    ownership.record(item.path, group, name=item.name, source=_job["source"],
                                     version=config.VERSION if runtime or accelerated or is_qwen else PACKAGES[item.name]["version"],
                                     url=item.url, digest=item.digest,
                                     dependencies=([qwen.RUNTIME] if is_qwen and item.name != qwen.RUNTIME else
                                                   [fast.RUNTIME] if item.name == fast.MODEL else
                                                   ["ocr-helper"] if item.name == "tesseract" else
                                                   ["tesseract"] if item.name.startswith("ocr-") and item.name != "ocr-helper" else []))
                except Exception:
                    item.path.rename(stage)
                    raise
                if runtime:
                    activate_runtime()
                item.part.unlink(missing_ok=True)
    else:
        with _lock:
            _check_cancel()
            if item.path.exists() and not _owned(item.path, "models"):
                item.part.unlink(missing_ok=True)
                raise ToolError("同名模型来自外部或已被修改，未覆盖。")
            item.part.replace(item.path)
            ownership.record(item.path, "models", name=item.name, source=_job["source"],
                             url=item.url, digest=item.digest, dependencies=[_RUNTIME, "ffmpeg"])
    ownership.receipt(item.part, "temp").unlink(missing_ok=True)
    capabilities.invalidate()
    if not dependency:
        _update(status="done")


def _fetch(item, dependency=False):
    try:
        if not item.part.is_file() or _size(item.part) != item.size:
            _download(item)
        _publish(item, dependency)
    except Exception:
        if item.part.is_file():
            ownership.record(item.part, "temp", name=item.name)
        raise


def _worker(item, download):
    try:
        if download:
            if item.name == "tesseract" and not _asset("ocr-helper").path.exists():
                helper = _asset("ocr-helper")
                _check_part(helper, creating=True)
                _fetch(helper, dependency=True)
                _update(status="downloading", done=0, total=item.size)
            _fetch(item)
        else:
            _publish(item)
    except Exception as error:
        if not item.part.exists():
            try:
                ownership.receipt(item.part, "temp").unlink(missing_ok=True)
            except OSError:
                pass
        if not isinstance(error, ToolError):
            logging.getLogger(__name__).exception("组件安装失败 %s", item.name)
        with _lock:
            if _stop.is_set():
                _update(status="cancelled", message="安装已取消。")
            else:
                message = error.message if isinstance(error, ToolError) else "安装失败，请检查网络、磁盘空间和目录权限，或导入本地文件。"
                _update(status="error", message=message)


def _launch(item, download):
    try:
        threading.Thread(target=_worker, args=(item, download), daemon=True).start()
    except RuntimeError:
        _update(status="error", message="无法启动安装任务。")
        raise ToolError("无法启动安装任务。", "install_failed", 503)


def start(name, source, size):
    item = _asset(name)
    if source not in ("download", "file"):
        raise ToolError("请选择下载或导入。", "invalid_source", 400)
    if name in qwen.LABELS:
        qwen.interpreter()
        if source == "file" and size != item.size:
            raise ToolError("请按清单选择该 Qwen 组件的全部原始文件。", "invalid_size", 400)
    if source == "file" and item.pieces and size != item.size:
        raise ToolError("请同时选择运行库 ZIP 和两个匹配的 WHL 文件。", "invalid_size", 400)
    if source == "file" and (type(size) is not int or not 0 < size <= item.size + 64 * 1024**2):
        raise ToolError("文件大小与所选组件不符。", "invalid_size", 400)
    with _lock:
        _idle()
        if name in PACKAGES or name in fast.ASSETS or name in qwen.LABELS:
            if item.path.exists():
                raise ToolError("目标已存在，请先检查安装目录或卸载旧副本。", "already_installed", 409)
            if name == "tesseract" and source == "file" and not _asset("ocr-helper").path.exists():
                raise ToolError("离线安装时请先导入 7-Zip 解包工具。")
        elif name == _RUNTIME:
            if item.path.exists() or speech.package_available():
                raise ToolError("运行库已安装。", "already_installed", 409)
        elif _readonly(item):
            raise ToolError("不能更改内置模型目录。", "model_readonly", 409)
        item.path.parent.mkdir(parents=True, exist_ok=True)
        if not ownership.plain(item.path.parent):
            raise ToolError("目标目录不可为链接。")
        _check_part(item, creating=True)
        if source == "file":
            _check_space(item, size)
            item.part.write_bytes(b"")
            ownership.record(item.part, "temp", name=item.name)
        _stop.clear()
        _job.clear()
        _job.update(id=secrets.token_hex(16), name=name, source=source, label=qwen.LABELS.get(name) or fast.LABELS.get(name) or PACKAGES.get(name, {}).get("label"),
                    status="importing" if source == "file" else "downloading",
                    done=0, total=size if source == "file" else None)
        if source == "download":
            _launch(item, True)
        return _job.copy()


def accept_chunk(task_id, offset, data):
    with _lock:
        if (_job.get("status") != "importing" or _job["id"] != task_id or offset != _job["done"]
                or offset + len(data) > _job["total"]):
            raise ToolError("导入已结束或分块顺序错误。", "invalid_chunk", 409)
        item = _asset(_job["name"])
        _check_part(item)
        with item.part.open("ab") as stream:
            stream.write(data)
        ownership.record(item.part, "temp", name=item.name)
        _job["done"] += len(data)
        if _job["done"] == _job["total"]:
            _update(status="verifying")
            _launch(item, False)
        return _job.copy()


def cancel(task_id):
    with _lock:
        if not _busy() or _job["id"] != task_id:
            raise ToolError("当前没有该安装任务。", "no_install", 409)
        _stop.set()
        if _job["status"] == "importing":
            ownership.remove(_asset(_job["name"]).part, "temp")
            _update(status="cancelled", message="已取消导入。")
        else:
            _update(status="cancelling")
        return _job.copy()


def _copy_models(destination, files):
    """Copy validated checkpoints. Commit the setting only after the entire copy succeeds."""
    try:
        copied = 0
        for source, expected in files:
            _check_cancel()
            checksum = hashlib.sha256()
            target = destination / source.name
            with tempfile.TemporaryDirectory(dir=destination) as tmp:
                part = Path(tmp) / source.name
                with source.open("rb") as stream, part.open("xb") as out:
                    while chunk := stream.read(CHUNK):
                        _check_cancel()
                        out.write(chunk)
                        checksum.update(chunk)
                        copied += len(chunk)
                        _update(done=copied)
                if checksum.hexdigest() != expected:
                    raise ToolError(f"{source.name} 校验失败，原目录保持不变。")
                if target.exists():
                    if target.is_symlink() or not target.is_file():
                        raise ToolError("目标目录中存在同名文件，未覆盖。")
                    other = hashlib.sha256()
                    with target.open("rb") as stream:
                        while chunk := stream.read(CHUNK):
                            _check_cancel()
                            other.update(chunk)
                    if other.digest() != checksum.digest():
                        raise ToolError(f"{source.name} 已存在且内容不同，未覆盖。")
                else:
                    os.link(part, target)
                    part.unlink()
                    ownership.record(target, "models", source="copy", digest=expected)
        with _lock:
            _check_cancel()
            with tempfile.TemporaryDirectory(dir=config.DATA_DIR) as tmp:
                choice = Path(tmp) / "location.json"
                choice.write_text(json.dumps(str(destination)), encoding="utf-8")
                choice.replace(config.MODEL_LOCATION)
            config.WHISPER_CACHE_DIR = destination
            _update(status="done", message="模型目录已切换，原文件仍保留。")
        capabilities.invalidate()
    except Exception as error:
        with _lock:
            message = error.message if isinstance(error, ToolError) else "复制失败，请检查目录权限和空间。"
            _update(status="cancelled" if _stop.is_set() else "error", message=message)


def migrate(parent):
    if os.environ.get("TOOLBOX_WHISPER_DIR"):
        raise ToolError("当前路径由 TOOLBOX_WHISPER_DIR 指定。", "directory_locked", 409)
    if not isinstance(parent, str) or not parent.strip() or not Path(parent).is_absolute():
        raise ToolError("请填写现有本地文件夹的绝对路径。")
    if os.name == "nt":
        import ctypes
        if len(Path(parent).drive) != 2 or ctypes.windll.kernel32.GetDriveTypeW(Path(parent).anchor) != 3:
            raise ToolError("请选择本机固定磁盘中的文件夹。")
    root = Path(parent).resolve()
    destination = root / "Toolbox-Whisper"
    if not root.is_dir() or destination.resolve() != destination or destination.is_symlink():
        raise ToolError("目录不存在或目标为链接，请选择其他文件夹。")
    with _lock:
        _idle()
        if destination == config.WHISPER_CACHE_DIR.resolve():
            raise ToolError("已在使用这个目录。")
        if destination == config.WHISPER_BUNDLED_DIR.resolve():
            raise ToolError("内置模型目录不可写。")
        files = []
        for name in config.WHISPER_MODELS:
            item = _asset(name)
            if _size(item.part):
                raise ToolError("请先完成下载或清除未完成的临时文件。")
            if item.path.is_file() and not _readonly(item):
                files.append((item.path, item.digest))
        total = sum(path.stat().st_size for path, _ in files)
        if shutil.disk_usage(root).free < total:
            raise ToolError("目标磁盘空间不足。", "model_disk_space", 507)
        destination.mkdir(exist_ok=True)
        _stop.clear()
        _job.clear()
        _job.update(id=secrets.token_hex(16), name="directory", source="copy",
                    status="migrating", done=0, total=total)
        try:
            threading.Thread(target=_copy_models, args=(destination, files), daemon=True).start()
        except RuntimeError:
            _update(status="error", message="无法开始迁移。")
            raise ToolError("无法开始迁移。", "migration_failed", 503)
        return _job.copy()


def remove(name, partial, version=None, *, remnants=False):
    item = _asset(name)
    with _lock:
        _idle()
        if remnants:
            if partial or version or name not in (*qwen.LABELS, *fast.ASSETS, *PACKAGES):
                raise ToolError("请重新检查要清理的组件。", "invalid_remnants", 400)
            group = qwen.group(name) if name in qwen.LABELS else fast.group(name) if name in fast.ASSETS else "components"
            state = ownership.directory_status(item.path, ownership.lookup(item.path, group), item.digest)
            if not state.get("repairable"):
                raise ToolError("组件状态已变化，未清理。请重新检查。", "component_changed", 409)
        if partial is True:
            _check_part(item)
            ownership.remove(item.part, "temp")
        elif name in qwen.LABELS:
            with components.changing():
                ownership.remove(item.path, qwen.group(name))
        elif name in fast.ASSETS:
            with components.changing():
                ownership.remove(item.path, fast.group(name))
        elif name in PACKAGES:
            path = item.path
            if version:
                match = next((v for v in ownership.records("components") if v.get("name") == name
                              and v.get("digest") == version), None)
                if not match:
                    raise ToolError("无法识别此版本。")
                path = Path(match["path"])
            with components.changing():
                ownership.remove(path, "components")
                settings = components.preferences()
                remaining = {k: v for k, v in settings.items() if path not in Path(v).parents and Path(v) != path}
                if remaining != settings:
                    ownership.atomic_json(config.DATA_DIR / "engine-paths.json", remaining)
        elif name == _RUNTIME:
            raise ToolError("请退出应用后再移除运行库目录。", "runtime_in_use", 409)
        else:
            speech.remove_checkpoint(name)
    capabilities.invalidate()
