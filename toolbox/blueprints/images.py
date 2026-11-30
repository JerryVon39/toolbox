"""图片工具：格式转换、缩放、图片转 PDF（Pillow 惰性导入）。"""

from __future__ import annotations

import time
from contextlib import contextmanager, suppress

from flask import Blueprint, request

from .. import config, storage
from ..textio import ensure_image_count
from ..helpers import (
    ToolError,
    format_size,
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


@contextmanager
def _open_image(Image, path, *, used_pixels=0, total_limit=None):
    """Check the image header and memory budget before decoding the pixels."""
    image = None
    try:
        try:
            image = Image.open(str(path))
            pixels = image.width * image.height
            _ensure_pixels(pixels, config.IMAGE_PIXEL_LIMIT, "原图片")
            if total_limit is not None:
                _ensure_pixels(used_pixels + pixels, total_limit, "本批图片")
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


def _flatten_to_rgb(Image, image):
    """透明图片转 RGB（白底），供 JPEG/PDF 使用。"""
    if image.mode in ("RGBA", "LA") or (
        image.mode == "P" and "transparency" in image.info
    ):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return image.convert("RGB")


def _save_image(Image, image, out_path, target_fmt: str, quality: int | None = None) -> None:
    """按目标格式保存（含透明通道填白底、GIF 调色板等兼容处理）。"""
    try:
        if target_fmt == "JPEG":
            image = _flatten_to_rgb(Image, image)
        elif target_fmt == "GIF":
            if image.mode not in ("P", "L"):
                image = image.convert("P", palette=Image.ADAPTIVE)
        elif target_fmt == "BMP":
            if image.mode == "RGBA":
                image = image.convert("RGB")
        kwargs: dict = {}
        if target_fmt in ("JPEG", "WEBP") and quality is not None:
            kwargs["quality"] = int(quality)
        if target_fmt == "JPEG":
            kwargs["optimize"] = True
        image.save(str(out_path), format=target_fmt, **kwargs)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ToolError(
            f"保存图片失败：{exc}。请重试或更换输出格式。",
            "save_failed",
            500,
        )


def _is_animated_gif(image) -> bool:
    return image.format == "GIF" and getattr(image, "is_animated", False)


def _save_animation(Image, image, out_path, target_fmt, *, size=None, quality=None):
    if target_fmt not in {"GIF", "PNG", "WEBP"}:
        raise ToolError(
            "所选格式无法保留 GIF 动画。请选择 GIF、WebP 或 PNG（APNG）。",
            "animation_format_required",
            400,
        )
    width, height = size or image.size
    _ensure_pixels(width * height * image.n_frames, config.IMAGE_PIXEL_LIMIT, "动画所有帧")
    repeat = image.info.get("loop")
    default_image = image.format == "PNG" and bool(image.info.get("default_image"))
    resampling = getattr(Image, "Resampling", Image)
    frames = []
    durations = []
    try:
        for index in range(image.n_frames):
            image.seek(index)
            # Decode the displayed canvas, including any partial updates.
            frame = image.convert("RGBA")
            if not default_image or index != 0:
                durations.append(image.info.get("duration", 0))
            if size is not None:
                with frame:
                    resized = frame.resize(size, resampling.LANCZOS)
                frame = resized
            frame.info.clear()
            frames.append(frame)

        options = {"save_all": True, "append_images": frames[1:], "duration": durations}
        if target_fmt == "GIF":
            options.update(disposal=2, optimize=False)
            if repeat is not None:
                options["loop"] = repeat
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
            if _is_animated_gif(image):
                _save_animation(Image, image, out_path, target_fmt, quality=quality)
            else:
                _save_image(Image, image, out_path, target_fmt, quality)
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
            new_width = max(1, int(round(width * percent / 100.0)))
            new_height = max(1, int(round(height * percent / 100.0)))
            _ensure_pixels(new_width * new_height, config.IMAGE_PIXEL_LIMIT, "缩放结果")
            size = (new_width, new_height)
            animated = image.format in {"GIF", "PNG", "WEBP"} and getattr(image, "is_animated", False)
            if animated:
                target_fmt = image.format
                out_ext = target_fmt.lower()
            out_name = f"{safe_stem(upload.filename)}_resize_{make_id()}.{out_ext}"
            out_path = storage.pending_output_path("documents", out_name)
            if animated:
                _save_animation(Image, image, out_path, target_fmt, size=size)
            else:
                resampling = getattr(Image, "Resampling", Image)
                with image.resize(size, resampling.LANCZOS) as resized:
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


# ── 图片转 PDF ─────────────────────────────────────────────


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

    upload_paths = []
    images = []
    total_pixels = 0
    out_path = None
    try:
        for item in storages:
            path = storage.save_upload(item, safe_ext(item.filename, "png"))
            upload_paths.append(path)
            with _open_image(
                Image, path, used_pixels=total_pixels, total_limit=config.IMAGE_PDF_PIXEL_LIMIT
            ) as image:
                total_pixels += image.width * image.height
                images.append(_flatten_to_rgb(Image, image))

        if len(storages) == 1:
            stem = safe_stem(storages[0].filename, "images")
        else:
            stem = "images"
        out_name = f"{stem}_pdf_{make_id()}.pdf"
        out_path = storage.pending_output_path("documents", out_name)
        images[0].save(
            str(out_path),
            "PDF",
            save_all=True,
            append_images=images[1:],
            resolution=150.0,
        )

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise ToolError("图片转 PDF 没有生成有效输出，请重试。", "output_missing", 500)

        entry = storage.publish_output("documents", out_path)
        meta = [
            {"label": "张数", "value": str(len(images))},
            {"label": "大小", "value": format_size(entry["size_bytes"])},
        ]
        data = storage.result_data(
            "file",
            files=[entry],
            meta=meta,
            preview=storage.preview_for_file(entry),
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
