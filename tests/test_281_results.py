"""Result availability is independent of task execution and file display names."""
import io
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from werkzeug.http import parse_options_header

from toolbox import config, create_app, jobs, ownership, storage


class Results(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        # Use the same canonical data root as config._resolve_data_dir on Windows.
        root = Path(resources.enter_context(tempfile.TemporaryDirectory())).resolve()
        output = root / "output"
        history = output / ".history.json"
        resources.enter_context(patch.multiple(
            config, IS_PACKAGED=False, DATA_DIR=root, OUTPUT_DIR=output, HISTORY_FILE=history,
            OUTPUT_DIRS={name: output / name for name in config.CATEGORIES},
            UPLOAD_DIR=root / "uploads", LOG_DIR=root / "logs",
        ))
        resources.enter_context(patch.multiple(
            storage, history_store=storage.HistoryStore(history), _WORK_DIRS={}, _PREVIEWS={}
        ))
        resources.enter_context(patch.object(jobs, "_tasks", {}))
        self.addCleanup(storage._close_work_dirs)
        self.client = create_app({"TESTING": True}).test_client()

    def output(self, name, source="录音.wav", index=None, category="transcriptions"):
        temp = storage.pending_output_path(category, name)
        temp.write_bytes(name.encode("utf8"))
        return storage.publish_output(category, temp, source_name=source, batch_index=index)

    def disposition(self, file):
        with self.client.get(file["url"] + "&download_name=bad.exe") as response:
            self.assertEqual(response.status_code, 200)
            kind, options = parse_options_header(response.headers["Content-Disposition"])
            self.assertEqual(kind, "attachment")
            return options["filename"]

    def test_partial_then_deleted_transcription(self):
        files = [self.output("internal." + ext, index=3) for ext in ("txt", "srt", "json")]
        for file in files:
            self.assertEqual(self.disposition(file), "03-录音" + Path(file["name"]).suffix)
        jobs.create("task", {"tool": "transcribe", "status": "done", "result": {"files": files, "text": "private"}})
        storage.record_history(tool="transcribe", tool_name="转写", title="录音", files=files)
        for index, expected in enumerate(("available", "partial", "partial", "deleted")):
            item = self.client.get("/api/tasks").json["data"]["items"][0]
            self.assertEqual(item["status"], "done")
            self.assertEqual(item["result_state"], expected)
            self.assertNotIn("result", item)
            detail = self.client.get("/api/transcribe/task")
            history = self.client.get("/api/history").json["data"]["items"][0]
            self.assertEqual(sum(f.get("available", True) for f in history["files"]), 3 - index)
            if index < 3:
                self.assertEqual(detail.json["data"]["result"]["files"], files[index:])
                storage.output_path("transcriptions", files[index]["name"]).unlink()
            else:
                self.assertEqual(detail.status_code, 404)
                self.assertEqual(detail.json["code"], "file_not_found")

    def test_category_cleanup_updates_summary_and_subtitle_source(self):
        video = self.output("video.mp4", category="media")
        sub = self.output("source.srt")
        jobs.create("burn", {
            "kind": "media", "tool": "burn-subtitles", "status": "done", "result": {"files": [video]},
            "params": {"srt_name": sub["name"], "srt_category": sub["category"]},
        })
        self.assertTrue(jobs.summaries()[0]["subtitle_available"])
        preview = self.client.get("/api/storage").json["data"]["preview_id"]
        result = self.client.post("/api/storage/clean", json={
            "targets": ["media", "transcriptions"], "preview_id": preview,
        })
        self.assertEqual(len(result.json["data"]["deleted_outputs"]), 2)
        item = jobs.summaries()[0]
        self.assertEqual(item["result_state"], "deleted")
        self.assertFalse(item["subtitle_available"])
        self.assertEqual(self.client.get("/api/media/jobs/burn").status_code, 404)

    def test_named_download_outlives_task_and_history(self):
        entry = self.output("original_id.wav", r"C:\fakepath\演讲.wav", 20, "conversions")
        jobs.create("convert", {"tool": "convert", "status": "done", "result": {"files": [entry]}})
        storage.record_history(tool="convert", tool_name="转换", title="演讲", files=[entry])
        jobs.clear()
        with patch.object(config, "HISTORY_LIMIT", 1):
            storage.record_history(tool="other", tool_name="other", title="latest")
        self.assertEqual(storage.history_store.list()["total"], 1)
        self.assertEqual(self.disposition(entry), "20-演讲.wav")
        with self.client.head(entry["inline_url"]) as response:
            self.assertEqual(response.status_code, 200)
        path = storage.output_path(entry["category"], entry["name"])
        path.write_bytes(b"external file")
        self.assertEqual(self.disposition(entry), entry["name"])
        self.assertEqual(ownership.erase(ownership.lookup(path, "outputs"))[0], 0)
        self.assertEqual(path.read_bytes(), b"external file")

    def test_safe_names_and_legacy_fallback(self):
        for i, source in enumerate(("..\\目录\\name:\r\n/ok.wav", "CON.wav", "note\u202eEXE*<>.mp4", "汉"*200+".mkv")):
            entry = self.output(f"internal{i}.srt", source)
            name = self.disposition(entry)
            self.assertEqual(entry["download_name"], name)
            self.assertNotRegex(name, r'[/\\:*?<>|\r\n\u202e]')
            self.assertLessEqual(len(name.encode()), 164)
            self.assertNotEqual(name, "CON.srt")
            self.assertTrue(name.endswith(".srt"))
        legacy = self.output("legacy.wav", category="conversions")
        self.assertNotIn("download_name", legacy)
        self.assertEqual(self.disposition(legacy), "legacy.wav")

    def test_invalid_queue_positions_never_create_tasks(self):
        for value in ("", "-1", "1.5", "0", "21", "../2", "A"):
            for path in ("/api/transcribe", "/api/ffmpeg/convert/jobs"):
                result = self.client.post(path, data={
                    "batch_index": value, "file": (io.BytesIO(b"sample"), "clip.wav"), "format": "wav",
                })
                self.assertEqual(result.status_code, 400, result.json)
                self.assertEqual(result.json["code"], "invalid_batch_index")
        self.assertEqual(jobs.count(), 0)
