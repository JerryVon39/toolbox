"""图片工具：格式转换、缩放、图片转 PDF（Pillow 惰性导入）。"""

from __future__ import annotations

import io
import math
import re
import time
import unicodedata
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

from flask import Blueprint, request

from .. import config, storage
from ..textio import ensure_image_count
from ..helpers import (
    ToolError,
    clean_basename,
    format_size,
    json_body,
    make_id,
    ok,
    parse_float,
    parse_int,
    safe_ext,
    safe_stem,
    title_for,
    tool_route,
)

bp = Blueprint("images", __name__)


def _pillow():
    try:
        from PIL import Image  # noqa: PLC0415 - 惰性导入
    except Exception:  # noqa: BLE001
        raise ToolError(
            "未安装 Pillow，无法处理图片。"
            "请运行 pip install Pillow 后重启工具箱。",
            "engine_missing",
            503,
        )
    return Image


def _ensure_pixels(pixels: int, limit: int, label: str) -> None:
    if pixels > limit:
        raise ToolError(
            f"{label}超过 {limit:,} 像素上限。请缩小图片、降低缩放比例或分批处理。",
            "image_too_many_pixels",
            422,
        )


def _page_pixels(image, used_pixels=0, total_limit=None):
    pixels = image.width * image.height
    _ensure_pixels(pixels, config.IMAGE_PIXEL_LIMIT, "原图片")
    if total_limit is not None:
        _ensure_pixels(used_pixels + pixels, total_limit, "本批图片")
    return pixels


@contextmanager
def _open_image(Image, path, *, used_pixels=0, total_limit=None):
    """Check the image header and memory budget before decoding the pixels."""
    image = None
    try:
        try:
            image = Image.open(str(path))
            _page_pixels(image, used_pixels, total_limit)
            image.load()
        except ToolError:
            raise
        except Image.DecompressionBombError as exc:
            raise ToolError("原图片像素过多，请缩小后重试。", "image_too_many_pixels", 422) from exc
        except Exception as exc:
            raise ToolError(
                "无法识别该图片：文件可能已损坏，或不是受支持的图片格式"
                "（PNG/JPG/WEBP/BMP/TIFF/GIF）。请换一个文件重试。",
                "invalid_image",
                400,
            ) from exc
        yield image
    finally:
        if image is not None:
            with suppress(OSError):
                image.close()


@contextmanager
def _oriented_page(image):
    from PIL import ImageOps

    image.load()  # The TIFF decoder may already have applied the orientation.
    orientation = image.getexif().get(274, 1)
    if orientation in (2, 3, 4, 5, 6, 7, 8):
        with ImageOps.exif_transpose(image) as oriented:
            dpi = _image_dpi(image)
            if dpi and orientation in (5, 6, 7, 8):
                oriented.info["dpi"] = dpi[::-1]
            yield oriented
    else:
        yield image


def _tiff_page_count(image):
    return image.n_frames if image.format == "TIFF" else 1


def _scaled_size(image, percent):
    return tuple(max(1, round(side * percent / 100.0)) for side in image.size)


def _image_dpi(image):
    value = image.info.get("dpi")
    try:
        x, y = map(float, value)
    except (ValueError, TypeError, OverflowError):
        return None
    return (x, y) if all(math.isfinite(n) and 1 <= n <= 65535 for n in (x, y)) else None


_DPI_FORMATS = {"JPEG", "PNG", "TIFF", "BMP"}
_ICC_FORMATS = {"JPEG", "PNG", "TIFF", "WEBP"}


def _color_profile(image, mode):
    from PIL import ImageCms

    raw = image.info.get("icc_profile")
    if not raw:
        return None
    try:
        profile = ImageCms.ImageCmsProfile(io.BytesIO(raw))
    except (ImageCms.PyCMSError, OSError, ValueError, TypeError):
        return None
    match = {"CMYK": "CMYK", "LAB": "Lab", "L": "GRAY"}
    return profile if profile.profile.xcolor_space.strip() == match.get(mode, "RGB") else None


