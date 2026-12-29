"""Exercise the public conversion preview API and independently inspect the media it predicts."""

import io
import json
import shutil
import struct
import tempfile
import time
import unittest
from contextlib import ExitStack
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

from preflight_fixtures import inspect, multitrack, run

from toolbox import config, create_app, jobs, storage

PREFLIGHT = "/api/ffmpeg/preflight"
CONVERT = "/api/ffmpeg/convert"


def rotated_video(root):
    # Move the display matrix without rotating the encoded pixels.
    raw, rotated = root / "no-sound.mp4", root / "turned.mp4"
    run("ffmpeg", "-f", "lavfi", "-i", "color=size=1280x720:rate=8:duration=1",
        "-c:v", "libx264", "-g", "4", raw)
    if b"-display_rotation" in run("ffmpeg", "-h", "full"):
        run("ffmpeg", "-display_rotation", "90", "-i", raw, "-c", "copy", rotated)
    else:
        run("ffmpeg", "-i", raw, "-c", "copy", "-metadata:s:v:0", "rotate=90", rotated)
    return rotated


def frequency(path):
    data = run("ffmpeg", "-i", path, "-map", "0:a:0", "-ss", "0.1", "-t", "0.5",
               "-ac", "1", "-ar", "8000", "-f", "s16le", "-")
    samples = [value for value, in struct.iter_unpack("<h", data)]
    if len(samples) < 3500:
        raise AssertionError("Expected a half-second of decoded samples")
    return 8000 * sum(a < 0 <= b for a, b in pairwise(samples)) / len(samples)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and FFprobe")
