#!/usr/bin/env python
"""生成 Toolbox 2.0 QA 测试夹具（tests/fixtures/）。

依赖：Python stdlib + Pillow；ffmpeg / pandoc 需在 PATH（缺失时对应夹具记 skip）。
可重复运行（每次覆盖）。生成后写出 tests/fixtures/_meta.json 记录环境信息。

用法：
    py tests/make_fixtures.py            # 生成/刷新全部夹具
    py tests/make_fixtures.py --quiet    # 只打印摘要

退出码：0 = 全部必需夹具就绪（可选夹具可 skip）；1 = 有必需夹具失败。
"""

from __future__ import annotations

import argparse
import array
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import time
import wave
import zipfile
from pathlib import Path

from _harness import background_run, qa_whisper_cache_dir

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ROOT = Path(__file__).resolve().parent.parent
TXT_EN = "Toolbox 2.0 local workbench"
TXT_ZH = "工具箱测试文本"
WAVE_FREQ = 440.0
WAVE_SECONDS = 2.0
WAVE_RATE = 44100


# ------------------------------------------------------------------ 基础工具
def log(msg: str, quiet: bool = False):
    if not quiet:
        print(msg)


def run_cmd(cmd: list, cwd=None, timeout=120) -> tuple[int, str]:
    try:
        proc = background_run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            timeout=timeout,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError:
        return 127, "not found: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "timeout: %s" % " ".join(str(c) for c in cmd)


def which(name: str) -> str | None:
    return shutil.which(name)