def _image_metadata(image, target):
    metadata = {}
    dpi = _image_dpi(image)
    if dpi and target in _DPI_FORMATS:
        metadata["dpi"] = dpi
    if target in _ICC_FORMATS:
        mode = "L" if image.mode in ("1", "L", "LA", "I", "I;16", "I;16B", "I;16L") else image.mode
        profile = _color_profile(image, mode)
        # Pillow otherwise may copy an incompatible ICC from image.info.
        metadata["icc_profile"] = profile.tobytes() if profile else None
    return metadata


def _to_srgb(image):
    """Return an RGB/RGBA copy, converting tagged colours and retaining alpha."""
    from PIL import ImageCms

    alpha = image.has_transparency_data
    source_mode = image.mode if image.mode in ("CMYK", "LAB") else (
        "L" if image.mode in ("1", "L", "LA") else "RGB"
    )
    profile = _color_profile(image, source_mode)
    if profile:
        srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
        with image.convert(source_mode) as source:
            try:
                rgb = ImageCms.profileToProfile(source, profile, srgb, outputMode="RGB")
            except (ImageCms.PyCMSError, OSError, ValueError):
                rgb = None
        if rgb is not None:
            if alpha:
                with image.convert("RGBA") as rgba, rgba.getchannel("A") as mask:
                    rgb.putalpha(mask)
            rgb.info.clear()
            rgb.info["icc_profile"] = srgb.tobytes()
            if dpi := _image_dpi(image):
                rgb.info["dpi"] = dpi
            return rgb
    rgb = image.convert("RGBA" if alpha else "RGB")
    rgb.info.pop("icc_profile", None)
    return rgb


def _save_tiff_pages(Image, image, out_path, percent=None):
    from PIL.TiffImagePlugin import AppendingTiffWriter

    count = ensure_image_count(_tiff_page_count(image), "TIFF 页面")
    resampling = getattr(Image, "Resampling", Image)
    input_pixels = output_pixels = 0
    limit = config.IMAGE_PDF_PIXEL_LIMIT
    try:
        with AppendingTiffWriter(str(out_path), new=True) as destination:
            for index in range(count):
                image.seek(index)
                input_pixels += _page_pixels(image, input_pixels, limit)
                with _oriented_page(image) as page:
                    width, height = page.size if percent is None else _scaled_size(page, percent)
                    pixels = width * height
                    _ensure_pixels(pixels, config.IMAGE_PIXEL_LIMIT, "缩放结果")
                    _ensure_pixels(output_pixels + pixels, limit, "TIFF 所有页面")
                    output_pixels += pixels
                    with (page.copy() if percent is None else page.resize((width, height), resampling.LANCZOS)) as rendered:
                        rendered.save(destination, format="TIFF", **_image_metadata(rendered, "TIFF"))
                destination.newFrame()
    except (OSError, ValueError, EOFError) as exc:
        raise ToolError("无法读取或保存完整的 TIFF 页面，请检查原文件。", "invalid_tiff_pages", 400) from exc


def _flatten_to_rgb(Image, image):
    """透明图片转 RGB（白底），供 JPEG/PDF 使用。"""
    if image.has_transparency_data:
        with image.convert("RGBA") as rgba, rgba.getchannel("A") as mask:
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=mask)
            return background
    return image.convert("RGB")


def _save_image(Image, image, out_path, target_fmt: str, quality: int | None = None) -> None:
    """按目标格式保存（含透明通道填白底、GIF 调色板等兼容处理）。"""
    try:
        with ExitStack() as stack:
            if (
                target_fmt in ("BMP", "GIF") and image.info.get("icc_profile")
                or target_fmt in ("JPEG", "WEBP") and image.mode not in ("RGB", "RGBA", "P")
                or target_fmt == "PNG" and image.mode in ("CMYK", "LAB", "HSV", "YCbCr")
            ):
                image = stack.enter_context(_to_srgb(image))
            kwargs = _image_metadata(image, target_fmt)
            if target_fmt == "JPEG":
                image = stack.enter_context(_flatten_to_rgb(Image, image))
                kwargs["optimize"] = True
            elif target_fmt == "GIF" and image.mode not in ("P", "L"):
                image = stack.enter_context(image.convert("P", palette=Image.ADAPTIVE))
            elif target_fmt == "BMP" and image.mode == "RGBA":
                image = stack.enter_context(image.convert("RGB"))
            if target_fmt in ("JPEG", "WEBP") and quality is not None:
                kwargs["quality"] = int(quality)
            image.save(str(out_path), format=target_fmt, **kwargs)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            f"保存图片失败：{exc}。请重试或更换输出格式。",
            "save_failed",
            500,
        )


