"""Precision, track mapping, subtitle exchange and ZIP integrity checks."""
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from toolbox import config, create_app, storage, subtitles, video_options
from toolbox.helpers import ToolError
from _harness import background_run


class Options(unittest.TestCase):
    def test_invalid_controls(self):
        for params in (dict(trim="other"), dict(trim="exact", end="0"),
                       dict(trim="exact", start="nan"), dict(audio_track="-1"),
                       dict(profile="invalid"), dict(resolution="0"),
                       dict(trim="keyframe", profile="compact")):
            with self.subTest(params=params), self.assertRaises(ToolError):
                video_options.options(params, "mp4", "mp4")

    def test_vtt_round_trip(self):
        raw = "1\n00:00:00,009 --> 00:00:01,005\n<b>第一句</b>\nA & B\n"
        out, lossy = subtitles.convert_webvtt(raw.encode(), "auto", "srt")
        self.assertFalse(lossy)
        self.assertIn("00:00:00.009", out.text)
        back, lossy = subtitles.convert_webvtt(out.text.encode(), "auto", "vtt")
        self.assertEqual(back.text, raw)
        self.assertFalse(lossy)

    def test_vtt_regions_and_short_timestamps(self):
        data = b"WEBVTT\n\nSTYLE\n::cue {color:red}\n\nnote-id\n00:01.234 --> 00:02.440 line:90%\n<v voice>hello"
        out, lossy = subtitles.convert_webvtt(data, "auto", "vtt")
        self.assertTrue(lossy)
        self.assertIn("00:00:01,234", out.text)
        self.assertIn("00:00:01,434", subtitles.prepare_burn_subtitles(out.text.encode(), "srt", 200))
        with self.assertRaises(ToolError):
            subtitles.convert_webvtt(data.replace(b"02.440", b"00.001"), "auto", "vtt")


class NewMedia(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        output = self.root / "output"
        history = output / ".history.json"
        for patch in [mock.patch.multiple(config, IS_PACKAGED=False, DATA_DIR=self.root, OUTPUT_DIR=output, HISTORY_FILE=history,
                                          OUTPUT_DIRS={k: output/k for k in config.CATEGORIES},
                                          UPLOAD_DIR=self.root/"uploads", LOG_DIR=self.root/"logs"),
                      mock.patch.object(storage, "history_store", storage.HistoryStore(history))]:
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(storage._close_work_dirs)
        self.client = create_app({"TESTING": True}).test_client()

    def test_archive(self):
        folder = config.OUTPUT_DIRS['transcriptions']
        items = []
        for n in range(2):
            name = f'20261220-111111-aaaaaaa{n}.json'
            (folder/name).write_text(str(n))
            items.append(dict(name="same.wav", files=[name]))
        items.append(dict(name="failed.mp3", files=[]))
        items[1]["files"].append(items[1]["files"][0].replace(".json", ".txt"))
        def send():
            return self.client.post("/api/transcribe/archive", json={"items": items})
        with mock.patch("toolbox.blueprints.transcribe.shutil.disk_usage", return_value=mock.Mock(free=1)):
            self.assertEqual(send().status_code, 507)
        response = send()
        self.assertEqual(response.status_code, 200, response.json)
        with zipfile.ZipFile(folder/response.json["data"]["files"][0]["name"]) as z:
            self.assertEqual(z.read("01-same/transcript.json"), b"0")
            self.assertEqual(z.read("02-same/transcript.json"), b"1")
            self.assertIn("已删除", z.read("未收录.txt").decode())
            self.assertIn("failed", z.read("未收录.txt").decode())
        items[0]["files"] = ["../outside.txt"]
        self.assertEqual(send().status_code, 400)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_tracks_trim_compress(self):
        source = self.root/"portrait.mp4"
        background_run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=540x960:duration=3",
                        "-f", "lavfi", "-i", "sine=f=440:d=3", "-f", "lavfi", "-i", "sine=f=660:d=3",
                        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-metadata:s:a:1", "language=jpn",
                        "-c:v", "libx264", "-g", "30", "-c:a", "aac", str(source)], check=True, timeout=30)
        def post(endpoint="convert", **fields):
            with source.open("rb") as f:
                response = self.client.post("/api/ffmpeg/" + endpoint, data=dict(file=(f, source.name), **fields))
            # Werkzeug's test client spools large multipart requests to disk.
            response.request.input_stream.close()
            self.addCleanup(response.close)
            return response
        tracks = post("tracks").json["data"]["audio"]
        self.assertEqual(tracks[1]["language"], "jpn")
        for fields in (dict(trim="exact", start=".37", end="2.17", profile="compact",
                            resolution="480", audio_track="2"), dict(trim="keyframe",start=".37",end="2.17")):
            result = post(format="mp4", **fields)
            self.assertEqual(result.status_code, 200, result.json)
            data = result.json["data"]
            output = config.OUTPUT_DIRS["conversions"]/data["files"][0]["name"]
            info = json.loads(background_run(["ffprobe","-v","error","-show_streams","-of","json",str(output)],
                                             capture_output=True,check=True,timeout=10).stdout)
            v,*audio = info["streams"]
            if fields["trim"] == "exact":
                self.assertLess(abs(data["duration_delta_seconds"]), .09)
                self.assertEqual(v["width"], 480)
                self.assertGreater(v["height"], v["width"])
                self.assertEqual(len(audio), 1)
                self.assertEqual(audio[0]["tags"]["language"], "jpn")
                self.assertLess(abs(float(audio[0]["duration"])-float(v["duration"])), .09)
            else:
                self.assertTrue(data["warnings"])
                self.assertEqual(len(audio), 2)
        self.assertEqual(post(format="wav",audio_track="2").status_code,200)
        self.assertEqual(post(format="wav",audio_track="3").status_code,400)
        self.assertEqual(post(format="mp4",trim="exact",start="4").status_code,400)
