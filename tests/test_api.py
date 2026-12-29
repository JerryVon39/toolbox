#!/usr/bin/env python
"""Toolbox API 冒烟测试（纯 stdlib urllib，不依赖 pytest）。

按 docs/API.md + docs/TOOLS.md 契约逐项验证：
  * 基础 GET 接口（health / capabilities / models / history / formats / languages）
  * 23 个工具中所有可本地执行的接口（用 tests/fixtures 夹具）
  * /api/files/* 文件服务（inline / attachment / 内容长度 / 目录穿越）
  * 旧下载链接兼容（/api/doc|ffmpeg|media/download/<name>）
  * 历史记录写入、单条删除、清空
  * 错误分支（缺文件 / 错误格式 / 非法参数 / 404 / 405）
  * Whisper 转写异步轮询（2s wav + base 模型）

用法：
    py tests/make_fixtures.py                 # 首次先造夹具
    py tests/test_api.py                      # 自动在 5099 启动测试服务
    py tests/test_api.py --port 5098          # 换端口
    py tests/test_api.py --base http://127.0.0.1:5000   # 复用 Lead 的服务
    $env:TEST_BASE="http://127.0.0.1:5000"; py tests/test_api.py

退出码：0 = 无 FAIL；1 = 有 FAIL；2 = 基础设施错误（服务起不来/夹具缺失）。
"""

from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import time
import urllib.parse
import wave
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _harness as H  # noqa: E402

try:  # 版本号以 toolbox/config.py 为准，避免升级时测试硬编码
    from toolbox import config as _config

    EXPECTED_VERSION = _config.VERSION
except Exception:  # pragma: no cover - 极端环境下退回默认值
    EXPECTED_VERSION = "2.1.0"

# ------------------------------------------------------------------ 契约常量
EXPECTED_MODELS = {"tiny", "base", "small", "medium", "large-v3", "turbo"}
ALLOWED_FILE_KINDS = {"audio", "video", "image", "document", "archive", "text", "other"}
ALLOWED_CATEGORIES = {"transcriptions", "conversions", "documents", "media"}
ALLOWED_PREVIEW_TYPES = {"image", "audio", "video", "pdf", "text", "none"}

TOOL_NAMES = {
    "transcribe": "语音识别",
    "convert": "格式转换",
    "audio-trim": "音频裁剪",
    "pitch-speed": "变速变调",
    "video-gif": "视频转 GIF",
    "extract-frames": "视频截帧",
    "burn-subtitles": "字幕烧录",
    "subtitle-convert": "字幕格式转换",
    "doc-convert": "文档转换",
    "ocr": "图片转文字",
    "pdf-merge": "PDF 合并",
    "pdf-split": "PDF 拆分",
    "pdf-pages": "PDF 页面管理",
    "pdf-extract": "提取文本",
    "pdf-compress": "PDF 压缩",
    "image-convert": "图片格式转换",
    "image-resize": "图片缩放",
    "image-to-pdf": "图片转 PDF",
    "text-encoding": "编码转换",
    "csv-to-json": "CSV 转 JSON",
    "json-to-csv": "JSON 转 CSV",
    "qrcode": "二维码",
    "checksum": "文件校验",
    "markdown": "Markdown 预览",
}


# ------------------------------------------------------------------ 小工具
def tool_fields(tool_id: str, **extra) -> dict:
    fields = {"tool": tool_id, "tool_name": TOOL_NAMES.get(tool_id, tool_id)}
    fields.update({k: v for k, v in extra.items()})
    return fields


def load_meta() -> dict:
    path = H.FIXTURES / "_meta.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def fixture(name: str) -> Path:
    return H.fixture(name)


def jdata(resp: H.Resp, name: str, statuses=(200,)) -> dict:
    """断言成功响应：HTTP 200 + JSON 信封 {ok:true, data:{}}。"""
    if resp.status not in statuses:
        raise AssertionError(
            "%s：期望 HTTP %s，实际 %s\n%s"
            % (name, "/".join(str(s) for s in statuses), resp.status, H.resp_detail(resp))
        )
    if "application/json" not in resp.header("content-type").lower():
        raise AssertionError(
            "%s：Content-Type 不是 JSON（%s）\n%s"
            % (name, resp.header("content-type") or "-", H.resp_detail(resp))
        )
    payload = resp.json()
    if not isinstance(payload, dict):
        raise AssertionError("%s：响应不是 JSON 对象\n%s" % (name, H.resp_detail(resp)))
    if payload.get("ok") is not True:
        raise AssertionError("%s：响应信封 ok != true\n%s" % (name, H.resp_detail(resp)))
    data = payload.get("data")
    if not isinstance(data, dict):
        raise AssertionError("%s：响应缺少 data 对象\n%s" % (name, H.resp_detail(resp)))
    return data


def jerr(resp: H.Resp, name: str, allowed=(400,), require_cjk: bool = True) -> dict:
    """断言失败响应：指定 4xx/5xx + JSON 信封 {ok:false,error}。"""
    if resp.status not in allowed:
        raise AssertionError(
            "%s：期望 HTTP %s，实际 %s\n%s"
            % (name, "/".join(str(s) for s in allowed), resp.status, H.resp_detail(resp))
        )
    if "application/json" not in resp.header("content-type").lower():
        raise AssertionError(
            "%s：错误响应不是 JSON（Content-Type=%s），禁止 HTML 错误页\n%s"
            % (name, resp.header("content-type") or "-", H.resp_detail(resp))
        )
    payload = resp.json()
    if not isinstance(payload, dict):
        raise AssertionError("%s：错误响应不是 JSON 对象\n%s" % (name, H.resp_detail(resp)))
    if payload.get("ok") is not False:
        raise AssertionError("%s：错误响应 ok 必须为 false\n%s" % (name, H.resp_detail(resp)))
    error = payload.get("error")
    if not isinstance(error, str) or not error.strip():
        raise AssertionError("%s：错误响应缺少可展示的 error 文案\n%s" % (name, H.resp_detail(resp)))
    if require_cjk and not H.has_cjk(error):
        raise AssertionError(
            "%s：error 必须是中文句子（发生了什么+怎么办），实际 %r" % (name, error)
        )
    code = payload.get("code")
    if code is not None and not isinstance(code, str):
        raise AssertionError("%s：code 必须是字符串\n%s" % (name, H.resp_detail(resp)))
    return payload


def expect_meta(data: dict, name: str, labels_contain: tuple = ()) -> list:
    meta = data.get("meta")
    if not isinstance(meta, list) or not meta:
        raise AssertionError("%s：data.meta 缺失或不是非空数组（%r）" % (name, data.get("meta")))
    labels = []
    for item in meta:
        if not isinstance(item, dict):
            raise AssertionError("%s：meta 项不是对象：%r" % (name, item))
        if "label" not in item or "value" not in item:
            raise AssertionError("%s：meta 项缺少 label/value：%r" % (name, item))
        if not isinstance(item["label"], str) or not item["label"]:
            raise AssertionError("%s：meta label 为空：%r" % (name, item))
        labels.append(item["label"])
    for needle in labels_contain:
        if not any(needle in label for label in labels):
            raise AssertionError(
                "%s：meta 缺少含 %r 的项，实际 %r" % (name, needle, labels)
            )
    return labels


def meta_map(data: dict, name: str) -> dict:
    """把 data.meta 转成 {label: value}，并校验结构。"""
    meta = data.get("meta")
    if not isinstance(meta, list) or not meta:
        raise AssertionError("%s：data.meta 缺失或不是非空数组（%r）" % (name, data.get("meta")))
    mapped = {}
    for item in meta:
        if not isinstance(item, dict) or "label" not in item or "value" not in item:
            raise AssertionError("%s：meta 项需含 label/value：%r" % (name, item))
        if not isinstance(item["label"], str) or not item["label"]:
            raise AssertionError("%s：meta label 为空：%r" % (name, item))
        mapped[item["label"]] = item["value"]
    return mapped


def meta_value(data: dict, name: str, needle: str) -> str:
    """取 meta 中 label 含 needle 的 value（如「页数」→「4」）。"""
    mapped = meta_map(data, name)
    for label, value in mapped.items():
        if needle in label:
            return str(value)
    raise AssertionError("%s：meta 缺少含 %r 的项，实际 %r" % (name, needle, list(mapped)))


def digits_of(value: str) -> int | None:
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits) if digits else None


def validate_file_entry(entry, name: str, expect_category: str | None = None):
    if not isinstance(entry, dict):
        raise AssertionError("%s：files[] 项不是对象：%r" % (name, entry))
    for key in ("name", "url", "inline_url", "size_bytes", "mime", "kind", "category"):
        if key not in entry:
            raise AssertionError(
                "%s：files[] 缺少字段 %r：%s" % (name, key, H.short_json(entry))
            )
    filename = entry["name"]
    if not isinstance(filename, str) or not filename:
        raise AssertionError("%s：files[].name 非法：%r" % (name, filename))
    if "/" in filename or "\\" in filename or ".." in filename:
        raise AssertionError("%s：files[].name 含路径字符：%r" % (name, filename))
    category = entry["category"]
    if category not in ALLOWED_CATEGORIES:
        raise AssertionError("%s：files[].category 非法：%r" % (name, category))
    if expect_category and category != expect_category:
        raise AssertionError(
            "%s：files[].category 期望 %r，实际 %r" % (name, expect_category, category)
        )
    kind = entry["kind"]
    if kind not in ALLOWED_FILE_KINDS:
        raise AssertionError("%s：files[].kind 非法：%r" % (name, kind))
    mime = entry["mime"]
    if not isinstance(mime, str) or "/" not in mime:
        raise AssertionError("%s：files[].mime 非法：%r" % (name, mime))
    size = entry["size_bytes"]
    if not isinstance(size, int) or size < 0:
        raise AssertionError("%s：files[].size_bytes 非法：%r" % (name, size))
    url = entry["url"]
    inline_url = entry["inline_url"]
    prefix = "/api/files/%s/" % category
    if not (isinstance(url, str) and url.startswith(prefix)):
        raise AssertionError("%s：files[].url 应指向 %s*，实际 %r" % (name, prefix, url))
    if "download=1" not in url:
        raise AssertionError("%s：files[].url 必须带 ?download=1，实际 %r" % (name, url))
    if not (isinstance(inline_url, str) and inline_url.startswith(prefix)):
        raise AssertionError(
            "%s：files[].inline_url 应指向 %s*，实际 %r" % (name, prefix, inline_url)
        )
    if "?" in inline_url:
        raise AssertionError("%s：files[].inline_url 不应带查询串，实际 %r" % (name, inline_url))
    return entry


def download_and_check(ctx, entry: dict, name: str) -> tuple[H.Resp, H.Resp]:
    """验证 inline 与 ?download=1 两种下载：状态码 / Content-Disposition / 长度 / MIME。"""
    inline = H.http("GET", entry["inline_url"], base=ctx.base, timeout=120)
    if inline.status != 200:
        raise AssertionError(
            "%s：inline 下载失败（%s）\n%s"
            % (name, entry["inline_url"], H.resp_detail(inline))
        )
    disposition = inline.header("content-disposition").lower()
    if not disposition.startswith("inline"):
        raise AssertionError(
            "%s：inline 下载 Content-Disposition 应以 inline 开头，实际 %r"
            % (name, inline.header("content-disposition") or "-")
        )
    if len(inline.body) != entry["size_bytes"]:
        raise AssertionError(
            "%s：size_bytes=%s 与实际响应 %d 字节不一致"
            % (name, entry["size_bytes"], len(inline.body))
        )
    main_mime = inline.header("content-type").split(";")[0].strip().lower()
    if main_mime.split("/")[0] != str(entry["mime"]).split("/")[0]:
        raise AssertionError(
            "%s：响应 Content-Type %r 与 files[].mime %r 大类不一致"
            % (name, main_mime, entry["mime"])
        )

    download = H.http("GET", entry["url"], base=ctx.base, timeout=120)
    if download.status != 200:
        raise AssertionError(
            "%s：?download=1 下载失败（%s）\n%s"
            % (name, entry["url"], H.resp_detail(download))
        )
    disposition = download.header("content-disposition").lower()
    if not disposition.startswith("attachment"):
        raise AssertionError(
            "%s：?download=1 的 Content-Disposition 应为 attachment，实际 %r"
            % (name, download.header("content-disposition") or "-")
        )
    if "filename" not in disposition:
        raise AssertionError("%s：attachment 响应缺少 filename" % name)
    if len(download.body) != entry["size_bytes"]:
        raise AssertionError(
            "%s：下载内容 %d 字节 != size_bytes %s"
            % (name, len(download.body), entry["size_bytes"])
        )
    return inline, download


def expect_file_result(
    ctx,
    name: str,
    data: dict,
    category: str = "documents",
    data_kind: str = "file",
    preview: str | None = None,
    min_files: int = 1,
) -> tuple[list, H.Resp]:
    if data.get("kind") != data_kind:
        raise AssertionError(
            "%s：data.kind 期望 %r，实际 %r；data=%s"
            % (name, data_kind, data.get("kind"), H.short_json(data))
        )
    files = data.get("files")
    if not isinstance(files, list) or len(files) < min_files:
        raise AssertionError(
            "%s：data.files 至少需要 %d 个，实际 %r" % (name, min_files, files)
        )
    for entry in files:
        validate_file_entry(entry, name, expect_category=category)
    if preview is not None:
        preview_obj = data.get("preview")
        if not isinstance(preview_obj, dict):
            raise AssertionError("%s：data.preview 缺失（期望 type=%s）" % (name, preview))
        if preview_obj.get("type") != preview:
            raise AssertionError(
                "%s：preview.type 期望 %r，实际 %r"
                % (name, preview, preview_obj.get("type"))
            )
        if preview not in ALLOWED_PREVIEW_TYPES:
            raise AssertionError("%s：非法 preview.type %r" % (name, preview))
        if not isinstance(preview_obj.get("url"), str) or not preview_obj["url"]:
            raise AssertionError("%s：preview.url 缺失" % name)
    inline, _ = download_and_check(ctx, files[0], name)
    ctx.created.append(files[0])
    ctx.by_tool.setdefault(name, files[0])
    return files, inline


def expect_text_result(
    ctx,
    name: str,
    data: dict,
    must_contain: tuple = (),
    category: str = "documents",
    require_files: bool = True,
) -> tuple[str, list]:
    if data.get("kind") != "text":
        raise AssertionError(
            "%s：data.kind 期望 'text'，实际 %r；data=%s"
            % (name, data.get("kind"), H.short_json(data))
        )
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        raise AssertionError("%s：data.text 为空：%r" % (name, text))
    for needle in must_contain:
        if needle.lower() not in text.lower():
            raise AssertionError(
                "%s：data.text 未包含 %r，实际前 300 字：%r" % (name, needle, text[:300])
            )
    files = data.get("files") or []
    if require_files and not files:
        raise AssertionError("%s：文本结果应同时返回 files（txt 文件），实际为空" % name)
    for entry in files:
        validate_file_entry(entry, name, expect_category=category)
    if files:
        download_and_check(ctx, files[0], name)
        ctx.created.append(files[0])
        ctx.by_tool.setdefault(name, files[0])
    return text, files


def expect_fields_result(data: dict, name: str, labels_contain: tuple = ()) -> dict:
    if data.get("kind") != "fields":
        raise AssertionError(
            "%s：data.kind 期望 'fields'，实际 %r；data=%s"
            % (name, data.get("kind"), H.short_json(data))
        )
    fields = data.get("fields")
    if not isinstance(fields, list) or not fields:
        raise AssertionError("%s：data.fields 缺失或为空" % name)
    mapped = {}
    for item in fields:
        if not isinstance(item, dict) or "label" not in item or "value" not in item:
            raise AssertionError("%s：fields 项需含 label/value：%r" % (name, item))
        mapped[str(item["label"]).lower()] = str(item["value"])
    for needle in labels_contain:
        if not any(needle in label for label in mapped):
            raise AssertionError(
                "%s：fields 缺少含 %r 的项，实际 %r" % (name, needle, list(mapped))
            )
    return mapped


def find_value(mapped: dict, needle: str) -> str:
    for label, value in mapped.items():
        if needle.lower() in label:
            return value
    raise AssertionError("fields 中找不到含 %r 的项：%r" % (needle, list(mapped)))


def pil_open(body: bytes, name: str):
    try:
        from PIL import Image
    except Exception as exc:  # noqa: BLE001
        raise H.SkipTest("Pillow 不可用，跳过图片解码校验：%s" % exc)
    return Image.open(io.BytesIO(body))


def audio_duration(body: bytes) -> float | None:
    try:
        with wave.open(io.BytesIO(body), "rb") as wf:
            return wf.getnframes() / float(wf.getframerate())
    except Exception:
        return None


def parse_iso(value: str) -> dt.datetime:
    if not isinstance(value, str):
        raise AssertionError("created_at 不是字符串：%r" % (value,))
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise AssertionError("created_at 不是合法 ISO 时间：%r（%s）" % (value, exc))
    if parsed.tzinfo is None:
        raise AssertionError("created_at 缺少时区信息：%r" % (value,))
    return parsed


def validate_history_item(item: dict, name: str):
    for key in ("id", "tool", "tool_name", "title", "created_at", "files", "meta"):
        if key not in item:
            raise AssertionError("%s：历史项缺少字段 %r：%s" % (name, key, H.short_json(item)))
    for key in ("id", "tool", "tool_name", "title"):
        if not isinstance(item[key], str) or not item[key]:
            raise AssertionError("%s：历史项 %s 非空字符串，实际 %r" % (name, key, item[key]))
    parse_iso(item["created_at"])
    if not isinstance(item["files"], list):
        raise AssertionError("%s：历史项 files 应是数组" % name)
    for entry in item["files"]:
        validate_file_entry(entry, name)
    if not isinstance(item["meta"], list):
        raise AssertionError("%s：历史项 meta 应是数组" % name)
    if item.get("preview_type") is not None:
        if item["preview_type"] not in ALLOWED_PREVIEW_TYPES:
            raise AssertionError(
                "%s：历史项 preview_type 非法：%r" % (name, item["preview_type"])
            )


# ------------------------------------------------------------------ 上下文
class Ctx:
    def __init__(self, base: str, reporter: H.Reporter, args, data_dir: Path | None):
        self.data_dir = data_dir
        self.base = base
        self.rep = reporter
        self.args = args
        self.caps: dict = {}
        self.models: dict = {}
        self.meta: dict = load_meta()
        self.created: list = []
        self.by_tool: dict = {}
        self.history_total: int = 0
        self.ocr_languages: list = []

    # -- HTTP 便捷方法
    def post(self, path, fields=None, files=None, timeout=180):
        return H.http(
            "POST", path, base=self.base, fields=fields, files=files, timeout=timeout
        )

    def post_json(self, path, payload, timeout=180):
        return H.http("POST", path, base=self.base, json_body=payload, timeout=timeout)

    def get(self, path, timeout=120):
        return H.http("GET", path, base=self.base, timeout=timeout)

    def delete(self, path, timeout=60):
        return H.http("DELETE", path, base=self.base, timeout=timeout)


# ================================================================== 基础接口
def check_health(ctx: Ctx):
    data = jdata(ctx.get("/api/health"), "/api/health")
    if data.get("status") != "up":
        raise AssertionError("health.status 期望 'up'，实际 %r" % data.get("status"))
    if data.get("version") != EXPECTED_VERSION:
        raise AssertionError(
            "health.version 期望 %r，实际 %r" % (EXPECTED_VERSION, data.get("version"))
        )
    uptime = data.get("uptime_seconds")
    if not isinstance(uptime, (int, float)) or uptime < 0:
        raise AssertionError("health.uptime_seconds 非法：%r" % (uptime,))