def _is_supported_animation(image) -> bool:
    return image.format in {"GIF", "PNG", "WEBP"} and getattr(image, "is_animated", False)


def _save_animation(Image, image, out_path, target_fmt, *, size=None, quality=None):
    if target_fmt not in {"GIF", "PNG", "WEBP"}:
        raise ToolError(
            "所选格式无法保留动画。请选择 GIF、WebP 或 PNG（APNG）。",
            "animation_format_required",
            400,
        )
    width, height = size or image.size
    _ensure_pixels(width * height * image.n_frames, config.IMAGE_PIXEL_LIMIT, "动画所有帧")
    repeat = image.info.get("loop")
    default_image = image.format == "PNG" and bool(image.info.get("default_image"))
    if default_image and target_fmt != "PNG":
        raise ToolError(
            "这张 APNG 有独立封面，所选格式无法保留。请选择 PNG 保留封面和动画。",
            "animation_cover_requires_png",
            400,
        )
    resampling = getattr(Image, "Resampling", Image)
    metadata = _image_metadata(image, target_fmt)
    normalize_colors = bool(image.info.get("icc_profile")) and (
        target_fmt == "GIF" or _color_profile(image, "RGB") is None
    )
    frames = []
    durations = []
    try:
        for index in range(image.n_frames):
            image.seek(index)
            # Decode the displayed canvas, including any partial updates.
            if normalize_colors:
                with _to_srgb(image) as managed:
                    if index == 0 and target_fmt in _ICC_FORMATS:
                        metadata["icc_profile"] = managed.info.get("icc_profile")
                    frame = managed.convert("RGBA")
            else:
                frame = image.convert("RGBA")
            if not default_image or index != 0:
                durations.append(image.info.get("duration", 0))
            if size is not None:
                with frame:
                    resized = frame.resize(size, resampling.LANCZOS)
                frame = resized
            frame.info.clear()
            frames.append(frame)

        options = {**metadata, "save_all": True, "append_images": frames[1:], "duration": durations}
        if target_fmt == "GIF":
            options.update(disposal=2, optimize=False)
            if image.format == "GIF" and repeat is not None:
                options["loop"] = repeat
            elif repeat == 0:
                options["loop"] = 0
            elif repeat is not None and repeat > 1:
                options["loop"] = repeat - 1
        else:
            # A GIF repeat count excludes the initial play. APNG and WebP count total plays.
            options["loop"] = (0 if repeat == 0 else (repeat or 0) + 1) if image.format == "GIF" else (repeat or 0)
            if target_fmt == "PNG" and default_image:
                options["default_image"] = True
            if target_fmt == "WEBP":
                # Full keyframes keep alpha when the visible pixels touch only part of the canvas.
                options.update(kmin=1, kmax=1)
                if quality is not None:
                    options["quality"] = quality
                elif size is not None and image.format == "WEBP":
                    options["lossless"] = True
        frames[0].save(str(out_path), format=target_fmt, **options)
    except (OSError, ValueError, EOFError) as exc:
        raise ToolError("无法保存完整的动画，请检查源文件后重试。", "invalid_animation", 400) from exc
    finally:
        for frame in frames:
            frame.close()


# ── 格式转换 ───────────────────────────────────────────────


