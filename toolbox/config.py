"""工具箱全局配置：路径、限制、格式与版本常量。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

VERSION = "2.9.1"
APP_NAME = "多媒体工具箱"

# ── 运行形态 ───────────────────────────────────────────────
# 源码运行（py app.py / run.bat）：数据仍留在项目目录，行为与 2.0 完全一致。
# 打包运行（启动器带内置 runtime，或显式设置 TOOLBOX_DATA_DIR）：数据写入用户可写目录。
APP_DIR = Path(__file__).resolve().parent.parent
IS_FROZEN = bool(getattr(sys, "frozen", False)) or os.environ.get("TOOLBOX_FROZEN") == "1"
IS_PACKAGED = IS_FROZEN or bool(os.environ.get("TOOLBOX_DATA_DIR"))


def _resolve_data_dir() -> Path:
    override = os.environ.get("TOOLBOX_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if IS_FROZEN:
        base = (
            os.environ.get("LOCALAPPDATA")
            or os.environ.get("APPDATA")
            or str(Path.home())
        )
        return Path(base) / "Toolbox"
    return APP_DIR


# ── 路径 ───────────────────────────────────────────────────
BASE_DIR = APP_DIR  # 兼容旧代码：只读资源目录（static / templates）
DATA_DIR = _resolve_data_dir()
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "output"
HISTORY_FILE = OUTPUT_DIR / ".history.json"
LOG_DIR = DATA_DIR / "logs"
MODELS_DIR = DATA_DIR / "models"
COMPONENTS_DIR = DATA_DIR / "components"

# 引擎搜索目录：打包内置 bin/ 优先 → 用户组件目录 → 系统 PATH（由 capabilities._which 兜底）
BIN_DIRS = [APP_DIR / "bin", DATA_DIR / "bin", COMPONENTS_DIR / "bin"]
# Tesseract 语言包搜索目录：用户扩展优先（便携版用户可把语言包放进数据目录），
# 其次可选组件目录，最后打包内置目录；TESSDATA_DIR 取第一个存在的目录（保持原有语义）。
TESSDATA_DIRS = [
    DATA_DIR / "bin" / "tessdata",
    COMPONENTS_DIR / "bin" / "tessdata",
    COMPONENTS_DIR / "tessdata",
    APP_DIR / "bin" / "tessdata",
]
TESSDATA_DIR = next((path for path in TESSDATA_DIRS if path.is_dir()), None)

CATEGORIES = ("transcriptions", "conversions", "documents", "media")
OUTPUT_DIRS = {name: OUTPUT_DIR / name for name in CATEGORIES}

# ── 限制 ───────────────────────────────────────────────────
MAX_CONTENT_LENGTH = 500 * 1024 * 1024  # 每次提交的文件总量，或非 multipart 请求体。
MULTIPART_OVERHEAD = 1024 * 1024  # 仅给表单头、边界与参数额外预留 1 MiB。
UPLOAD_LIMIT_MESSAGE = "每次提交的文件合计不能超过 500 MiB，含表单的请求不能超过 501 MiB。"
HISTORY_LIMIT = 100
HISTORY_VERSION = 1
TEXT_FILE_LIMIT = 32 * 1024 * 1024  # 文本 / JSON / CSV 类工具单文件上限（32 MB）
CSV_CELL_LIMIT = 5_000_000  # 按表头展开后的数据单元格数，含缺失字段
TABLE_JSON_OUTPUT_LIMIT = 128 * 1024 * 1024  # CSV 转 JSON 时每行都会重复列名
PDF_PAGE_LIMIT = 500  # 单次 PDF 操作页数上限（防止大文件内存爆炸）
IMAGE_PIXEL_LIMIT = 64_000_000  # 单张解码或缩放输出像素
IMAGE_PDF_PIXEL_LIMIT = 96_000_000  # 单次图片转 PDF 的累计解码像素
IMAGE_BATCH_LIMIT = 20
SUBTITLE_BATCH_LIMIT = 20
SUBTITLE_FILE_LIMIT = 4 * 1024 * 1024


def http_port(explicit=None) -> int:
    """Read the environment only when an HTTP endpoint needs a default port."""
    raw = os.environ.get("TOOLBOX_PORT", "5000") if explicit is None else str(explicit)
    raw = raw.strip()
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 5 or not 1 <= int(raw) <= 65535:
        raise ValueError("监听端口应为 1 到 65535 的整数。请检查 TOOLBOX_PORT 或使用 --port 5055 指定端口。")
    return int(raw)

# ── Whisper ────────────────────────────────────────────────
WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3", "turbo"]

MODEL_SIZES_MB = {
    "tiny": 72, "base": 139, "small": 461,
    "medium": 1460, "large-v3": 2945, "turbo": 1550,
}

# 与 whisper._MODELS 中 URL 的文件名保持一致（不 import whisper 也能探测缓存）
MODEL_FILENAMES = {
    "tiny": "tiny.pt",
    "base": "base.pt",
    "small": "small.pt",
    "medium": "medium.pt",
    "large-v3": "large-v3.pt",
    "turbo": "large-v3-turbo.pt",
}

# Pinned OpenAI checkpoint identities. Never accept URLs or digests from the UI.
MODEL_SHA256 = {
    "tiny": "65147644a518d12f04e32d6f3b26facc3f8dd46e5390956a9424a650c0ce22b9",
    "base": "ed3a0b6b1c0edf879ad9b11b1af5a0e6ab5db9205f891f668f8b0e6c6326e34e",
    "small": "9ecf779972d90ba49c06d968637d720dd632c55bbf19d441fb42bf17a411e794",
    "medium": "345ae4da62f9b3d59415adc60127b97c714f32e89e936602e85993674d08dcb1",
    "large-v3": "e5b1a55b89c1367dacf97e3e19bfd829a01529dbfdeefa8caeb59b3f1b81dadb",
    "turbo": "aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a",
}

# CPU 实时倍率（1 秒音频约需多少秒处理）
MODEL_SPEED = {
    "tiny": 1.5, "base": 3, "small": 6,
    "medium": 15, "large-v3": 30, "turbo": 10,
}

# 打包版把模型放在用户数据目录（可随组件包分发）；源码运行保持 ~/.cache/whisper 不变。
WHISPER_BUNDLED_DIR = APP_DIR / "models" / "whisper"
MODEL_LOCATION = DATA_DIR / "model-directory.json"
DEFAULT_WHISPER_DIR = MODELS_DIR / "whisper" if IS_PACKAGED else Path.home() / ".cache" / "whisper"


def _model_directory() -> Path:
    if os.environ.get("TOOLBOX_WHISPER_DIR"):
        return Path(os.environ["TOOLBOX_WHISPER_DIR"]).expanduser()
    try:
        directory = Path(json.loads(MODEL_LOCATION.read_text(encoding="utf-8")))
        if directory.is_absolute() and directory.name == "Toolbox-Whisper":
            return directory
    except (OSError, TypeError, ValueError):
        pass
    return DEFAULT_WHISPER_DIR


WHISPER_CACHE_DIR = _model_directory()

TRANSCRIBE_EXTENSIONS = {
    "mp3", "wav", "m4a", "ogg", "flac", "webm", "mp4", "wma", "aac",
    "opus", "aiff", "aif", "mka", "mkv", "mov", "avi", "3gp", "ts",
}

# ── 格式 ───────────────────────────────────────────────────
AUDIO_FORMATS = ["mp3", "wav", "ogg", "flac", "m4a", "aac", "opus", "wma"]
VIDEO_FORMATS = ["mp4", "webm", "avi", "mkv", "mov", "wmv"]
CONVERT_FORMATS = AUDIO_FORMATS + VIDEO_FORMATS

# 前端字段值 → pandoc writer / 输出扩展名
DOC_OUTPUT_FORMATS = {
    "docx": {"writer": "docx", "ext": "docx"},
    "md": {"writer": "markdown", "ext": "md"},
    "html": {"writer": "html", "ext": "html"},
    "epub": {"writer": "epub", "ext": "epub"},
    "rst": {"writer": "rst", "ext": "rst"},
    "latex": {"writer": "latex", "ext": "tex"},
    "txt": {"writer": "plain", "ext": "txt"},
    "odt": {"writer": "odt", "ext": "odt"},
}

# pandoc 输入扩展名 → 显式输入格式（避免推断失败）
DOC_INPUT_FORMATS = {
    "docx": "docx", "odt": "odt", "md": "markdown", "markdown": "markdown",
    "html": "html", "htm": "html", "epub": "epub", "rst": "rst",
    "tex": "latex", "latex": "latex", "txt": "markdown", "ipynb": "ipynb",
}

PANDOC_FALLBACK_INPUTS = [
    "docx", "markdown", "html", "epub", "rst", "latex", "plain", "odt",
]
PANDOC_FALLBACK_OUTPUTS = [
    "docx", "markdown", "html", "epub", "rst", "latex", "plain", "odt",
]

IMAGE_OUTPUT_FORMATS = {
    "png": "PNG", "jpg": "JPEG", "jpeg": "JPEG", "webp": "WEBP",
    "bmp": "BMP", "tif": "TIFF", "tiff": "TIFF", "gif": "GIF",
}
IMAGE_OUTPUT_EXTS = {
    "png": "png", "jpg": "jpg", "jpeg": "jpg", "webp": "webp",
    "bmp": "bmp", "tif": "tiff", "tiff": "tiff", "gif": "gif",
}

TESSERACT_LANGS = [
    "eng", "chi_sim", "chi_tra", "jpn", "kor", "deu", "fra", "rus",
    "spa", "ita", "por", "nld", "ara", "hin", "tha", "vie",
]

TEXT_ENCODINGS = ["utf-8", "gbk", "shift-jis", "shift_jis", "latin-1", "gb18030", "big5"]
TEXT_ENCODING_LABELS = {
    "utf-8": "UTF-8", "utf8": "UTF-8", "gbk": "GBK", "gb18030": "GB18030",
    "shift-jis": "Shift-JIS", "shift_jis": "Shift-JIS", "latin-1": "Latin-1",
    "big5": "Big5",
}

# ── 子进程超时（秒）───────────────────────────────────────
TIMEOUT_FFMPEG = 600
TIMEOUT_PANDOC = 300
TIMEOUT_TESSERACT = 120
TIMEOUT_PROBE = 3

# ── 工具元数据（缺省 tool/tool_name 时按端点兜底）──────────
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

ENDPOINT_TOOLS = {
    "/api/transcribe": ("transcribe", "语音识别"),
    "/api/ffmpeg/convert": ("convert", "格式转换"),
    "/api/doc/convert": ("doc-convert", "文档转换"),
    "/api/ocr": ("ocr", "图片转文字"),
    "/api/pdf/merge": ("pdf-merge", "PDF 合并"),
    "/api/pdf/split": ("pdf-split", "PDF 拆分"),
    "/api/pdf/extract-text": ("pdf-extract", "提取文本"),
    "/api/pdf/compress": ("pdf-compress", "PDF 压缩"),
    "/api/image/convert": ("image-convert", "图片格式转换"),
    "/api/image/resize": ("image-resize", "图片缩放"),
    "/api/image/to-pdf": ("image-to-pdf", "图片转 PDF"),
    "/api/text/convert-encoding": ("text-encoding", "编码转换"),
    "/api/text/csv-to-json": ("csv-to-json", "CSV 转 JSON"),
    "/api/text/json-to-csv": ("json-to-csv", "JSON 转 CSV"),
    "/api/tools/qrcode": ("qrcode", "二维码"),
    "/api/tools/checksum": ("checksum", "文件校验"),
    "/api/tools/markdown-preview": ("markdown", "Markdown 预览"),
    "/api/media/audio-trim": ("audio-trim", "音频裁剪"),
    "/api/media/video-to-gif": ("video-gif", "视频转 GIF"),
    "/api/media/extract-frames": ("extract-frames", "视频截帧"),
    "/api/media/burn-subtitles": ("burn-subtitles", "字幕烧录"),
    "/api/media/subtitle-convert": ("subtitle-convert", "字幕格式转换"),
    "/api/media/pitch-speed": ("pitch-speed", "变速变调"),
}