# ------------------------------------------------------------------ 音频
def make_wav(path: Path):
    """2 秒 440Hz 正弦波（16bit/mono/44.1kHz），带淡入淡出。"""
    n = int(WAVE_RATE * WAVE_SECONDS)
    fade = int(WAVE_RATE * 0.05)
    samples = array.array("h")
    for i in range(n):
        amp = 0.32
        if i < fade:
            amp *= i / fade
        elif i >= n - fade:
            amp *= (n - i) / fade
        value = int(amp * 32767 * math.sin(2 * math.pi * WAVE_FREQ * i / WAVE_RATE))
        samples.append(max(-32768, min(32767, value)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(WAVE_RATE)
        wf.writeframes(samples.tobytes())


def verify_wav(path: Path) -> str:
    with wave.open(str(path), "rb") as wf:
        seconds = wf.getnframes() / wf.getframerate()
        if abs(seconds - WAVE_SECONDS) > 0.05:
            raise AssertionError("wav 时长 %.2fs != 2s" % seconds)
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise AssertionError("wav 格式异常")
    return "%.2fs %dHz mono 16bit" % (seconds, WAVE_RATE)


# ------------------------------------------------------------------ 视频
def make_mp4(path: Path) -> str:
    """2 秒 320x240 testsrc + 音轨。优先 libx264/aac，失败回退 mpeg4。"""
    ffmpeg = which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg 不在 PATH")
    video_in = "testsrc=duration=%s:size=320x240:rate=25" % WAVE_SECONDS
    audio_in = "sine=frequency=%s:duration=%s" % (WAVE_FREQ, WAVE_SECONDS)
    attempts = [
        ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
        ["-c:v", "mpeg4", "-q:v", "4", "-c:a", "aac"],
    ]
    errors = []
    for codec in attempts:
        cmd = [
            ffmpeg, "-hide_banner", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", video_in,
            "-f", "lavfi", "-i", audio_in,
            *codec, "-shortest", str(path),
        ]
        code, out = run_cmd(cmd)
        if code == 0 and path.exists() and path.stat().st_size > 1000:
            return "320x240 25fps + 440Hz，%s" % " ".join(codec[:2])
        errors.append("exit=%s %s" % (code, out.strip()[-300:]))
        path.unlink(missing_ok=True)
    raise RuntimeError("生成 mp4 失败：\n" + "\n".join(errors))


def ffprobe_info(path: Path) -> dict:
    ffprobe = which("ffprobe")
    if not ffprobe:
        return {}
    code, out = run_cmd(
        [ffprobe, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type", "-of", "json", str(path)]
    )
    if code != 0:
        return {}
    try:
        return json.loads(out)
    except Exception:
        return {}


def verify_mp4(path: Path) -> str:
    info = ffprobe_info(path)
    if not info:
        raise AssertionError("ffprobe 无法读取 mp4")
    duration = float(info.get("format", {}).get("duration", 0))
    kinds = {s.get("codec_type") for s in info.get("streams", [])}
    if abs(duration - WAVE_SECONDS) > 0.2:
        raise AssertionError("mp4 时长 %.2fs != 2s" % duration)
    if "video" not in kinds or "audio" not in kinds:
        raise AssertionError("mp4 缺少视频或音频轨：%s" % kinds)
    return "%.2fs，轨道 %s" % (duration, "+".join(sorted(kinds)))


# ------------------------------------------------------------------ Pillow 图片 / PDF
def load_font(size: int):
    """找一个能显示中文的 Windows 系统字体；失败用 Pillow 默认字体。"""
    from PIL import ImageFont

    candidates = [
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for candidate in candidates:
        try:
            if Path(candidate).exists():
                return ImageFont.truetype(candidate, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def draw_centered(draw, box, text, font, fill):
    x0, y0, x1, y1 = box
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    except Exception:
        w, h = len(text) * font.size, font.size
    draw.text((x0 + (x1 - x0 - w) / 2, y0 + (y1 - y0 - h) / 2), text, font=font, fill=fill)


def make_png(path: Path):
    """320x200 白底黑字 PNG：大号英文 TOOLBOX 便于 tesseract eng 识别。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (320, 200), (252, 252, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, 319, 199], outline=(22, 24, 26), width=2)
    draw_centered(draw, (10, 18, 310, 78), "TOOLBOX 2.0", load_font(42), (17, 18, 20))
    draw_centered(draw, (10, 88, 310, 140), TXT_ZH, load_font(30), (30, 32, 35))
    draw_centered(draw, (10, 150, 310, 182), "QA SAMPLE 2026", load_font(20), (86, 91, 97))
    img.save(path, "PNG")
    verify = Image.open(path)
    assert verify.size == (320, 200), "png 尺寸 %s != 320x200" % (verify.size,)


def make_alpha_png(path: Path):
    """320x200 带透明通道 PNG，用于验证透明图转 JPEG 填白底。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (320, 200), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([16, 16, 304, 184], radius=18, fill=(239, 91, 43, 255))
    draw_centered(draw, (16, 70, 304, 130), "ALPHA", load_font(52), (255, 255, 255, 255))
    img.save(path, "PNG")
    verify = Image.open(path)
    assert verify.mode == "RGBA" and verify.size == (320, 200)


def make_jpg(src_png: Path, path: Path):
    from PIL import Image

    Image.open(src_png).convert("RGB").save(path, "JPEG", quality=90)
    assert Image.open(path).size == (320, 200)


def make_broken_png(path: Path):
    """扩展名是 .png、内容不是图片的坏文件：用于 UI 错误态（服务端 4xx）测试。"""
    path.write_bytes(
        b"THIS IS NOT A REAL PNG FILE\n"
        b"Toolbox QA broken fixture - expected server-side decode error.\n" + b"\x00" * 32
    )
    if not path.exists() or path.read_bytes()[0:4] == b"\x89PNG":
        raise AssertionError("broken.png 生成异常")


def make_pdf(src_png: Path, path: Path):
    """Pillow 存小 PDF（图片页，1 页）。"""
    from PIL import Image

    Image.open(src_png).convert("RGB").save(path, "PDF", resolution=150)
    verify_pdf(path, expect_pages=1)


def make_multi_pdf(path: Path, pages: int = 3):
    """Pillow 存多页 PDF（供合并/拆分测试）。"""
    from PIL import Image, ImageDraw

    images = []
    for index in range(1, pages + 1):
        img = Image.new("RGB", (320, 200), (252, 252, 250))
        draw = ImageDraw.Draw(img)
        draw.text((20, 60), "PAGE %d" % index, font=load_font(44), fill=(17, 18, 20))
        draw.text((20, 130), "Toolbox QA multi-page PDF", font=load_font(16), fill=(86, 91, 97))
        images.append(img)
    images[0].save(path, "PDF", resolution=120, save_all=True, append_images=images[1:])
    verify_pdf(path, expect_pages=pages)


def make_text_pdf(path: Path):
    """手写最小 PDF（真实文本层），用于验证 pdfplumber 提取文本。"""
    escape = lambda s: s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    lines = [
        "Toolbox QA sample PDF",
        "This document has a real text layer.",
        "Encoding test: ASCII only.",
    ]
    ops = ["BT", "/F1 18 Tf", "40 150 Td", "22 TL"]
    for index, line in enumerate(lines):
        ops.append("(%s) Tj" % escape(line))
        if index != len(lines) - 1:
            ops.append("T*")
    ops.append("ET")
    stream = ("\n".join(ops) + "\n").encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 320 200] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += ("%d 0 obj\n" % number).encode() + obj + b"\nendobj\n"
    xref_offset = len(out)
    out += ("xref\n0 %d\n" % (len(objects) + 1)).encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += ("%010d 00000 n \n" % offset).encode()
    out += (
        "trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, xref_offset)
    ).encode()
    path.write_bytes(bytes(out))
    verify_pdf(path, expect_pages=1)


def verify_pdf(path: Path, expect_pages: int):
    try:
        from pypdf import PdfReader
    except Exception:
        return
    reader = PdfReader(str(path))
    pages = len(reader.pages)
    if pages != expect_pages:
        raise AssertionError("%s 页数 %d != %d" % (path.name, pages, expect_pages))


def verify_text_pdf(path: Path) -> str:
    try:
        import pdfplumber
    except Exception:
        return "pdfplumber 不可用，跳过文本层校验"
    with pdfplumber.open(str(path)) as pdf:
        text = "\n".join((page.extract_text() or "") for page in pdf.pages)
    if "Toolbox QA sample PDF" not in text:
        raise AssertionError("text.pdf 文本层提取失败：%r" % text[:200])
    return "可提取文本 %d 字符" % len(text.strip())


# ------------------------------------------------------------------ 文本类
SAMPLE_CSV = """name,role,score
张三,设计师,92
李四,工程师,88
王五,产品经理,95
"""

SAMPLE_JSON = [
    {"name": "张三", "role": "designer", "score": 92},
    {"name": "李四", "role": "engineer", "score": 88},
]

SAMPLE_MD = """# 工具箱测试文档

这是一段 **加粗** 文字，用于 Pandoc 转换测试。

- 第一项
- 第二项

[示例链接](https://example.com)
"""

SAMPLE_TXT = (
    "工具箱 2.0 QA 测试文本\n"
    "Toolbox local workbench\n"
    "第 2 行：编码转换 · 校验和\n"
    "UTF-8 sample\n"
)

SAMPLE_SRT = """1
00:00:00,000 --> 00:00:00,900
第一行字幕 Toolbox QA

2
00:00:01,000 --> 00:00:01,900
Second subtitle line
"""


def make_text_files():
    (FIXTURES / "sample.csv").write_text(SAMPLE_CSV, encoding="utf-8")
    # 校验 CSV 可解析
    rows = SAMPLE_CSV.strip().splitlines()
    if len(rows) != 4 or rows[0] != "name,role,score":
        raise AssertionError("sample.csv 内容异常")

    (FIXTURES / "sample.json").write_text(
        json.dumps(SAMPLE_JSON, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if len(json.loads((FIXTURES / "sample.json").read_text(encoding="utf-8"))) != 2:
        raise AssertionError("sample.json 内容异常")

    (FIXTURES / "sample.md").write_text(SAMPLE_MD, encoding="utf-8")
    (FIXTURES / "sample.txt").write_text(SAMPLE_TXT, encoding="utf-8")
    if (FIXTURES / "sample.txt").read_text(encoding="utf-8") != SAMPLE_TXT:
        raise AssertionError("sample.txt 回读失败")

    gbk_content = "工具箱 2.0 GBK 编码测试\nGBK sample file\n中文内容\n"
    (FIXTURES / "sample_gbk.txt").write_bytes(gbk_content.encode("gbk"))
    if (FIXTURES / "sample_gbk.txt").read_bytes().decode("gbk") != gbk_content:
        raise AssertionError("sample_gbk.txt 回读失败")

    (FIXTURES / "sample.srt").write_text(SAMPLE_SRT, encoding="utf-8")
    if "-->" not in (FIXTURES / "sample.srt").read_text(encoding="utf-8"):
        raise AssertionError("sample.srt 内容异常")


def make_docx(source_md: Path, path: Path) -> str | None:
    """用 pandoc 从 md 生成 docx；pandoc 缺失/失败返回 None（记 skip）。"""
    pandoc = which("pandoc")
    if not pandoc:
        return None
    code, out = run_cmd(
        [pandoc, str(source_md), "-f", "markdown", "-t", "docx", "-o", str(path)]
    )
    if code != 0 or not path.exists() or path.stat().st_size < 500:
        log("  [skip] pandoc 生成 docx 失败：%s" % out.strip()[-300:])
        path.unlink(missing_ok=True)
        return None
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
        if "word/document.xml" not in names:
            raise AssertionError("docx 缺少 word/document.xml")
    except Exception as exc:
        log("  [skip] docx 校验失败：%s" % exc)
        path.unlink(missing_ok=True)
        return None
    return "%d bytes" % path.stat().st_size


# ------------------------------------------------------------------ 环境探测（写入 _meta.json）
def probe_env() -> dict:
    meta: dict = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "skips": []}

    ffmpeg = which("ffmpeg")
    meta["ffmpeg"] = {"path": ffmpeg, "version": ""}
    if ffmpeg:
        code, out = run_cmd([ffmpeg, "-version"])
        if code == 0:
            meta["ffmpeg"]["version"] = out.splitlines()[0] if out else ""

    pandoc = which("pandoc")
    meta["pandoc"] = {"path": pandoc, "version": ""}
    if pandoc:
        code, out = run_cmd([pandoc, "--version"])
        if code == 0:
            meta["pandoc"]["version"] = out.splitlines()[0] if out else ""

    tesseract = which("tesseract")
    meta["tesseract"] = {"path": tesseract, "version": "", "languages": []}
    if tesseract:
        code, out = run_cmd([tesseract, "--version"])
        if code == 0 and out:
            meta["tesseract"]["version"] = out.splitlines()[0]
        code, out = run_cmd([tesseract, "--list-langs"])
        if code == 0:
            langs = []
            for line in out.splitlines():
                line = line.strip()
                if line and not line.lower().startswith("list of available"):
                    langs.append(line)
            meta["tesseract"]["languages"] = langs

    whisper_dir = qa_whisper_cache_dir()
    meta["whisper_cache"] = {
        "dir": str(whisper_dir),
        "models": sorted(p.name for p in whisper_dir.glob("*.pt")) if whisper_dir.exists() else [],
    }
    meta["python"] = sys.version.split()[0]
    meta["platform"] = sys.platform
    try:
        import PIL

        meta["pillow"] = PIL.__version__
    except Exception:
        meta["pillow"] = None
    return meta


def probe_subtitles(meta: dict):
    """验证本机 ffmpeg 是否具备 libass 字幕烧录能力（供 API 测试跳过判断）。"""
    ffmpeg = which("ffmpeg")
    mp4 = FIXTURES / "sample.mp4"
    srt = FIXTURES / "sample.srt"
    meta["ffmpeg_subtitles_ok"] = False
    meta["ffmpeg_subtitles_detail"] = ""
    if not ffmpeg or not mp4.exists() or not srt.exists():
        meta["ffmpeg_subtitles_detail"] = "缺少 ffmpeg/sample.mp4/sample.srt"
        return
    code, out = run_cmd([ffmpeg, "-hide_banner", "-filters"])
    if code != 0 or " subtitles " not in out:
        meta["ffmpeg_subtitles_detail"] = "ffmpeg -filters 中没有 subtitles 滤镜（可能无 libass）"
        return
    tmp_out = FIXTURES / "_subtitles_probe.mp4"
    code, out = run_cmd(
        [
            ffmpeg, "-hide_banner", "-y", "-loglevel", "error",
            "-i", "sample.mp4", "-vf", "subtitles=sample.srt",
            "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-an", str(tmp_out),
        ],
        cwd=FIXTURES,
    )
    tmp_out.unlink(missing_ok=True)
    if code == 0:
        meta["ffmpeg_subtitles_ok"] = True
        meta["ffmpeg_subtitles_detail"] = "libass 可用"
    else:
        meta["ffmpeg_subtitles_detail"] = "烧录探测失败：%s" % out.strip()[-400:]


# ------------------------------------------------------------------ 主流程
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成 Toolbox 2.0 QA 测试夹具")
    parser.add_argument("--quiet", action="store_true", help="只打印摘要")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    FIXTURES.mkdir(parents=True, exist_ok=True)
    results: list[tuple[str, str, str]] = []  # (status, name, detail)

    def record(status: str, name: str, detail: str):
        results.append((status, name, detail))
        if status == "PASS":
            log("  [ok]   %-22s %s" % (name, detail), args.quiet)
        else:
            log("  [%-4s] %-22s %s" % (status, name, detail), args.quiet)

    # 1) wav
    try:
        make_wav(FIXTURES / "sample.wav")
        record("PASS", "sample.wav", verify_wav(FIXTURES / "sample.wav"))
    except Exception as exc:
        record("FAIL", "sample.wav", str(exc))

    # 2) mp4
    try:
        detail = make_mp4(FIXTURES / "sample.mp4")
        record("PASS", "sample.mp4", verify_mp4(FIXTURES / "sample.mp4") + "；" + detail)
    except Exception as exc:
        record("FAIL", "sample.mp4", str(exc))

    # 3) png / alpha / jpg
    try:
        make_png(FIXTURES / "sample.png")
        record("PASS", "sample.png", "320x200 PNG（含中英文文字，供 OCR）")
    except Exception as exc:
        record("FAIL", "sample.png", str(exc))
    try:
        make_alpha_png(FIXTURES / "alpha.png")
        record("PASS", "alpha.png", "320x200 RGBA 透明 PNG")
    except Exception as exc:
        record("FAIL", "alpha.png", str(exc))
    try:
        make_jpg(FIXTURES / "sample.png", FIXTURES / "sample.jpg")
        record("PASS", "sample.jpg", "320x200 JPEG")
    except Exception as exc:
        record("FAIL", "sample.jpg", str(exc))
    try:
        make_broken_png(FIXTURES / "broken.png")
        record("PASS", "broken.png", "非法 PNG（扩展名 .png、内容非图片，供错误态测试）")
    except Exception as exc:
        record("FAIL", "broken.png", str(exc))

    # 4) PDF
    try:
        make_pdf(FIXTURES / "sample.png", FIXTURES / "sample.pdf")
        record("PASS", "sample.pdf", "1 页（Pillow 图片 PDF）")
    except Exception as exc:
        record("FAIL", "sample.pdf", str(exc))
    try:
        make_multi_pdf(FIXTURES / "multi.pdf", pages=3)
        record("PASS", "multi.pdf", "3 页（供合并/拆分）")
    except Exception as exc:
        record("FAIL", "multi.pdf", str(exc))
    try:
        make_text_pdf(FIXTURES / "text.pdf")
        record("PASS", "text.pdf", "1 页真实文本层：" + verify_text_pdf(FIXTURES / "text.pdf"))
    except Exception as exc:
        record("FAIL", "text.pdf", str(exc))

    # 5) 文本类
    try:
        make_text_files()
        record("PASS", "文本类夹具", "csv/json/md/txt/GBK/srt")
    except Exception as exc:
        record("FAIL", "文本类夹具", str(exc))

    # 6) docx（可选，pandoc）
    docx_detail = make_docx(FIXTURES / "sample.md", FIXTURES / "sample.docx")
    if docx_detail:
        record("PASS", "sample.docx", docx_detail + "（pandoc 生成）")
    else:
        record("SKIP", "sample.docx", "pandoc 缺失或转换失败（docx→md 用例将跳过）")

    # 7) 环境探测
    meta = probe_env()
    probe_subtitles(meta)
    meta["files"] = {
        p.name: p.stat().st_size
        for p in sorted(FIXTURES.iterdir())
        if p.is_file() and not p.name.startswith("_")
    }
    if not meta["ffmpeg_subtitles_ok"]:
        meta["skips"].append("字幕烧录环境探测失败：" + meta["ffmpeg_subtitles_detail"])
    (FIXTURES / "_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 摘要
    counts = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    for status, _, _ in results:
        counts[status] = counts.get(status, 0) + 1
    print("\n夹具目录：%s" % FIXTURES)
    print(
        "结果：PASS %d / FAIL %d / SKIP %d；环境：ffmpeg_subtitles=%s，tesseract=%s，"
        "pandoc=%s，whisper_models=%s"
        % (
            counts["PASS"],
            counts["FAIL"],
            counts["SKIP"],
            "ok" if meta["ffmpeg_subtitles_ok"] else "no",
            ",".join(meta["tesseract"]["languages"]) or "missing",
            "ok" if meta["pandoc"]["path"] else "missing",
            ",".join(meta["whisper_cache"]["models"]) or "none",
        )
    )
    failures = [r for r in results if r[0] == "FAIL"]
    if failures:
        print("失败项：")
        for _, name, detail in failures:
            print("  - %s: %s" % (name, detail))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