@bp.post("/api/image/convert")
@tool_route
def image_convert():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要转换的图片文件。", "missing_file", 400)
    target = str(request.form.get("format") or "").strip().lower()
    if not target:
        raise ToolError("请选择输出格式后再开始转换。", "missing_field", 400)
    if target not in config.IMAGE_OUTPUT_FORMATS:
        raise ToolError(
            f"不支持的图片输出格式「{target}」。可选："
            + "、".join(sorted(set(config.IMAGE_OUTPUT_EXTS.values())))
            + "。",
            "unsupported_format",
            400,
        )
    quality = parse_int(request.form.get("quality"), "质量", default=85, minimum=10, maximum=100)
    target_fmt = config.IMAGE_OUTPUT_FORMATS[target]
    out_ext = config.IMAGE_OUTPUT_EXTS[target]

    Image = _pillow()
    upload_path = storage.save_upload(upload, safe_ext(upload.filename, "png"))
    out_path = None
    try:
        started = time.perf_counter()
        with _open_image(Image, upload_path) as image:
            width, height = image.size
            out_name = f"{safe_stem(upload.filename)}_img_{make_id()}.{out_ext}"
            out_path = storage.pending_output_path("documents", out_name)
            if _tiff_page_count(image) > 1:
                if target_fmt != "TIFF":
                    raise ToolError(
                        "这是多页 TIFF。请选择 TIFF 保留所有页面，或用「图片转 PDF」生成多页 PDF。",
                        "multipage_tiff_requires_tiff", 400,
                    )
                _save_tiff_pages(Image, image, out_path)
            elif _is_supported_animation(image):
                _save_animation(Image, image, out_path, target_fmt, quality=quality)
            else:
                with _oriented_page(image) as oriented:
                    width, height = oriented.size
                    _save_image(Image, oriented, out_path, target_fmt, quality)
        elapsed = round(time.perf_counter() - started, 1)

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError("图片转换没有生成有效输出，请重试。", "output_missing", 500)

        entry = storage.publish_output("documents", out_path)
        meta = [
            {"label": "格式", "value": out_ext.upper()},
            {"label": "尺寸", "value": f"{width}×{height}"},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
            {"label": "耗时", "value": f"{elapsed}s"},
        ]
        data = storage.result_data(
            "file",
            files=[entry],
            meta=meta,
            preview=storage.preview_for_file(entry),
        )
        storage.record_tool_history(
            data, title_for(upload.filename, [out_name]), "image-convert", "图片格式转换"
        )
        return ok(data, "图片转换完成")
    except Exception:
        # 审计 D1：失败时清掉半成品输出
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)


# ── 缩放 ───────────────────────────────────────────────────


@bp.post("/api/image/resize")
@tool_route
def image_resize():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ToolError("请选择要缩放的图片文件。", "missing_file", 400)
    percent = parse_float(
        request.form.get("percent"), "缩放比例", default=50, minimum=1, maximum=1000
    )

    Image = _pillow()
    src_ext = safe_ext(upload.filename, "png")
    target_ext = src_ext if src_ext in config.IMAGE_OUTPUT_EXTS else "png"
    target_fmt = config.IMAGE_OUTPUT_FORMATS[target_ext]
    out_ext = config.IMAGE_OUTPUT_EXTS[target_ext]

    upload_path = storage.save_upload(upload, src_ext)
    out_path = None
    try:
        with _open_image(Image, upload_path) as image:
            width, height = image.size
            new_width, new_height = _scaled_size(image, percent)
            _ensure_pixels(new_width * new_height, config.IMAGE_PIXEL_LIMIT, "缩放结果")
            size = (new_width, new_height)
            animated = _is_supported_animation(image)
            multipage = _tiff_page_count(image) > 1
            if animated or multipage:
                target_fmt = image.format
                out_ext = target_fmt.lower()
            out_name = f"{safe_stem(upload.filename)}_resize_{make_id()}.{out_ext}"
            out_path = storage.pending_output_path("documents", out_name)
            if animated:
                _save_animation(Image, image, out_path, target_fmt, size=size)
            elif multipage:
                _save_tiff_pages(Image, image, out_path, percent)
            else:
                resampling = getattr(Image, "Resampling", Image)
                with _oriented_page(image) as oriented:
                    width, height = oriented.size
                    size = new_width, new_height = _scaled_size(oriented, percent)
                    with oriented.resize(size, resampling.LANCZOS) as resized:
                        _save_image(Image, resized, out_path, target_fmt)

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError("图片缩放没有生成有效输出，请重试。", "output_missing", 500)

        entry = storage.publish_output("documents", out_path)
        meta = [
            {"label": "原尺寸", "value": f"{width}×{height}"},
            {"label": "新尺寸", "value": f"{new_width}×{new_height}"},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        data = storage.result_data(
            "file",
            files=[entry],
            meta=meta,
            preview=storage.preview_for_file(entry),
        )
        storage.record_tool_history(
            data, title_for(upload.filename, [out_name]), "image-resize", "图片缩放"
        )
        return ok(data, "图片缩放完成")
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        storage.remove_quietly(upload_path)


def _zip_image_name(source_name: str, path: Path, used_names: set[str]) -> str:
    stem = Path(clean_basename(source_name) or path.name).stem
    stem = unicodedata.normalize("NFC", stem)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)[:100].strip(". ") or "图片"
    if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", stem, re.IGNORECASE):
        stem = "_" + stem
    suffix = path.suffix.lower()
    name = stem + suffix
    index = 2
    while name.casefold() in used_names:
        name = f"{stem} ({index}){suffix}"
        index += 1
    used_names.add(name.casefold())
    return name


