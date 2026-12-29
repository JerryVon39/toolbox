"""RC5 media regressions. Verify streams in the final file, not just container metadata."""
import io
import json
import shutil
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from _harness import background_run

from toolbox import clip_subtitles, config, create_app, jobs, storage, subtitles


def command(program, *args):
    result = background_run([program, "-v", "error", *map(str, args)], capture_output=True, timeout=40)
    if result.returncode:
        raise AssertionError(result.stderr.decode("utf8", "replace"))
    return result.stdout


def sample(root, name, tracks=(), *, attachment=False):
    path = root / (name + ".mkv")
    args = ["-f", "lavfi", "-i", "color=s=96x96:r=25:d=8", "-f", "lavfi", "-i", "anullsrc=r=48000:d=8"]
    for i, (_, text) in enumerate(tracks):
        sub = root / f"{name}-{i}.srt"
        sub.write_text(text, encoding="utf8")
        args.extend(["-i", sub])
    args.extend(["-map", "0:v", "-map", "1:a", "-metadata:s:a:0", "language=eng"])
    for i, (language, _) in enumerate(tracks):
        args.extend(["-map", f"{i+2}:s", f"-metadata:s:s:{i}", "language=" + language,
                     f"-disposition:s:{i}", "default" if i == 0 else "forced"])
    if attachment:
        file = root / (name + ".txt")
        file.write_text("attachment", encoding="utf8")
        args.extend(["-attach", file, "-metadata:s:t:0", "mimetype=text/plain"])
    command("ffmpeg", *args, "-c:v", "libx264", "-c:a", "pcm_s16le", "-c:s", "srt", path)
    return path


def streams(path):
    return json.loads(command("ffprobe", "-show_streams", "-of", "json", path))["streams"]


def read_track(path, index):
    rendered = command("ffmpeg", "-i", path, "-map", f"0:s:{index}", "-f", "srt", "-")
    cues, invalid = subtitles._read_srt(rendered.decode("utf8"))
    assert not invalid, rendered
    return [(start, end, "\n".join(lines)) for start, end, _, lines in cues]


BOUNDARIES = (
    "1\n00:00:00,500 --> 00:00:03,800\nOne\n\n"
    "2\n00:00:04,800 --> 00:00:07,800\nTwo\n"
)
INSIDE = (
    "1\n00:00:00,250 --> 00:00:01,000\noutside\n\n"
    "2\n00:00:02,345 --> 00:00:02,950\n中间\n第二行\n\n"
    "3\n00:00:05,000 --> 00:00:06,500\noutside\n"
)


