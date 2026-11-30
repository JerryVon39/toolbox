"""文本读取上限、分块哈希与 HTML 白名单清洗（仅标准库）。

审计修复（P1/P2）：
- 文本/CSV/JSON 不再 `upload.read()` 整块读入内存：超过 config.TEXT_FILE_LIMIT 直接 413；
- 校验和用分块 update，不拒绝大文件；
- Markdown / Pandoc 生成的 HTML 在返回或落盘前用 html.parser 做白名单清洗，
  去掉 script/style/iframe 等危险标签、on* 事件属性与 javascript: 链接。
"""

from __future__ import annotations

import hashlib
import html as html_module
from collections.abc import Callable
from html.parser import HTMLParser

from . import config
from .helpers import ToolError, decode_bytes

_CHUNK_SIZE = 1024 * 1024


def _limit_label(limit: int) -> str:
    if limit >= 1024 * 1024:
        value = limit / (1024 * 1024)
        return f"{value:g} MB"
    if limit >= 1024:
        return f"{limit / 1024:g} KB"
    return f"{limit} 字节"


def read_upload_bytes(upload, label: str = "文件", limit: int | None = None) -> bytes:
    """分块读取上传文件，超过 limit 抛中文 413（默认 TEXT_FILE_LIMIT）。"""
    limit = int(config.TEXT_FILE_LIMIT if limit is None else limit)
    declared = getattr(upload, "content_length", None)
    if isinstance(declared, int) and declared > limit:
        raise ToolError(
            f"{label}超过 {_limit_label(limit)} 上限，请拆分或换用更小的文件后重试。",
            "file_too_large",
            413,
        )

    buffered = bytearray()
    try:
        while True:
            chunk = upload.stream.read(_CHUNK_SIZE)
            if not chunk:
                break
            buffered.extend(chunk)
            if len(buffered) > limit:
                raise ToolError(
                    f"{label}超过 {_limit_label(limit)} 上限，"
                    "请拆分或换用更小的文件后重试。",
                    "file_too_large",
                    413,
                )
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - 读取失败统一中文 500
        raise ToolError(
            f"读取{label}失败：{exc}。请重新选择文件后重试。",
            "read_failed",
            500,
        )
    return bytes(buffered)


def read_text_file(
    upload, label: str = "文本文件", limit: int | None = None
) -> tuple[str, str]:
    """分块读取 + 自动检测编码，返回 (文本, 实际编码)。"""
    raw = read_upload_bytes(upload, label=label, limit=limit)
    return decode_bytes(raw)


def chunked_hash(stream, algorithms: tuple[str, ...] = ("md5", "sha256")):
    """对二进制流分块计算哈希，返回 (总字节数, {算法: 十六进制摘要})。"""
    hashers = {}
    for name in algorithms:
        try:
            hashers[name] = hashlib.new(name)
        except ValueError:  # pragma: no cover - 固定算法不会触发
            raise ToolError(
                f"不支持的校验算法「{name}」。",
                "invalid_algorithm",
                400,
            )
    total = 0
    try:
        while True:
            chunk = stream.read(_CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            for hasher in hashers.values():
                hasher.update(chunk)
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            f"读取文件失败：{exc}。请重新选择文件后重试。",
            "read_failed",
            500,
        )
    return total, {name: hasher.hexdigest() for name, hasher in hashers.items()}


# ── PDF / 图片数量上限 ─────────────────────────────────────


def ensure_pdf_pages(count: int, label: str = "PDF") -> int:
    """页数超过 config.PDF_PAGE_LIMIT 时抛中文 422。"""
    limit = int(config.PDF_PAGE_LIMIT)
    if count > limit:
        raise ToolError(
            f"{label}共 {count} 页，超过 {limit} 页的单次处理上限。"
            "请先用「PDF 拆分」拆成较小文件后重试。",
            "pdf_too_many_pages",
            422,
        )
    return count


def ensure_image_count(count: int, label: str = "图片") -> int:
    """图片数量超过 PDF_PAGE_LIMIT 时抛中文 422（防止一次性驻留过多像素）。"""
    limit = int(config.PDF_PAGE_LIMIT)
    if count > limit:
        raise ToolError(
            f"一次最多处理 {limit} 张{label}，本次选择了 {count} 张。"
            "请分批转换后重试。",
            "too_many_images",
            422,
        )
    return count


# ── HTML 白名单清洗 ────────────────────────────────────────

# 允许的标签（Markdown/Pandoc 常见输出）
_ALLOWED_TAGS = {
    "a", "abbr", "b", "blockquote", "br", "caption", "cite", "code", "col",
    "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt", "em",
    "figcaption", "figure", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i",
    "img", "ins", "kbd", "li", "mark", "ol", "p", "pre", "q", "s", "samp",
    "small", "span", "strong", "sub", "summary", "sup", "table", "tbody",
    "td", "tfoot", "th", "thead", "time", "tr", "u", "ul", "var", "wbr",
}

# 仅「完整文档」模式允许（Pandoc --standalone 输出）
_DOCUMENT_TAGS = {"html", "head", "body", "title", "style"}

# 整段丢弃（含标签内容）的标签：脚本/嵌入/表单/SVG 等
_DROP_CONTENT_TAGS = {
    "script", "style", "iframe", "frame", "frameset", "object", "applet",
    "template", "noscript", "svg", "math", "form", "textarea",
    "select", "button", "title",
}

# 危险的自闭合标签：只丢标签本身，不吞掉后续内容
_DROP_VOID_TAGS = {"embed", "input", "link", "meta", "base", "param", "source", "track"}

_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}

