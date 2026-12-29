"""Metadata-only batch inspection, risk summaries and indexed single-file handoff."""

import io
import shutil
import tempfile
import time
import unittest
import wave
from collections import OrderedDict
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from werkzeug.http import parse_options_header

from toolbox import config, conversion_plan, create_app, jobs, preflight_cache, storage
from toolbox.helpers import ToolError

PREVIEW = "/api/ffmpeg/preflight"
CONVERT = "/api/ffmpeg/convert"


def _metadata(*extra):
    return conversion_plan._metadata({
        "format": {"start_time": "0", "duration": "6", "format_name": "matroska,webm"},
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "index": 0, "width": 320, "height": 180},
            {"codec_type": "audio", "codec_name": "aac", "index": 1, "start_time": "0", "duration": "6"},
            *extra,
        ],
    })


def _file():
    return io.BytesIO(b"unique sample payload"), "private recording.mkv"


class BatchPreview(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        root = Path(resources.enter_context(tempfile.TemporaryDirectory())).resolve()
        output = root / "output"
        history = output / ".history.json"
        resources.enter_context(patch.multiple(
            config, IS_PACKAGED=False, DATA_DIR=root, OUTPUT_DIR=output, HISTORY_FILE=history,
            OUTPUT_DIRS={name: output / name for name in config.CATEGORIES},
            UPLOAD_DIR=root / "uploads", LOG_DIR=root / "logs",
        ))
        resources.enter_context(patch.multiple(storage, history_store=storage.HistoryStore(history), _WORK_DIRS={}))
        resources.enter_context(patch.object(jobs, "_tasks", {}))
        resources.enter_context(patch.multiple(
            preflight_cache, _entries=OrderedDict(), _pending={}, _summaries=OrderedDict(), _summary_timer=None,
        ))
        self.addCleanup(storage._close_work_dirs)
        self.addCleanup(preflight_cache.close)
        self.client = create_app({"TESTING": True}).test_client()

    def preview(self, **fields):
        if "summary_id" in fields or "probe_id" in fields:
            response = self.client.post(PREVIEW, json=fields)
        else:
            response = self.client.post(PREVIEW, data={"file": _file(), **fields})
        with response:
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return response.json["data"]

    def assert_expired(self, key):
        response = self.client.post(PREVIEW, json={"summary_id": key, "format": "wav"})
        self.assertEqual(response.status_code, 410)
        self.assertEqual(response.json["code"], "preflight_expired")

    def test_twenty_summaries_reuse_probe_without_storing_sources_or_evicting_upload(self):
        with patch.object(conversion_plan, "probe", return_value=_metadata()) as probe:
            retained = self.preview(format="wav")["probe_id"]
            ids = []
            for _ in range(20):
                data = self.preview(format="mp4", summary_only="1")
                self.assertNotIn("probe_id", data)
                self.assertGreater(data["expires_in"], 0)
                ids.append(data["summary_id"])
            self.assertEqual(len(set(ids)), 20)
            for key in ids:
                report = self.preview(summary_id=key, format="wav")
                self.assertEqual(report["review_reasons"], [])
                self.assertEqual(report["summary_id"], key)
                self.assertNotIn("probe_id", report)
            self.assertEqual(self.preview(probe_id=retained, format="wav")["review_reasons"], [])
            self.assertEqual(probe.call_count, 21)
        self.assertEqual(list(preflight_cache._entries), [retained])
        for item in preflight_cache._summaries.values():
            self.assertFalse(hasattr(item, "path"))
            self.assertNotIn(b"unique sample payload", item.metadata)
            self.assertNotIn(b"private recording", item.metadata)
        self.assertEqual(storage.storage_summary()["uploads"]["files"], 1)
        self.assertEqual(storage.history_store.list()["total"], 0)
        self.assertEqual(jobs.count(), 0)
        self.client.delete(f"{PREVIEW}/{retained}")
        self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)
        for _ in range(2):
            self.assertFalse(self.client.delete(f"{PREVIEW}/{ids[0]}").json["data"]["pending"])
        self.assert_expired(ids[0])
        self.assertEqual(self.preview(summary_id=ids[1])["summary_id"], ids[1])

    def test_summary_and_convertible_ids_cannot_be_substituted_or_mixed(self):
        with patch.object(conversion_plan, "probe", return_value=_metadata()):
            summary = self.preview(summary_only="1")["summary_id"]
            token = self.preview()["probe_id"]
        self.assert_expired(token)
        for endpoint in (PREVIEW, CONVERT, CONVERT + "/jobs"):
            with self.subTest(endpoint=endpoint):
                mixed = self.client.post(endpoint, json={"summary_id": summary, "probe_id": token, "format": "wav"})
                self.assertEqual(mixed.status_code, 400)
                uploaded = self.client.post(endpoint, data={"file": _file(), "summary_id": summary, "format": "wav"})
                self.assertEqual(uploaded.status_code, 400)
                disguised = self.client.post(endpoint, json={"probe_id": summary, "format": "wav"})
                self.assertEqual(disguised.status_code, 410)
                if endpoint != PREVIEW:
                    direct = self.client.post(endpoint, json={"summary_id": summary, "format": "wav"})
                    self.assertEqual(direct.status_code, 400)
                    self.assertEqual(direct.json["code"], "summary_not_convertible")
        self.assertEqual(self.preview(probe_id=token)["probe_id"], token)
        self.assertEqual(self.preview(summary_id=summary)["summary_id"], summary)
        self.assertEqual(jobs.count(), 0)
        self.assertEqual(storage.history_store.list()["total"], 0)

    def test_lru_and_payload_limits_do_not_affect_full_lease(self):
        with patch.object(conversion_plan, "probe", return_value=_metadata()), \
                patch.object(preflight_cache, "MAX_SUMMARIES", 2):
            token = self.preview()["probe_id"]
            first = self.preview(summary_only="1")["summary_id"]
            second = self.preview(summary_only="1")["summary_id"]
            self.preview(summary_id=first)
            self.preview(summary_only="1")
            self.assert_expired(second)
            self.assertEqual(self.preview(summary_id=first)["summary_id"], first)
            size = len(preflight_cache._summaries[first].metadata)
            with patch.object(preflight_cache, "MAX_SUMMARY_BYTES", size):
                newest = self.preview(summary_only="1")["summary_id"]
                self.assertEqual(list(preflight_cache._summaries), [newest])
            with patch.object(preflight_cache, "MAX_SUMMARY_BYTES", size - 1):
                self.assertEqual(self.client.post(PREVIEW, data={"file": _file(), "summary_only": "1"}).status_code, 413)
            self.assertEqual(self.preview(probe_id=token)["probe_id"], token)
            self.assertEqual(storage.storage_summary()["uploads"]["files"], 1)

    def test_summary_timer_drops_metadata_and_failed_probe_cleans_file(self):
        with patch.object(preflight_cache, "TTL_SECONDS", .08):
            key = preflight_cache.put_summary("short.wav", _metadata())
            deadline = time.monotonic() + 2
            while key in preflight_cache._summaries and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse(preflight_cache._summaries)
            self.assert_expired(key)
        with patch.object(conversion_plan, "probe", side_effect=ToolError("无法读取", "invalid_media", 400)):
            result = self.client.post(PREVIEW, data={"file": _file(), "summary_only": "1"})
            self.assertEqual(result.status_code, 400)
        self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)
        self.assertFalse(preflight_cache._entries)

    def test_review_reasons_match_full_plan_and_keep_blocking_separate(self):
        multi = _metadata(
            {"codec_type": "audio", "index": 2, "codec_name": "aac", "start_time": "0", "duration": "6"},
            {"codec_type": "subtitle", "index": 3, "codec_name": "subrip"},
            {"codec_type": "attachment", "index": 4, "tags": {"filename": "caption.ttf", "mimetype": "font/ttf"}},
        )
        with patch.object(conversion_plan, "probe", return_value=multi) as probe:
            summary = self.preview(format="wav", summary_only="1")
            normal = self.preview(format="wav")
            self.assertEqual(summary["review_reasons"], normal["review_reasons"])
            self.assertTrue(set(normal["warnings"]).issubset(normal["review_reasons"]))
            reasons = " ".join(summary["review_reasons"])
            for word in ("音轨", "字幕", "附件"):
                self.assertIn(word, reasons)
            self.assertNotIn("画面", reasons)
            key = summary["summary_id"]
            self.assertEqual(self.preview(summary_id=key, format="mkv")["review_reasons"], [])
            self.assertIn("字幕", " ".join(self.preview(summary_id=key, format="mp4")["review_reasons"]))
            exact = self.preview(summary_id=key, format="mkv", trim="exact", start=1, end=3)
            self.assertIn("字幕", " ".join(exact["review_reasons"]))
            invalid = self.preview(summary_id=key, format="mp4", trim="exact", start=4, end=2)
            self.assertTrue(invalid["blocking"])
            self.assertFalse(invalid["review_reasons"])
            self.assertEqual(probe.call_count, 2)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_real_wav_summary_and_indexed_probe_handoff(self):
        wave_bytes = io.BytesIO()
        with wave.open(wave_bytes, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(bytes(16000))
        for queued in (False, True):
            fields = {"format": "wav", "file": (io.BytesIO(wave_bytes.getvalue()), "同名.wav")}
            if not queued:
                report = self.client.post(PREVIEW, data={**fields, "summary_only": "1"}).json["data"]
                self.assertEqual(report["review_reasons"], [])
                self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)
                fields["file"] = (io.BytesIO(wave_bytes.getvalue()), "同名.wav")
            token = self.client.post(PREVIEW, data=fields).json["data"]["probe_id"]
            payload = {"probe_id": token, "format": "wav", "batch_index": 2}
            if queued:
                submission = self.client.post(CONVERT + "/jobs", data=payload, content_type="multipart/form-data")
                self.assertEqual(submission.status_code, 202, submission.json)
                key = submission.json["data"]["task_id"]
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    task = self.client.get(CONVERT + "/jobs/" + key).json["data"]
                    if task["status"] not in ("processing", "publishing"):
                        break
                    time.sleep(.05)
                self.assertEqual(task["status"], "done", task)
                self.assertEqual(jobs.summaries()[0]["params"], {"format": "wav", "batch_index": 2})
                result = task["result"]
            else:
                result = self.client.post(CONVERT, json=payload).json["data"]
            file = result["files"][0]
            self.assertEqual(file["download_name"], "02-同名.wav")
            with self.client.get(file["url"]) as received:
                name = parse_options_header(received.headers["Content-Disposition"])[1]["filename"]
                self.assertEqual(name, file["download_name"])
                with wave.open(io.BytesIO(received.data)) as audio:
                    self.assertEqual(audio.getnframes(), 8000)
            self.assertEqual(self.client.post(CONVERT, json=payload).status_code, 410)
        self.assertEqual(storage.storage_summary()["uploads"]["files"], 0)