def check_capabilities(ctx: Ctx):
    data = jdata(ctx.get("/api/capabilities"), "/api/capabilities")
    engines = data.get("engines")
    if not isinstance(engines, list):
        raise AssertionError("capabilities.engines 不是数组")
    ids = [e.get("id") for e in engines if isinstance(e, dict)]
    if len(ids) != 5 or set(ids) != {"whisper", "ffmpeg", "ffprobe", "pandoc", "tesseract"}:
        raise AssertionError("capabilities.engines 应含五个本机引擎，实际 %r" % ids)
    for engine in engines:
        for key in ("id", "name", "available", "version", "detail", "hint"):
            if key not in engine:
                raise AssertionError("capabilities.engines[] 缺少字段 %r：%r" % (key, engine))
        if not isinstance(engine["available"], bool):
            raise AssertionError("engine.available 不是 bool：%r" % (engine,))
        if not isinstance(engine["version"], str):
            raise AssertionError("engine.version 不是字符串：%r" % (engine,))
        if not isinstance(engine["hint"], str):
            raise AssertionError("engine.hint 不是字符串：%r" % (engine,))
    whisper = data.get("whisper")
    if not isinstance(whisper, dict):
        raise AssertionError("capabilities.whisper 缺失")
    if not isinstance(whisper.get("package_available"), bool):
        raise AssertionError("capabilities.whisper.package_available 不是 bool")
    if whisper.get("current_model") is not None and not isinstance(
        whisper["current_model"], str
    ):
        raise AssertionError("capabilities.whisper.current_model 应为 null 或字符串")
    if not isinstance(whisper.get("models"), list):
        raise AssertionError("capabilities.whisper.models 不是数组")
    app = data.get("app")
    if not isinstance(app, dict):
        raise AssertionError("capabilities.app 缺失")
    if app.get("version") != EXPECTED_VERSION:
        raise AssertionError(
            "capabilities.app.version 期望 %r，实际 %r"
            % (EXPECTED_VERSION, app.get("version"))
        )
    ctx.caps = data


def check_models(ctx: Ctx):
    data = jdata(ctx.get("/api/models"), "/api/models")
    models = data.get("models")
    if not isinstance(models, list):
        raise AssertionError("models.models 不是数组")
    names = {m.get("name") for m in models if isinstance(m, dict)}
    if names != EXPECTED_MODELS:
        raise AssertionError(
            "models 名称集合不符：期望 %r，实际 %r" % (sorted(EXPECTED_MODELS), sorted(names))
        )
    for model in models:
        for key in ("name", "cached", "size_mb"):
            if key not in model:
                raise AssertionError("models[] 缺少字段 %r：%r" % (key, model))
        if not isinstance(model["cached"], bool):
            raise AssertionError("models[].cached 不是 bool：%r" % model)
        if not isinstance(model["size_mb"], (int, float)) or model["size_mb"] <= 0:
            raise AssertionError("models[].size_mb 非法：%r" % model)
    current = data.get("current")
    if current is not None and current not in EXPECTED_MODELS:
        raise AssertionError("models.current 非法：%r" % (current,))
    ctx.models = data


def check_model_switch(ctx: Ctx):
    if _engine_status(ctx, "whisper").get("available") is False:
        raise H.SkipTest("当前环境缺少 Whisper 运行库")
    models = ctx.models.get("models") or []
    base = next((m for m in models if m.get("name") == "base"), None)
    if not base:
        raise H.SkipTest("/api/models 未返回 base 模型，无法测试切换")
    if not base.get("cached"):
        raise H.SkipTest("base 模型未缓存（离线环境不下载 139MB）")
    data = jdata(ctx.post_json("/api/model", {"model": "base"}, timeout=300), "POST /api/model")
    if data.get("model") != "base":
        raise AssertionError("POST /api/model 返回 model != 'base'：%r" % data)
    if data.get("cached") is not True:
        raise AssertionError("POST /api/model 返回 cached != true：%r" % data)
    seconds = data.get("load_seconds")
    if not isinstance(seconds, (int, float)) or seconds < 0:
        raise AssertionError("POST /api/model 返回 load_seconds 非法：%r" % (seconds,))
    data2 = jdata(ctx.get("/api/models"), "/api/models（切换后）")
    if data2.get("current") != "base":
        raise AssertionError(
            "切换后 models.current 期望 'base'，实际 %r" % (data2.get("current"),)
        )


def check_history_initial(ctx: Ctx):
    data = jdata(ctx.get("/api/history?limit=5"), "/api/history")
    items = data.get("items")
    total = data.get("total")
    if not isinstance(items, list):
        raise AssertionError("history.items 不是数组")
    if not isinstance(total, int) or total < 0:
        raise AssertionError("history.total 非法：%r" % (total,))
    if total < len(items):
        raise AssertionError("history.total(%r) < len(items)(%r)" % (total, len(items)))
    for item in items:
        validate_history_item(item, "/api/history")
    ctx.history_total = total


def check_ffmpeg_formats(ctx: Ctx):
    data = jdata(ctx.get("/api/ffmpeg/formats"), "/api/ffmpeg/formats")
    audio = data.get("audio")
    video = data.get("video")
    if not isinstance(audio, list) or not audio:
        raise AssertionError("ffmpeg.formats.audio 缺失或为空")
    if not isinstance(video, list) or not video:
        raise AssertionError("ffmpeg.formats.video 缺失或为空")
    if "mp3" not in [str(x).lower() for x in audio]:
        raise AssertionError("ffmpeg.formats.audio 缺少 mp3：%r" % (audio,))
    if "mp4" not in [str(x).lower() for x in video]:
        raise AssertionError("ffmpeg.formats.video 缺少 mp4：%r" % (video,))


def check_doc_formats(ctx: Ctx):
    data = jdata(ctx.get("/api/doc/formats"), "/api/doc/formats")
    inputs = data.get("input_formats")
    outputs = data.get("output_formats")
    if not isinstance(inputs, list) or not inputs:
        raise AssertionError("doc.formats.input_formats 缺失或为空")
    if not isinstance(outputs, list) or not outputs:
        raise AssertionError("doc.formats.output_formats 缺失或为空")
    out_lower = [str(x).lower() for x in outputs]
    if "docx" not in out_lower:
        raise AssertionError("doc.formats.output_formats 缺少 docx：%r" % (outputs,))
    in_lower = [str(x).lower() for x in inputs]
    if not ({"docx", "md", "markdown"} & set(in_lower)):
        raise AssertionError("doc.formats.input_formats 缺少 docx/md：%r" % (inputs,))


def check_ocr_languages(ctx: Ctx):
    data = jdata(ctx.get("/api/ocr/languages"), "/api/ocr/languages")
    languages = data.get("languages")
    if not isinstance(languages, list) or any(not isinstance(x, str) for x in languages):
        raise AssertionError("ocr.languages 应为实际检测到的语言列表")
    if not _engine_status(ctx, "tesseract").get("available") and languages:
        raise AssertionError("未安装 Tesseract 时不应报告已安装的语言")
    ctx.ocr_languages = languages


def check_removed_chat_routes(ctx: Ctx):
    jerr(ctx.get("/api/claude/status"), "已移除的助手状态", allowed=(404,))
    jerr(ctx.post_json("/api/claude/chat", {"message": "test"}), "已移除的助手接口", allowed=(404,))


def check_index_page(ctx: Ctx):
    resp = ctx.get("/")
    if resp.status != 200:
        raise AssertionError("GET / 期望 200，实际 %s\n%s" % (resp.status, H.resp_detail(resp)))
    content_type = resp.header("content-type").lower()
    if "text/html" not in content_type:
        raise AssertionError("GET / Content-Type 应为 text/html，实际 %r" % content_type)
    text = resp.text
    if "<html" not in text.lower():
        raise AssertionError("GET / 未返回 HTML 页面")
    if "工具箱" not in text and "toolbox" not in text.lower():
        raise AssertionError("GET / 页面内容缺少应用标识")


# ================================================================== 23 个工具
def check_convert(ctx: Ctx):
    resp = ctx.post(
        "/api/ffmpeg/convert",
        fields=tool_fields("convert", format="mp3"),
        files=[H.file_part("file", fixture("sample.wav"))],
        timeout=240,
    )
    data = jdata(resp, "ffmpeg/convert wav→mp3")
    files, _ = expect_file_result(
        ctx, "convert", data, category="conversions", preview="audio"
    )
    first = files[0]
    if not first["name"].lower().endswith(".mp3"):
        raise AssertionError("转换输出扩展名应为 .mp3，实际 %r" % first["name"])
    if first["mime"] != "audio/mpeg":
        raise AssertionError("mp3 输出 mime 应为 audio/mpeg，实际 %r" % first["mime"])


def check_conversion_job(ctx: Ctx):
    route = "/api/ffmpeg/convert/jobs"
    response = ctx.post(
        route, fields=tool_fields("convert", format="mkv"),
        files=[H.file_part("file", fixture("sample.mp4"))],
    )
    assert response.status == 202, H.resp_detail(response)
    task_id = response.json()["data"]["task_id"]
    path = f"{route}/{task_id}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        task = jdata(ctx.get(path), "转换任务")
        if task["status"] in ("done", "cancelled", "error"):
            break
        time.sleep(0.15)
    assert task["status"] == "done" and task["progress"] == 1, task
    _, output = expect_file_result(ctx, "后台视频转码", task["result"], category="conversions")
    assert output.body.startswith(b"\x1a\x45\xdf\xa3")
    assert jdata(ctx.delete(path), "完成后请求取消")["status"] == "done"
    assert jdata(ctx.get(path), "再次查询已完成的任务")["result"] == task["result"]
    assert jerr(ctx.get(f"/api/transcribe/{task_id}"), "转换与转写任务隔离", allowed=(404,))["code"] == "task_not_found"


def _assert_audio_frequency(ffmpeg: str, path: Path, index: int, expected: int):
    pcm = H.background_run([
        ffmpeg, "-v", "error", "-i", str(path), "-map", f"0:a:{index}",
        "-ss", "0.15", "-t", "0.4", "-ac", "1", "-ar", "8000", "-f", "s16le", "pipe:1",
    ], check=True, capture_output=True, timeout=10)
    samples = [sample for (sample,) in struct.iter_unpack("<h", pcm.stdout)]
    assert len(samples) >= 2500, (path.name, index)
    crossings = sum(left < 0 <= right for left, right in zip(samples, samples[1:]))
    frequency = crossings * 8000 / (len(samples) - 1)
    assert abs(frequency - expected) < 20, (path.name, index, frequency)


def check_convert_multi_audio(ctx: Ctx):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise H.SkipTest("测试环境缺少 ffmpeg 或 ffprobe")
    with tempfile.TemporaryDirectory(prefix="toolbox-qa-multi-audio-") as tmp:
        root = Path(tmp)
        for index in (1, 2):
            (root / f"sub{index}.srt").write_text(
                f"1\n00:00:00,000 --> 00:00:00,800\nCaption track {index}\n", encoding="utf-8",
            )
        (root / "qa-font.ttf").write_bytes(b"Toolbox fixture for opaque font attachment copying.")
        H.background_run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=96x64:d=1",
            "-f", "lavfi", "-i", "sine=f=440:d=1", "-f", "lavfi", "-i", "sine=f=660:d=1",
            "-i", "sub1.srt", "-i", "sub2.srt",
            "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s", "-map", "4:s",
            "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn",
            "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=jpn",
            "-disposition:s:0", "0", "-disposition:s:1", "default",
            "-c:v", "libx264", "-c:a", "aac", "-c:s", "srt",
            "-attach", "qa-font.ttf", "-metadata:s:t:0", "mimetype=application/x-truetype-font", "source.mkv",
        ], cwd=root, check=True, capture_output=True, timeout=30)

        for target in ("mkv", "mp4", "mov", "webm", "avi", "wmv"):
            resp = ctx.post(
                "/api/ffmpeg/convert", fields=tool_fields("convert", format=target),
                files=[H.file_part("file", root / "source.mkv")], timeout=60,
            )
            data = jdata(resp, f"多音轨转 {target}")
            _, inline = expect_file_result(ctx, f"多音轨转 {target}", data, category="conversions")
            converted = root / f"converted.{target}"
            converted.write_bytes(inline.body)
            probe = H.background_run([
                ffprobe, "-v", "error", "-show_entries",
                "stream=codec_type:stream_tags=language,filename,mimetype:stream_disposition=default",
                "-of", "json", str(converted),
            ], check=True, capture_output=True, timeout=10)
            streams = json.loads(probe.stdout)["streams"]
            audio = [stream for stream in streams if stream["codec_type"] == "audio"]
            assert len(audio) == 2, (target, streams)
            assert any(stream["codec_type"] == "video" for stream in streams), target
            subtitles = [stream for stream in streams if stream["codec_type"] == "subtitle"]
            if target in {"mkv", "mp4", "mov", "webm"}:
                assert [stream["tags"]["language"] for stream in subtitles] == ["eng", "jpn"], target
                assert [stream["disposition"]["default"] for stream in subtitles] == [0, 1], target
                for index in range(2):
                    content = H.background_output([
                        ffmpeg, "-v", "error", "-i", str(converted), "-map", f"0:s:{index}",
                        "-c:s", "srt", "-f", "srt", "pipe:1",
                    ], timeout=10)
                    assert f"Caption track {index + 1}".encode() in content, (target, index)
            else:
                assert not subtitles and any("2 条" in warning for warning in data["warnings"]), target
            attachments = [stream for stream in streams if stream["codec_type"] == "attachment"]
            if target == "mkv":
                assert len(attachments) == 1, attachments
                assert attachments[0]["tags"]["filename"] == "qa-font.ttf"
                assert attachments[0]["tags"]["mimetype"] == "application/x-truetype-font"
                H.background_run([
                    ffmpeg, "-v", "error", "-dump_attachment:t:0", "exported.ttf", "-i", str(converted),
                    "-map", "0:v:0", "-f", "null", "-",
                ], cwd=root, check=True, capture_output=True, timeout=10)
                assert (root / "exported.ttf").read_bytes() == (root / "qa-font.ttf").read_bytes()
            else:
                assert not attachments and any("附件" in warning for warning in data["warnings"]), target
            if target in {"mkv", "mp4"}:
                assert [stream["tags"]["language"] for stream in audio] == ["eng", "jpn"], target
            for index, expected_frequency in enumerate((440, 660)):
                _assert_audio_frequency(ffmpeg, converted, index, expected_frequency)


def check_image_convert(ctx: Ctx):
    resp = ctx.post(
        "/api/image/convert",
        fields=tool_fields("image-convert", format="webp", quality="85"),
        files=[H.file_part("file", fixture("sample.png"))],
    )
    data = jdata(resp, "image/convert png→webp")
    files, inline = expect_file_result(
        ctx, "image-convert", data, preview="image"
    )
    first = files[0]
    if not first["name"].lower().endswith(".webp"):
        raise AssertionError("输出扩展名应为 .webp，实际 %r" % first["name"])
    if first["mime"] != "image/webp":
        raise AssertionError("输出 mime 应为 image/webp，实际 %r" % first["mime"])
    image = pil_open(inline.body, "image-convert")
    if (image.format or "").upper() != "WEBP":
        raise AssertionError("输出文件不是 WEBP：format=%r" % (image.format,))
    if image.size != (320, 200):
        raise AssertionError("转换后尺寸变化：%r" % (image.size,))


