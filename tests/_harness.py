"""Toolbox QA 共用工具（纯 stdlib）。

只被 tests/test_api.py 与 tests/ui_check.py 引用，不属于产品代码。
提供：
  * HTTP 请求（urllib，禁用系统代理，支持 multipart / JSON）
  * 测试服务进程管理（子进程启动 `py app.py --port N --no-browser`）
  * PASS/FAIL/SKIP 结果记录器
  * 夹具 / 截图路径常量
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from functools import partial
from pathlib import Path

if os.name == "nt":
    import _winapi

# ---------------------------------------------------------------- 路径常量
ROOT = Path(__file__).resolve().parent.parent
VERSION = re.search(r'^VERSION\s*=\s*"([\d.]+)"', (ROOT / "toolbox/config.py").read_text(encoding="utf-8"), re.M)[1]
TESTS_DIR = Path(__file__).resolve().parent
FIXTURES = TESTS_DIR / "fixtures"
SCREENSHOTS = ROOT / "screenshots" / "qa"
SERVER_LOG_DIR = Path(tempfile.gettempdir()) / "toolbox-qa"

DEFAULT_PORT = int(os.environ.get("TOOLBOX_TEST_PORT", "5099"))
DEFAULT_BASE = "http://127.0.0.1:%d" % DEFAULT_PORT
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
background_run = partial(subprocess.run, creationflags=NO_WINDOW)
background_output = partial(subprocess.check_output, creationflags=NO_WINDOW)

# 不经过系统代理，避免 localhost 请求被代理拦截
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------- 异常
class SkipTest(Exception):
    """标记该项测试跳过（环境缺失 / 契约未定义），不算失败。"""


# ---------------------------------------------------------------- HTTP
class Resp:
    """一个 HTTP 响应（含 4xx/5xx，不抛异常）。"""

    def __init__(self, status: int, headers: dict, body: bytes, url: str):
        self.status = status
        self.headers = {str(k).lower(): str(v) for k, v in headers.items()}
        self.body = body
        self.url = url

    @property
    def text(self) -> str:
        ctype = self.headers.get("content-type", "")
        m = re.search(r"charset=([\w.-]+)", ctype, re.I)
        encoding = m.group(1) if m else "utf-8"
        try:
            return self.body.decode(encoding, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    def json(self):
        try:
            return json.loads(self.text)
        except Exception:
            return None

    def __repr__(self) -> str:
        return "<Resp %s %s %dB>" % (self.status, self.url, len(self.body))


def encode_multipart(fields: dict, files: list) -> tuple[bytes, str]:
    """构造 multipart/form-data 请求体。

    fields: {name: str | list[str]}           普通表单字段（UTF-8）
    files:  [(field, filename, bytes, mime)]  文件字段，可重复同名
    """
    boundary = "----toolboxqa" + uuid.uuid4().hex
    out = bytearray()
    for name, value in fields.items():
        values = value if isinstance(value, (list, tuple)) else [value]
        for v in values:
            out += ("--%s\r\n" % boundary).encode()
            out += ('Content-Disposition: form-data; name="%s"\r\n' % name).encode("utf-8")
            out += b"Content-Type: text/plain; charset=UTF-8\r\n\r\n"
            out += str(v).encode("utf-8") + b"\r\n"
    for item in files:
        field, filename, content, mime = item
        out += ("--%s\r\n" % boundary).encode()
        disposition = 'Content-Disposition: form-data; name="%s"; filename="%s"\r\n' % (
            field,
            filename,
        )
        out += disposition.encode("utf-8")
        out += ("Content-Type: %s\r\n\r\n" % mime).encode()
        out += content + b"\r\n"
    out += ("--%s--\r\n" % boundary).encode()
    return bytes(out), "multipart/form-data; boundary=%s" % boundary


def guess_mime(filename: str) -> str:
    mime, _ = mimetypes.guess_type(filename)
    return mime or "application/octet-stream"


def file_part(field: str, path) -> tuple:
    """把本地文件转成 multipart 文件字段。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            "夹具缺失：%s —— 先运行 `py tests/make_fixtures.py`" % p
        )
    return (field, p.name, p.read_bytes(), guess_mime(p.name))


