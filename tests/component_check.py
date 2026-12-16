"""Offline end-to-end smoke test. Pass a directory containing the pinned upstream assets."""
from functools import lru_cache
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(source, root):
    os.environ["TOOLBOX_DATA_DIR"] = str(root)
    from PIL import Image, ImageDraw
    from toolbox import capabilities, components, config, model_manager as manager, cleanup, ownership
    from toolbox.component_catalog import PACKAGES
    from toolbox.subprocess_utils import run

    config.BIN_DIRS = []
    os.environ["PATH"] = os.environ["SystemRoot"] + "/System32"
    components._windows_dirs = lru_cache()(lambda _: [])
    for name in ("ffmpeg", "pandoc", "ocr-helper", "tesseract", "ocr-eng", "ocr-chi_sim"):
        spec = PACKAGES[name]
        asset = source / spec["url"].split("/")[-1]
        assert asset.is_file() and asset.stat().st_size == spec["size"], asset
        job = manager.start(name, "file", asset.stat().st_size)
        with asset.open("rb") as stream:
            offset = 0
            while chunk := stream.read(manager.CHUNK):
                manager.accept_chunk(job["id"], offset, chunk)
                offset += len(chunk)
        deadline = time.monotonic() + 100
        while manager._busy() and time.monotonic() < deadline:
            time.sleep(.05)
        assert manager._job["status"] == "done", manager._job
        print("Installed", name, flush=True)

    for key in components.PROGRAMS:
        assert str(root) in capabilities._which(key)
    components.select("ffmpeg", str(components.package_path("ffmpeg")))
    sound = root / "task.wav"
    assert run(["ffmpeg", "-f", "lavfi", "-i", "sine=duration=1", str(sound)], 10).returncode == 0
    assert "duration=1." in run(["ffprobe", "-show_format", str(sound)], 10).stdout
    doc = root / "sample.md"
    doc.write_text("# Toolbox")
    assert "<h1" in run(["pandoc", str(doc)], 10).stdout
    picture = root / "text.png"
    image = Image.new("RGB", (420, 120), "white")
    ImageDraw.Draw(image).text((24, 24), "HELLO 123", fill="black", font_size=48)
    image.save(picture)
    with components.language_args("eng+chi_sim") as extra:
        result = run(["tesseract", str(picture), "stdout", "-l", "eng+chi_sim", "--psm", "7", *extra], 20)
        assert result.returncode == 0 and "123" in result.stdout, result
    print("Media, document and mixed-language OCR passed")
    manager.remove("ocr-helper", False)
    manager.remove("ffmpeg", False)
    assert not components.resolve("ffmpeg")
    assert not cleanup.scan(["components"])["errors"]
    assert not list(ownership.records("components"))
    assert sound.exists() and picture.exists() and doc.exists()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="toolbox-check-") as tmp:
        main(Path(sys.argv[1]), Path(tmp))