class ConversionPreflight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures = tempfile.TemporaryDirectory(prefix="toolbox-preflight-")
        cls.addClassCleanup(fixtures.cleanup)
        cls.fixture = root = Path(fixtures.name)
        cls.multi = multitrack(root)
        cls.turned = rotated_video(root)

    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.root = root = Path(contexts.enter_context(tempfile.TemporaryDirectory()))
        output = root / "output"
        history = output / ".history.json"
        contexts.enter_context(patch.multiple(
            config, IS_PACKAGED=False, DATA_DIR=root, OUTPUT_DIR=output, HISTORY_FILE=history,
            OUTPUT_DIRS={name: output / name for name in config.CATEGORIES},
            UPLOAD_DIR=root / "uploads", LOG_DIR=root / "logs", COMPONENTS_DIR=root / "components",
            MODELS_DIR=root / "models", WHISPER_CACHE_DIR=root / "models/whisper",
        ))
        contexts.enter_context(patch.multiple(storage, history_store=storage.HistoryStore(history), _WORK_DIRS={}))
        contexts.enter_context(patch.object(jobs, "_tasks", {}))
        self.addCleanup(storage._close_work_dirs)
        self.client = create_app({"TESTING": True}).test_client()
        self.tokens = set()

    def tearDown(self):
        for token in self.tokens:
            self.client.delete(f"{PREFLIGHT}/{token}").close()

    def state(self):
        """Preview must neither enqueue jobs nor write or replace outputs/history."""
        history = self.client.get("/api/history").json["data"]
        tasks = self.client.get("/api/tasks").json["data"]["items"]
        files = {p.relative_to(config.OUTPUT_DIR): p.read_bytes() for p in config.OUTPUT_DIR.rglob("*")
                 if p.is_file() and p.name not in {".lease", ".history.json.lock"}}
        return history, [task["task_id"] for task in tasks], files

    def preview(self, source, target="mp4", **options):
        previous = self.state()
        fields = {"format": target, **options}
        if isinstance(source, Path):
            fields["file"] = (io.BytesIO(source.read_bytes()), source.name)
            response = self.client.post(PREFLIGHT, data=fields)
        else:
            response = self.client.post(PREFLIGHT, json={"probe_id": source, **fields})
        with response:
            response.request.input_stream.close()
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            data = response.json["data"]
        token = data["probe_id"]
        self.assertTrue(token)
        self.tokens.add(token)
        if isinstance(source, str):
            self.assertEqual(token, source)
        self.assertEqual(self.state(), previous)
        self.assertIsInstance(data["warnings"], list)
        self.assertIsInstance(data["blocking"], list)
        return data

    def assert_expired(self, token):
        with self.client.post(PREFLIGHT, json={"probe_id": token, "format": "mkv"}) as response:
            self.assertEqual(response.status_code, 410, response.json)
            self.assertEqual(response.json["code"], "preflight_expired")
        self.tokens.discard(token)

    def convert(self, preview, *, queued=False, **options):
        self.assertFalse(preview["blocking"], preview)
        token = preview["probe_id"]
        url = CONVERT + ("/jobs" if queued else "")
        data = {"probe_id": token, "format": preview["output"]["format"], **options}
        before = self.client.get("/api/history").json["data"]["total"]
        with self.client.post(url, data=data, content_type="multipart/form-data") as response:
            response.request.input_stream.close()
            self.assertEqual(response.status_code, 202 if queued else 200, response.json)
            result = response.json["data"]
        if queued:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                job = self.client.get(url + "/" + result["task_id"]).json["data"]
                if job["status"] not in {"processing", "publishing"}:
                    self.assertEqual(job["status"], "done", job)
                    result = job["result"]
                    break
                time.sleep(.05)
            else:
                self.fail("Queued conversion did not finish")
        self.assert_expired(token)
        self.assertEqual(self.client.get("/api/history").json["data"]["total"], before + 1)
        path = config.OUTPUT_DIRS["conversions"] / result["files"][0]["name"]
        media = inspect(path)
        for kind in ("video", "audio", "subtitle", "attachment"):
            rows = [s for s in preview["streams"] if s["type"] == kind]
            actual = [s for s in media["streams"] if s["codec_type"] == kind]
            kept = [s for s in rows if s["action"] in ("copy", "transcode")]
            if any(s["action"] == "unknown" for s in rows):
                self.assertLessEqual(len(actual), len(kept) + sum(s["action"] == "unknown" for s in rows))
                self.assertGreaterEqual(len(actual), len(kept))
                continue
            self.assertEqual(len(kept), len(actual), (rows, actual))
            for predicted, observed in zip(kept, actual):
                if predicted["action"] == "copy":
                    self.assertEqual(predicted["codec"], observed.get("codec_name"))
                elif predicted["action"] == "transcode":
                    self.assertEqual(predicted["output_codec"], observed.get("codec_name"))
        return path, media, result

    def test_reuse_release_and_invalid_options_have_no_output(self):
        preview = self.preview(self.multi, "mkv")
        token = preview["probe_id"]
        for target, options in [
            ("mp4", {"audio_track": "3"}), ("mp4", {"trim": "exact", "start": "6"}),
            ("mkv", {"trim": "exact", "start": "2", "end": "1"}),
            ("mp4", {"trim": "keyframe"}), ("avi", {"profile": "compact"}),
            ("mkv", {"resolution": "0"}),
        ]:
            with self.subTest(target=target, options=options):
                self.assertTrue(self.preview(token, target, **options)["blocking"])
        self.assertFalse(self.preview(token, "mkv")["blocking"])
        with self.client.delete(f"{PREFLIGHT}/{token}") as response:
            self.assertEqual(response.status_code, 200, response.json)
        self.assert_expired(token)
        self.assertEqual(self.client.get("/api/storage").json["data"]["uploads"]["files"], 0)

    def test_invalid_conversion_cannot_consume_or_replace_probe(self):
        token = self.preview(self.multi, "mp4")["probe_id"]
        baseline = self.state()
        for url in (CONVERT, CONVERT + "/jobs"):
            for fields, code in [
                ({"audio_track": "99"}, "invalid_track"),
                ({"file": (io.BytesIO(self.turned.read_bytes()), self.turned.name)}, "ambiguous_source"),
            ]:
                form = {"format": "mp4", "probe_id": token, **fields}
                with self.client.post(url, data=form, content_type="multipart/form-data") as response:
                    response.request.input_stream.close()
                    self.assertEqual(response.status_code, 400, response.json)
                    self.assertEqual(response.json["code"], code)
                self.assertEqual(self.state(), baseline)
        data = self.preview(token, "mp4", audio_track=2)
        self.assertEqual([t["action"] for t in data["audio"]], ["omit", "transcode"])
        _, media, _ = self.convert(data, queued=True, audio_track="2")
        audio = [s for s in media["streams"] if s["codec_type"] == "audio"]
        self.assertEqual([s["tags"]["language"] for s in audio], ["jpn"])

    def test_container_mismatch_and_attachment_label(self):
        path = self.root / "actually-matroska.mp4"
        run("ffmpeg", "-i", self.multi, "-map", "0", "-c", "copy",
            "-metadata:s:t:0", "filename=private/fonts/proof.ttf", "-f", "matroska", path)
        preview = self.preview(path, "mp4", trim="keyframe", start=".1")
        self.assertIn("容器", " ".join(preview["blocking"]))
        self.assertEqual(preview["streams"][-1]["filename"], "proof.ttf")
        self.assertNotIn("private/fonts", json.dumps(preview))
        corrected = self.preview(preview["probe_id"], "mp4", trim="exact", start=".1")
        self.assertFalse(corrected["blocking"])

    def test_missing_and_broken_uploads_do_not_leave_a_preview_or_output(self):
        previous = self.state()
        for form in ({"format": "mp4"}, {"format": "mp4", "file": (io.BytesIO(b"broken"), "bad.mov")}):
            with self.client.post(PREFLIGHT, data=form) as response:
                response.request.input_stream.close()
                self.assertTrue(400 <= response.status_code < 500, response.json)
                self.assertFalse(response.json["ok"])
        self.assertEqual(previous, self.state())
        self.assertEqual(self.client.get("/api/storage").json["data"]["uploads"]["files"], 0)

    def test_multitrack_mkv_copy_and_format_omissions(self):
        for target in ("mkv", "avi"):
            with self.subTest(target=target):
                data = self.preview(self.multi, target)
                self.assertAlmostEqual(data["source"]["duration_seconds"], 6, delta=.02)
                self.assertEqual([s["index"] for s in data["streams"]], list(range(6)))
                self.assertEqual([s["type"] for s in data["streams"]],
                                 ["video", "audio", "audio", "subtitle", "subtitle", "attachment"])
                self.assertEqual([t["language"] for t in data["audio"]], ["eng", "jpn"])
                self.assertEqual([t["number"] for t in data["audio"]], [1, 2])
                self.assertEqual(data["audio"][1]["title"], "Original")
                self.assertTrue(data["audio"][1]["default"])
                self.assertAlmostEqual(data["audio"][1]["offset_seconds"], 2, delta=.01)
                self.assertEqual(data["streams"][-1]["filename"], "proof.ttf")
                self.assertEqual([s["action"] for s in data["streams"][3:]],
                                 ["copy" if target == "mkv" else "omit"] * 3)
                path, media, result = self.convert(data)
                if target == "mkv":
                    self.assertEqual(media["streams"][-1]["tags"]["filename"], "proof.ttf")
                    self.assertEqual([s["tags"]["language"] for s in media["streams"][1:5]],
                                     ["eng", "jpn", "eng", "jpn"])
                    self.assertAlmostEqual(float(media["streams"][2]["start_time"]), 2, delta=.08)
                    attachment = self.root / "received.ttf"
                    run("ffmpeg", "-dump_attachment:t:0", attachment, "-i", path, "-map", "0:v", "-f", "null", "-")
                    self.assertEqual(attachment.read_bytes(), (self.fixture / "proof.ttf").read_bytes())
                else:
                    for warning_list in (data["warnings"], result["warnings"]):
                        self.assertIn("字幕", " ".join(warning_list))
                        self.assertIn("附件", " ".join(warning_list))

    def test_audio_extraction_checks_actual_selected_waveform(self):
        for track, selected, hz, duration in [("auto", 2, 700, 4), ("1", 1, 440, 6)]:
            with self.subTest(track=track):
                data = self.preview(self.multi, "wav", audio_track=track)
                active = [row for row in data["streams"] if row["action"] != "omit"]
                self.assertEqual([(s["type"], s["number"]) for s in active], [("audio", selected)])
                self.assertAlmostEqual(data["output"]["audio_duration_seconds"], duration, delta=.01)
                path, media, _ = self.convert(data, audio_track=track)
                self.assertAlmostEqual(frequency(path), hz, delta=4)
                self.assertAlmostEqual(float(media["format"]["duration"]), duration, delta=.01)

    def test_container_origin_is_not_an_extra_delay(self):
        shifted = self.root / "shifted.mkv"
        run("ffmpeg", "-i", self.multi, "-map", "0", "-c", "copy", "-output_ts_offset", "5", shifted)
        source = inspect(shifted)
        self.assertEqual(float(source["format"]["start_time"]), 5)
        data = self.preview(shifted, "wav", audio_track="2")
        self.assertAlmostEqual(data["source"]["start_seconds"], 5)
        self.assertAlmostEqual(data["source"]["duration_seconds"], 6)
        self.assertAlmostEqual(data["audio"][1]["start_seconds"], 7)
        self.assertAlmostEqual(data["audio"][1]["offset_seconds"], 2)
        self.assertAlmostEqual(data["output"]["audio_duration_seconds"], 4)
        path, media, _ = self.convert(data, audio_track="2")
        self.assertAlmostEqual(frequency(path), 700, delta=4)
        self.assertAlmostEqual(float(media["format"]["duration"]), 4, delta=.01)

    def test_no_audio_or_interval_before_audio(self):
        empty = self.preview(self.turned, "wav")
        self.assertFalse(empty["audio"])
        self.assertTrue(empty["blocking"])
        success = self.preview(empty["probe_id"], "mp4")
        self.assertFalse(success["blocking"])
        self.assertIsNone(success["output"]["audio_codec"])
        args = {"trim": "exact", "start": ".3", "end": "1.8", "audio_track": "2"}
        early = self.preview(self.multi, "wav", **args)
        self.assertTrue(early["blocking"])
        video = self.preview(early["probe_id"], "mp4", **args)
        self.assertTrue(video["blocking"] or video["warnings"])
        if not video["blocking"]:
            _, media, _ = self.convert(video, **args)
            self.assertNotIn("audio", [s["codec_type"] for s in media["streams"]])

    def test_exact_clip_omits_late_audio_and_clamps_end(self):
        data = self.preview(self.multi, "mp4", trim="exact", start=".1", end="1.5")
        self.assertEqual([s["action"] for s in data["audio"]], ["transcode", "omit"])
        self.assertTrue(data["audio"][1]["reason"])
        self.assertIn("音轨", " ".join(data["warnings"]))
        self.convert(data, trim="exact", start=".1", end="1.5")
        tail = self.preview(self.multi, "mp4", trim="exact", start="5.2", end="9.3")
        self.assertAlmostEqual(tail["output"]["end_seconds"], 6)
        self.assertAlmostEqual(tail["output"]["duration_seconds"], .8)
        self.assertIn("片尾", " ".join(tail["warnings"]))
        _, media, _ = self.convert(tail, trim="exact", start="5.2", end="9.3")
        self.assertAlmostEqual(float(media["format"]["duration"]), .8, delta=.09)

    def test_exact_clip_marks_uncertain_subtitles_and_checks_intersection(self):
        options = {"trim": "exact", "start": "1.2", "end": "4.2"}
        data = self.preview(self.multi, "mp4", **options)
        output = data["output"]
        self.assertEqual(output["trim"], "exact")
        self.assertTrue(output["exact"])
        self.assertAlmostEqual(output["start_seconds"], 1.2)
        self.assertAlmostEqual(output["end_seconds"], 4.2)
        self.assertAlmostEqual(output["duration_seconds"], 3.0)
        for track in data["streams"][3:5]:
            self.assertEqual(track["action"], "unknown")
            self.assertTrue(track["reason"])
        path, media, result = self.convert(data, queued=True, **options)
        self.assertAlmostEqual(float(media["format"]["duration"]), 3, delta=.09)
        self.assertAlmostEqual(float(media["streams"][2]["start_time"]), 2 - 1.2, delta=.08)
        subs = [s for s in media["streams"] if s["codec_type"] == "subtitle"]
        self.assertEqual([s["tags"]["language"] for s in subs], ["eng"])
        text = run("ffmpeg", "-i", path, "-map", "0:s:0", "-f", "srt", "-").decode("utf8")
        self.assertIn("00:00:00,000 --> 00:00:02,550", text)
        self.assertIn("00:00:02,800 --> 00:00:03,000", text)
        self.assertIn("第 2 条字幕轨", " ".join(result["warnings"]))

    def test_exact_incompatible_subtitles_require_explicit_omission(self):
        options = {"trim": "exact", "start": "1.2", "end": "4.2"}
        refused = self.preview(self.multi, "avi", **options)
        self.assertTrue(refused["blocking"])
        accepted = self.preview(refused["probe_id"], "avi", subtitle_policy="omit", **options)
        self.assertIn("字幕", " ".join(accepted["warnings"]))
        self.assertTrue(all(row["action"] == "omit" for row in accepted["streams"][3:]))
        _, media, result = self.convert(accepted, subtitle_policy="omit", **options)
        self.assertNotIn("subtitle", [s["codec_type"] for s in media["streams"]])
        self.assertIn("已省略", " ".join(result["warnings"]))

    def test_display_rotation_and_fast_cut(self):
        for options, dimensions, rotation in [
            ({"profile": "compatible"}, (720, 1280), 0),
            ({"profile": "compatible", "resolution": "480"}, (480, 852), 0),
            ({"trim": "keyframe", "start": ".3", "end": ".7"}, (1280, 720), 90),
        ]:
            with self.subTest(options=options):
                data = self.preview(self.turned, "mp4", **options)
                source, output = data["source"], data["output"]
                self.assertEqual((source["width"], source["height"]), (1280, 720))
                self.assertEqual((source["display_width"], source["display_height"]), (720, 1280))
                self.assertEqual(abs(source["rotation"]), 90)
                self.assertEqual((output["width"], output["height"]), dimensions)
                if rotation:
                    self.assertFalse(output["exact"])
                    self.assertAlmostEqual(output["duration_seconds"], .4)
                    self.assertIn("关键帧", " ".join(data["warnings"]))
                _, media, _ = self.convert(data, **options)
                observed = media["streams"][0]
                self.assertEqual((observed["width"], observed["height"]), dimensions)
                actual = next((e["rotation"] for e in observed.get("side_data_list", []) if "rotation" in e), 0)
                self.assertEqual(abs(actual), rotation)
                self.assertEqual(abs(output["rotation"]), rotation)
                self.assertEqual((output["display_width"], output["display_height"]),
                                 dimensions[::-1] if rotation else dimensions)

    def test_odd_ultrawide_no_silent_downscale(self):
        source = self.root / "odd-wide.mkv"
        run("ffmpeg", "-f", "lavfi", "-i", "color=s=4097x255:d=0.08,format=yuv444p",
            "-frames:v", "1", "-c:v", "libx264", source)
        for resolution, expected in [("original", (4098, 256)), ("480", (852, 54))]:
            with self.subTest(resolution=resolution):
                fields = {"profile": "compatible", "resolution": resolution}
                plan = self.preview(source, "mp4", **fields)
                self.assertEqual((plan["output"]["width"], plan["output"]["height"]), expected)
                if resolution == "original":
                    self.assertIn("补", " ".join(plan["warnings"]))
                _, media, _ = self.convert(plan, **fields)
                video = media["streams"][0]
                self.assertEqual((video["width"], video["height"]), expected)
                self.assertEqual(video["pix_fmt"], "yuv420p")

    def test_live_matroska_with_unknown_duration(self):
        source = self.root / "unknown-length.mkv"
        run("ffmpeg", "-f", "lavfi", "-i", "color=s=96x96:d=0.25", "-c:v", "libx264", "-live", "1", source)
        self.assertNotIn("duration", inspect(source)["format"])
        invalid = self.preview(source, "mp4", trim="exact", start="0", end=".1")
        self.assertTrue(invalid["blocking"])
        plan = self.preview(invalid["probe_id"], "mp4")
        self.assertIsNone(plan["source"]["duration_seconds"])
        self.assertIsNone(plan["output"]["duration_seconds"])
        self.assertIsNone(plan["output"]["end_seconds"])
        self.assertIn("时长", " ".join(plan["warnings"]))
        _, media, _ = self.convert(plan)
        self.assertGreater(float(media["format"]["duration"]), 0)