@bp.post("/api/image/batch-archive")
@tool_route
def image_batch_archive():
    body = json_body()
    files = body.get("files")
    if not isinstance(files, list) or not 1 <= len(files) <= config.IMAGE_BATCH_LIMIT:
        raise ToolError(f"请选择 1 至 {config.IMAGE_BATCH_LIMIT} 张已处理的图片。", "invalid_archive_files", 400)
    tool_id = body.get("tool")
    if tool_id not in ("image-convert", "image-resize"):
        raise ToolError("请从图片转换或缩放的结果区打包。", "invalid_archive_tool", 400)

    entries = []
    used_names: set[str] = set()
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ToolError("要打包的图片信息无效。", "invalid_archive_files", 400)
        path = storage.resolve_output_file("documents", item["name"])
        if path.suffix.lower().lstrip(".") not in config.IMAGE_OUTPUT_EXTS.values():
            raise ToolError("只能打包已处理的图片文件。", "invalid_archive_type", 400)
        if not path.is_file():
            raise ToolError("有图片成品已被清理，请更新结果后重试。", "archive_file_missing", 404)
        source_name = item.get("source_name")
        name = _zip_image_name(source_name if isinstance(source_name, str) else "", path, used_names)
        entries.append((path, name))

    out_path = storage.pending_output_path("documents", f"image_batch_{make_id()}.zip")
    try:
        # Image formats are usually already compressed. Write to disk to keep
        # large TIFF batches out of the request and browser heaps.
        with ZipFile(out_path, "w", compression=ZIP_STORED, strict_timestamps=False) as archive:
            for path, name in entries:
                archive.write(path, arcname=name)
        entry = storage.publish_output("documents", out_path)
    except FileNotFoundError as exc:
        raise ToolError("有图片成品已被清理，请更新结果后重试。", "archive_file_missing", 404) from exc
    finally:
        storage.remove_quietly(out_path)

    data = storage.result_data("file", files=[entry], meta=[{"label": "图片", "value": f"{len(entries)} 张"}])
    tool_name = "图片格式转换" if tool_id == "image-convert" else "图片缩放"
    storage.record_tool_history(data, f"{len(entries)} 张图片 → {entry['name']}", tool_id, tool_name)
    return ok(data, "图片已打包")


# ── 图片转 PDF ─────────────────────────────────────────────


_PAPERS = {"a4": (210 * 72 / 25.4, 297 * 72 / 25.4), "letter": (612, 792)}
_PAPER_LABELS = {"pixels": "按像素（150 DPI）", "source": "按原图 DPI", "a4": "A4", "letter": "Letter"}
_DEFAULT_DPI = (150, 150)