_GLOBAL_ATTRS = {"class", "id", "title", "lang", "dir"}
_TAG_ATTRS = {
    "a": {"href", "rel", "target"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan", "align"},
    "th": {"colspan", "rowspan", "align", "scope"},
    "ol": {"start", "reversed"},
    "li": {"value"},
    "col": {"span"},
    "colgroup": {"span"},
    "details": {"open"},
    "time": {"datetime"},
    "abbr": {"title"},
    "blockquote": {"cite"},
    "q": {"cite"},
    "del": {"cite", "datetime"},
    "ins": {"cite", "datetime"},
}

_URL_ATTRS = {"href", "src", "cite"}
_SAFE_SCHEMES = ("http:", "https:", "mailto:", "tel:")
_SAFE_DATA_PREFIXES = ("data:image/png", "data:image/jpeg", "data:image/gif", "data:image/webp")


def _strip_url(value: str) -> str:
    cleaned = "".join(
        ch for ch in value if ch >= " " and ch != "\x7f"
    ).strip()
    return cleaned


def _is_safe_url(value: str, attr: str) -> bool:
    cleaned = _strip_url(value).replace("\t", "").replace("\n", "").replace("\r", "")
    lowered = cleaned.lower()
    if not lowered:
        return False
    if lowered.startswith(_SAFE_SCHEMES):
        return True
    if lowered.startswith("data:"):
        return attr == "src" and lowered.startswith(_SAFE_DATA_PREFIXES)
    if lowered.startswith(("javascript:", "vbscript:", "file:", "about:")):
        return False
    # 相对地址 / 锚点 / 无协议写法
    if lowered.startswith(("#", "/", "./", "../", "?")):
        return True
    return ":" not in cleaned.split("/", 1)[0]


class _HTMLSanitizer(HTMLParser):
    """基于白名单重建 HTML；危险标签连内容一起丢弃，未知标签只丢标签保留文本。"""

    def __init__(
        self, allow_document: bool = False, image_source: Callable[[str], str] | None = None,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.allow = set(_ALLOWED_TAGS)
        if allow_document:
            self.allow |= _DOCUMENT_TAGS
        self.parts: list[str] = []
        self.stack: list[str] = []
        self._suppress_tag: str | None = None
        self._raw_tag: str | None = None
        self.image_source = image_source

    # -- 属性过滤
    def _clean_attrs(self, tag: str, attrs) -> str:
        allowed = _GLOBAL_ATTRS | _TAG_ATTRS.get(tag, set())
        rendered: list[str] = []
        for name, value in attrs:
            name = (name or "").lower()
            if name not in allowed or name.startswith("on"):
                continue
            if value is None:
                value = ""
            if tag == "img" and name == "src" and self.image_source and value.startswith("data:"):
                value = self.image_source(value)
            elif name in _URL_ATTRS and not _is_safe_url(value, name):
                continue
            rendered.append(
                ' %s="%s"' % (name, html_module.escape(str(value), quote=True))
            )
        return "".join(rendered)

    # -- 标签处理
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self._suppress_tag is not None:
            return
        if tag in _DROP_VOID_TAGS:
            return
        if tag in _DROP_CONTENT_TAGS and tag not in self.allow:
            self._suppress_tag = tag
            return
        if tag not in self.allow:
            return
        self.parts.append("<%s%s>" % (tag, self._clean_attrs(tag, attrs)))
        if tag not in _VOID_TAGS:
            self.stack.append(tag)
        if tag == "style":
            self._raw_tag = "style"

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self._suppress_tag is not None:
            return
        if tag in _DROP_VOID_TAGS or tag in _DROP_CONTENT_TAGS:
            return
        if tag not in self.allow:
            return
        if tag in _VOID_TAGS:
            self.parts.append("<%s%s>" % (tag, self._clean_attrs(tag, attrs)))
        else:
            self.parts.append(
                "<%s%s></%s>" % (tag, self._clean_attrs(tag, attrs), tag)
            )

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._suppress_tag is not None:
            if tag == self._suppress_tag:
                self._suppress_tag = None
            return
        if tag == self._raw_tag:
            self._raw_tag = None
        if tag not in self.stack:
            return
        while self.stack:
            opened = self.stack.pop()
            if opened not in _VOID_TAGS:
                self.parts.append("</%s>" % opened)
            if opened == tag:
                break

    def handle_data(self, data):
        if self._suppress_tag is not None:
            return
        if self._raw_tag == "style":
            self.parts.append(data)
            return
        self.parts.append(html_module.escape(data, quote=False))

    def handle_comment(self, data):  # noqa: ARG002 - 注释直接丢弃
        return

    def handle_decl(self, decl):  # noqa: ARG002 - DOCTYPE 由前端页面自己负责
        return

    def handle_pi(self, data):  # noqa: ARG002
        return

    def unknown_decl(self, data):  # noqa: ARG002
        return

    def result(self) -> str:
        while self.stack:
            opened = self.stack.pop()
            if opened not in _VOID_TAGS:
                self.parts.append("</%s>" % opened)
        return "".join(self.parts)


def sanitize_html(
    markup: str, allow_document: bool = False, *, image_source: Callable[[str], str] | None = None,
) -> str:
    """白名单清洗 HTML；allow_document=True 时保留 html/head/body/style 等文档骨架。"""
    if not isinstance(markup, str) or not markup:
        return ""
    sanitizer = _HTMLSanitizer(allow_document=allow_document, image_source=image_source)
    try:
        sanitizer.feed(markup)
        sanitizer.close()
    except ToolError:
        raise
    except Exception:  # noqa: BLE001 - 解析异常时退回纯文本，绝不透传原始 HTML
        return html_module.escape(markup, quote=False)
    return sanitizer.result()