def http(
    method: str,
    path_or_url: str,
    base: str = "",
    json_body=None,
    fields: dict | None = None,
    files: list | None = None,
    raw: bytes | None = None,
    headers: dict | None = None,
    timeout: float = 180,
) -> Resp:
    """发一个 HTTP 请求，返回 Resp（4xx/5xx 也返回，不抛异常）。"""
    url = path_or_url
    if not url.lower().startswith(("http://", "https://")):
        if not base:
            raise ValueError("相对路径需要 base：%s" % path_or_url)
        url = base.rstrip("/") + url
    data = raw
    hdrs = dict(headers or {})
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif fields is not None or files is not None:
        data, ctype = encode_multipart(fields or {}, files or [])
        hdrs.setdefault("Content-Type", ctype)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return Resp(r.status, dict(r.headers), r.read(), url)
    except urllib.error.HTTPError as e:  # 4xx / 5xx
        return Resp(e.code, dict(e.headers), e.read(), url)
    except urllib.error.URLError as e:
        raise RuntimeError(
            "无法连接 %s：%s（服务未启动或端口错误？）" % (url, e.reason)
        ) from e
    except TimeoutError as e:
        raise RuntimeError("请求超时 %ss：%s" % (timeout, url)) from e


def parse_base(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError("空 base URL")
    if "://" not in value:
        value = "http://" + value
    return value.rstrip("/")


def port_from_base(base: str) -> int:
    parsed = urllib.parse.urlparse(base)
    if parsed.port:
        return int(parsed.port)
    return 443 if parsed.scheme == "https" else 80


def health(base: str, timeout: float = 3) -> Resp | None:
    """探测 /api/health；不可达返回 None。"""
    try:
        r = http("GET", "/api/health", base=base, timeout=timeout)
        return r if r.status == 200 else None
    except Exception:
        return None


# ---------------------------------------------------------------- 服务进程
class ServerHandle:
    def __init__(self, proc, base: str, port: int, log_path: Path, data_dir: Path, temp_data):
        self.proc = proc
        self.base = base
        self.port = port
        self.log_path = log_path
        self._temp_data = temp_data
        self.data_dir = data_dir
        self._log_file = None
        self._server_handle = None

    def watch_server(self, pid: int):
        if os.name == "nt" and pid != self.proc.pid and self._server_handle is None:
            process_terminate = 0x0001
            self._server_handle = _winapi.OpenProcess(process_terminate | _winapi.SYNCHRONIZE, False, pid)

    def attach_log(self, fh):
        self._log_file = fh

    def log_tail(self, limit: int = 8000) -> str:
        if not self.log_path or not self.log_path.exists():
            return ""
        try:
            data = self.log_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""
        return data[-limit:]

    def stop(self, timeout: float = 10):
        try:
            if self._server_handle is not None:
                try:
                    if _winapi.WaitForSingleObject(self._server_handle, 0) == _winapi.WAIT_TIMEOUT:
                        _winapi.TerminateProcess(self._server_handle, 0)
                    if _winapi.WaitForSingleObject(self._server_handle, int(timeout * 1000)) == _winapi.WAIT_TIMEOUT:
                        raise RuntimeError("测试服务子进程未停止。")
                finally:
                    _winapi.CloseHandle(self._server_handle)
                    self._server_handle = None
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
        finally:
            if self._log_file is not None:
                try:
                    self._log_file.close()
                except Exception:
                    pass
                self._log_file = None
            if self._temp_data is not None:
                self._temp_data.cleanup()


def app_has_new_cli() -> bool:
    """新版入口必须支持 `--port/--no-browser`（docs/API.md §9）。

    旧版 app.py 会忽略参数并固定占用 5000（Lead 联调端口），因此在启动前
    必须确认 CLI 已实现，否则拒绝自动拉起服务，避免误伤。
    """
    entry = ROOT / "app.py"
    try:
        src = entry.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return False
    return ("--no-browser" in src) and ("--port" in src)


def qa_whisper_cache_dir() -> Path:
    override = os.environ.get("TOOLBOX_WHISPER_DIR")
    if override:
        return (ROOT / Path(override).expanduser()).resolve()
    data_dir = os.environ.get("TOOLBOX_DATA_DIR")
    if data_dir:
        return (Path(data_dir).expanduser() / "models" / "whisper").resolve()
    return Path.home() / ".cache" / "whisper"


def start_server(port: int = DEFAULT_PORT, timeout: float = 75, *, keep_data: bool = False) -> ServerHandle:
    """子进程启动测试服务并等待 /api/health 就绪。

    每次使用独立临时数据目录，拒绝复用该端口上现有的服务。
    """
    base = "http://127.0.0.1:%d" % int(port)
    if health(base, timeout=1.5) is not None:
        raise RuntimeError(f"端口 {port} 已有服务，请为隔离测试另选端口。")

    if not app_has_new_cli():
        raise RuntimeError(
            "app.py 尚未实现新版启动 CLI（需要 --port 与 --no-browser，见 docs/API.md §9）。\n"
            "为避免旧版服务误占 5000 端口，QA 不自动启动服务。"
        )

    SERVER_LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = SERVER_LOG_DIR / ("server-%d.log" % int(port))
    log_file = open(log_path, "wb")
    env = os.environ.copy()
    env["TOOLBOX_NO_BROWSER"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    # 模型缓存可共用，历史、上传和输出始终位于当前测试的临时目录。
    env["TOOLBOX_WHISPER_DIR"] = str(qa_whisper_cache_dir())
    temp_data = None if keep_data else tempfile.TemporaryDirectory(prefix="toolbox-qa-data-")
    data_dir = Path(temp_data.name if temp_data else tempfile.mkdtemp(prefix="toolbox-qa-data-"))
    env["TOOLBOX_DATA_DIR"] = str(data_dir)
    pid_file = data_dir / "qa-server.pid"
    # Windows venv 的 python.exe 可以是启动器。由执行入口的解释器写出自己的 PID。
    bootstrap = (
        "import os, runpy, sys; from pathlib import Path; "
        "Path(sys.argv.pop(1)).write_text(str(os.getpid()), encoding='ascii'); "
        "runpy.run_path('app.py', run_name='__main__')"
    )
    cmd = [sys.executable, "-c", bootstrap, str(pid_file), "--port", str(int(port)), "--no-browser"]
    print(f"  [start] {base} 数据目录：{data_dir}")
    try:
        proc = subprocess.Popen(
            cmd, cwd=ROOT, env=env, stdout=log_file, stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
        )
    except BaseException:
        log_file.close()
        if temp_data is not None:
            temp_data.cleanup()
        raise
    handle = ServerHandle(proc, base, int(port), log_path, data_dir, temp_data)
    handle.attach_log(log_file)

    deadline = time.time() + timeout
    last_error = ""
    server_pid = None
    while time.time() < deadline:
        if proc.poll() is not None:
            handle.stop()
            raise RuntimeError(
                "测试服务进程启动即退出（exit=%s）。\n--- 服务日志末尾 ---\n%s"
                % (proc.returncode, handle.log_tail())
            )
        try:
            if server_pid is None:
                pid = int(pid_file.read_text(encoding="ascii"))
                handle.watch_server(pid)
                server_pid = pid
            r = http("GET", "/api/health", base=base, timeout=2)
            if r.status == 200 and r.json().get("data", {}).get("pid") == server_pid:
                print("  [ready] %s/api/health 200（%.1fs）" % (base, timeout - (deadline - time.time())))
                return handle
            last_error = "HTTP %s: %s" % (r.status, r.text[:300])
        except Exception as e:
            last_error = str(e)
        time.sleep(0.35)

    handle.stop()
    raise RuntimeError(
        "测试服务在 %.0fs 内未就绪（%s）。\n--- 服务日志末尾 ---\n%s"
        % (timeout, last_error, handle.log_tail())
    )


def wait_health(base: str, timeout: float = 30) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if health(base, timeout=1.5) is not None:
            return True
        time.sleep(0.35)
    return False


# ---------------------------------------------------------------- 结果记录
class Reporter:
    """逐项 PASS/FAIL/SKIP 记录 + 摘要。"""

    def __init__(self, title: str):
        self.title = title
        self.rows: list[tuple[str, str, str]] = []
        self.started = time.time()

    def section(self, title: str):
        print("\n== %s ==" % title)

    def add(self, status: str, name: str, detail: str = ""):
        self.rows.append((status, name, detail))
        first_line = detail.splitlines()[0] if detail else ""
        if status == "PASS":
            print("  [PASS] %s" % name)
        elif status == "SKIP":
            print("  [SKIP] %s :: %s" % (name, first_line))
        else:
            print("  [FAIL] %s :: %s" % (name, first_line))

    def check(self, name: str, fn):
        """运行 fn()，异常记为 FAIL，SkipTest 记为 SKIP。"""
        try:
            fn()
            self.add("PASS", name)
        except SkipTest as e:
            self.add("SKIP", name, str(e))
        except AssertionError as e:
            self.add("FAIL", name, str(e) or "断言失败")
        except Exception:
            self.add("FAIL", name, traceback.format_exc(limit=4))

    def skip(self, name: str, reason: str):
        self.add("SKIP", name, reason)

    # -- 统计
    @property
    def counts(self) -> dict:
        c = {"PASS": 0, "FAIL": 0, "SKIP": 0}
        for status, _, _ in self.rows:
            c[status] = c.get(status, 0) + 1
        return c

    def summary(self) -> int:
        counts = self.counts
        elapsed = time.time() - self.started
        print("\n" + "=" * 78)
        print(
            "%s 结果：PASS %d / FAIL %d / SKIP %d，用时 %.1fs"
            % (
                self.title,
                counts["PASS"],
                counts["FAIL"],
                counts["SKIP"],
                elapsed,
            )
        )
        failures = [(n, d) for s, n, d in self.rows if s == "FAIL"]
        if failures:
            print("-" * 78)
            print("失败明细（%d）：" % len(failures))
            for i, (name, detail) in enumerate(failures, 1):
                print("\n[%d] %s\n%s" % (i, name, detail.rstrip()))
        skips = [(n, d) for s, n, d in self.rows if s == "SKIP"]
        if skips:
            print("-" * 78)
            print("跳过明细（%d）：" % len(skips))
            for name, detail in skips:
                print("  - %s：%s" % (name, detail.splitlines()[0] if detail else ""))
        print("=" * 78)
        return 0 if counts["FAIL"] == 0 else 1

    def dump_json(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "title": self.title,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "elapsed_seconds": round(time.time() - self.started, 1),
            "counts": self.counts,
            "rows": [
                {"status": s, "name": n, "detail": d} for s, n, d in self.rows
            ],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 小工具
def setup_stdout():
    """Windows 控制台/管道下保证中文输出不炸。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def fixture(name: str) -> Path:
    p = FIXTURES / name
    if not p.exists():
        raise FileNotFoundError(
            "夹具缺失：%s —— 先运行 `py tests/make_fixtures.py`" % p
        )
    return p


def short_json(payload, limit: int = 1500) -> str:
    try:
        text = json.dumps(payload, ensure_ascii=False)
    except Exception:
        text = repr(payload)
    return text if len(text) <= limit else text[:limit] + "...(truncated)"


def resp_detail(resp: Resp, limit: int = 1500) -> str:
    """失败时打印响应头 + 响应体（截断）。"""
    body = resp.text
    if len(body) > limit:
        body = body[:limit] + "...(truncated)"
    return "HTTP %s %s\nContent-Type: %s\nContent-Disposition: %s\nBody:\n%s" % (
        resp.status,
        resp.url,
        resp.header("content-type") or "-",
        resp.header("content-disposition") or "-",
        body,
    )


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def artifact_path(filename: str) -> Path:
    d = TESTS_DIR / ".artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d / filename