def check_image_gif_animation(ctx: Ctx):
    from PIL import Image

    source = io.BytesIO()
    with Image.new("RGBA", (32, 24), (255, 0, 0, 255)) as red, Image.new("RGBA", (32, 24), (0, 0, 255, 255)) as blue:
        red.paste((0, 0, 0, 0), (24, 0, 32, 24))
        blue.paste((0, 0, 0, 0), (0, 0, 8, 24))
        red.save(source, format="GIF", save_all=True, append_images=[blue], duration=[120, 230], loop=2, disposal=2)
    files = [("file", "two-frames.gif", source.getvalue(), "image/gif")]
    for tool, path, options, expected_size, expected_loop in (
        ("image-convert", "/api/image/convert", {"format": "gif"}, (32, 24), 2),
        ("image-convert", "/api/image/convert", {"format": "png"}, (32, 24), 3),
        ("image-convert", "/api/image/convert", {"format": "webp"}, (32, 24), 3),
        ("image-resize", "/api/image/resize", {"percent": "50"}, (16, 12), 2),
    ):
        result = ctx.post(path, fields=tool_fields(tool, **options), files=files)
        data = jdata(result, f"GIF 动画 {options}")
        _, inline = expect_file_result(ctx, f"GIF 动画 {options}", data, preview="image")
        with Image.open(io.BytesIO(inline.body)) as output:
            assert output.n_frames == 2 and output.size == expected_size, options
            assert output.info["loop"] == expected_loop, options
            for index, expected_duration in enumerate((120, 230)):
                output.seek(index)
                with output.convert("RGBA") as frame:
                    assert output.info["duration"] == expected_duration, (options, index)
                    rgba = frame.getpixel((frame.width // 2, frame.height // 2))
                    assert rgba[index * 2] > 220 and rgba[2 - index * 2] < 30, (options, index, rgba)
                    edge = frame.getpixel((frame.width - 1 if index == 0 else 0, frame.height // 2))
                    assert edge[3] == 0, (options, index, edge)
    unsupported = ctx.post("/api/image/convert", fields=tool_fields("image-convert", format="jpg"), files=files)
    assert jerr(unsupported, "拒绝将 GIF 动画保存为 JPEG")["code"] == "animation_format_required"


def check_resize_apng_and_animated_webp(ctx: Ctx):
    from PIL import Image

    for suffix, format_, poster in (("png", "PNG", False), ("apng", "PNG", True), ("webp", "WEBP", False)):
        with (
            Image.new("RGBA", (32, 24), (0, 255, 0, 255)) as cover,
            Image.new("RGBA", (32, 24), (255, 0, 0, 255)) as red,
            Image.new("RGBA", (32, 24), (0, 0, 255, 255)) as blue,
        ):
            red.paste((0, 0, 0, 0), (24, 0, 32, 24))
            blue.paste((0, 0, 0, 0), (0, 0, 8, 24))
            options = {"default_image": poster} if format_ == "PNG" else {"lossless": True, "kmin": 1, "kmax": 1}
            source = io.BytesIO()
            (cover if poster else red).save(
                source, format=format_, save_all=True, append_images=[red, blue] if poster else [blue],
                duration=[120, 230], loop=3, **options,
            )
        response = ctx.post(
            "/api/image/resize", fields=tool_fields("image-resize", percent="50"),
            files=[("file", f"animated.{suffix}", source.getvalue(), f"image/{suffix}")],
        )
        data = jdata(response, f"{suffix} 动图缩放")
        _, inline = expect_file_result(ctx, f"{suffix} 动图缩放", data, preview="image")
        with Image.open(io.BytesIO(inline.body)) as output:
            assert output.size == (16, 12) and output.format == format_, suffix
            assert output.n_frames == 2 + poster and output.info["loop"] == 3, suffix
            assert bool(output.info.get("default_image")) == poster, suffix
            if poster:
                assert output.convert("RGBA").getpixel((8, 6)) == (0, 255, 0, 255)
            for index, (duration, color) in enumerate(((120, (255, 0, 0, 255)), (230, (0, 0, 255, 255)))):
                output.seek(index + poster)
                with output.convert("RGBA") as frame:
                    assert output.info["duration"] == duration, (suffix, index)
                    assert frame.getpixel((8, 6)) == color, (suffix, index)
                    assert frame.getpixel((15 if index == 0 else 0, 6))[3] == 0, (suffix, index)

        files = [("file", f"animated.{suffix}", source.getvalue(), f"image/{suffix}")]
        targets = ("png",) if poster else ("png", "gif", "webp")
        for target in targets:
            response = ctx.post(
                "/api/image/convert", fields=tool_fields("image-convert", format=target), files=files,
            )
            label = f"{suffix} 动图转 {target}"
            _, inline = expect_file_result(ctx, label, jdata(response, label), preview="image")
            with Image.open(io.BytesIO(inline.body)) as output:
                assert output.size == (32, 24) and output.format == target.upper(), label
                assert output.n_frames == 2 + poster, label
                assert output.info["loop"] == (2 if target == "gif" else 3), label
                assert bool(output.info.get("default_image")) == poster, label
                if poster:
                    assert output.convert("RGBA").getpixel((16, 12)) == (0, 255, 0, 255), label
                for index, duration in enumerate((120, 230)):
                    output.seek(index + poster)
                    with output.convert("RGBA") as frame:
                        assert output.info["duration"] == duration, (label, index)
                        rgba = frame.getpixel((16, 12))
                        assert rgba[index * 2] > 220 and rgba[2 - index * 2] < 30, (label, index, rgba)
                        assert frame.getpixel((31 if index == 0 else 0, 12))[3] == 0, (label, index)
        target = "webp" if poster else "jpg"
        response = ctx.post(
            "/api/image/convert", fields=tool_fields("image-convert", format=target), files=files,
        )
        expected_error = "animation_cover_requires_png" if poster else "animation_format_required"
        assert jerr(response, f"拒绝丢失 {suffix} 动画内容")["code"] == expected_error


def check_image_alpha_to_jpeg(ctx: Ctx):
    resp = ctx.post(
        "/api/image/convert",
        fields=tool_fields("image-convert", format="jpg", quality="90"),
        files=[H.file_part("file", fixture("alpha.png"))],
    )
    data = jdata(resp, "image/convert 透明PNG→JPEG")
    files, inline = expect_file_result(ctx, "image-convert-alpha", data, preview="image")
    first = files[0]
    if not (first["name"].lower().endswith(".jpg") or first["name"].lower().endswith(".jpeg")):
        raise AssertionError("输出扩展名应为 .jpg/.jpeg，实际 %r" % first["name"])
    if first["mime"] != "image/jpeg":
        raise AssertionError("输出 mime 应为 image/jpeg，实际 %r" % first["mime"])
    image = pil_open(inline.body, "image-convert-alpha")
    if image.mode != "RGB":
        raise AssertionError("透明图转 JPEG 后 mode 应为 RGB，实际 %r" % (image.mode,))
    corner = image.getpixel((3, 3))
    if not all(channel >= 235 for channel in corner[:3]):
        raise AssertionError(
            "透明通道转 JPEG 应填白底，实际左上角像素 %r（API.md §7 缺陷 3）" % (corner,)
        )


def check_image_resize(ctx: Ctx):
    resp = ctx.post(
        "/api/image/resize",
        fields=tool_fields("image-resize", percent="50"),
        files=[H.file_part("file", fixture("sample.png"))],
    )
    data = jdata(resp, "image/resize 50%")
    files, inline = expect_file_result(ctx, "image-resize", data, preview="image")
    labels = expect_meta(data, "image-resize", ("尺寸",))
    image = pil_open(inline.body, "image-resize")
    if image.size != (160, 100):
        raise AssertionError(
            "320x200 缩放 50%% 应得 160x100，实际 %r（meta=%r）" % (image.size, labels)
        )
    first = files[0]
    if not first["name"].lower().endswith(".png"):
        raise AssertionError("缩放输出应保持 png，实际 %r" % first["name"])


def check_image_batch_archive(ctx: Ctx):
    originals = []
    outputs = []
    for name in ("alpha.png", "sample.png"):
        response = ctx.post(
            "/api/image/resize", fields=tool_fields("image-resize", percent="50"),
            files=[H.file_part("file", fixture(name))],
        )
        entries, inline = expect_file_result(ctx, "批量图片", jdata(response, "批量图片"))
        outputs.append({"name": entries[0]["name"], "source_name": "同名.png"})
        originals.append(inline.body)

    body = {"tool": "image-resize", "files": outputs}
    response = ctx.post_json("/api/image/batch-archive", body)
    data = jdata(response, "图片 ZIP")
    entries, inline = expect_file_result(ctx, "图片 ZIP", data, category="documents")
    assert entries[0]["name"].endswith(".zip")
    with zipfile.ZipFile(io.BytesIO(inline.body)) as archive:
        assert archive.namelist() == ["同名.png", "同名 (2).png"]
        assert [archive.read(name) for name in archive.namelist()] == originals

    missing = ctx.post_json("/api/image/batch-archive", {**body, "files": [{"name": "missing.png"}]})
    assert jerr(missing, "图片已被清理", allowed=(404,))["code"] == "archive_file_missing"
    wrong_type = ctx.post_json("/api/image/batch-archive", {**body, "files": [{"name": entries[0]["name"]}]})
    assert jerr(wrong_type, "只打包图片", allowed=(400,))["code"] == "invalid_archive_type"


def check_image_orientation_and_tiff(ctx: Ctx):
    from PIL import Image
    from pypdf import PdfReader

    jpeg = io.BytesIO()
    tiff = io.BytesIO()
    with Image.new("RGB", (40, 20), "red") as first, Image.new("RGB", (28, 16), "blue") as second:
        first.paste("white", (0, 0, 20, 20))
        exif = first.getexif()
        exif[274] = 6
        first.save(jpeg, format="JPEG", exif=exif)
        del exif[274]
        first.save(tiff, format="TIFF", save_all=True, append_images=[second])
    photo = ("file", "phone.jpg", jpeg.getvalue(), "image/jpeg")
    scan = ("file", "scan.tiff", tiff.getvalue(), "image/tiff")

    for tool, endpoint, options, expected_size in (
        ("image-convert", "convert", {"format": "png"}, (20, 40)),
        ("image-resize", "resize", {"percent": "50"}, (10, 20)),
    ):
        response = ctx.post(f"/api/image/{endpoint}", fields=tool_fields(tool, **options), files=[photo])
        _, output = expect_file_result(ctx, tool, jdata(response, tool))
        with pil_open(output.body, tool) as image:
            assert image.size == expected_size and image.getexif().get(274, 1) == 1
            assert image.getpixel((image.width // 2, 2))[1] > 220
            assert image.getpixel((image.width // 2, image.height - 3))[1] < 40

    for tool, endpoint, options, sizes in (
        ("image-convert", "convert", {"format": "tiff"}, [(40, 20), (28, 16)]),
        ("image-resize", "resize", {"percent": "50"}, [(20, 10), (14, 8)]),
    ):
        response = ctx.post(f"/api/image/{endpoint}", fields=tool_fields(tool, **options), files=[scan])
        _, output = expect_file_result(ctx, tool, jdata(response, tool))
        with pil_open(output.body, tool) as image:
            assert image.n_frames == 2
            for index, size in enumerate(sizes):
                image.seek(index)
                assert image.size == size and image.getpixel((size[0] - 2, 2))[index * 2] == 255

    response = ctx.post("/api/image/convert", fields=tool_fields("image-convert", format="png"), files=[scan])
    assert jerr(response, "拒绝舍弃 TIFF 页面")["code"] == "multipage_tiff_requires_tiff"
    response = ctx.post("/api/image/to-pdf", fields=tool_fields("image-to-pdf"), files=[scan, photo])
    _, output = expect_file_result(ctx, "图片转 PDF", jdata(response, "图片转 PDF"))
    reader = PdfReader(io.BytesIO(output.body))
    assert len(reader.pages) == 3
    images = [page.images[0].image for page in reader.pages]
    assert [image.size for image in images] == [(40, 20), (28, 16), (20, 40)]
    assert images[1].getpixel((5, 5))[2] > 230


def check_image_to_pdf(ctx: Ctx):
    resp = ctx.post(
        "/api/image/to-pdf",
        fields=tool_fields("image-to-pdf"),
        files=[
            H.file_part("file", fixture("sample.png")),
            H.file_part("file", fixture("sample.jpg")),
        ],
    )
    data = jdata(resp, "image/to-pdf 2 张")
    files, inline = expect_file_result(ctx, "image-to-pdf", data, preview="pdf")
    first = files[0]
    if not first["name"].lower().endswith(".pdf") or first["mime"] != "application/pdf":
        raise AssertionError("输出应为 PDF：%r" % first)
    if not inline.body.startswith(b"%PDF"):
        raise AssertionError("下载内容不是 PDF 文件头")
    count_value = meta_value(data, "image-to-pdf", "张数")
    if digits_of(count_value) != 2:
        raise AssertionError("image-to-pdf meta 张数应为 2，实际 %r" % count_value)


def check_qrcode(ctx: Ctx):
    text = "https://example.com/toolbox-qa?from=qrcode"
    data = jdata(
        ctx.post_json(
            "/api/tools/qrcode",
            tool_fields("qrcode", text=text),
            timeout=60,
        ),
        "tools/qrcode",
    )
    files, inline = expect_file_result(
        ctx, "qrcode", data, category="media", preview="image"
    )
    first = files[0]
    if not first["name"].lower().endswith(".png") or first["mime"] != "image/png":
        raise AssertionError("二维码输出应为 PNG：%r" % first)
    image = pil_open(inline.body, "qrcode")
    if (image.format or "").upper() != "PNG":
        raise AssertionError("二维码文件不是 PNG：%r" % (image.format,))


def check_checksum(ctx: Ctx):
    content = fixture("sample.txt").read_bytes()
    data = jdata(
        ctx.post(
            "/api/tools/checksum",
            fields=tool_fields("checksum"),
            files=[H.file_part("file", fixture("sample.txt"))],
        ),
        "tools/checksum",
    )
    mapped = expect_fields_result(data, "checksum", ("md5", "sha256"))
    md5 = find_value(mapped, "md5").lower()
    sha256 = find_value(mapped, "sha256").lower()
    if md5 != hashlib.md5(content).hexdigest():
        raise AssertionError(
            "MD5 不匹配：期望 %s，实际 %s" % (hashlib.md5(content).hexdigest(), md5)
        )
    if sha256 != hashlib.sha256(content).hexdigest():
        raise AssertionError(
            "SHA256 不匹配：期望 %s，实际 %s"
            % (hashlib.sha256(content).hexdigest(), sha256)
        )
    if "filename" not in mapped and not any("文件名" in k for k in mapped):
        raise AssertionError("checksum fields 缺少文件名项：%r" % list(mapped))


def check_markdown(ctx: Ctx):
    markdown_text = "# 标题\n\n这是一段 **加粗** 文字。\n\n- 第一项\n- 第二项\n"
    data = jdata(
        ctx.post_json(
            "/api/tools/markdown-preview",
            tool_fields("markdown", text=markdown_text),
            timeout=60,
        ),
        "tools/markdown-preview",
    )
    if data.get("kind") != "html":
        raise AssertionError("markdown.data.kind 期望 'html'，实际 %r" % data.get("kind"))
    html = data.get("html")
    if not isinstance(html, str) or not html.strip():
        raise AssertionError("markdown.data.html 为空")
    for fragment in ("<h1", "<strong", "<li"):
        if fragment not in html.lower():
            raise AssertionError("渲染 HTML 缺少 %r：%r" % (fragment, html[:300]))


def check_pdf_merge(ctx: Ctx):
    resp = ctx.post(
        "/api/pdf/merge",
        fields=tool_fields("pdf-merge"),
        files=[
            H.file_part("files", fixture("text.pdf")),
            H.file_part("files", fixture("multi.pdf")),
        ],
    )
    data = jdata(resp, "pdf/merge")
    files, inline = expect_file_result(ctx, "pdf-merge", data, preview="pdf")
    first = files[0]
    if first["mime"] != "application/pdf" or not inline.body.startswith(b"%PDF"):
        raise AssertionError("合并输出不是 PDF：%r" % first)
    pages_value = meta_value(data, "pdf-merge", "页数")
    if digits_of(pages_value) != 4:
        raise AssertionError("合并后页数应为 4（1+3），meta 实际 %r" % pages_value)


def check_pdf_document_structure(ctx: Ctx):
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, RectangleObject, TextStringObject

    def make_pdf(label):
        writer = PdfWriter()
        for _ in range(3):
            writer.add_blank_page(width=150, height=200)
        writer.add_outline_item(title=label, page_number=2)
        link = writer.add_annotation(1, Link(rect=(10, 10, 30, 30), target_page_index=2))
        link["/Dest"][0] = writer.pages[2].indirect_reference
        widget = writer.add_annotation(1, DictionaryObject({
            NameObject("/Subtype"): NameObject("/Widget"),
            NameObject("/FT"): NameObject("/Tx"),
            NameObject("/T"): TextStringObject("Name"),
            NameObject("/V"): TextStringObject(label),
            NameObject("/Rect"): RectangleObject((40, 40, 90, 60)),
        }))
        writer.root_object[NameObject("/AcroForm")] = DictionaryObject({
            NameObject("/Fields"): ArrayObject([widget.indirect_reference]),
        })
        writer.add_attachment("notes.txt", label.encode())
        stream = io.BytesIO()
        writer.write(stream)
        return stream.getvalue()

    def assert_page_link(reader, source, target):
        links = [annotation.get_object() for annotation in reader.pages[source]["/Annots"]
                 if annotation.get_object()["/Subtype"] == "/Link"]
        assert len(links) == 1
        assert links[0]["/Dest"][0] == reader.pages[target].indirect_reference

    first = make_pdf("Alpha")
    response = ctx.post("/api/pdf/merge", fields=tool_fields("pdf-merge"), files=[
        ("files", "alpha.pdf", first, "application/pdf"),
        ("files", "beta.pdf", make_pdf("Beta"), "application/pdf"),
    ])
    _, output = expect_file_result(ctx, "合并 PDF 结构", jdata(response, "合并 PDF 结构"))
    result = PdfReader(io.BytesIO(output.body))
    assert [(item.title, result.get_destination_page_number(item)) for item in result.outline] == [
        ("Alpha", 2), ("Beta", 5),
    ]
    assert result.attachments["notes.txt"] == [b"Alpha"]
    assert result.attachments["notes (2).txt"] == [b"Beta"]
    fields = result.get_fields()
    assert fields["document_1_Name"]["/V"] == "Alpha" and fields["document_2_Name"]["/V"] == "Beta"
    assert_page_link(result, 1, 2)
    assert_page_link(result, 4, 5)

    for pages, target in (("2-3", 1), ("1-3", 2)):
        response = ctx.post(
            "/api/pdf/split", fields=tool_fields("pdf-split", mode="range", pages=pages),
            files=[("file", "alpha.pdf", first, "application/pdf")],
        )
        data = jdata(response, "拆分 PDF 结构")
        _, output = expect_file_result(ctx, "拆分 PDF 结构", data, data_kind="files")
        result = PdfReader(io.BytesIO(output.body))
        assert len(result.outline) == 1 and result.get_destination_page_number(result.outline[0]) == target
        assert result.get_fields()["Name"]["/V"] == "Alpha"
        assert_page_link(result, target - 1, target)
        if target == 2:
            assert result.attachments["notes.txt"] == [b"Alpha"]
        else:
            assert any("附件" in warning for warning in data["warnings"])


def check_pdf_page_management(ctx: Ctx):
    from PIL import Image
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link

    writer = PdfWriter()
    for width in (100, 150, 200):
        writer.add_blank_page(width=width, height=250)
    writer.add_outline_item(title="keep", page_number=2)
    writer.add_outline_item(title="remove", page_number=0)
    for target in (2, 0):
        link = writer.add_annotation(1, Link(rect=(10, 10, 30, 30), target_page_index=target))
        link["/Dest"][0] = writer.pages[target].indirect_reference
    writer.add_metadata({"/Title": "Original"})
    writer.add_attachment("notes.txt", b"untouched")
    stream = io.BytesIO()
    writer.write(stream)
    source = stream.getvalue()
    part = ("file", "original.pdf", source, "application/pdf")

    response = ctx.post("/api/pdf/pages/preview", files=[part])
    assert response.status == 200, H.resp_detail(response)
    records = [json.loads(line) for line in response.body.splitlines()]
    assert records[0] == {"total": 3}
    assert [record["page"] for record in records[1:]] == [1, 2, 3]
    for record in records[1:]:
        with Image.open(io.BytesIO(base64.b64decode(record["jpeg"]))) as thumbnail:
            assert thumbnail.format == "JPEG" and max(thumbnail.size) == 200

    route = "/api/pdf/pages"
    edits = [{"page": 3, "rotation": 90}, {"page": 2, "rotation": 270}]
    response = ctx.post(route, fields=tool_fields("pdf-pages", pages=json.dumps(edits)), files=[part])
    entries, output = expect_file_result(ctx, "PDF 页面管理", jdata(response, "PDF 页面管理"))
    result = PdfReader(io.BytesIO(output.body))
    assert [(int(page.mediabox.width), page.rotation) for page in result.pages] == [(200, 90), (150, 270)]
    assert [(item.title, result.get_destination_page_number(item)) for item in result.outline] == [("keep", 0)]
    links = [annotation.get_object() for annotation in result.pages[1]["/Annots"]]
    assert len(links) == 1 and links[0]["/Dest"][0] == result.pages[0].indirect_reference
    assert result.metadata.title == "Original" and result.attachments["notes.txt"] == [b"untouched"]
    assert len(PdfReader(io.BytesIO(source)).pages) == 3 and entries[0]["name"] != "original.pdf"
    for invalid in ([], [{"page": 1}, {"page": 1}], [{"page": 0}], [{"page": True}], [{"page": 2, "rotation": 91}]):
        response = ctx.post(route, fields={"pages": json.dumps(invalid)}, files=[part])
        assert jerr(response, "拒绝非法页面编辑", allowed=(400,))["code"] == "invalid_pages"


def check_pdf_split_range(ctx: Ctx):
    resp = ctx.post(
        "/api/pdf/split",
        fields=tool_fields("pdf-split", mode="range", pages="1-2"),
        files=[H.file_part("file", fixture("multi.pdf"))],
    )
    data = jdata(resp, "pdf/split range=1-2")
    files, _ = expect_file_result(
        ctx, "pdf-split-range", data, data_kind="files", min_files=1, preview=None
    )
    for entry in files:
        if not entry["name"].lower().endswith(".pdf"):
            raise AssertionError("拆分输出应为 PDF：%r" % entry)


def check_pdf_split_parts(ctx: Ctx):
    resp = ctx.post(
        "/api/pdf/split",
        fields=tool_fields("pdf-split", mode="parts", pages="2"),
        files=[H.file_part("file", fixture("multi.pdf"))],
    )
    data = jdata(resp, "pdf/split parts=2")
    files, _ = expect_file_result(
        ctx, "pdf-split-parts", data, data_kind="files", min_files=2
    )
    for entry in files:
        if not entry["name"].lower().endswith(".pdf"):
            raise AssertionError("拆分输出应为 PDF：%r" % entry)


def check_pdf_extract(ctx: Ctx):
    resp = ctx.post(
        "/api/pdf/extract-text",
        fields=tool_fields("pdf-extract"),
        files=[H.file_part("file", fixture("text.pdf"))],
    )
    data = jdata(resp, "pdf/extract-text")
    text, _files = expect_text_result(
        ctx, "pdf-extract", data, must_contain=("Toolbox QA sample PDF",)
    )
    expect_meta(data, "pdf-extract", ("页数",))
    if "text layer" not in text.lower():
        raise AssertionError("提取文本不完整：%r" % text[:300])


def check_pdf_compress(ctx: Ctx):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    content = b"0 0 10 10 re f\n" * 1000
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/Title": "Toolbox compression test"})
    writer.add_outline_item(title="First page", page_number=0)

    def compress(pdf):
        response = ctx.post("/api/pdf/compress", fields=tool_fields("pdf-compress"), files=[
            ("file", "compression.pdf", pdf, "application/pdf"),
        ])
        data = jdata(response, "pdf/compress")
        _, inline = expect_file_result(ctx, "pdf-compress", data, preview="pdf")
        return response.json()["message"], data, inline.body

    original = io.BytesIO()
    writer.write(original)
    message, data, compressed = compress(original.getvalue())
    assert message == "PDF 压缩完成"
    assert len(compressed) < len(original.getvalue()) // 2
    assert "已节省" in str(data["meta"])
    with PdfReader(io.BytesIO(compressed)) as reader:
        assert len(reader.pages) == 1
        assert reader.pages[0].get_contents().get_data() == content
        assert reader.metadata.title == "Toolbox compression test"
        assert reader.outline[0].title == "First page"

    message, data, output = compress(compressed)
    assert message == "PDF 体积未缩小"
    assert "体积未缩小" in str(data["meta"])
    assert output == compressed


def check_text_encoding(ctx: Ctx):
    resp = ctx.post(
        "/api/text/convert-encoding",
        fields=tool_fields("text-encoding", **{"from": "gbk", "to": "utf-8"}),
        files=[H.file_part("file", fixture("sample_gbk.txt"))],
    )
    data = jdata(resp, "text/convert-encoding gbk→utf-8")
    files, inline = expect_file_result(ctx, "text-encoding", data)
    try:
        decoded = inline.body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AssertionError("输出文件不是合法 UTF-8：%s" % exc)
    if "GBK" not in decoded or "工具箱" not in decoded:
        raise AssertionError("转码后中文内容丢失：%r" % decoded[:200])
    expect_meta(data, "text-encoding", ("编码",))


def check_text_encoding_auto(ctx: Ctx):
    resp = ctx.post(
        "/api/text/convert-encoding",
        fields=tool_fields("text-encoding", **{"from": "auto", "to": "utf-8"}),
        files=[H.file_part("file", fixture("sample_gbk.txt"))],
    )
    data = jdata(resp, "text/convert-encoding auto→utf-8")
    _files, inline = expect_file_result(ctx, "text-encoding-auto", data)
    try:
        decoded = inline.body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AssertionError("auto 检测后输出不是合法 UTF-8：%s" % exc)
    if "工具箱" not in decoded:
        raise AssertionError("auto 检测失败，中文内容乱码/丢失：%r" % decoded[:200])


def check_csv_to_json(ctx: Ctx):
    resp = ctx.post(
        "/api/text/csv-to-json",
        fields=tool_fields("csv-to-json"),
        files=[H.file_part("file", fixture("sample.csv"))],
    )
    data = jdata(resp, "text/csv-to-json")
    files, inline = expect_file_result(ctx, "csv-to-json", data)
    first = files[0]
    if not first["name"].lower().endswith(".json"):
        raise AssertionError("输出扩展名应为 .json，实际 %r" % first["name"])
    try:
        parsed = json.loads(inline.body.decode("utf-8-sig"))
    except Exception as exc:
        raise AssertionError("输出不是合法 JSON：%s" % exc)
    if not isinstance(parsed, list) or len(parsed) != 3:
        raise AssertionError("CSV 3 行数据应转出 3 个对象，实际 %r" % (parsed,))
    if parsed[0].get("name") != "张三" or str(parsed[0].get("score")) != "92":
        raise AssertionError("CSV 转 JSON 字段/值错误：%r" % (parsed[0],))
    expect_meta(data, "csv-to-json", ("行数", "列数"))
    rows_value = meta_value(data, "csv-to-json", "行数")
    if digits_of(rows_value) != 3:
        raise AssertionError("meta 行数应为 3，实际 %r" % rows_value)


def check_csv_duplicate_headers(ctx: Ctx):
    resp = ctx.post(
        "/api/text/csv-to-json", fields=tool_fields("csv-to-json"),
        files=[("file", "duplicates.csv", b"name,name,name_2,name\nAlice,Bob,Carol,Dan\n", "text/csv")],
    )
    data = jdata(resp, "CSV 重名列")
    _, inline = expect_file_result(ctx, "CSV 重名列", data)
    assert json.loads(inline.body) == [{"name": "Alice", "name_3": "Bob", "name_2": "Carol", "name_4": "Dan"}]
    assert any("重名" in warning for warning in data["warnings"])


def check_csv_source_encoding(ctx: Ctx):
    route = "/api/text/csv-to-json"
    for encoding, text in (("big5", "繁體中文"), ("shift_jis", "日本語")):
        part = ("file", "legacy.csv", f"value\n{text}\n".encode(encoding), "text/csv")
        response = ctx.post(route, files=[part])
        assert jerr(response, "拒绝猜测歧义编码", allowed=(400,))["code"] == "ambiguous_csv_encoding"
        response = ctx.post(route, fields={"encoding": encoding}, files=[part])
        _, restored = expect_file_result(ctx, "按原编码导入 CSV", jdata(response, "按原编码导入 CSV"))
        assert json.loads(restored.body) == [{"value": text}]

    source = "列名\r\n繁體中文\r\n"
    for encoding in ("utf-8-sig", "utf-16"):
        response = ctx.post(route, files=[("file", "unicode.csv", source.encode(encoding), "text/csv")])
        _, restored = expect_file_result(ctx, "按 BOM 导入 CSV", jdata(response, "按 BOM 导入 CSV"))
        assert json.loads(restored.body) == [{"列名": "繁體中文"}]

    malformed = b'name,value\r\n"open,1\r\nnext,2\r\n'
    response = ctx.post(route, files=[("file", "malformed.csv", malformed, "text/csv")])
    failure = jerr(response, "CSV 未闭合引号", allowed=(400,))
    assert failure["code"] == "invalid_csv" and "第 3 行" in failure["error"]


def check_csv_extra_cells(ctx: Ctx):
    source = b"name,null,_extra_columns,_extra_columns_2\nAlice,keep,x,y,first,,last\nBob,short\n"
    response = ctx.post(
        "/api/text/csv-to-json", fields=tool_fields("csv-to-json"),
        files=[("file", "extra.csv", source, "text/csv")],
    )
    data = jdata(response, "CSV 多余单元格")
    _, inline = expect_file_result(ctx, "CSV 多余单元格", data)
    assert json.loads(inline.body) == [
        {"name": "Alice", "null": "keep", "_extra_columns": "x", "_extra_columns_2": "y",
         "_extra_columns_3": ["first", "", "last"]},
        {"name": "Bob", "null": "short", "_extra_columns": None, "_extra_columns_2": None},
    ]
    assert any("_extra_columns_3" in warning for warning in data["warnings"])


def check_csv_options(ctx: Ctx):
    source = [
        {"文本": "中文;第二行\n引号 \"", "空值": None, "可选": "", "嵌套": {"页": [1, True, None]}},
        {"文本": "第二条", "嵌套": ["值;2", False]},
        {},
    ]
    part = ("file", "values.json", json.dumps(source, ensure_ascii=False).encode(), "application/json")
    export = "/api/text/json-to-csv"
    response = ctx.post(
        export, fields=tool_fields("json-to-csv", delimiter="semicolon", encoding="utf-8-sig", values="json"),
        files=[part],
    )
    _, output = expect_file_result(ctx, "CSV 分号及 BOM", jdata(response, "CSV 分号及 BOM"))
    assert output.body.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(output.body.decode("utf-8-sig"), newline=""), delimiter=";"))
    assert rows[0]["空值"] == "null" and rows[0]["可选"] == '""' and rows[1]["可选"] == ""
    assert json.loads(rows[0]["嵌套"]) == source[0]["嵌套"]

    route = "/api/text/csv-to-json"
    response = ctx.post(route, fields=tool_fields("csv-to-json", delimiter="semicolon", values="json"),
                        files=[("file", "values.csv", output.body, "text/csv")])
    _, restored = expect_file_result(ctx, "CSV 类型往返", jdata(response, "CSV 类型往返"))
    assert json.loads(restored.body) == source

    response = ctx.post(export, fields=tool_fields("json-to-csv", delimiter="tab"), files=[part])
    _, output = expect_file_result(ctx, "普通表格中的嵌套 JSON", jdata(response, "普通表格中的嵌套 JSON"))
    plain = list(csv.DictReader(io.StringIO(output.text, newline=""), delimiter="\t"))
    assert plain[0]["文本"] == source[0]["文本"] and json.loads(plain[0]["嵌套"]) == source[0]["嵌套"]

    for fields, body, code in (
        ({"delimiter": "custom"}, b"x\n1\n", "invalid_csv_options"),
        ({"values": "json"}, b"x\nnot_json\n", "invalid_csv_cell"),
        ({"values": "json"}, b"x\n1e9999\n", "invalid_csv_cell"),
    ):
        response = ctx.post(route, fields=fields, files=[("file", "invalid.csv", body, "text/csv")])
        assert jerr(response, "无效 CSV 参数或单元格", allowed=(400,))["code"] == code


def check_csv_precision(ctx: Ctx):
    from decimal import Decimal

    number = "1234567890.123456789012345678"
    source = ('[{"a":%s,"b":[-1.123456789012345678e-80,{"c":%s}],"d":"%s"}]'
              % (number, number, number)).encode()
    for mode in ("text", "json"):
        export = ctx.post("/api/text/json-to-csv", fields={"values": mode},
                          files=[("file", "precision.json", source, "application/json")])
        _, output = expect_file_result(ctx, "高精度小数导出", jdata(export, "高精度小数导出"))
        row = next(csv.DictReader(io.StringIO(output.text)))
        assert row["a"] == number and number in row["b"]
        if mode == "json":
            response = ctx.post("/api/text/csv-to-json", fields={"values": mode},
                                files=[("file", "precision.csv", output.body, "text/csv")])
            _, restored = expect_file_result(ctx, "高精度小数往返", jdata(response, "高精度小数往返"))
            assert json.loads(restored.body, parse_float=Decimal) == json.loads(source, parse_float=Decimal)


def check_csv_large_values(ctx: Ctx):
    source = [{"note": "文本" * 70000 + '\n"end"'}]
    response = ctx.post(
        "/api/text/json-to-csv", fields={"values": "json", "encoding": "utf-8-sig"},
        files=[("file", "long.json", json.dumps(source, ensure_ascii=False).encode(), "application/json")],
    )
    _, output = expect_file_result(ctx, "长字段导出", jdata(response, "长字段导出"))
    response = ctx.post(
        "/api/text/csv-to-json", fields={"values": "json"},
        files=[("file", "long.csv", output.body, "text/csv")],
    )
    _, restored = expect_file_result(ctx, "长字段导入", jdata(response, "长字段导入"))
    assert json.loads(restored.body) == source
    sparse = [{str(i): i} for i in range(2300)]
    response = ctx.post(
        "/api/text/json-to-csv", fields={},
        files=[("file", "sparse.json", json.dumps(sparse).encode(), "application/json")],
    )
    assert jerr(response, "稀疏表格上限", allowed=(413,))["code"] == "table_too_large"


def check_json_to_csv(ctx: Ctx):
    resp = ctx.post(
        "/api/text/json-to-csv",
        fields=tool_fields("json-to-csv"),
        files=[H.file_part("file", fixture("sample.json"))],
    )
    data = jdata(resp, "text/json-to-csv")
    files, inline = expect_file_result(ctx, "json-to-csv", data)
    first = files[0]
    if not first["name"].lower().endswith(".csv"):
        raise AssertionError("输出扩展名应为 .csv，实际 %r" % first["name"])
    text = inline.body.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) != 3:
        raise AssertionError("2 条 JSON 应转出表头+2 行，实际 %r 行：%r" % (len(rows), rows))
    if "name" not in rows[0]:
        raise AssertionError("CSV 表头缺少 name：%r" % rows[0])
    expect_meta(data, "json-to-csv", ("行数",))
    assert b"\r\r\n" not in inline.body
    values = [{"text": '中文,"引号"\n第二行'}, {"text": "末行"}]
    response = ctx.post(
        "/api/text/json-to-csv", fields=tool_fields("json-to-csv"),
        files=[("file", "quoted.json", json.dumps(values, ensure_ascii=False).encode("utf-8"), "application/json")],
    )
    _, output = expect_file_result(ctx, "CSV 引号与换行", jdata(response, "CSV 引号与换行"))
    assert list(csv.DictReader(io.StringIO(output.body.decode("utf-8"), newline=""))) == values


def check_doc_convert_md_to_docx(ctx: Ctx):
    if not ctx.meta.get("pandoc", {}).get("path"):
        raise H.SkipTest("环境无 pandoc")
    resp = ctx.post(
        "/api/doc/convert",
        fields=tool_fields("doc-convert", format="docx"),
        files=[H.file_part("file", fixture("sample.md"))],
        timeout=240,
    )
    data = jdata(resp, "doc/convert md→docx")
    files, inline = expect_file_result(ctx, "doc-convert", data)
    first = files[0]
    if not first["name"].lower().endswith(".docx"):
        raise AssertionError("输出扩展名应为 .docx，实际 %r" % first["name"])
    if "wordprocessingml" not in first["mime"]:
        raise AssertionError("docx mime 非法：%r" % first["mime"])
    try:
        with zipfile.ZipFile(io.BytesIO(inline.body)) as zf:
            names = zf.namelist()
    except Exception as exc:
        raise AssertionError("输出不是合法 docx（zip）：%s" % exc)
    if "word/document.xml" not in names:
        raise AssertionError("docx 缺少 word/document.xml")


def check_doc_convert_docx_to_md(ctx: Ctx):
    if not ctx.meta.get("pandoc", {}).get("path"):
        raise H.SkipTest("环境无 pandoc")
    docx = H.FIXTURES / "sample.docx"
    if not docx.exists():
        raise H.SkipTest("夹具 sample.docx 未生成（pandoc 转换失败）")
    resp = ctx.post(
        "/api/doc/convert",
        fields=tool_fields("doc-convert", format="md"),
        files=[H.file_part("file", docx)],
        timeout=240,
    )
    data = jdata(resp, "doc/convert docx→md")
    files, inline = expect_file_result(ctx, "doc-convert-docx-md", data)
    first = files[0]
    if not first["name"].lower().endswith(".md"):
        raise AssertionError("输出扩展名应为 .md，实际 %r" % first["name"])
    text = inline.body.decode("utf-8", errors="replace")
    if "工具箱测试文档" not in text:
        raise AssertionError("docx→md 输出缺少原标题文本：%r" % text[:300])


def check_docx_to_html_images(ctx: Ctx):
    from PIL import Image

    pandoc = shutil.which("pandoc")
    if not pandoc:
        raise H.SkipTest("测试环境缺少 Pandoc")
    with tempfile.TemporaryDirectory(prefix="toolbox-qa-docx-images-") as tmp:
        root = Path(tmp)
        with Image.new("RGB", (20, 16), "blue") as image:
            image.save(root / "blue.png")
            image.save(root / "blue.bmp")
            image.save(root / "blue.tiff")
        with Image.new("RGB", (16, 20), "red") as image:
            image.save(root / "red.jpg")
        (root / "vector.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">'
            '<rect width="16" height="16" fill="blue"/></svg>', encoding="utf-8",
        )
        (root / "source.md").write_text(
            "# Embedded pictures\n\n![Blue](blue.png)\n\n![Red](red.jpg)\n\n"
            "![Bitmap](blue.bmp)\n\n![Tiff](blue.tiff)\n\n![Vector](vector.svg)\n", encoding="utf-8",
        )
        H.background_run(
            [pandoc, "source.md", "-o", "source.docx"], cwd=root, check=True, capture_output=True, timeout=30,
        )
        resp = ctx.post(
            "/api/doc/convert", fields=tool_fields("doc-convert", format="html"),
            files=[H.file_part("file", root / "source.docx")], timeout=60,
        )
        data = jdata(resp, "DOCX 转 HTML 保留图片")
        _, inline = expect_file_result(ctx, "DOCX 转 HTML 保留图片", data)
        markup = inline.body.decode("utf-8")
        assert "Embedded pictures" in markup
        embedded = {
            alt: (mime, base64.b64decode(payload, validate=True))
            for mime, payload, alt in re.findall(
                r'<img\b[^>]*\bsrc="data:(image/[^;]+);base64,([^"]+)"[^>]*\balt="([^"]+)"', markup,
            )
        }
        for alt, name in (("Blue", "blue.png"), ("Red", "red.jpg"), ("Bitmap", "blue.bmp"), ("Vector", "vector.svg")):
            assert embedded[alt][1] == (root / name).read_bytes(), alt
        assert embedded["Tiff"][0] == "image/png"
        with Image.open(io.BytesIO(embedded["Tiff"][1])) as image:
            assert image.size == (20, 16) and image.getpixel((0, 0)) == (0, 0, 255, 255)

        for target, extension in (("md", ".md"), ("rst", ".rst"), ("latex", ".tex")):
            resp = ctx.post(
                "/api/doc/convert", fields=tool_fields("doc-convert", format=target),
                files=[H.file_part("file", root / "source.docx")], timeout=60,
            )
            files, inline = expect_file_result(ctx, f"DOCX 转 {target} 资源包", jdata(resp, target))
            assert files[0]["name"].endswith(".zip")
            with zipfile.ZipFile(io.BytesIO(inline.body)) as archive:
                document, = (name for name in archive.namelist() if name.endswith(extension))
                resources = [name for name in archive.namelist() if name.startswith("assets/")]
                text = archive.read(document).decode("utf-8")
                assert "Embedded pictures" in text
                assert len(resources) == 5
                assert all(name in text for name in resources)
                assert {archive.read(name) for name in resources} == {
                    (root / name).read_bytes() for name in ("blue.png", "red.jpg", "blue.bmp", "blue.tiff", "vector.svg")
                }

        resp = ctx.post(
            "/api/doc/convert", fields=tool_fields("doc-convert", format="docx"),
            files=[H.file_part("file", root / "source.md")], timeout=60,
        )
        data = jdata(resp, "Markdown 转 DOCX 报告缺少的配套图片")
        _, inline = expect_file_result(ctx, "Markdown 转 DOCX 报告缺少的配套图片", data)
        assert any("blue.png" in warning for warning in data["warnings"])
        with zipfile.ZipFile(io.BytesIO(inline.body)) as archive:
            assert b"Embedded pictures" in archive.read("word/document.xml")


def check_audio_trim(ctx: Ctx):
    resp = ctx.post(
        "/api/media/audio-trim",
        fields=tool_fields("audio-trim", start="0", duration="1"),
        files=[H.file_part("file", fixture("sample.wav"))],
        timeout=240,
    )
    data = jdata(resp, "media/audio-trim")
    files, inline = expect_file_result(
        ctx, "audio-trim", data, category="media", preview="audio"
    )
    first = files[0]
    if first["mime"] not in ("audio/wav", "audio/x-wav"):
        raise AssertionError("裁剪输出 mime 应为 wav，实际 %r" % first["mime"])
    duration = audio_duration(inline.body)
    if duration is None:
        raise AssertionError("裁剪输出不是可解析的 WAV（不重新编码契约）")
    if not (0.7 <= duration <= 1.3):
        raise AssertionError("裁剪 1s 后时长异常：%.2fs" % duration)
    clipped = ctx.post(
        "/api/media/audio-trim",
        fields=tool_fields("audio-trim", start="1.5", duration="3"),
        files=[H.file_part("file", fixture("sample.wav"))],
    )
    clipped_data = jdata(clipped, "media/audio-trim clipped")
    _, clipped_file = expect_file_result(ctx, "media/audio-trim clipped", clipped_data, category="media")
    assert audio_duration(clipped_file.body) == clipped_data["duration_seconds"] == 0.5, clipped_data
    assert clipped_data["requested_duration_seconds"] == 3 and clipped_data["warnings"], clipped_data


def check_pitch_speed(ctx: Ctx):
    resp = ctx.post(
        "/api/media/pitch-speed",
        fields=tool_fields("pitch-speed", speed="1.2", pitch="1.1"),
        files=[H.file_part("file", fixture("sample.wav"))],
        timeout=240,
    )
    data = jdata(resp, "media/pitch-speed")
    files, inline = expect_file_result(
        ctx, "pitch-speed", data, category="media", preview="audio"
    )
    if not files[0]["mime"].startswith("audio/"):
        raise AssertionError("变速输出 mime 非法：%r" % files[0]["mime"])
    duration = audio_duration(inline.body)
    if duration is not None and not (0.5 <= duration <= 3.0):
        raise AssertionError("变速后时长异常：%.2fs" % duration)


def check_video_to_gif(ctx: Ctx):
    resp = ctx.post(
        "/api/media/video-to-gif",
        fields=tool_fields("video-gif", start="0", duration="1", fps="10", width="160"),
        files=[H.file_part("file", fixture("sample.mp4"))],
        timeout=240,
    )
    data = jdata(resp, "media/video-to-gif")
    files, inline = expect_file_result(
        ctx, "video-gif", data, category="media", preview="image"
    )
    first = files[0]
    if not first["name"].lower().endswith(".gif") or first["mime"] != "image/gif":
        raise AssertionError("GIF 输出非法：%r" % first)
    if not inline.body.startswith((b"GIF87a", b"GIF89a")):
        raise AssertionError("输出不是 GIF 文件头")
    image = pil_open(inline.body, "video-gif")
    if image.size[0] > 162:
        raise AssertionError("GIF 宽度 %r 超出请求的 160px" % (image.size,))


def check_extract_frames(ctx: Ctx):
    resp = ctx.post(
        "/api/media/extract-frames",
        fields=tool_fields("extract-frames", fps="2"),
        files=[H.file_part("file", fixture("sample.mp4"))],
        timeout=240,
    )
    data = jdata(resp, "media/extract-frames")
    files, inline = expect_file_result(
        ctx, "extract-frames", data, category="media", preview=None
    )
    first = files[0]
    if not first["name"].lower().endswith(".zip") or first["mime"] not in (
        "application/zip",
        "application/x-zip-compressed",
    ):
        raise AssertionError("截帧输出应为 zip：%r" % first)
    expect_meta(data, "extract-frames", ("帧数",))
    frame_value = meta_value(data, "extract-frames", "帧数")
    frame_count = digits_of(frame_value)
    if frame_count is None or frame_count < 2:
        raise AssertionError("meta 帧数非法：%r" % frame_value)
    try:
        with zipfile.ZipFile(io.BytesIO(inline.body)) as zf:
            names = zf.namelist()
    except Exception as exc:
        raise AssertionError("截帧输出不是合法 zip：%s" % exc)
    if len(names) < 2:
        raise AssertionError("zip 中帧数过少：%r" % names)
    if frame_count != len(names):
        raise AssertionError(
            "zip 内文件数 %d 与 meta 帧数 %d 不一致" % (len(names), frame_count)
        )
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg
    with tempfile.TemporaryDirectory(prefix="toolbox-qa-frames-") as tmp:
        short = Path(tmp) / "short.mp4"
        H.background_run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=blue:s=96x64:r=25:d=0.24",
            "-c:v", "libx264", str(short),
        ], check=True, capture_output=True, timeout=15)
        short_response = ctx.post(
            "/api/media/extract-frames", fields=tool_fields("extract-frames", fps="1"),
            files=[H.file_part("file", short)],
        )
        short_data = jdata(short_response, "extract-frames short clip")
        _, short_file = expect_file_result(ctx, "extract-frames short clip", short_data, category="media")
        with zipfile.ZipFile(io.BytesIO(short_file.body)) as archive:
            assert len(archive.namelist()) == 1
        assert short_data["warnings"], short_data


def check_subtitle_convert(ctx: Ctx):
    from werkzeug.http import parse_options_header

    source = (
        "[Script Info]\r\nWrapStyle: 2\r\n[Events]\r\nFormat: Start, Text, End\r\n"
        r"Dialogue: 0:00:03.12,{\i1}字幕, 后半句{\i0}\n下一行,0:00:04.50" "\r\n"
        r"Dialogue: 0:00:01.02,{\p1}m 0 0 l 50 0{\p0}首句,0:00:02.13" "\r\n"
        r"Dialogue: 0:00:05.00,{\p1}m 0 0 l 50 0,0:00:06.00" "\r\n"
        "Dialogue: invalid,时间错误,0:00:02.00\r\n"
    )
    body = tool_fields("subtitle-convert", encoding="auto")
    # This original fixture is valid both as GB18030 and Big5. Require a choice,
    # then add a disambiguating ASS comment to exercise mixed automatic detection.
    conflict = ctx.post("/api/media/subtitle-convert", fields=body, files=[
        ("file", "ambiguous.ass", source.encode("gb18030"), "text/plain"),
    ])
    assert jerr(conflict, "字幕旧编码歧义", allowed=(400,))["code"] == "ambiguous_encoding"
    source = source.replace("WrapStyle:", "; 简体中文内容\r\nWrapStyle:")
    basename = "第 01 話 [简体] & 100%#"
    data = jdata(ctx.post("/api/media/subtitle-convert", fields=body, files=[
        ("file", basename + ".ASS", source.encode("gb18030"), "text/plain"),
        ("file", "broken.ass", b"[Script Info]\n", "text/plain"),
        ("file", basename + ".ssa", source.encode("utf-16"), "text/plain"),
    ]), "subtitle-convert")
    if data["kind"] != "files" or len(data["files"]) != 2:
        raise AssertionError("有效输入应各生成一个 SRT")
    assert data["converted_indices"] == [0, 2]
    warnings = "\n".join(data["warnings"])
    assert "broken.ass" in warnings and "1 条时间轴无效、1 条绘图或空字幕" in warnings
    assert len({file["name"] for file in data["files"]}) == 2
    ctx.converted_srt = data["files"][0]
    expected_name = basename + ".srt"
    for file, expected_encoding in zip(data["files"], ("gb18030", "utf-16le")):
        validate_file_entry(file, "SRT 结果", expect_category="media")
        assert file["name"].endswith(".srt")
        assert file["name"] != expected_name
        assert file["download_name"] == expected_name
        assert file["meta"][0]["value"] == expected_encoding
        assert "字幕, 后半句\n下一行" in file["text_preview"]
        response = ctx.get(file["url"])
        assert response.status == 200 and response.body.startswith(b"\xef\xbb\xbf")
        assert parse_options_header(response.header("content-disposition")) == (
            "attachment", {"filename": expected_name}
        )
        assert response.body.decode("utf-8-sig") == (
            "1\r\n00:00:01,020 --> 00:00:02,130\r\n首句\r\n\r\n"
            "2\r\n00:00:03,120 --> 00:00:04,500\r\n字幕, 后半句\r\n下一行\r\n"
        )
    first = ctx.converted_srt
    invalid_name = ctx.get(first["inline_url"] + "?download=1&download_name=..%2Fbad.srt")
    assert parse_options_header(invalid_name.header("content-disposition"))[1]["filename"] == first["name"]

    if ctx.data_dir is not None:
        history_path = ctx.data_dir / "output" / ".history.json"
        original = history_path.read_bytes()
        legacy = json.loads(original)
        item = next(it for it in legacy["items"] if it["tool"] == "subtitle-convert")
        legacy_file = item["files"][0]
        legacy_file.pop("download_name")
        legacy_file["url"] = legacy_file["inline_url"] + "?download=1"
        item["files"] = [legacy_file]
        item["title"] = f'{legacy_file["source_name"]} → {legacy_file["name"]}'
        legacy_contents = json.dumps(legacy, ensure_ascii=False).encode("utf-8")
        try:
            history_path.write_bytes(legacy_contents)
            history = jdata(ctx.get("/api/history"), "读取旧字幕历史")
            restored = next(it for it in history["items"] if it["id"] == item["id"])
            assert restored["title"] == f'{legacy_file["source_name"]} → {expected_name}'
            restored_file = restored["files"][0]
            assert restored_file["name"] == first["name"]
            assert restored_file["download_name"] == expected_name
            download = ctx.get(restored_file["url"])
            assert parse_options_header(download.header("content-disposition"))[1]["filename"] == expected_name
            assert history_path.read_bytes() == legacy_contents
            ctx.converted_srt = restored_file
        finally:
            history_path.write_bytes(original)

    invalid = ctx.post("/api/media/subtitle-convert", fields=body, files=[
        ("file", "broken.ass", b"[Script Info]\n", "text/plain"),
    ])
    assert jerr(invalid, "没有有效的字幕文件", allowed=(400,))["code"] == "invalid_subtitle"
    too_many = ctx.post("/api/media/subtitle-convert", fields=body, files=[
        ("file", "queue.ass", source.encode("utf-8"), "text/plain"),
    ] * (_config.SUBTITLE_BATCH_LIMIT + 1))
    assert jerr(too_many, "过多的字幕文件", allowed=(422,))["code"] == "too_many_subtitles"


def check_burn_subtitles(ctx: Ctx):
    if ctx.meta.get("ffmpeg_subtitles_ok") is False:
        raise H.SkipTest(
            "本机 ffmpeg 字幕烧录不可用：%s"
            % ctx.meta.get("ffmpeg_subtitles_detail", "libass 缺失")
        )
    resp = ctx.post(
        "/api/media/burn-subtitles",
        fields=tool_fields("burn-subtitles"),
        files=[
            H.file_part("file", fixture("sample.mp4")),
            H.file_part("srt", fixture("sample.srt")),
        ],
        timeout=300,
    )
    data = jdata(resp, "media/burn-subtitles")
    files, _inline = expect_file_result(
        ctx, "burn-subtitles", data, category="media", preview="video"
    )
    first = files[0]
    if not first["name"].lower().endswith(".mp4"):
        raise AssertionError("烧录输出应为 .mp4，实际 %r" % first["name"])
    if first["mime"] != "video/mp4":
        raise AssertionError("烧录输出 mime 应为 video/mp4，实际 %r" % first["mime"])


def check_burn_audio_tracks(ctx: Ctx):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or ctx.meta.get("ffmpeg_subtitles_ok") is False:
        raise H.SkipTest("测试环境需要 FFmpeg 字幕滤镜和 FFprobe")

    def audio_metadata(path: Path) -> list[tuple[str, int]]:
        result = H.background_run([
            ffprobe, "-v", "error", "-select_streams", "a",
            "-show_entries", "stream_tags=language:stream_disposition=default",
            "-of", "json", str(path),
        ], check=True, capture_output=True, timeout=10)
        return [
            (track["tags"]["language"], track["disposition"]["default"])
            for track in json.loads(result.stdout)["streams"]
        ]

    cases = {
        "dual": (("eng", 440, 0), ("jpn", 660, 1)),
        "dual_without_default": (("eng", 440, 0), ("jpn", 660, 0)),
        "single": (("jpn", 660, 1),),
        "silent": (),
    }
    with tempfile.TemporaryDirectory(prefix="toolbox-qa-burn-audio-") as tmp:
        root = Path(tmp)
        for name, tracks in cases.items():
            source = root / f"{name}.mkv"
            output = root / f"{name}.mp4"
            command = [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=96x64:d=1"]
            for _, frequency, _ in tracks:
                command += ["-f", "lavfi", "-i", f"sine=f={frequency}:d=1"]
            command += ["-map", "0:v", "-c:v", "libx264", "-c:a", "aac"]
            for index, (language, _, default) in enumerate(tracks):
                command += [
                    "-map", f"{index + 1}:a", f"-metadata:s:a:{index}", f"language={language}",
                    f"-disposition:a:{index}", "default" if default else "0",
                ]
            H.background_run([*command, str(source)], check=True, capture_output=True, timeout=30)
            expected = [(language, default) for language, _, default in tracks]
            assert audio_metadata(source) == expected, (name, "unexpected fixture audio")

            response = ctx.post(
                "/api/media/burn-subtitles", fields=tool_fields("burn-subtitles"),
                files=[H.file_part("file", source), H.file_part("srt", fixture("sample.srt"))],
                timeout=60,
            )
            label = f"字幕烧录 {name}"
            _, inline = expect_file_result(
                ctx, label, jdata(response, label), category="media", preview="video",
            )
            output.write_bytes(inline.body)
            actual = audio_metadata(output)
            if expected and not any(default for _, default in expected):
                # The MP4 muxer enables one audio track for playback.
                expected[0] = (expected[0][0], 1)
            assert actual == expected, (name, actual, expected)
            for index, (_, frequency, _) in enumerate(tracks):
                _assert_audio_frequency(ffmpeg, output, index, frequency)
            print(f"      {label}：音轨数 {len(expected)}，语言/默认标记 {actual}")


def _check_burn_saved(ctx: Ctx, subtitle: dict):
    if ctx.meta.get("ffmpeg_subtitles_ok") is False:
        raise H.SkipTest("本机 ffmpeg 缺少字幕滤镜")
    source = ctx.get(subtitle["url"]).body
    response = ctx.post(
        "/api/media/burn-subtitles",
        fields=tool_fields("burn-subtitles", srt_category=subtitle["category"], srt_name=subtitle["name"]),
        files=[H.file_part("file", fixture("sample.mp4"))],
        timeout=300,
    )
    data = jdata(response, "烧录已有 SRT")
    expect_file_result(ctx, "烧录已有 SRT", data, category="media", preview="video")
    assert meta_map(data, "烧录已有 SRT")["字幕"] == subtitle["name"]
    assert ctx.get(subtitle["url"]).body == source


def check_burn_converted_subtitle(ctx: Ctx):
    _check_burn_saved(ctx, ctx.converted_srt)


def check_ass_conversion_and_burn(ctx: Ctx):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or ctx.meta.get("ffmpeg_subtitles_ok") is False:
        raise H.SkipTest("测试环境需要 FFmpeg 字幕滤镜")
    from toolbox.subtitles import prepare_burn_subtitles

    source_srt = "1\r\n00:00:00,203 --> 00:00:00,690\r\n<b>中文</b>, Test\r\nSecond line\r\n"
    response = ctx.post(
        "/api/media/subtitle-convert", fields=tool_fields("subtitle-convert", font_size="100"),
        files=[("file", "样本 中文字幕.srt", source_srt.encode("utf-8-sig"), "text/plain")],
    )
    data = jdata(response, "SRT 转 ASS")
    subtitle = data["files"][0]
    assert subtitle["download_name"] == "样本 中文字幕.ass"
    assert "Second line" in subtitle["text_preview"]
    saved = ctx.get(subtitle["url"])
    assert saved.status == 200 and "attachment" in saved.header("content-disposition")
    assert "样本 中文字幕.ass" in urllib.parse.unquote(saved.header("content-disposition"))
    ass = saved.body.decode("utf-8-sig")
    assert "Style: Default,Arial,100," in ass
    assert r"0:00:00.20,0:00:00.69,Default,,0,0,0,,{\b1}中文{\b0}, Test\NSecond line" in ass
    shifted = prepare_burn_subtitles(saved.body, "ass", -300)
    assert "0:00:00.00,0:00:00.39,Default" in shifted and r"{\b1}中文{\b0}" in shifted
    shifted_srt = prepare_burn_subtitles(source_srt.encode(), "srt", 700)
    assert "00:00:00,903 --> 00:00:01,390" in shifted_srt

    with tempfile.TemporaryDirectory(prefix="toolbox-qa-burn-ass-") as directory:
        root = Path(directory)
        source = root / "plain.mp4"
        target = root / "burned.mp4"
        H.background_run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x180:r=25:d=2",
            "-c:v", "libx264", str(source),
        ], check=True, capture_output=True, timeout=15)
        response = ctx.post(
            "/api/media/burn-subtitles",
            fields=tool_fields("burn-subtitles", srt_category="media", srt_name=subtitle["name"], offset_ms=700),
            files=[H.file_part("file", source)],
        )
        result = jdata(response, "直接烧录转换后的 ASS")
        assert meta_map(result, "ASS 偏移")["字幕偏移"] == "+700 ms"
        _, output = expect_file_result(ctx, "ASS 烧录成品", result, category="media", preview="video")
        target.write_bytes(output.body)

        def lit_pixels(at: str) -> int:
            raw = H.background_run([
                ffmpeg, "-v", "error", "-ss", at, "-i", str(target),
                "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
            ], check=True, capture_output=True, timeout=10).stdout
            assert len(raw) == 320 * 180
            return sum(value > 150 for value in raw)

        assert lit_pixels("0.40") == 0
        assert lit_pixels("1.10") > 50
        assert ctx.get(subtitle["url"]).body == saved.body


def check_burn_transcription_subtitle(ctx: Ctx):
    task_url = getattr(ctx, "transcribe_task_url", None)
    if not task_url:
        raise H.SkipTest("本次测试未生成转写结果")
    result = jdata(ctx.get(task_url), "转写结果")["result"]
    subtitle = next((file for file in result["files"] if file["name"].endswith(".srt")), None)
    if subtitle is None and result.get("empty"):
        raise H.SkipTest("音调样本未检出语音，转写未生成 SRT")
    assert subtitle is not None, result
    _check_burn_saved(ctx, subtitle)


def check_burn_invalid_reference(ctx: Ctx):
    test_cases = [
        ("documents", "outside.srt", 400, "invalid_subtitle_source"),
        ("media", "../outside.srt", 400, "invalid_name"),
        ("media", "outside.txt", 400, "unsupported_format"),
        ("transcriptions", "toolbox-qa-missing.srt", 404, "file_not_found"),
    ]
    video = H.file_part("file", fixture("sample.mp4"))
    for category, name, status, code in test_cases:
        response = ctx.post("/api/media/burn-subtitles", fields={"srt_category": category, "srt_name": name}, files=[video])
        assert jerr(response, "无效字幕引用", allowed=(status,))["code"] == code
    both = ctx.post(
        "/api/media/burn-subtitles",
        fields={"srt_category": "media", "srt_name": "both.srt"},
        files=[video, H.file_part("srt", fixture("sample.srt"))],
    )
    assert jerr(both, "重复字幕来源", allowed=(400,))["code"] == "invalid_subtitle_source"


def check_ocr(ctx: Ctx):
    if _engine_status(ctx, "tesseract").get("available") is False:
        raise H.SkipTest("测试环境缺少 Tesseract OCR")
    langs = ctx.ocr_languages
    if "eng" not in langs:
        raise H.SkipTest("tesseract eng 语言包不可用：%r" % langs)
    language = "eng"
    resp = ctx.post(
        "/api/ocr",
        fields=tool_fields("ocr", language=language),
        files=[H.file_part("file", fixture("sample.png"))],
        timeout=180,
    )
    data = jdata(resp, "ocr")
    text, _files = expect_text_result(ctx, "ocr", data, require_files=True)
    normalized = "".join(text.upper().split())
    if "TOOLBOX" not in normalized:
        raise AssertionError(
            "OCR 未识别出 TOOLBOX（夹具 PNG 含大号英文），实际文本：%r" % text[:300]
        )
    labels = expect_meta(data, "ocr", ("语言",))
    if not any("耗时" in label for label in labels):
        raise AssertionError("OCR meta 缺少耗时，实际 %r" % labels)

    from PIL import Image, ImageDraw
    from make_fixtures import load_font

    source = io.BytesIO()
    with Image.new("RGB", (380, 140), "white") as first, Image.new("RGB", (380, 140), "white") as second:
        font = load_font(56)
        ImageDraw.Draw(first).text((25, 30), "ALPHA", font=font, fill="black")
        ImageDraw.Draw(second).text((25, 30), "BRAVO", font=font, fill="black")
        first.save(source, format="TIFF", save_all=True, append_images=[second])
    response = ctx.post(
        "/api/ocr", fields=tool_fields("ocr", language=language),
        files=[("file", "scan.tiff", source.getvalue(), "image/tiff")],
    )
    data = jdata(response, "多页 TIFF OCR")
    assert re.search(r"第 1 页\s+ALPHA\s+第 2 页\s+BRAVO", data["text"], re.IGNORECASE), data["text"]


def check_transcribe(ctx: Ctx):
    caps = ctx.caps or {}
    whisper_caps = caps.get("whisper") or {}
    engines = caps.get("engines") or []
    whisper_engine = next(
        (e for e in engines if isinstance(e, dict) and e.get("id") == "whisper"), {}
    )
    package_available = whisper_caps.get("package_available")
    if package_available is None:
        package_available = whisper_engine.get("available", True)
    if not package_available:
        raise H.SkipTest("openai-whisper 不可用（capabilities 报告缺失）")

    models = (ctx.models or {}).get("models") or []
    base = next((m for m in models if isinstance(m, dict) and m.get("name") == "base"), None)
    if base is None:
        raise H.SkipTest("/api/models 无 base 模型信息")
    if not base.get("cached"):
        raise H.SkipTest("Whisper base 模型未缓存（离线环境不下载 139MB）")

    spoken = os.environ.get("TOOLBOX_TEST_SPEECH_WAV")
    sample = Path(spoken) if spoken else fixture("sample.wav")
    with wave.open(str(sample), "rb") as wav:
        expected_duration = wav.getnframes() / wav.getframerate()
    resp = ctx.post(
        "/api/transcribe",
        fields=tool_fields("transcribe", model="base", language="en"),
        files=[H.file_part("file", sample)],
        timeout=300,
    )
    if resp.status == 503:
        raise H.SkipTest("后端 503：Whisper 运行时不可用")
    data = jdata(resp, "POST /api/transcribe")
    task_id = data.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise AssertionError("transcribe 未返回 task_id：%r" % data)
    duration = data.get("duration_seconds")
    if not isinstance(duration, (int, float)) or abs(duration - expected_duration) > 0.4:
        raise AssertionError("duration_seconds 应约 %.2fs，实际 %r" % (expected_duration, duration))
    estimated = data.get("estimated_seconds")
    if not isinstance(estimated, (int, float)) or estimated <= 0:
        raise AssertionError("estimated_seconds 非法：%r" % (estimated,))
    if data.get("model") != "base":
        raise AssertionError("transcribe 返回 model != 'base'：%r" % data.get("model"))

    deadline = time.time() + ctx.args.transcribe_timeout
    task_url = "/api/transcribe/" + urllib.parse.quote(task_id)
    last_status = None
    last_stage = None
    last_progress = None
    started = time.time()
    while time.time() < deadline:
        poll = H.http("GET", task_url, base=ctx.base, timeout=60)
        poll_data = jdata(poll, "GET " + task_url)
        status = poll_data.get("status")
        last_status = status
        if status == "done":
            result = poll_data.get("result")
            if not isinstance(result, dict):
                raise AssertionError("转写 done 但缺少 result：%s" % H.short_json(poll_data))
            _validate_transcript(ctx, result)
            if spoken:
                assert result.get("text") and result.get("segments"), "指定的语音样本未生成字幕"
            print(
                "      [transcribe] 完成，耗时 %.1fs，文件 %d 个"
                % (time.time() - started, len(result.get("files") or []))
            )
            # 审计 A4：保留任务地址，供「二轮修复」段落复核 done 任务不会被首次轮询删除。
            ctx.transcribe_task_url = task_url
            return
        if status not in ("processing", "pending"):
            raise AssertionError("未知轮询状态 %r：%s" % (status, H.short_json(poll_data)))
        stage = poll_data.get("stage")
        if stage not in ("queued", "loading_model", "downloading_model", "transcribing", "publishing", None):
            raise AssertionError("stage 非法：%r" % (stage,))
        progress = poll_data.get("progress")
        if not isinstance(progress, (int, float)) or not (0 <= progress <= 0.99):
            raise AssertionError("progress 非法：%r（要求 0..0.98）" % (progress,))
        if stage != last_stage:
            print("      [transcribe] stage=%s progress=%.2f" % (stage, progress))
            last_stage = stage
        last_progress = progress
        time.sleep(1.0)
    raise AssertionError(
        "转写轮询超时（%ss）：最后 status=%r progress=%r"
        % (ctx.args.transcribe_timeout, last_status, last_progress)
    )


def _validate_transcript(ctx: Ctx, result: dict):
    if result.get("kind") != "transcript":
        raise AssertionError("转写 result.kind 应为 'transcript'，实际 %r" % result.get("kind"))
    if not isinstance(result.get("text"), str):
        raise AssertionError("转写 result.text 不是字符串：%r" % result.get("text"))
    language = result.get("language")
    if not isinstance(language, str) or not language:
        raise AssertionError("转写 result.language 缺失：%r" % (language,))
    segments = result.get("segments")
    if not isinstance(segments, list):
        raise AssertionError("转写 result.segments 不是数组")
    for segment in segments:
        for key in ("start", "end", "text"):
            if key not in segment:
                raise AssertionError("segment 缺少 %r：%r" % (key, segment))
        if not isinstance(segment["text"], str):
            raise AssertionError("segment.text 不是字符串：%r" % segment)
    files = result.get("files")
    if not isinstance(files, list):
        raise AssertionError("转写结果缺少文件列表")
    suffixes = set()
    for entry in files:
        validate_file_entry(entry, "transcribe", expect_category="transcriptions")
        suffixes.add(Path(entry["name"]).suffix.lower())
    if result.get("empty"):
        assert suffixes == {".json"}, "空转写只能导出诊断 JSON"
        expect_meta(result, "transcribe.empty", ("提示",))
    else:
        assert suffixes == {".txt", ".srt", ".json"}, suffixes
        srt = next(entry for entry in files if entry["name"].lower().endswith(".srt"))
        inline, _ = download_and_check(ctx, srt, "transcribe:srt")
        assert "-->" in inline.body.decode("utf-8"), "转写 SRT 缺少时间轴"
    json_file = next(entry for entry in files if entry["name"].lower().endswith(".json"))
    json_inline, _ = download_and_check(ctx, json_file, "transcribe:json")
    try:
        payload = json.loads(json_inline.body.decode("utf-8"))
    except Exception as exc:
        raise AssertionError("转写 JSON 输出无法解析：%s" % exc)
    if not isinstance(payload, dict):
        raise AssertionError("转写 JSON 输出应为对象")
    expect_meta(result, "transcribe.result", ("语言", "模型", "耗时"))
    ctx.created.extend(files)
    ctx.by_tool["transcribe"] = files[0]


# ================================================================== 文件服务 / 历史 / 错误
def check_task_registry(ctx: Ctx):
    response = ctx.get("/api/tasks")
    rows = jdata(response, "任务摘要")["items"]
    assert "no-store" in response.header("cache-control")
    assert rows and len(rows) <= 20
    assert all("result" not in r and "segments" not in r for r in rows)
    ids = [r["task_id"] for r in rows]
    assert len(ids) == len(set(ids))
    if getattr(ctx, "transcribe_task_url", None):
        transcribed = next(r for r in rows if r["task_id"] == ctx.transcribe_task_url.split("/")[-1])
        assert transcribed["tool"] == "transcribe" and transcribed["params"]["language"] == "en"
    assert any(r["tool"] == "convert" and r["status"] == "done" for r in rows)


def check_edit_srt(ctx: Ctx):
    route = "/api/media/subtitles/edit"
    samples = "1\n00:00:00,010 --> 00:00:01,120\n第一条\nEnglish\n\n2\n00:00:01,100 --> 00:00:01,990\n第二条\n"
    def send(content, **fields):
        return ctx.post(route, fields=fields, files=[("file", "校订.srt", content, "text/plain")])
    parsed = jdata(send(samples.encode("utf-16")), "校订打开")["cues"]
    assert len(parsed) == 2 and parsed[0]["text"] == "第一条\nEnglish"
    assert parsed[1]["start"] == "00:00:01,100"
    payload = samples.replace("第一条", "修订版").encode()
    first = jdata(send(payload, mode="save", count="2"), "校订另存")["files"][0]
    second = jdata(send(payload, mode="save", count="2"), "校订另存副本")["files"][0]
    assert first["name"] != second["name"] and first["category"] == "media"
    assert ctx.get(first["url"]).body == ctx.get(second["url"]).body == payload
    history = jdata(ctx.get("/api/history?limit=100"), "校订历史")["items"]
    assert {first["name"], second["name"]} <= {f["name"] for row in history for f in row["files"]}
    ctx.created.extend([first, second])
    _check_burn_saved(ctx, first)


def check_invalid_edits(ctx: Ctx):
    route = "/api/media/subtitles/edit"
    for value in (b"", b"1\n00:00:02,000 --> 00:00:01,000\ninvalid",
                  b"1\n00:00:00,000 --> 00:00:01,000\ntext\n\n2\nbad"):
        response = ctx.post(route, fields={"mode": "save", "count": "1"},
                            files=[("file", "bad.srt", value, "text/plain")])
        assert jerr(response, "校订拒绝无效时间和丢行", allowed=(400,))["code"] == "invalid_srt"


def check_files_missing(ctx: Ctx):
    resp = ctx.get("/api/files/documents/__qa_missing_file__.png")
    jerr(resp, "files 404", allowed=(404,), require_cjk=True)


def check_files_unknown_category(ctx: Ctx):
    # 契约只规定 category 的合法枚举，未规定非法值的状态码（400/404 均合理），
    # 这里断言是 JSON 错误信封且不是 200。
    resp = ctx.get("/api/files/unknown-category/x.png")
    jerr(resp, "files 未知分类", allowed=(400, 404), require_cjk=True)


def check_files_traversal(ctx: Ctx):
    payloads = [
        "/api/files/documents/..%2F..%2Fapp.py",
        "/api/files/documents/%2e%2e%2fapp.py",
        "/api/files/documents/../app.py",
    ]
    for path in payloads:
        resp = ctx.get(path)
        if resp.status == 200:
            raise AssertionError("目录穿越成功返回 200（安全问题）：%s" % path)
        if resp.status not in (400, 404):
            raise AssertionError(
                "目录穿越期望 400/404，实际 %s：%s\n%s"
                % (resp.status, path, H.resp_detail(resp))
            )
        if "application/json" not in resp.header("content-type").lower():
            raise AssertionError("目录穿越错误响应不是 JSON：%s" % path)


def check_legacy_downloads(ctx: Ctx):
    entry = ctx.by_tool.get("image-convert")
    if entry:
        resp = ctx.get("/api/doc/download/" + urllib.parse.quote(entry["name"]))
        if resp.status != 200:
            raise AssertionError(
                "旧链接 /api/doc/download/%s 应可用（302/直接返回），实际 %s\n%s"
                % (entry["name"], resp.status, H.resp_detail(resp))
            )
        if len(resp.body) != entry["size_bytes"]:
            raise AssertionError("旧链接下载内容长度不一致")

    media_entry = ctx.by_tool.get("qrcode")
    if media_entry:
        resp = ctx.get("/api/media/download/" + urllib.parse.quote(media_entry["name"]))
        if resp.status != 200:
            raise AssertionError(
                "旧链接 /api/media/download/%s 应可用，实际 %s\n%s"
                % (media_entry["name"], resp.status, H.resp_detail(resp))
            )
        resp2 = ctx.get("/api/doc/download/" + urllib.parse.quote(media_entry["name"]))
        if resp2.status != 200:
            raise AssertionError(
                "旧链接 /api/doc/download 应能查到 media 文件 %s，实际 %s"
                % (media_entry["name"], resp2.status)
            )

    conv_entry = ctx.by_tool.get("convert")
    if conv_entry:
        resp = ctx.get("/api/ffmpeg/download/" + urllib.parse.quote(conv_entry["name"]))
        if resp.status != 200:
            raise AssertionError(
                "旧链接 /api/ffmpeg/download/%s 应可用，实际 %s"
                % (conv_entry["name"], resp.status)
            )


def check_history_populated(ctx: Ctx):
    data = jdata(ctx.get("/api/history?limit=100"), "/api/history（操作后）")
    items = data.get("items")
    total = data.get("total")
    if not isinstance(items, list) or not isinstance(total, int):
        raise AssertionError("history 数据结构非法")
    if total < 10:
        raise AssertionError(
            "文件类操作后历史仅 %d 条，应写入历史（API.md §4）" % total
        )
    tools = set()
    for item in items:
        validate_history_item(item, "/api/history")
        tools.add(item["tool"])
        if item.get("files"):
            entry = item["files"][0]
            if not entry["url"] or not entry["inline_url"]:
                raise AssertionError("历史 files[] 缺少可下载 URL：%r" % entry)
    # 时间倒序
    times = [parse_iso(item["created_at"]) for item in items]
    if times != sorted(times, reverse=True):
        raise AssertionError("历史记录未按时间倒序返回")
    expected = {"image-convert", "qrcode"}
    if getattr(ctx, "transcribe_task_url", None):
        expected.add("transcribe")
    missing = expected - tools
    if missing:
        raise AssertionError("历史缺少工具记录 %r，实际 %r" % (missing, sorted(tools)))


def check_history_limit(ctx: Ctx):
    data = jdata(ctx.get("/api/history?limit=2"), "/api/history?limit=2")
    items = data.get("items")
    if not isinstance(items, list) or len(items) > 2:
        raise AssertionError("limit=2 返回 %r 条" % (len(items) if isinstance(items, list) else items))


def check_history_delete_single(ctx: Ctx):
    # 新生成一条二维码记录，确保删除的是刚写入的历史
    data = jdata(
        ctx.post_json(
            "/api/tools/qrcode",
            tool_fields("qrcode", text="https://example.com/delete-me"),
            timeout=60,
        ),
        "qrcode（用于删除历史）",
    )
    expect_file_result(ctx, "qrcode-delete", data, category="media", preview="image")
    listing = jdata(ctx.get("/api/history?limit=5"), "/api/history（删除前）")
    items = listing.get("items") or []
    if not items:
        raise AssertionError("历史为空，无法测试单条删除")
    name = data["files"][0]["name"]
    item = next(
        (item for item in items if any(file.get("name") == name for file in item.get("files", []))),
        None,
    )
    if item is None:
        raise AssertionError("找不到本次生成的二维码历史")
    resp = ctx.delete("/api/history/" + urllib.parse.quote(item["id"]))
    if resp.status not in (200, 204):
        raise AssertionError(
            "DELETE /api/history/<id> 期望 200/204，实际 %s\n%s"
            % (resp.status, H.resp_detail(resp))
        )
    if resp.status == 200:
        jdata(resp, "DELETE /api/history/<id>")
    after = jdata(ctx.get("/api/history?limit=100"), "/api/history（删除后）")
    ids = [entry["id"] for entry in after.get("items") or []]
    if item["id"] in ids:
        raise AssertionError("删除单条后历史中仍存在 id=%r" % item["id"])


def check_history_delete_unknown(ctx: Ctx):
    resp = ctx.delete("/api/history/qa-not-a-real-id-000000")
    jerr(resp, "DELETE 未知历史", allowed=(404,), require_cjk=True)


def check_history_clear(ctx: Ctx):
    if ctx.data_dir is None or ctx.args.keep_history:
        raise H.SkipTest(
            "仅在自启动的隔离服务中清空历史，--keep-history 也会跳过"
        )
    resp = ctx.delete("/api/history")
    data = jdata(resp, "DELETE /api/history")
    cleared = data.get("cleared")
    if not isinstance(cleared, int) or cleared < 1:
        raise AssertionError("清空历史应返回 cleared>=1，实际 %r" % (cleared,))
    after = jdata(ctx.get("/api/history?limit=5"), "/api/history（清空后）")
    if after.get("total") != 0:
        raise AssertionError("清空后 total 应为 0，实际 %r" % (after.get("total"),))
    if after.get("items") != []:
        raise AssertionError("清空后 items 应为空数组，实际 %r" % (after.get("items"),))


def check_api_404_json(ctx: Ctx):
    resp = ctx.get("/api/definitely-not-a-real-endpoint")
    jerr(resp, "未知 API 404", allowed=(404,), require_cjk=False)


def check_method_405_json(ctx: Ctx):
    resp = ctx.get("/api/tools/checksum")  # 只允许 POST
    jerr(resp, "错误方法 405", allowed=(405,), require_cjk=False)


def check_unknown_task_404(ctx: Ctx):
    resp = ctx.get("/api/transcribe/qa-not-a-real-task")
    jerr(resp, "未知转写任务 404", allowed=(404,), require_cjk=False)


def check_missing_file_field(ctx: Ctx):
    resp = ctx.post(
        "/api/image/convert",
        fields=tool_fields("image-convert", format="png"),
        files=[],
    )
    jerr(resp, "缺 file 字段", allowed=(400, 422))


def check_wrong_format(ctx: Ctx):
    resp = ctx.post(
        "/api/image/convert",
        fields=tool_fields("image-convert", format="png"),
        files=[H.file_part("file", fixture("sample.txt"))],
    )
    jerr(resp, "错误文件格式", allowed=(400, 415, 422))


def check_unknown_encoding(ctx: Ctx):
    resp = ctx.post(
        "/api/text/convert-encoding",
        fields=tool_fields("text-encoding", **{"from": "utf-8", "to": "rot13"}),
        files=[H.file_part("file", fixture("sample.txt"))],
    )
    jerr(resp, "未知编码名", allowed=(400,))


def check_bad_pdf_pages(ctx: Ctx):
    for pages in ("abc", "99-120"):
        resp = ctx.post(
            "/api/pdf/split",
            fields=tool_fields("pdf-split", mode="range", pages=pages),
            files=[H.file_part("file", fixture("multi.pdf"))],
        )
        jerr(resp, "PDF 拆分非法页码 %r" % pages, allowed=(400,))


def check_unknown_model(ctx: Ctx):
    resp = ctx.post_json("/api/model", {"model": "definitely-not-a-model"})
    if (ctx.caps.get("whisper") or {}).get("package_available") is False:
        error = jerr(resp, "缺少 Whisper 运行库", allowed=(503,))
        assert error["code"] == "whisper_unavailable", error
    else:
        jerr(resp, "未知 Whisper 模型", allowed=(400,))


def check_empty_qrcode(ctx: Ctx):
    resp = ctx.post_json(
        "/api/tools/qrcode", tool_fields("qrcode", text="   "), timeout=60
    )
    jerr(resp, "二维码空文本", allowed=(400,))


def check_file_too_large_413(ctx: Ctx):
    """用 raw socket 声明超过 501 MiB 的 multipart 请求，且不发送请求体。

    标准 Werkzeug/Flask 会在读取 body 前直接返回 413（可无损验证，无需真的上传 500MB）。
    若服务端选择先读 body（WSGI 实现差异），则记为 SKIP 而非 FAIL。
    """
    parsed = urllib.parse.urlparse(ctx.base)
    if parsed.scheme != "http":
        raise H.SkipTest("仅对 http 服务用 raw socket 验证 413")
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    declared = 501 * 1024 * 1024 + 1
    request = (
        "POST /api/image/convert HTTP/1.1\r\n"
        "Host: %s:%d\r\n"
        "Content-Type: multipart/form-data; boundary=----toolboxqa413\r\n"
        "Content-Length: %d\r\n"
        "Connection: close\r\n\r\n" % (host, port, declared)
    ).encode("ascii")
    try:
        sock = socket.create_connection((host, port), timeout=8)
    except OSError as exc:
        raise H.SkipTest("无法建立 raw socket 连接：%s" % exc)
    data = b""
    try:
        sock.sendall(request)
        sock.settimeout(8)
        try:
            while len(data) < 65536:
                chunk = sock.recv(8192)
                if not chunk:
                    break
                data += chunk
        except (TimeoutError, socket.timeout):
            raise H.SkipTest("服务端未在读取 body 前返回 413（未能无损验证）")
    finally:
        sock.close()
    if not data:
        raise AssertionError("声明的超大 Content-Length 未得到任何 HTTP 响应")
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1", errors="replace").splitlines()
    status_line = lines[0] if lines else ""
    if "413" not in status_line:
        raise AssertionError(
            "声明 Content-Length=%d 应返回 413，实际 %r" % (declared, status_line)
        )
    content_type = ""
    for line in lines:
        if line.lower().startswith("content-type:"):
            content_type = line.split(":", 1)[1].strip()
    if "application/json" not in content_type.lower():
        raise AssertionError(
            "413 响应 Content-Type 应为 application/json，实际 %r" % content_type
        )
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except Exception as exc:
        raise AssertionError("413 响应体不是 JSON：%s；body=%r" % (exc, body[:300]))
    if payload.get("ok") is not False:
        raise AssertionError("413 响应 ok 必须为 false：%r" % (payload,))
    if payload.get("code") != "file_too_large":
        raise AssertionError("413 响应 code 应为 'file_too_large'：%r" % (payload,))
    error = payload.get("error") or ""
    if not H.has_cjk(error) or "500" not in error:
        raise AssertionError("413 error 应为中文 500 MiB 提示：%r" % (error,))


def check_reveal_route(ctx: Ctx):
    # API.md §5 对 /api/reveal 请求体描述不完整（契约歧义：url? path?），
    # 这里只验证路由存在 + JSON 信封，不实际弹出资源管理器。
    resp = ctx.post_json("/api/reveal", {})
    if resp.status == 404:
        raise AssertionError("POST /api/reveal 路由不存在（API.md §5 要求）")
    if resp.status not in (200, 400, 404, 422):
        raise AssertionError(
            "POST /api/reveal 响应状态异常：%s\n%s"
            % (resp.status, H.resp_detail(resp))
        )
    if resp.status != 404 and "application/json" not in resp.header("content-type").lower():
        raise AssertionError("POST /api/reveal 未返回 JSON 信封")
    payload = resp.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("ok"), bool):
        raise AssertionError("POST /api/reveal 响应不是 {ok:...} 信封：%r" % (payload,))


# ------------------------------------------------------------------ 硬化回归（P1/P2 审计修复）
def _qa_pdf(path: Path, pages: int = 2, encrypt: bool = False) -> Path:
    """在系统临时目录生成 QA 用 PDF（可加密），不污染仓库夹具。"""
    try:
        from pypdf import PdfWriter
    except ImportError as exc:  # pragma: no cover - 仓库依赖缺失时跳过
        raise H.SkipTest("pypdf 不可用，无法生成 PDF 用例夹具：%s" % exc)
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if encrypt:
        writer.encrypt(
            user_password="qa-pw123",
            owner_password="qa-owner456",
            algorithm="AES-128",
        )
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def _qa_temp_pdf(tag: str, **kwargs) -> Path:
    path = Path(tempfile.gettempdir()) / ("toolbox-qa-%s-%d.pdf" % (tag, os.getpid()))
    return _qa_pdf(path, **kwargs)


def _remove_qa_temp(*paths: Path) -> None:
    for path in paths:
        try:
            path.unlink()
        except OSError:
            pass


def check_encrypted_pdf_400(ctx: Ctx):
    """审计 B3：加密 PDF 在合并/拆分/压缩/提取文本都必须 400 + code=encrypted_pdf。"""
    encrypted = _qa_temp_pdf("encrypted", pages=2, encrypt=True)
    try:
        cases = [
            (
                "/api/pdf/merge",
                tool_fields("pdf-merge"),
                [
                    H.file_part("files", encrypted),
                    H.file_part("files", encrypted),
                ],
                "merge",
            ),
            (
                "/api/pdf/split",
                tool_fields("pdf-split", mode="range", pages="1"),
                [H.file_part("file", encrypted)],
                "split",
            ),
            (
                "/api/pdf/compress",
                tool_fields("pdf-compress"),
                [H.file_part("file", encrypted)],
                "compress",
            ),
            (
                "/api/pdf/extract-text",
                tool_fields("pdf-extract"),
                [H.file_part("file", encrypted)],
                "extract-text",
            ),
        ]
        for path, fields, files, label in cases:
            resp = ctx.post(path, fields=fields, files=files)
            payload = jerr(resp, "加密 PDF %s" % label, allowed=(400,))
            if payload.get("code") != "encrypted_pdf":
                raise AssertionError(
                    "加密 PDF %s 的 code 应为 'encrypted_pdf'：%r" % (label, payload)
                )
            if "加密" not in (payload.get("error") or ""):
                raise AssertionError(
                    "加密 PDF %s 的 error 应提示已加密：%r"
                    % (label, payload.get("error"))
                )
    finally:
        _remove_qa_temp(encrypted)


def check_pdf_page_limit_422(ctx: Ctx):
    """审计 B5：PDF 页数超过 config.PDF_PAGE_LIMIT 时返回 422。"""
    try:
        from toolbox import config as toolbox_config

        page_limit = int(toolbox_config.PDF_PAGE_LIMIT)
    except Exception as exc:
        raise H.SkipTest("无法读取 toolbox.config.PDF_PAGE_LIMIT：%s" % exc)
    oversized = _qa_temp_pdf("pages", pages=page_limit + 1)
    try:
        for path, fields, label in (
            ("/api/pdf/compress", tool_fields("pdf-compress"), "compress"),
            ("/api/pdf/extract-text", tool_fields("pdf-extract"), "extract-text"),
        ):
            resp = ctx.post(
                path,
                fields=fields,
                files=[H.file_part("file", oversized)],
                timeout=240,
            )
            payload = jerr(resp, "PDF 页数上限 %s" % label, allowed=(422,))
            if payload.get("code") != "pdf_too_many_pages":
                raise AssertionError(
                    "PDF 页数上限 %s 的 code 应为 'pdf_too_many_pages'：%r"
                    % (label, payload)
                )
    finally:
        _remove_qa_temp(oversized)


def check_markdown_xss_sanitized(ctx: Ctx):
    """审计 S1：Markdown 内联 HTML 必须清洗（script / on* / javascript:）。"""
    markup = (
        "# 标题\n\n<script>alert(1)</script>\n\n"
        "<img src=x onerror=alert(2)>\n\n"
        "[点我](javascript:alert(3))\n"
    )
    resp = ctx.post_json(
        "/api/tools/markdown-preview",
        tool_fields("markdown", text=markup),
        timeout=60,
    )
    data = jdata(resp, "markdown XSS")
    html = str(data.get("html") or "")
    lowered = html.lower()
    for needle in ("<script", "onerror", "javascript:", "alert(1)"):
        if needle in lowered:
            raise AssertionError("Markdown 输出未清洗 %r：%r" % (needle, html[:300]))
    if "<h1" not in lowered:
        raise AssertionError("Markdown 正常标题被误删：%r" % html[:300])


def check_origin_guard_403(ctx: Ctx):
    """审计 S2：跨站 Origin/Referer 的写请求 403，同源与无来源放行。"""
    body = tool_fields("qrcode", text="hi")
    evil = H.http(
        "POST",
        "/api/tools/qrcode",
        base=ctx.base,
        json_body=body,
        headers={"Origin": "http://evil.example"},
        timeout=60,
    )
    payload = jerr(evil, "跨站 Origin POST", allowed=(403,))
    if payload.get("code") != "cross_origin_forbidden":
        raise AssertionError("跨站请求 code 应为 'cross_origin_forbidden'：%r" % payload)
    same = H.http(
        "POST",
        "/api/tools/qrcode",
        base=ctx.base,
        json_body=body,
        headers={"Origin": ctx.base},
        timeout=60,
    )
    if same.status == 403:
        raise AssertionError("同源 Origin 不应被拦截：%s" % H.resp_detail(same))
    referer = H.http(
        "POST",
        "/api/tools/qrcode",
        base=ctx.base,
        json_body=body,
        headers={"Referer": "http://evil.example/page"},
        timeout=60,
    )
    jerr(referer, "跨站 Referer POST", allowed=(403,))


def check_extract_frames_limits(ctx: Ctx):
    """审计：抽帧频率 > 30 → 422（中文说明），不是含糊 400/500。"""
    resp = ctx.post(
        "/api/media/extract-frames",
        fields=tool_fields("extract-frames", fps="31"),
        files=[H.file_part("file", fixture("sample.mp4"))],
        timeout=60,
    )
    payload = jerr(resp, "截帧频率上限", allowed=(422,))
    if payload.get("code") != "fps_too_high":
        raise AssertionError("截帧频率上限 code 应为 'fps_too_high'：%r" % payload)


def check_html_csp_header(ctx: Ctx):
    """审计 S1/S2：pandoc 生成的 HTML 内联服务必须带 CSP sandbox 头（防脚本执行）。"""
    resp = ctx.post(
        "/api/doc/convert",
        fields=tool_fields("doc-convert", format="html"),
        files=[H.file_part("file", fixture("sample.md"))],
        timeout=120,
    )
    data = jdata(resp, "doc/convert → html")
    files, inline = expect_file_result(ctx, "doc-html-csp", data, preview=None)
    entry = files[0]
    if not entry["name"].lower().endswith((".html", ".htm")):
        raise H.SkipTest(
            "doc/convert 未生成 HTML 输出（本机 pandoc 差异）：%r" % (entry,)
        )
    csp = inline.header("content-security-policy")
    if "default-src 'none'" not in csp or "sandbox" not in csp:
        raise AssertionError("HTML 文件服务缺少 CSP sandbox 头：%r" % csp)
    nosniff = inline.header("x-content-type-options")
    if "nosniff" not in nosniff.lower():
        raise AssertionError(
            "HTML 文件服务缺少 X-Content-Type-Options: nosniff：%r" % nosniff
        )


# ------------------------------------------------------------------ 存储管理（WP4）
_STORAGE_FIELD_LABELS = ["输出文件", "占用空间", "历史记录", "临时上传"]
_STORAGE_CATEGORY_IDS = ["documents", "conversions", "transcriptions", "media"]
_CLEAN_FIELD_LABELS = ["删除文件", "释放空间", "保留历史"]
_HUMAN_SIZE_RE = r"^\d+(?:\.\d)? (?:B|KB|MB|GB)$"


def _human_size_like(value) -> bool:
    return isinstance(value, str) and re.fullmatch(_HUMAN_SIZE_RE, value) is not None


def check_storage_summary(ctx: Ctx):
    """GET /api/storage：字段、四类明细、历史/上传/总计契约。"""
    resp = ctx.get("/api/storage", timeout=60)
    payload = resp.json()
    data = jdata(resp, "GET /api/storage")
    if payload.get("message") != "存储统计":
        raise AssertionError("存储统计 message 应为「存储统计」：%r" % payload.get("message"))
    if data.get("kind") != "fields":
        raise AssertionError("存储统计 kind 应为 fields：%r" % data.get("kind"))
    fields = data.get("fields")
    if not isinstance(fields, list) or [item.get("label") for item in fields] != _STORAGE_FIELD_LABELS:
        raise AssertionError("存储统计 fields 标签不符合契约：%r" % (fields,))
    for item in fields:
        if not isinstance(item.get("value"), str) or not item["value"].strip():
            raise AssertionError("存储统计字段 value 必须是非空字符串：%r" % (item,))
    if not fields[0]["value"].endswith(" 个"):
        raise AssertionError("「输出文件」value 应以「个」结尾：%r" % fields[0]["value"])
    if not fields[2]["value"].endswith(" 条"):
        raise AssertionError("「历史记录」value 应以「条」结尾：%r" % fields[2]["value"])
    if not _human_size_like(fields[1]["value"]):
        raise AssertionError("「占用空间」value 不是合法大小：%r" % fields[1]["value"])
    if not _human_size_like(fields[3]["value"]):
        raise AssertionError("「临时上传」value 不是合法大小：%r" % fields[3]["value"])

    categories = data.get("categories")
    if not isinstance(categories, list):
        raise AssertionError("存储统计 categories 必须是列表：%r" % (categories,))
    if [category.get("id") for category in categories] != _STORAGE_CATEGORY_IDS:
        raise AssertionError(
            "存储统计 categories 顺序/ID 不符合契约：%r"
            % ([category.get("id") for category in categories],)
        )
    for category in categories:
        if not isinstance(category.get("label"), str) or not category["label"]:
            raise AssertionError("分类 label 必须是非空字符串：%r" % (category,))
        if not isinstance(category.get("files"), int) or category["files"] < 0:
            raise AssertionError("分类 files 必须是非负整数：%r" % (category,))
        if not isinstance(category.get("bytes"), int) or category["bytes"] < 0:
            raise AssertionError("分类 bytes 必须是非负整数：%r" % (category,))
        if not _human_size_like(category.get("human")):
            raise AssertionError("分类 human 不是合法大小：%r" % (category,))

    history = data.get("history")
    if not isinstance(history, dict):
        raise AssertionError("存储统计 history 必须是对象：%r" % (history,))
    for key in ("count", "missing"):
        if not isinstance(history.get(key), int) or history[key] < 0:
            raise AssertionError("history.%s 必须是非负整数：%r" % (key, history))
    uploads = data.get("uploads")
    if not isinstance(uploads, dict):
        raise AssertionError("存储统计 uploads 必须是对象：%r" % (uploads,))
    for key in ("files", "bytes"):
        if not isinstance(uploads.get(key), int) or uploads[key] < 0:
            raise AssertionError("uploads.%s 必须是非负整数：%r" % (key, uploads))
    if not _human_size_like(uploads.get("human")):
        raise AssertionError("uploads.human 不是合法大小：%r" % (uploads,))
    total = data.get("total")
    if not isinstance(total, dict):
        raise AssertionError("存储统计 total 必须是对象：%r" % (total,))
    for key in ("files", "bytes"):
        if not isinstance(total.get(key), int) or total[key] < 0:
            raise AssertionError("total.%s 必须是非负整数：%r" % (key, total))
    if not _human_size_like(total.get("human")):
        raise AssertionError("total.human 不是合法大小：%r" % (total,))
    if total["files"] != sum(category["files"] for category in categories):
        raise AssertionError("total.files 应等于四类之和：%r" % (total,))
    if total["bytes"] != sum(category["bytes"] for category in categories):
        raise AssertionError("total.bytes 应等于四类之和：%r" % (total,))
    if data.get("files") != [] or data.get("meta") != []:
        raise AssertionError("存储统计 files/meta 应为空列表：%r" % (data,))
    if data.get("text") is not None or data.get("html") is not None:
        raise AssertionError("存储统计 text/html 应为 null：%r" % (data,))
    if data.get("preview") is not None:
        raise AssertionError("存储统计 preview 应为 null：%r" % (data,))


def check_storage_clean_uploads(ctx: Ctx):
    """POST /api/storage/clean：只清 uploads，历史与其他文件保持不变。"""
    if ctx.data_dir is None:
        raise H.SkipTest("仅在自启动的隔离服务中清空临时上传")
    before = jdata(ctx.get("/api/storage", timeout=60), "clean 前存储统计")
    before_total_files = before["total"]["files"]
    before_history = before["history"]["count"]
    resp = ctx.post_json("/api/storage/clean", {"targets": ["uploads"]}, timeout=120)
    payload = resp.json()
    data = jdata(resp, "POST /api/storage/clean uploads")
    if payload.get("message") != "已清理":
        raise AssertionError("清理 message 应为「已清理」：%r" % payload.get("message"))
    if data.get("kind") != "fields":
        raise AssertionError("清理 kind 应为 fields：%r" % data.get("kind"))
    fields = data.get("fields")
    if not isinstance(fields, list) or [item.get("label") for item in fields] != _CLEAN_FIELD_LABELS:
        raise AssertionError("清理 fields 标签不符合契约：%r" % (fields,))
    if not str(fields[0].get("value", "")).isdigit():
        raise AssertionError("「删除文件」value 应为数字：%r" % (fields[0],))
    if not _human_size_like(fields[1].get("value")):
        raise AssertionError("「释放空间」value 不是合法大小：%r" % (fields[1],))
    if not str(fields[2].get("value", "")).endswith(" 条"):
        raise AssertionError("「保留历史」value 应以「条」结尾：%r" % (fields[2],))
    if data.get("categories") not in ([], None):
        raise AssertionError("清理响应 categories 应为空列表：%r" % (data.get("categories"),))
    if data.get("files") not in ([], None):
        raise AssertionError("清理响应 files 应为空列表：%r" % (data.get("files"),))

    after = jdata(ctx.get("/api/storage", timeout=60), "clean 后存储统计")
    if after["uploads"]["files"] != 0 or after["uploads"]["bytes"] != 0:
        raise AssertionError("清理 uploads 后临时上传应为 0：%r" % (after["uploads"],))
    if after["history"]["count"] != before_history:
        raise AssertionError("清理 uploads 不应改变历史记录数：%r" % (after["history"],))
    if after["total"]["files"] != before_total_files:
        raise AssertionError("清理 uploads 不应删除输出文件：%r" % (after["total"],))


def check_storage_clean_invalid_target(ctx: Ctx):
    """POST /api/storage/clean：未知 target / 非列表 body → 400 中文。"""
    resp = ctx.post_json("/api/storage/clean", {"targets": ["bogus"]}, timeout=60)
    payload = jerr(resp, "clean 未知 target", allowed=(400,))
    if payload.get("code") != "invalid_target":
        raise AssertionError("未知 target code 应为 'invalid_target'：%r" % payload)
    resp = ctx.post_json("/api/storage/clean", {"targets": "uploads"}, timeout=60)
    payload = jerr(resp, "clean targets 非列表", allowed=(400,))
    if payload.get("code") != "invalid_targets":
        raise AssertionError("targets 非列表 code 应为 'invalid_targets'：%r" % payload)


def check_delete_output_file(ctx: Ctx):
    """DELETE /api/files/<category>/<name>：删除刚生成的输出并同步历史。"""
    resp = ctx.post(
        "/api/tools/qrcode",
        fields=tool_fields("qrcode", text="删除用例 https://example.com/qa-delete"),
        timeout=60,
    )
    data = jdata(resp, "删除用例：生成二维码")
    files = data.get("files") or []
    if not files:
        raise AssertionError("二维码未生成输出文件：%r" % (data,))
    entry = files[0]
    category = entry.get("category")
    name = entry.get("name")
    if category not in _STORAGE_CATEGORY_IDS or not name:
        raise AssertionError("二维码输出条目缺少 category/name：%r" % (entry,))
    resp = ctx.delete("/api/files/%s/%s" % (category, name), timeout=60)
    payload = resp.json()
    deleted = jdata(resp, "DELETE /api/files")
    if payload.get("message") != "已删除":
        raise AssertionError("删除 message 应为「已删除」：%r" % payload.get("message"))
    if deleted.get("kind") != "data":
        raise AssertionError("删除 kind 应为 data：%r" % deleted.get("kind"))
    updated = deleted.get("files")
    if not isinstance(updated, list) or not any(item is None for item in updated):
        raise AssertionError("删除后历史条目 files 清空应返回 null：%r" % (updated,))
    gone = ctx.get(entry["inline_url"], timeout=60)
    if gone.status != 404:
        raise AssertionError("删除后文件仍可访问：%s" % H.resp_detail(gone))
    resp = ctx.delete("/api/files/%s/%s" % (category, name), timeout=60)
    payload = jerr(resp, "重复删除输出文件", allowed=(404,))
    if payload.get("code") != "file_not_found":
        raise AssertionError("重复删除 code 应为 'file_not_found'：%r" % payload)


def check_delete_file_errors(ctx: Ctx):
    """DELETE /api/files：不存在 404、非法类别 400、路径分隔符/穿越 400。"""
    resp = ctx.delete("/api/files/documents/no-such-file-qa.pdf", timeout=60)
    payload = jerr(resp, "DELETE 不存在文件", allowed=(404,))
    if payload.get("code") != "file_not_found":
        raise AssertionError("不存在文件 code 应为 'file_not_found'：%r" % payload)
    resp = ctx.delete("/api/files/not-a-category/a.pdf", timeout=60)
    payload = jerr(resp, "DELETE 非法类别", allowed=(400,))
    if payload.get("code") != "invalid_category":
        raise AssertionError("非法类别 code 应为 'invalid_category'：%r" % payload)
    resp = ctx.delete("/api/files/documents/..%5Cescape.txt", timeout=60)
    payload = jerr(resp, "DELETE 反斜杠穿越", allowed=(400,))
    if payload.get("code") not in ("invalid_name", "invalid_path"):
        raise AssertionError("反斜杠穿越 code 应为 invalid_name/invalid_path：%r" % payload)
    resp = ctx.delete("/api/files/documents/..%2Fescape.txt", timeout=60)
    if resp.status == 400:
        jerr(resp, "DELETE 编码斜杠穿越", allowed=(400,))
    elif resp.status != 404:
        raise AssertionError("编码斜杠穿越应返回 400（或路由层 404）：%s" % H.resp_detail(resp))


# ------------------------------------------------------------------ 二轮缺陷修复（A1-A7/H1-H2）
def _engine_status(ctx: Ctx, engine_id: str) -> dict:
    engines = (ctx.caps or {}).get("engines") or []
    return next(
        (e for e in engines if isinstance(e, dict) and e.get("id") == engine_id), {}
    )


def _storage_snapshot(ctx: Ctx) -> dict:
    """取用于「不得变化」断言的稳定存储字段（历史条数 + 输出文件数/字节）。"""
    data = jdata(ctx.get("/api/storage", timeout=60), "存储统计快照")
    return {
        "history": data["history"]["count"],
        "files": data["total"]["files"],
        "bytes": data["total"]["bytes"],
    }


def check_storage_clean_body_guard(ctx: Ctx):
    """审计 A2：清理端点请求体解析失败/缺 targets 必须 400，绝不隐式按「全部」清理。"""
    before = _storage_snapshot(ctx)
    resp = H.http(
        "POST",
        "/api/storage/clean",
        base=ctx.base,
        raw=b'{"targets": ["uploads"]',
        headers={"Content-Type": "application/json"},
        timeout=60,
    )
    payload = jerr(resp, "clean 截断 JSON 体", allowed=(400,))
    if payload.get("code") != "invalid_body":
        raise AssertionError("截断 JSON 体 code 应为 'invalid_body'：%r" % payload)
    resp = H.http(
        "POST",
        "/api/storage/clean",
        base=ctx.base,
        raw=b"",
        headers={"Content-Type": "application/json"},
        timeout=60,
    )
    payload = jerr(resp, "clean 空请求体", allowed=(400,))
    if payload.get("code") != "missing_targets":
        raise AssertionError("空请求体 code 应为 'missing_targets'：%r" % payload)
    resp = H.http(
        "POST",
        "/api/storage/clean",
        base=ctx.base,
        raw=b"targets=uploads",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=60,
    )
    payload = jerr(resp, "clean 表单体", allowed=(400,))
    if payload.get("code") != "invalid_body":
        raise AssertionError("表单体 code 应为 'invalid_body'：%r" % payload)
    resp = ctx.post_json("/api/storage/clean", {"targets": []}, timeout=60)
    payload = jerr(resp, "clean 空 targets 数组", allowed=(400,))
    if payload.get("code") != "invalid_targets":
        raise AssertionError(
            "空 targets 数组 code 应为 'invalid_targets'（显式拒绝而非静默全清）：%r"
            % payload
        )
    after = _storage_snapshot(ctx)
    if after != before:
        raise AssertionError(
            "非法/空清理请求不应改变存储或历史：before=%r after=%r" % (before, after)
        )
    print("      [A2] 截断/空/表单体/空数组均 400，存储与历史未变化")


def check_json_array_body_400(ctx: Ctx):
    """审计 A3：JSON 数组体 → 400 invalid_body（不得 AttributeError 500）。"""
    cases = [
        ("POST /api/tools/qrcode", "/api/tools/qrcode", [{"text": "hi"}]),
        ("POST /api/tools/markdown-preview", "/api/tools/markdown-preview", ["# hi"]),
        ("POST /api/reveal", "/api/reveal", ["/api/files/media/x.png"]),
        ("POST /api/model", "/api/model", ["base"]),
    ]
    for label, path, body in cases:
        resp = H.http("POST", path, base=ctx.base, json_body=body, timeout=60)
        payload = jerr(resp, label + " 数组体", allowed=(400,))
        if payload.get("code") != "invalid_body":
            raise AssertionError(
                "%s 数组体 code 应为 'invalid_body'：%r" % (label, payload)
            )
    print("      [A3] qrcode/markdown/reveal/model 数组体均 400 invalid_body")


def check_number_overflow_400(ctx: Ctx):
    """审计 A1：畸形超大数字参数 → 400 invalid_field（不得 OverflowError 500）。"""
    huge = "1" + "0" * 400 + ".0"
    cases = [
        (
            "图片质量",
            "/api/image/convert",
            tool_fields("image-convert", format="webp", quality=huge),
            [H.file_part("file", fixture("sample.png"))],
        ),
        (
            "GIF 帧率",
            "/api/media/video-to-gif",
            tool_fields("video-gif", start="0", duration="1", fps=huge, width="160"),
            [H.file_part("file", fixture("sample.mp4"))],
        ),
        (
            "裁剪起始",
            "/api/media/audio-trim",
            tool_fields("audio-trim", start=huge, duration="1"),
            [H.file_part("file", fixture("sample.wav"))],
        ),
    ]
    for label, path, fields, files in cases:
        resp = ctx.post(path, fields=fields, files=files, timeout=120)
        payload = jerr(resp, "超大数字参数：" + label, allowed=(400,))
        if payload.get("code") != "invalid_field":
            raise AssertionError(
                "%s code 应为 'invalid_field'：%r" % (label, payload)
            )
    print("      [A1] quality/fps/start 超长数字均 400 invalid_field")


def check_audio_trim_bounds(ctx: Ctx):
    """审计 A7：起始时间超出音频时长 → 400 invalid_time，不得生成 200 + 空音频。"""
    resp = ctx.post(
        "/api/media/audio-trim",
        fields=tool_fields("audio-trim", start="600", duration="2"),
        files=[H.file_part("file", fixture("sample.wav"))],
        timeout=120,
    )
    payload = jerr(resp, "音频裁剪起始时间超出时长", allowed=(400,))
    if payload.get("code") != "invalid_time":
        raise AssertionError("起始时间越界 code 应为 'invalid_time'：%r" % payload)
    if "起始时间" not in str(payload.get("error") or ""):
        raise AssertionError("错误文案应说明起始时间：%r" % payload.get("error"))
    print("      [A7] start=600s 超出 sample.wav 时长 → 400 invalid_time")


def check_output_limits(ctx: Ctx):
    with tempfile.TemporaryDirectory(prefix="toolbox-qa-limits-") as tmp:
        root = Path(tmp)
        pdf = _qa_pdf(root / "single.pdf", pages=1)
        result = ctx.post(
            "/api/pdf/split",
            fields={"pages": ",".join(["1"] * (_config.PDF_PAGE_LIMIT + 1))},
            files=[H.file_part("file", pdf)],
        )
        assert jerr(result, "PDF 输出累计页数", allowed=(422,))["code"] == "pdf_too_many_pages"
        from PIL import Image

        photo = root / "photo.png"
        with Image.new("RGB", (1000, 1000)) as image:
            image.save(photo)
        result = ctx.post(
            "/api/image/resize", fields={"percent": "1000"}, files=[H.file_part("file", photo)],
        )
        assert jerr(result, "缩放输出像素", allowed=(422,))["code"] == "image_too_many_pixels"


def check_pdf_long_token_400(ctx: Ctx):
    """审计 A6：超长数字页码/份数 token → 400（不得 ValueError 500）。"""
    long_token = "9" * 5000
    resp = ctx.post(
        "/api/pdf/split",
        fields=tool_fields("pdf-split", mode="parts", pages=long_token),
        files=[H.file_part("file", fixture("sample.pdf"))],
        timeout=120,
    )
    payload = jerr(resp, "PDF 拆分超长份数", allowed=(400,))
    if payload.get("code") != "invalid_parts":
        raise AssertionError("超长份数 code 应为 'invalid_parts'：%r" % payload)
    resp = ctx.post(
        "/api/pdf/split",
        fields=tool_fields("pdf-split", mode="range", pages=long_token),
        files=[H.file_part("file", fixture("sample.pdf"))],
        timeout=120,
    )
    payload = jerr(resp, "PDF 拆分超长页码", allowed=(400,))
    if payload.get("code") != "invalid_pages":
        raise AssertionError("超长页码 code 应为 'invalid_pages'：%r" % payload)
    print("      [A6] 5000 位数字 token（parts/range）均 400")


def check_transcribe_done_retention(ctx: Ctx):
    """审计 A4：done 任务连续轮询返回同一 result（保留 1 小时，不是首次轮询删除）。"""
    task_url = getattr(ctx, "transcribe_task_url", "")
    if not task_url:
        raise H.SkipTest("转写用例未完成（无可复用任务）")
    first = jdata(H.http("GET", task_url, base=ctx.base, timeout=60), "done 任务首次复核")
    second = jdata(H.http("GET", task_url, base=ctx.base, timeout=60), "done 任务二次复核")
    if first.get("status") != "done" or second.get("status") != "done":
        raise AssertionError(
            "done 任务重复轮询应保持 done：%r / %r"
            % (first.get("status"), second.get("status"))
        )
    first_files = sorted(
        f.get("name") for f in (first.get("result") or {}).get("files") or []
    )
    second_files = sorted(
        f.get("name") for f in (second.get("result") or {}).get("files") or []
    )
    if not first_files or first_files != second_files:
        raise AssertionError(
            "done 任务重复轮询的 files 应一致：%r vs %r" % (first_files, second_files)
        )
    print(
        "      [A4] done 任务连续两次轮询均 200 且 files 一致（%d 个）"
        % len(first_files)
    )


def check_delete_occupied_500(ctx: Ctx):
    """审计 A5：文件被占用删除失败 → 500 且历史引用不变（先删文件再改历史）。"""
    if os.name != "nt":
        raise H.SkipTest("仅 Windows 能模拟跨进程文件占用（POSIX 允许删除打开中的文件）")
    if ctx.data_dir is None:
        raise H.SkipTest("复用外部服务时无法确定其数据目录，跳过文件占用用例")
    resp = ctx.post(
        "/api/tools/qrcode",
        fields=tool_fields("qrcode", text="占用删除用例 https://example.com/qa-locked"),
        timeout=60,
    )
    data = jdata(resp, "占用删除：生成二维码")
    files = data.get("files") or []
    if not files:
        raise AssertionError("二维码未生成输出文件：%r" % data)
    entry = files[0]
    category = entry.get("category")
    name = entry.get("name")
    if category not in ALLOWED_CATEGORIES or not name:
        raise AssertionError("二维码输出条目缺少 category/name：%r" % entry)
    path = ctx.data_dir / "output" / category / name
    if not path.is_file():
        raise AssertionError("无法定位刚生成的输出文件：%s" % path)
    before = _storage_snapshot(ctx)
    handle = open(path, "rb")
    try:
        resp = ctx.delete("/api/files/%s/%s" % (category, name), timeout=60)
        payload = jerr(resp, "占用文件 DELETE", allowed=(500,))
        if payload.get("code") != "delete_failed":
            raise AssertionError("删除失败 code 应为 'delete_failed'：%r" % payload)
    finally:
        handle.close()
    after = _storage_snapshot(ctx)
    if after != before:
        raise AssertionError(
            "删除失败时历史/存储不得变化：before=%r after=%r" % (before, after)
        )
    if not path.is_file():
        raise AssertionError("删除失败时文件应保留：%s" % path)
    jdata(
        ctx.delete("/api/files/%s/%s" % (category, name), timeout=60),
        "占用解除后 DELETE",
    )
    print("      [A5] 占用中 DELETE → 500 delete_failed 且历史未丢；解除后删除成功")


def check_history_bad_encoding(ctx: Ctx):
    """审计 H1：历史文件含非法 UTF-8 → 先备份 .corrupt-* 再重建，读取/写入均正常。"""
    if ctx.data_dir is None:
        raise H.SkipTest("仅在自启动的隔离服务中修改历史文件")
    history_path = ctx.data_dir / "output" / ".history.json"
    if not history_path.parent.is_dir():
        raise H.SkipTest("无法定位历史文件目录：%s" % history_path.parent)
    existing = set(history_path.parent.glob(".history.corrupt-*.json"))
    history_path.write_bytes(b"\xff\xfe\x00bad-history")
    try:
        payload = jdata(
            ctx.get("/api/history", timeout=60), "坏编码后 GET /api/history"
        )
        if payload.get("total") != 0:
            raise AssertionError(
                "非法 UTF-8 历史应先备份并重建为空：total=%r" % payload.get("total")
            )
        backups = set(history_path.parent.glob(".history.corrupt-*.json")) - existing
        if not backups:
            raise AssertionError("非法 UTF-8 历史文件应先备份为 .history.corrupt-*.json")
        resp = ctx.post(
            "/api/tools/qrcode",
            fields=tool_fields("qrcode", text="坏编码恢复用例 https://example.com/qa-utf8"),
            timeout=60,
        )
        jdata(resp, "坏编码后写入新记录")
        payload = jdata(ctx.get("/api/history", timeout=60), "坏编码后新历史")
        if (payload.get("total") or 0) < 1:
            raise AssertionError(
                "坏编码备份后新的历史应可写入：%r" % payload.get("total")
            )
    finally:
        for backup in set(history_path.parent.glob(".history.corrupt-*.json")) - existing:
            try:
                backup.unlink()
            except OSError:
                pass
    print("      [H1] 非法 UTF-8 历史已备份并重建，新记录写入正常")


def check_empty_doc_400(ctx: Ctx):
    """审计 H2：0 字节文档 → 400 invalid_doc（而不是 pandoc process_failed 500）。"""
    pandoc = _engine_status(ctx, "pandoc")
    if not pandoc.get("available", True):
        raise H.SkipTest("Pandoc 不可用")
    with tempfile.TemporaryDirectory(prefix="toolbox-qa-empty-doc-") as tmp:
        empty = Path(tmp) / "empty.docx"
        empty.write_bytes(b"")
        resp = ctx.post(
            "/api/doc/convert",
            fields=tool_fields("doc-convert", format="md"),
            files=[H.file_part("file", empty)],
            timeout=120,
        )
    if resp.status == 503:
        raise H.SkipTest("Pandoc 不可用（503）")
    payload = jerr(resp, "0 字节文档转换", allowed=(400,))
    if payload.get("code") != "invalid_doc":
        raise AssertionError("空文档 code 应为 'invalid_doc'：%r" % payload)
    print("      [H2] 0 字节 docx → 400 invalid_doc")


# ================================================================== 主流程
CHECKS: list[tuple[str, object]] = []


def build_checks():
    sections = [
        (
            "基础接口（GET）",
            [
                ("GET /api/health", check_health),
                ("GET /api/capabilities", check_capabilities),
                ("GET /api/models", check_models),
                ("POST /api/model 切换 base", check_model_switch),
                ("GET /api/history（初始）", check_history_initial),
                ("GET /api/ffmpeg/formats", check_ffmpeg_formats),
                ("GET /api/doc/formats", check_doc_formats),
                ("GET /api/ocr/languages", check_ocr_languages),
                ("已移除的助手接口返回 404", check_removed_chat_routes),
                ("GET / 首页 HTML", check_index_page),
            ],
        ),
        (
            "23 工具接口（本地可执行）",
            [
                ("ffmpeg/convert 音频转 MP3", check_convert),
                ("后台转码完成可重复查询，完成后保留成品", check_conversion_job),
                ("视频转码保留双音轨及兼容的双字幕轨", check_convert_multi_audio),
                ("image/convert PNG→WebP", check_image_convert),
                ("GIF 转换与缩放保留帧、时长、循环及透明区", check_image_gif_animation),
                ("APNG 和动图 WebP 转换与缩放保留帧、时序、透明区及封面", check_resize_apng_and_animated_webp),
                ("image/convert 透明PNG→JPEG（缺陷3）", check_image_alpha_to_jpeg),
                ("image/resize 50%", check_image_resize),
                ("图片批量 ZIP 保留同名图片与原始成品数据", check_image_batch_archive),
                ("image/to-pdf 两张图", check_image_to_pdf),
                ("图片处理保留照片方向及 TIFF 全部页面", check_image_orientation_and_tiff),
                ("tools/qrcode", check_qrcode),
                ("tools/checksum", check_checksum),
                ("tools/markdown-preview", check_markdown),
                ("pdf/merge", check_pdf_merge),
                ("PDF 合并和拆分保留书签、链接及表单，合并保留附件", check_pdf_document_structure),
                ("PDF 页面缩略图、重排旋转删页与保留结构", check_pdf_page_management),
                ("pdf/split range", check_pdf_split_range),
                ("pdf/split parts", check_pdf_split_parts),
                ("pdf/extract-text", check_pdf_extract),
                ("pdf/compress", check_pdf_compress),
                ("text/convert-encoding GBK→UTF-8", check_text_encoding),
                ("text/convert-encoding auto→UTF-8", check_text_encoding_auto),
                ("text/csv-to-json", check_csv_to_json),
                ("CSV 多编码歧义、显式编码、BOM 与缺失引号", check_csv_source_encoding),
                ("CSV 重名列与已有编号列保留所有数据", check_csv_duplicate_headers),
                ("CSV 行多于表头仍保留单元格和原列", check_csv_extra_cells),
                ("CSV 分隔符、BOM 与 JSON 类型往返", check_csv_options),
                ("CSV 长字段往返与稀疏表展开限制", check_csv_large_values),
                ("text/json-to-csv", check_json_to_csv),
                ("CSV 高精度小数往返", check_csv_precision),
                ("doc/convert MD→DOCX", check_doc_convert_md_to_docx),
                ("doc/convert DOCX→MD", check_doc_convert_docx_to_md),
                ("文档转换保留内嵌图片并报告缺少的资源", check_docx_to_html_images),
                ("media/audio-trim", check_audio_trim),
                ("media/pitch-speed", check_pitch_speed),
                ("media/video-to-gif", check_video_to_gif),
                ("media/extract-frames", check_extract_frames),
                ("media/burn-subtitles", check_burn_subtitles),
                ("字幕烧录保留双音轨、单音轨和无音轨", check_burn_audio_tracks),
                ("字幕格式转换：混合编码、畸形字幕、SRT 下载", check_subtitle_convert),
                ("ocr 图片转文字", check_ocr),
                ("transcribe 异步转写（2s wav）", check_transcribe),
                ("烧录字幕转换生成的 SRT", check_burn_converted_subtitle),
                ("SRT 转 ASS 保留原名和基础样式，偏移后直接烧录", check_ass_conversion_and_burn),
                ("烧录语音识别生成的 SRT", check_burn_transcription_subtitle),
                ("后台任务摘要与参数", check_task_registry),
                ("校订 SRT 另存、历史与烧录", check_edit_srt),
                ("字幕校订无效条目保护", check_invalid_edits),
                ("拒绝无效或缺失的字幕引用", check_burn_invalid_reference),
            ],
        ),
        (
            "文件服务与旧链接兼容",
            [
                ("/api/files 不存在文件 404", check_files_missing),
                ("/api/files 未知分类 404", check_files_unknown_category),
                ("/api/files 目录穿越拦截", check_files_traversal),
                ("旧下载链接兼容", check_legacy_downloads),
                ("POST /api/reveal（契约歧义，仅信封）", check_reveal_route),
            ],
        ),
        (
            "历史记录",
            [
                ("历史写入与字段", check_history_populated),
                ("history?limit 生效", check_history_limit),
                ("DELETE /api/history/<id> 单条", check_history_delete_single),
                ("DELETE /api/history/<未知id> 404", check_history_delete_unknown),
                ("DELETE /api/history 清空", check_history_clear),
            ],
        ),
        (
            "错误分支",
            [
                ("未知 API 404 JSON", check_api_404_json),
                ("错误方法 405 JSON", check_method_405_json),
                ("未知转写任务 404", check_unknown_task_404),
                ("缺 file 字段 400", check_missing_file_field),
                ("错误文件格式 4xx", check_wrong_format),
                ("未知编码名 400", check_unknown_encoding),
                ("PDF 拆分非法页码 400", check_bad_pdf_pages),
                ("未知模型或缺少 Whisper 运行库", check_unknown_model),
                ("二维码空文本 400", check_empty_qrcode),
                ("413 超大文件（raw socket）", check_file_too_large_413),
            ],
        ),
        (
            "硬化回归（P1/P2 审计修复）",
            [
                ("加密 PDF merge 400", check_encrypted_pdf_400),
                ("PDF 页数上限 422", check_pdf_page_limit_422),
                ("Markdown XSS 清洗", check_markdown_xss_sanitized),
                ("跨站 Origin/Referer 403", check_origin_guard_403),
                ("截帧频率上限 422", check_extract_frames_limits),
                ("HTML 内联服务 CSP", check_html_csp_header),
            ],
        ),
        (
            "存储管理（WP4）",
            [
                ("GET /api/storage 契约字段", check_storage_summary),
                ("POST /api/storage/clean 只清 uploads", check_storage_clean_uploads),
                ("POST /api/storage/clean 未知 target 400", check_storage_clean_invalid_target),
                ("DELETE 输出文件 + 历史同步", check_delete_output_file),
                ("DELETE 错误分支（404/类别/穿越）", check_delete_file_errors),
            ],
        ),
        (
            "二轮修复（A1-A7/H1-H2）",
            [
                ("A2 clean 请求体破坏性守卫 400", check_storage_clean_body_guard),
                ("A3 JSON 数组体 400 invalid_body", check_json_array_body_400),
                ("A1 超大数字参数 400", check_number_overflow_400),
                ("A4 转写 done 重复轮询 200", check_transcribe_done_retention),
                ("A5 占用文件删除失败不丢历史", check_delete_occupied_500),
                ("A6 PDF 超长数字 token 400", check_pdf_long_token_400),
                ("图片缩放和 PDF 拆分输出限制", check_output_limits),
                ("A7 音频裁剪起始越界 400", check_audio_trim_bounds),
                ("H1 历史非法 UTF-8 自愈", check_history_bad_encoding),
                ("H2 空文档 400 invalid_doc", check_empty_doc_400),
            ],
        ),
    ]
    return sections


def resolve_base(args) -> tuple[str, bool]:
    """返回 (base, should_start_server)。"""
    explicit = args.base or os.environ.get("TEST_BASE") or os.environ.get("TOOLBOX_TEST_BASE")
    if explicit:
        return H.parse_base(explicit), False
    return "http://127.0.0.1:%d" % args.port, True


def main(argv=None) -> int:
    H.setup_stdout()
    parser = argparse.ArgumentParser(description=f"Toolbox {H.VERSION} API 冒烟测试")
    parser.add_argument("--port", type=int, default=H.DEFAULT_PORT, help="自动启动服务所用端口（默认 5099）")
    parser.add_argument("--base", default=None, help="复用已运行服务的 URL（也可用 TEST_BASE 环境变量）")
    parser.add_argument("--no-server", action="store_true", help="不自动启动服务，只连已有 base")
    parser.add_argument("--keep-server", action="store_true", help="测试结束后保留测试服务进程")
    parser.add_argument(
        "--keep-history",
        action="store_true",
        help="跳过 DELETE /api/history 全局清空（多实例共享 history 时用；清空用例记 SKIP）",
    )
    parser.add_argument("--transcribe-timeout", type=float, default=300, help="转写轮询超时秒数（默认 300）")
    parser.add_argument("--json-out", default=None, help="结果 JSON 输出路径")
    parser.add_argument("--list", action="store_true", help="只列出测试项")
    args = parser.parse_args(argv)

    sections = build_checks()
    if args.list:
        for section, checks in sections:
            print("== %s ==" % section)
            for name, _fn in checks:
                print("  - %s" % name)
        return 0

    if not H.FIXTURES.exists() or not (H.FIXTURES / "sample.wav").exists():
        print("夹具缺失：%s\n请先运行：py tests/make_fixtures.py" % H.FIXTURES)
        return 2

    base, should_start = resolve_base(args)
    server = None
    if should_start and not args.no_server:
        try:
            server = H.start_server(port=args.port, keep_data=args.keep_server)
        except Exception as exc:
            print("基础设施错误：无法启动隔离测试服务")
            print(str(exc))
            return 2
    else:
        if not H.wait_health(base, timeout=30):
            print("基础设施错误：%s 不可达（/api/health 未就绪）" % base)
            return 2
        print("复用已有服务：%s" % base)

    reporter = H.Reporter(f"Toolbox {H.VERSION} API 冒烟")
    ctx = Ctx(base, reporter, args, server.data_dir if server else None)
    print("测试服务：%s" % base)
    print("夹具目录：%s" % H.FIXTURES)
    print("环境：%s" % json.dumps(
        {
            "ffmpeg": (ctx.meta.get("ffmpeg") or {}).get("version", "")[:60],
            "pandoc": (ctx.meta.get("pandoc") or {}).get("version", ""),
            "tesseract": (ctx.meta.get("tesseract") or {}).get("languages", []),
            "whisper_models": (ctx.meta.get("whisper_cache") or {}).get("models", []),
            "ffmpeg_subtitles": ctx.meta.get("ffmpeg_subtitles_ok"),
        },
        ensure_ascii=False,
    ))

    try:
        for section, checks in sections:
            reporter.section(section)
            for name, fn in checks:
                reporter.check(name, lambda fn=fn: fn(ctx))
    finally:
        if server is not None and not args.keep_server:
            server.stop()
            print("\n[stop] 测试服务已停止")
        elif server is not None:
            print("\n[keep] 测试服务保留在 %s（pid=%s）" % (server.base, server.proc.pid if server.proc else "?"))

    code = reporter.summary()
    out = args.json_out or str(H.artifact_path("api-results.json"))
    try:
        reporter.dump_json(Path(out))
        print("结果 JSON：%s" % out)
    except Exception as exc:  # noqa: BLE001
        print("结果 JSON 写入失败：%s" % exc)
    return code


if __name__ == "__main__":
    sys.exit(main())