def _write_image_pdf(images, resolutions, paper, path):
    if paper == "pixels":
        images[0].save(str(path), "PDF", save_all=True, append_images=images[1:], resolution=150.0)
        return

    from pypdf import PdfReader, PdfWriter, Transformation
    from pypdf.generic import RectangleObject

    writer = PdfWriter()
    for image, dpi in zip(images, resolutions):
        with io.BytesIO() as page_pdf:
            image.save(page_pdf, format="PDF", dpi=dpi)
            with PdfReader(page_pdf) as reader:
                page = writer.add_page(reader.pages[0])
        if paper in _PAPERS:
            width, height = _PAPERS[paper]
            image_width, image_height = float(page.mediabox.width), float(page.mediabox.height)
            # Scale proportionally within a quarter-inch border.
            scale = min((width - 36) / image_width, (height - 36) / image_height)
            page.add_transformation(
                Transformation().scale(scale).translate(
                    (width - scale * image_width) / 2, (height - scale * image_height) / 2
                )
            )
            page.mediabox = RectangleObject((0, 0, width, height))
    writer.write(str(path))


@bp.post("/api/image/to-pdf")
@tool_route
def image_to_pdf():
    Image = _pillow()
    storages = [item for item in request.files.getlist("file") if item and item.filename]
    if not storages:
        storages = [item for item in request.files.getlist("files") if item and item.filename]
    if not storages:
        raise ToolError(
            "请至少选择 1 张图片后再生成 PDF。",
            "missing_file",
            400,
        )
    ensure_image_count(len(storages))
    paper = request.form.get("paper", "pixels")
    if paper not in _PAPER_LABELS:
        raise ToolError("请选择按像素、按原图 DPI、A4 或 Letter。", "invalid_paper", 400)

    upload_paths = []
    images = []
    resolutions = []
    missing_dpi = 0
    total_pixels = 0
    out_path = None
    try:
        for item in storages:
            path = storage.save_upload(item, safe_ext(item.filename, "png"))
            upload_paths.append(path)
            with _open_image(
                Image, path, used_pixels=total_pixels, total_limit=config.IMAGE_PDF_PIXEL_LIMIT
            ) as image:
                count = _tiff_page_count(image)
                ensure_image_count(len(images) + count, "图片页")
                for index in range(count):
                    image.seek(index)
                    total_pixels += _page_pixels(image, total_pixels, config.IMAGE_PDF_PIXEL_LIMIT)
                    with _oriented_page(image) as oriented:
                        dpi = _image_dpi(oriented)
                        resolutions.append(dpi or _DEFAULT_DPI)
                        if not dpi:
                            missing_dpi += 1
                        with _to_srgb(oriented) as managed:
                            images.append(_flatten_to_rgb(Image, managed))

        if len(storages) == 1:
            stem = safe_stem(storages[0].filename, "images")
        else:
            stem = "images"
        out_name = f"{stem}_pdf_{make_id()}.pdf"
        out_path = storage.pending_output_path("documents", out_name)
        _write_image_pdf(images, resolutions, paper, out_path)

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError("图片转 PDF 没有生成有效输出，请重试。", "output_missing", 500)

        entry = storage.publish_output("documents", out_path)
        meta = [
            {"label": "张数", "value": str(len(images))},
            {"label": "纸张", "value": _PAPER_LABELS[paper]},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        warnings = [f"{missing_dpi} 页没有有效 DPI，已按 150 DPI 生成。"] if paper == "source" and missing_dpi else []
        data = storage.result_data(
            "file",
            files=[entry],
            meta=meta,
            preview=storage.preview_for_file(entry),
            extra={"warnings": warnings} if warnings else None,
        )
        storage.record_tool_history(
            data,
            f"{len(storages)} 张图片 → {out_name}",
            "image-to-pdf",
            "图片转 PDF",
        )
        return ok(data, "图片已合成为 PDF")
    except Exception:
        storage.cleanup_paths(out_path)
        raise
    finally:
        for image in images:
            try:
                image.close()
            except Exception:  # noqa: BLE001
                pass
        storage.remove_quietly(*upload_paths)
