"""Stream-planning checks plus a decoded AVI synchronization regression."""

import shutil
import struct
import tempfile
import unittest
from copy import deepcopy
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

from _harness import background_run

from toolbox import conversion_plan as plan
from toolbox.helpers import ToolError


def _probe(*streams):
    return plan._metadata({
        "format": {"start_time": "0", "duration": "6", "format_name": "matroska,webm"},
        "streams": list(streams),
    })


def _video(index, **fields):
    return {"index": index, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, **fields}


def _audio(index, channels, default=False):
    return {"index": index, "codec_type": "audio", "codec_name": "aac", "channels": channels,
            "disposition": {"default": int(default)}, "start_time": "0", "duration": "6"}


class ConversionPlan(unittest.TestCase):
    def mapped(self, candidate, params=None):
        runner = Mock(side_effect=AssertionError("Planning must not launch a process"))
        command = plan.command(candidate, "sample.mkv", params or {}, runner, [])
        return [command[i + 1] for i, token in enumerate(command) if token == "-map"]

    def test_first_real_picture_and_sparse_indices(self):
        data = _probe(
            _video(0, disposition={"attached_pic": 1}), _audio(2, 1),
            _video(4), _video(5), {"index": 8, "codec_type": "data"},
            {"index": 9, "codec_type": "attachment", "tags": {"filename": r"D:\source\caption.ttf"}},
        )
        original = deepcopy(data)
        candidate = plan.build(data, "clip.mkv", "mkv", {})
        self.assertEqual(self.mapped(candidate), ["0:4", "0:2"])
        self.assertEqual(candidate.streams[0]["type"], "cover")
        self.assertEqual(candidate.streams[-1]["filename"], "caption.ttf")
        self.assertEqual([s["index"] for s in candidate.streams if s["action"] == "omit"], [0, 5, 8, 9])
        self.assertEqual(data, original)

    def test_audio_priority_default_channels_source_order_and_manual(self):
        data = _probe(_audio(0, 6), _audio(2, 1, True), _audio(3, 2, True), _audio(4, 2, True))
        self.assertEqual(self.mapped(plan.build(data, "clip.mkv", "wav", {})), ["0:3"])
        self.assertEqual(self.mapped(plan.build(data, "clip.mkv", "wav", {"audio_track": 1})), ["0:0"])
        self.assertEqual(self.mapped(plan.build(data, "clip.mkv", "mkv", {})), ["0:0", "0:2", "0:3", "0:4"])

    def test_rotation_padding_identity_and_unknown_angle(self):
        for angle, expected in ((-90, (722, 1282)), (180, (1282, 722)), (45, (None, None))):
            with self.subTest(angle=angle):
                data = _probe(_video(0, width=1281, height=721, side_data_list=[{"rotation": angle}]))
                candidate = plan.build(data, "clip.mkv", "mp4", {"profile": "compatible"})
                self.assertEqual((candidate.output["width"], candidate.output["height"]), expected)
                self.assertTrue(candidate.warnings)
                self.assertIsNone(candidate.output["audio_codec"])
                full = plan.build(data, "clip.mkv", "mkv", {"trim": "keyframe", "start": 0})
                self.assertEqual((full.output["width"], full.output["height"]), (1281, 721))

    def test_invalid_settings_and_client_supplied_streams(self):
        data = _probe(_video(0))
        for options in ({"trim": "keyframe"}, {"trim": "exact", "end": {}}, {"resolution": [720]},
                        {"format": "wav", "streams": [_audio(1, 2)], "source": {"duration_seconds": 99}}):
            with self.subTest(options=options):
                public = plan.preview(data, "wrong.mp4", {"format": "mp4", **options})
                self.assertTrue(public["blocking"])
                self.assertEqual(public["source"]["duration_seconds"], 6)
                self.assertEqual(public["audio"], [])
        self.assertFalse(plan.preview(data, "clip.mkv", {
            "format": "mp4", "trim": "exact", "start": 1, "end": 4.5, "resolution": 720,
        })["blocking"])

    def test_picture_subtitle_blocked_before_encoding(self):
        data = _probe(_video(0), {"index": 1, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"})
        params = {"trim": "exact", "start": 1}
        with self.assertRaises(ToolError) as raised:
            self.mapped(plan.build(data, "clip.mkv", "mkv", params), params)
        self.assertEqual(raised.exception.code, "subtitle_clip_unsupported")
        params["subtitle_policy"] = "omit"
        self.assertEqual(self.mapped(plan.build(data, "clip.mkv", "mkv", params), params), ["0:0"])

    def test_no_probe_keeps_basic_conversion(self):
        runner = Mock()
        with patch.object(plan.capabilities, "ffprobe_executable", return_value=None):
            self.assertIsNone(plan.probe("sample.mkv", runner))
        runner.assert_not_called()
        args, warnings = plan.without_probe("sample.mkv", "mp4")
        self.assertIn("0:a?", args)
        self.assertTrue(warnings)

    def test_delayed_stream_duration_cautions(self):
        data = _probe(_video(0), {**_audio(1, 2), "start_time": "1", "duration": "5"})
        for target in ("wmv", "wma", "opus"):
            with self.subTest(target=target):
                preview = plan.preview(data, "clip.mkv", {"format": target})
                self.assertEqual(preview["output"]["audio_duration_seconds"], 5)
                self.assertIn("容器报告的时长", " ".join(preview["warnings"]))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_avi_delay_preserved_in_sound_after_selection_and_trim(self):
        execute = partial(background_run, capture_output=True, check=True)

        def run(*args):
            return execute(list(map(str, args)), timeout=20).stdout

        def onset(path, index):
            # AVI reports zero start timestamps even on delayed MP3 streams.
            # Measure the first active sample, not packet or container duration.
            pcm = run("ffmpeg", "-v", "error", "-i", path, "-map", f"0:a:{index}",
                      "-ar", "8000", "-ac", "1", "-f", "s16le", "-")
            return next(i / 8000 for i, (value,) in enumerate(struct.iter_unpack("<h", pcm)) if abs(value) > 1000)

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "delay.mkv"
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=96x64:d=4",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:d=4", "-itsoffset", "1",
                "-f", "lavfi", "-i", "sine=frequency=700:sample_rate=48000:d=3",
                "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-c:a", "pcm_s16le", source)
            with patch.object(plan.capabilities, "ffprobe_executable", return_value=shutil.which("ffprobe")):
                data = plan.probe(source, execute)
            for start in (0, .75, 1.5):
                for single in (False, True):
                    with self.subTest(start=start, single=single):
                        params = {"audio_track": 2} if single else {}
                        if start:
                            params.update(trim="exact", start=start, end=start + 2.5)
                        candidate = plan.build(data, source.name, "avi", params)
                        shift = max(0, 1 - start)
                        self.assertEqual(candidate.preview()["audio"][1].get("leading_silence_ms", 0), shift * 1000)
                        dest = Path(folder) / f"clip-{start}-{single}.avi"
                        run(*plan.command(candidate, source, params, execute, []), dest)
                        self.assertAlmostEqual(onset(dest, 0 if single else 1), shift, delta=.06)
                        if not single:
                            self.assertLess(onset(dest, 0), .06)