class Timeline(unittest.TestCase):
    def test_ass_styles_and_commas_survive(self):
        text = "[Events]\nDialogue: 0,0:00:00.50,0:00:05.60,Default,,0,0,0,,{\\b1}A, B\n"
        self.assertIn("0:00:00.00,0:00:04.00,Default,,0,0,0,,{\\b1}A, B", clip_subtitles._ass(text, 1000, 5000))
        self.assertIsNone(clip_subtitles._ass(text, 6000, 7000))

    def test_mov_text_overlaps_are_explicit(self):
        with self.assertRaises(clip_subtitles.UnsupportedTrack):
            clip_subtitles._srt(BOUNDARIES.replace("04,800", "02,800"), 1000, 5000, single=True)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class Media(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.root = Path(contexts.enter_context(tempfile.TemporaryDirectory()))
        output = self.root / "output"
        history = output / ".history.json"
        contexts.enter_context(patch.multiple(
            config, IS_PACKAGED=False, DATA_DIR=self.root, OUTPUT_DIR=output, HISTORY_FILE=history,
            OUTPUT_DIRS={name: output / name for name in config.CATEGORIES},
            UPLOAD_DIR=self.root / "uploads", LOG_DIR=self.root / "logs",
        ))
        contexts.enter_context(patch.multiple(storage, history_store=storage.HistoryStore(history), _WORK_DIRS={}))
        contexts.enter_context(patch.object(jobs, "_tasks", {}))
        self.addCleanup(storage._close_work_dirs)
        self.client = create_app({"TESTING": True}).test_client()

    def convert(self, path, target, queued=False, **fields):
        url = "/api/ffmpeg/convert" + ("/jobs" if queued else "")
        data = {"file": (io.BytesIO(path.read_bytes()), path.name), "format": target, **fields}
        with self.client.post(url, data=data) as response:
            response.request.input_stream.close()
            self.assertEqual(response.status_code, 202 if queued else 200, response.json)
            result = response.json["data"]
        if queued:
            deadline = time.monotonic() + 30
            while True:
                self.assertLess(time.monotonic(), deadline)
                with self.client.get(url + "/" + result["task_id"]) as response:
                    job = response.json["data"]
                if job["status"] not in {"processing", "publishing"}:
                    self.assertEqual(job["status"], "done", job)
                    result = job["result"]
                    break
                time.sleep(.05)
        self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)
        return config.OUTPUT_DIRS["conversions"] / result["files"][0]["name"], result

    def test_exact_trim_multiple_tracks_and_attachment(self):
        source = sample(self.root, "multi", [("eng", BOUNDARIES), ("jpn", INSIDE)], attachment=True)
        for target in ("mp4", "mkv"):
            for queued in (False, True):
                with self.subTest(target=target, queued=queued):
                    path, data = self.convert(source, target, queued, trim="exact", start="1", end="5")
                    self.assertLess(abs(data["duration_delta_seconds"]), .05)
                    info = streams(path)
                    self.assertEqual(info[1]["tags"]["language"], "eng")
                    tracks = [row for row in info if row["codec_type"] == "subtitle"]
                    self.assertEqual([t["tags"]["language"] for t in tracks], ["eng", "jpn"])
                    self.assertEqual(tracks[0]["disposition"]["default"], 1)
                    self.assertEqual(read_track(path, 0), [(0, 2800, "One"), (3800, 4000, "Two")])
                    self.assertEqual(read_track(path, 1), [(1345, 1950, "中间\n第二行")])
                    if target == "mkv":
                        self.assertEqual(info[-1]["codec_type"], "attachment")
                        self.assertEqual(tracks[1]["disposition"]["forced"], 1)
                        self.assertNotIn("warnings", data)
                    else:
                        self.assertIn("附件", data["warnings"][0])
                        self.assertEqual(storage.history_store.list(1)["items"][0]["warnings"], data["warnings"])

    def test_incompatible_subtitles_need_explicit_consent(self):
        path = sample(self.root, "sub", [("eng", BOUNDARIES)])
        opts = {"trim": "exact", "start": "1", "end": "5"}
        with self.client.post("/api/ffmpeg/convert", data={
            "file": (io.BytesIO(path.read_bytes()), path.name), "format": "avi", **opts,
        }) as response:
            response.request.input_stream.close()
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json["code"], "subtitle_clip_unsupported")
        self.assertEqual(storage.history_store.list()["total"], 0)
        result, data = self.convert(path, "avi", subtitle_policy="omit", **opts)
        self.assertIn("已省略", data["warnings"][0])
        self.assertNotIn("subtitle", [s["codec_type"] for s in streams(result)])

    def test_empty_track_skipped_and_input_mappings_stay_aligned(self):
        path = sample(self.root, "empty", [("jpn", INSIDE), ("eng", BOUNDARIES)])
        result, data = self.convert(path, "mp4", trim="exact", start="6.5", end="7.5")
        self.assertEqual(read_track(result, 0), [(0, 1000, "Two")])
        self.assertIn("第 1 条字幕轨", data["warnings"][0])

    def test_compatibility_has_no_implicit_size_limit(self):
        for w, h in ((4096, 2160), (1080, 1920), (6000, 96), (721, 1281)):
            with self.subTest(width=w, height=h):
                source = self.root / f"{w}x{h}.mkv"
                command("ffmpeg", "-f", "lavfi", "-i", f"color=s={w}x{h}:d=0.1,format=yuv444p",
                        "-frames:v", "1", "-c:v", "libx264", source)
                result, _ = self.convert(source, "mp4", resolution="original", profile="compatible")
                stream = streams(result)[0]
                self.assertEqual((stream["width"], stream["height"]), (w + w % 2, h + h % 2))
                self.assertEqual(stream["sample_aspect_ratio"], "1:1")
                self.assertEqual(stream["pix_fmt"], "yuv420p")
