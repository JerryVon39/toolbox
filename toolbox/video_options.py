"""Allowlisted parameters shared by synchronous and queued media conversions."""
from .helpers import ToolError, parse_float, parse_int

H264 = {"mp4", "mkv", "mov"}
QUALITY = {"quality": "18", "balanced": "23", "compact": "29", "compatible": "23"}


def options(form, target, source):
    mode = form.get("trim", "none")
    profile = form.get("profile", "default")
    height = form.get("resolution", "original")
    track = form.get("audio_track", "auto")
    if mode not in ("none", "exact", "keyframe") or profile not in {*QUALITY, "default"}:
        raise ToolError("无效的裁剪方式或压缩预设。", "invalid_profile", 400)
    if height not in {"original", "1080", "720", "480"}:
        raise ToolError("请选择支持的输出分辨率。", "invalid_resolution", 400)
    if target not in H264 and (profile != "default" or height != "original"):
        raise ToolError("压缩设置仅支持 MP4、MKV 和 MOV。", "invalid_profile", 400)
    params = {}
    if track != "auto":
        params["audio_track"] = parse_int(track, "音轨序号", minimum=1)
    if profile != "default":
        params["profile"] = profile
    if height != "original":
        params["resolution"] = height
    if mode == "keyframe" and (source != target or target not in H264 or profile != "default" or height != "original"):
        raise ToolError("快速裁剪需保持原 MP4、MKV 或 MOV 容器和原画质，请切换为精确裁剪。", "invalid_trim", 400)
    if mode != "none":
        params.update(trim=mode, start=parse_float(form.get("start"), "起点", default=0, minimum=0))
        if form.get("end") is not None and str(form["end"]).strip():
            params["end"] = parse_float(form["end"], "终点", minimum=0)
            if params["end"] <= params["start"]:
                raise ToolError("终点必须晚于起点。", "invalid_time", 400)
    if mode == "exact" and form.get("subtitle_policy") == "omit":
        params["subtitle_policy"] = "omit"
    return params


def selection(params, duration, warnings):
    if not params.get("trim"):
        return [], [], duration
    start = params["start"]
    if not duration or start >= duration:
        raise ToolError("无法读取时长或裁剪起点超过源文件时长。", "invalid_time", 400)
    end = params.get("end", duration)
    if end > duration:
        warnings.append("终点超过原片时长，已截到片尾。")
    length = min(end, duration) - start
    seek = ["-ss", f"{start:.6f}"]
    limit = ["-t", f"{length:.6f}"]
    if params["trim"] == "keyframe":
        warnings.append("快速裁剪按关键帧定位，实际起点可能提前。需要逐帧定位时请选择精确裁剪。")
        return seek, limit + ["-avoid_negative_ts", "make_zero"], length
    # Seek only the original media. Any extra subtitle inputs already start
    # on the clipped timeline and must not be shifted by an output-level -ss.
    return ["-accurate_seek", *seek], limit, length


def dimensions(width, height, params):
    """Resolve the same post-rotation dimensions for preview and encoding."""
    if not width or not height:
        return None, None
    if params.get("trim") == "keyframe":
        return width, height
    if params.get("resolution"):
        side = int(params["resolution"])
        long_side = side * 16 // 9
        box_w = min(width, long_side if width > height else side)
        box_h = min(height, side if width > height else long_side)
        # Nearest even size inside the box, without upscaling. The scale
        # filter also adjusts sample aspect ratio for any rounding.
        w = min(box_w // 2, (box_h * width + height) // (2 * height))
        h = min(box_h // 2, (box_w * height + width) // (2 * width))
        if not w or not h:
            raise ToolError("视频过窄，无法按所选分辨率缩放。请保持原尺寸。", "invalid_resolution", 400)
        return 2 * w, 2 * h
    if params.get("profile") == "compatible":
        return width + width % 2, height + height % 2
    return width, height


def codecs(params, args, *, size=(None, None)):
    if params.get("trim") == "keyframe":
        return ["-c", "copy"]
    args = list(args)
    profile = params.get("profile")
    height = params.get("resolution")
    if profile:
        args[args.index("-crf")+1] = QUALITY[profile]
    if height and all(size):
        args += ["-vf", f"scale={size[0]}:{size[1]}"]
    elif height:
        # Limit the short/long axes after FFmpeg applies the display rotation.
        side = int(height)
        long_side = side * 16 // 9
        w = f"min(iw,if(gt(iw,ih),{long_side},{side}))"
        h = f"min(ih,if(gt(iw,ih),{side},{long_side}))"
        args += ["-vf", f"scale=w='{w}':h='{h}':force_original_aspect_ratio=decrease:force_divisible_by=2"]
    if profile == "compatible":
        if not height:
            # 4:2:0 needs both dimensions even. Leave every even input intact.
            args += ["-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0"]
        args += ["-pix_fmt", "yuv420p", "-profile:v", "main"]
    return args
