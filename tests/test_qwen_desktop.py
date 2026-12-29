"""Desktop Qwen regression cases. No external downloads, model or GPU required."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from toolbox import (
    config,
    create_app,
    jobs,
    media_tasks,
    model_manager,
    ownership,
    storage,
)
from toolbox import (
    qwen_components as assets,
)
from toolbox import (
    qwen_speech as engine,
)
from toolbox.blueprints import transcribe
from toolbox.helpers import ToolError


class QwenDesktop(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = root = Path(folder.name)
        outputs = root / "output"
        history = outputs / ".history.json"
        for change in (
            patch.multiple(
                config,
                DATA_DIR=root,
                UPLOAD_DIR=root / "uploads",
                OUTPUT_DIR=outputs,
                OUTPUT_DIRS={k: outputs / k for k in config.CATEGORIES},
                HISTORY_FILE=history,
                MODELS_DIR=root / "models",
                COMPONENTS_DIR=root / "components",
            ),
            patch.object(storage, "history_store", storage.HistoryStore(history)),
            patch.object(jobs, "_tasks", {}),
            patch.object(model_manager, "_job", {}),
            patch.object(assets, "interpreter", return_value=Path("python.exe")),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.client = create_app({"TESTING": True}).test_client()
        self.addCleanup(storage._close_work_dirs)

    def test_choices_are_passive_and_separately_confirmed(self):
        with patch.object(model_manager, "_download") as download:
            catalog = self.client.get("/api/models").json["data"]
            self.assertFalse(catalog["qwen_ready"])
            self.assertEqual({row["name"] for row in catalog["qwen"]}, set(assets.LABELS))
            for item in catalog["qwen"]:
                self.assertFalse(item["installed"])
                self.assertEqual(item["size"], sum(p["size"] for p in item["pieces"]))
                self.assertTrue(
                    all(p["url"].startswith("https://") and len(p["sha256"]) == 64 for p in item["pieces"])
                )
                response = self.client.post("/api/models/install", json={"name": item["name"]})
                self.assertEqual(response.status_code, 400)
            download.assert_not_called()

    def test_unavailable_model_never_submits(self):
        for opts, status in [
            ({}, 409),
            ({"qwen_output": "bad"}, 400),
            ({"device": "metal"}, 400),
            ({"language": "bogus"}, 400),
        ]:
            response = self.client.post(
                "/api/transcribe",
                data=dict(file=(io.BytesIO(b"sample"), "a.wav"), model=assets.MODEL, **opts),
            )
            self.assertEqual(response.status_code, status)
        self.assertFalse(jobs.summaries())

    def test_subtitles_require_aligner_only(self):
        with (
            patch.object(assets, "ready", return_value=True),
            patch.object(engine.components, "resolve", return_value="ffmpeg"),
        ):
            engine.validate("cpu", "text", "yue")
            with self.assertRaisesRegex(ToolError, "对齐"):
                engine.validate("cpu", "subtitles", "yue")

    def test_changed_or_extra_module_never_runs(self):
        path = assets.location(assets.RUNTIME)
        path.mkdir(parents=True)
        mod = path / "example.py"
        mod.write_bytes(b"data")
        ownership.record(path, "runtime", digest=assets.digest(assets.RUNTIME))
        self.assertEqual(assets.verify_installed(assets.RUNTIME, lambda: None), path)
        extra = path / "unknown.py"
        extra.write_bytes(b"unregistered")
        with self.assertRaises(ToolError):
            assets.verify_installed(assets.RUNTIME, lambda: None)
        extra.unlink()
        mod.write_bytes(b"changed")
        with self.assertRaises(ToolError):
            assets.verify_installed(assets.RUNTIME, lambda: None)
        with self.assertRaises(ToolError):
            model_manager.remove(assets.RUNTIME, False)
        self.assertTrue(mod.exists())

    def test_wrong_import_is_not_published(self):
        item = assets.asset(assets.ALIGN)
        item.path.parent.mkdir(parents=True)
        item.part.write_bytes(b"incorrect")
        with self.assertRaisesRegex(ToolError, "SHA-256"):
            model_manager._publish(item)
        self.assertFalse(item.path.exists())

    def run_backend(self, action, device="cpu", output="subtitles"):
        with (
            patch.object(engine, "validate"),
            patch.object(assets, "verify_installed", return_value=self.root),
            patch.object(assets, "installed_bytes", return_value=12),
            patch.object(
                engine,
                "_decode",
                side_effect=lambda _, work, *a, **kw: (work / "audio.pcm").write_bytes(bytes(64000)),
            ),
            patch.object(engine, "worker", side_effect=action),
        ):
            return engine.transcribe(
                self.root / "clip.wav", "en", device, output, True, Mock(), lambda: None, Mock(), 1
            )

    def worker(self, base, overlay, action, folder, language, mode, work, check, progress):
        if action == "align":
            return SimpleNamespace(returncode=1)
        (work / "asr.json").write_text(
            json.dumps({"text": "real words", "device": "cpu", "language": "English"})
        )
        return SimpleNamespace(returncode=0)

    def test_failed_alignment_preserves_text_without_placeholder_srt(self):
        result = self.run_backend(self.worker)
        self.assertTrue(result["warnings"])
        self.assertFalse(result["segments"])
        self.assertEqual(result["text"], "real words")
        self.assertFalse(list(config.UPLOAD_DIR.glob("qwen-*")))

    def test_cuda_failure_falls_back_once(self):
        attempts = []

        def fail_gpu(*args):
            attempts.append(bool(args[1]))
            if args[1]:
                return SimpleNamespace(returncode=35)
            return self.worker(*args)

        result = self.run_backend(fail_gpu, "cuda", "text")
        self.assertEqual(attempts, [True, False])
        self.assertTrue(result["fallback"])
        self.assertEqual(result["device"], "cpu")

    def test_cancel_during_alignment_does_not_retry_or_export(self):
        def cancel(*args):
            if args[2] == "align":
                raise media_tasks.Cancelled()
            return self.worker(*args)

        with self.assertRaises(media_tasks.Cancelled):
            self.run_backend(cancel)
        self.assertFalse(list(config.UPLOAD_DIR.glob("qwen-*")))

    def test_output_and_history_exclude_unaligned_srt(self):
        jobs.create("trial", {"tool": "transcribe", "stage": "queued"})
        result = {
            "text": "first\nsecond",
            "segments": [],
            "device": "cpu",
            "model": assets.MODEL,
            "warnings": ["no timing"],
        }
        with patch.object(transcribe.whisper_service, "transcribe_file", return_value=result):
            transcribe._run_transcription(
                task_id="trial",
                upload_path=self.root / "a.wav",
                model_name=assets.MODEL,
                language="en",
                filename="a.wav",
                duration=20,
                qwen_output="subtitles",
            )
        job = jobs.get("trial")
        self.assertEqual(job["status"], "done", job)
        files = job["result"]["files"]
        self.assertEqual({Path(f["name"]).suffix for f in files}, {".txt", ".json"})
        self.assertFalse(list(config.OUTPUT_DIRS["transcriptions"].glob("*.srt")))
        self.assertEqual(len(storage.history_store.list(10)["items"][0]["files"]), 2)
