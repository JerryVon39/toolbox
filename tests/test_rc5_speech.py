"""Regression cases for media time and damaged component recovery. No downloads."""

import hashlib
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from _harness import background_run

from toolbox import (
    cleanup,
    config,
    create_app,
    fast_speech,
    jobs,
    model_manager,
    ownership,
    qwen_speech,
    speech_timing,
    storage,
    subtitles,
)
from toolbox import qwen_components as qwen
from toolbox.blueprints import transcribe
from toolbox.helpers import ToolError


class Isolated(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = self.root = Path(folder.name).resolve()
        output = root / "output"
        history = output / ".history.json"
        for change in (
            patch.multiple(
                config,
                IS_PACKAGED=False,
                DATA_DIR=root,
                OUTPUT_DIR=output,
                UPLOAD_DIR=root / "uploads",
                OUTPUT_DIRS={k: output / k for k in config.CATEGORIES},
                HISTORY_FILE=history,
                LOG_DIR=root / "logs",
                COMPONENTS_DIR=root / "components",
                MODELS_DIR=root / "models",
                WHISPER_CACHE_DIR=root / "models/whisper",
            ),
            patch.object(storage, "history_store", storage.HistoryStore(history)),
            patch.object(jobs, "_tasks", {}),
            patch.object(model_manager, "_job", {}),
            patch.object(model_manager, "_stop", Event()),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.addCleanup(storage._close_work_dirs)
        self.client = create_app({"TESTING": True}).test_client()


class ComponentRepair(Isolated):
    def setUp(self):
        super().setUp()
        self.content = b"tiny isolated Qwen test model"
        parts = [
            {
                "filename": "model.safetensors",
                "size": len(self.content),
                "unpacked": len(self.content),
                "sha256": hashlib.sha256(self.content).hexdigest(),
                "url": "https://example.invalid/model",
            }
        ]
        for change in (
            patch.dict(qwen.PIECES, {qwen.MODEL: parts}),
            patch.object(qwen, "interpreter", return_value=Path("python.exe")),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.folder = qwen.location(qwen.MODEL)
        (self.folder / "sub").mkdir(parents=True)
        self.main = self.folder / "model.safetensors"
        self.second = self.folder / "sub/config.json"
        self.main.write_bytes(self.content)
        self.second.write_bytes(b"config")
        ownership.record(
            self.folder, "models", name=qwen.MODEL, digest=qwen.digest(qwen.MODEL)
        )

    def status(self):
        return next(
            m
            for m in self.client.get("/api/models").json["data"]["qwen"]
            if m["name"] == qwen.MODEL
        )

    def test_unknown_entries_block_removal_before_any_file_is_deleted(self):
        for name, directory in [("sub/extra.txt", False), ("empty", True)]:
            path = self.folder / name
            if directory:
                path.mkdir()
            else:
                path.write_bytes(b"external")
            self.assertFalse(self.status()["installed"])
            self.assertFalse(self.status()["repairable"])
            with self.assertRaisesRegex(ToolError, "未登记"):
                model_manager.remove(qwen.MODEL, False)
            self.assertTrue(cleanup.scan(["models"])["errors"])
            self.assertEqual(self.main.read_bytes(), self.content)
            self.assertEqual(self.second.read_bytes(), b"config")
            self.assertTrue(path.exists())
            if directory:
                path.rmdir()
            else:
                path.unlink()
        self.assertTrue(self.status()["installed"])
        with self.assertRaises(ToolError):
            model_manager.remove(qwen.MODEL, False, remnants=True)
        model_manager.remove(qwen.MODEL, False)
        self.assertFalse(self.folder.exists())

    def test_progress_poll_skips_inventory_until_terminal(self):
        self.assertIsNone(self.client.get("/api/models?progress=1").json["data"]["job"])
        model_manager._job.update(id="import", status="importing", done=1, total=3)
        with patch.object(
            ownership, "_inspect_tree", wraps=ownership._inspect_tree
        ) as inspect:
            poll = self.client.get("/api/models?progress=1").json["data"]
            self.assertEqual(poll, {"job": model_manager._job})
            inspect.assert_not_called()
            model_manager._job["status"] = "done"
            terminal = self.client.get("/api/models?progress=1").json["data"]
            self.assertIn("qwen", terminal)
            self.assertEqual(inspect.call_count, 1)

    def test_missing_file_then_empty_folder_can_be_reinstalled_offline(self):
        self.main.unlink()
        self.assertTrue(self.status()["needs_repair"])
        self.assertTrue(self.status()["repairable"])
        self.second.unlink()
        preview = next(
            group for group in cleanup.scan()["groups"] if group["key"] == "models"
        )
        self.assertIn(str(self.folder), preview["paths"])
        result = self.client.post(
            "/api/models/remove",
            json={"name": qwen.MODEL, "confirm": True, "remnants": True},
        )
        self.assertEqual(result.status_code, 200, result.json)
        self.assertFalse(self.folder.exists())
        with patch.object(model_manager, "urlopen") as download:
            job = model_manager.start(qwen.MODEL, "file", len(self.content))
            model_manager.accept_chunk(job["id"], 0, self.content)
            deadline = time.monotonic() + 10
            while model_manager._busy() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(model_manager._job["status"], "done", model_manager._job)
            self.assertTrue(self.status()["installed"])
            self.assertEqual(self.main.read_bytes(), self.content)
            download.assert_not_called()

    def test_modified_file_and_legacy_receipt(self):
        record = ownership.lookup(self.folder, "models")
        record.pop("folders")
        record.pop("root_id")
        ownership.atomic_json(ownership.receipt(self.folder, "models"), record)
        self.assertTrue(self.status()["installed"])
        self.second.write_bytes(b"my edits")
        self.assertFalse(self.status()["repairable"])
        with self.assertRaises(ToolError):
            model_manager.remove(qwen.MODEL, False)
        self.assertEqual(self.second.read_bytes(), b"my edits")
        self.assertEqual(self.main.read_bytes(), self.content)

    @unittest.skipUnless(os.name == "nt", "Windows sharing semantics")
    def test_locked_second_file_preserves_first_and_retries(self):
        with self.second.open("rb"), self.assertRaisesRegex(ToolError, "占用"):
            model_manager.remove(qwen.MODEL, False)
        self.assertEqual(self.main.read_bytes(), self.content)
        model_manager.remove(qwen.MODEL, False)
        self.assertFalse(self.folder.exists())


class MediaTime(Isolated):
    def test_clock_failure_retains_transcript_and_history_warning(self):
        jobs.create("clock", {"tool": "transcribe", "stage": "queued"})
        inference = {
            "text": "voice",
            "segments": [{"start": 0, "end": 1, "text": "voice"}],
        }
        with (
            patch.object(
                transcribe.whisper_service, "transcribe_file", return_value=inference
            ),
            patch.object(
                speech_timing, "run", side_effect=ToolError("invalid media clock")
            ),
        ):
            transcribe._run_transcription(
                task_id="clock",
                upload_path=self.root / "x.mkv",
                model_name="base",
                language="en",
                filename="x.mkv",
                duration=2,
            )
        result = jobs.get("clock")["result"]
        self.assertEqual(result["segments"], inference["segments"])
        self.assertIn("无法核对", result["warnings"][0])
        self.assertEqual(
            storage.history_store.list(1)["items"][0]["warnings"], result["warnings"]
        )

    def test_active_clock_and_pcm_files_use_the_server_lease(self):
        lease = storage.temporary_upload_path("session").parent

        def probe(command, **kwargs):
            report = Path(command[command.index("-o") + 1])
            self.assertEqual(report.parent.parent, lease)
            report.write_text(
                "frame|best_effort_timestamp_time=2.0|nb_samples=16000\n"
                "stream|sample_rate=16000\nformat|start_time=0\n",
                "utf8",
            )
            storage.clean_storage(["uploads"])
            self.assertTrue(report.is_file())
            return unittest.mock.Mock(returncode=0)

        def decode(path, work, check):
            self.assertEqual(work.parent, lease)
            pcm = work / "audio.pcm"
            pcm.write_bytes(b"test")
            storage.clean_storage(["uploads"])
            self.assertTrue(pcm.is_file())
            raise ToolError("stop before inference")

        with patch.object(speech_timing, "run", side_effect=probe):
            placed, _ = speech_timing.on_media_clock(
                "x.mkv", [{"start": 0, "end": 1}], lambda: None
            )
            self.assertEqual(placed[0]["start"], 2)
        with (
            patch.object(qwen_speech, "validate"),
            patch.object(qwen, "verify_installed"),
            patch.object(qwen_speech, "_decode", side_effect=decode),
            self.assertRaisesRegex(ToolError, "stop before inference"),
        ):
            qwen_speech.transcribe(
                "x.mkv",
                None,
                "cpu",
                "text",
                False,
                lambda _: None,
                lambda: None,
                None,
                1,
            )
        self.assertEqual([file.name for file in lease.iterdir()], [".lease"])

    def test_wav_never_requires_ffprobe(self):
        rows = [{"start": 2, "end": 3, "text": "first"}]
        with patch.object(speech_timing, "run") as probe:
            self.assertEqual(
                speech_timing.on_media_clock("clip.WAV", rows, lambda: None), (rows, [])
            )
            probe.assert_not_called()

    def clip(self, name, delay=0, origin=0, audio_filter="anull", multi=False):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("FFmpeg and FFprobe required")
        path = self.root / (name + ".mkv")
        extra = (
            [
                "-f",
                "lavfi",
                "-i",
                "anullsrc=channel_layout=stereo:duration=8",
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-map",
                "2:a",
                "-disposition:a:1",
                "default",
            ]
            if multi
            else []
        )
        background_run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=320x180:d=8:r=10",
                "-itsoffset",
                str(delay),
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=800:sample_rate=16000:duration=3",
                *extra,
                "-af",
                audio_filter,
                "-c:v",
                "mpeg4",
                "-c:a",
                "pcm_s16le",
                "-output_ts_offset",
                str(origin),
                str(path),
            ],
            check=True,
            timeout=15,
        )
        return path

    def test_origin_first_track_digital_silence_and_discontinuity(self):
        rows = [{"start": 0, "end": 1}, {"start": 1, "end": 2}]
        for clip, expected in [
            (self.clip("control"), rows),
            (
                self.clip("offset", delay=2, origin=5, multi=True),
                [{"start": 2, "end": 3}, {"start": 3, "end": 4}],
            ),
            (self.clip("silence", audio_filter="adelay=2000:all=1"), rows),
            (
                self.clip(
                    "gap",
                    audio_filter=r"asetnsamples=n=1600:p=0,asetpts=PTS+if(gte(T\,1)\,2/TB\,0)",
                ),
                [{"start": 0, "end": 1}, {"start": 3, "end": 4}],
            ),
        ]:
            with self.subTest(clip.name):
                self.assertEqual(
                    speech_timing.on_media_clock(clip, rows, lambda: None),
                    (expected, []),
                )
        crossing = [{"start": 0.5, "end": 1.5, "text": "across gap"}]
        placed, notes = speech_timing.on_media_clock(
            self.root / "gap.mkv", crossing, lambda: None
        )
        self.assertEqual(placed, [{"start": 0.5, "end": 3.5, "text": "across gap"}])
        self.assertTrue(notes)

    def test_all_backends_publish_the_same_media_time_and_burn_frames(self):
        source = self.clip("delay", delay=2)
        for model in ["base", fast_speech.MODEL, qwen.MODEL]:
            path = Path(shutil.copy(source, self.root / (model + ".mkv")))
            jobs.create(model, {"tool": "transcribe", "stage": "queued"})
            inference = {
                "text": "tone",
                "device": "cpu",
                "precision": "int8",
                "segments": [{"start": 0, "end": 1, "text": "tone"}],
            }
            with patch.object(
                transcribe.whisper_service, "transcribe_file", return_value=inference
            ):
                transcribe._run_transcription(
                    task_id=model,
                    upload_path=path,
                    filename=path.name,
                    language="en",
                    model_name=model,
                    duration=8,
                    qwen_output="subtitles",
                )
            task = jobs.get(model)
            self.assertEqual(task["status"], "done", task)
            files = {
                Path(f["name"]).suffix: config.OUTPUT_DIRS["transcriptions"] / f["name"]
                for f in task["result"]["files"]
            }
            self.assertEqual(
                task["result"]["segments"], [{"start": 2, "end": 3, "text": "tone"}]
            )
            self.assertEqual(
                json.loads(files[".json"].read_text("utf8"))["segments"],
                task["result"]["segments"],
            )
            cues = subtitles.editable_srt(files[".srt"].read_bytes(), "auto")
            self.assertEqual(
                (cues[0]["start"], cues[0]["end"]), ("00:00:02,000", "00:00:03,000")
            )
            if model != qwen.MODEL:
                self.assertIn(
                    "00:00:02.00 -> 00:00:03.00", files[".txt"].read_text("utf8")
                )
        if (
            " subtitles "
            not in background_run(
                ["ffmpeg", "-filters"], capture_output=True, text=True
            ).stdout
        ):
            self.skipTest("FFmpeg lacks subtitles filter")
        output = self.client.post(
            "/api/media/burn-subtitles",
            data={
                "file": (io.BytesIO(source.read_bytes()), source.name),
                "srt_category": "transcriptions",
                "srt_name": files[".srt"].name,
            },
        )
        self.assertEqual(output.status_code, 200, output.json)
        burned = config.OUTPUT_DIRS["media"] / output.json["data"]["files"][0]["name"]
        for t, visible in [(0.5, False), (2.5, True), (3.5, False)]:
            pixels = background_run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(burned),
                    "-ss",
                    str(t),
                    "-frames:v",
                    "1",
                    "-pix_fmt",
                    "gray",
                    "-f",
                    "rawvideo",
                    "-",
                ],
                capture_output=True,
                check=True,
                timeout=15,
            ).stdout
            self.assertEqual(max(pixels) > 60, visible)
