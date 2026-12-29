"""RC5 regression cases for preview-scoped output cleanup, encoding and draft consent."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from toolbox import config, create_app, ownership, preferences, storage


class Workbench(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Match config._resolve_data_dir(): Windows TEMP can use an 8.3 alias.
        # Receipts and the cleanup preview must see the same spelling.
        root = Path(temp.name).resolve()
        output = root / "output"
        history = output / ".history.json"
        for p in (patch.multiple(config, IS_PACKAGED=False, DATA_DIR=root, OUTPUT_DIR=output, HISTORY_FILE=history,
                                 OUTPUT_DIRS={k: output / k for k in config.CATEGORIES},
                                 UPLOAD_DIR=root / "uploads", LOG_DIR=root / "logs"),
                  patch.object(storage, "history_store", storage.HistoryStore(history))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(storage._close_work_dirs)
        self.client = create_app({"TESTING": True}).test_client()

    def output(self, name, category="conversions"):
        path = storage.pending_output_path(category, name)
        path.write_bytes(b"before")
        storage.publish_output(category, path)
        return config.OUTPUT_DIRS[category] / name

    def preview(self):
        return self.client.get("/api/storage").json["data"]["preview_id"]

    def clean(self, key, *targets):
        return self.client.post("/api/storage/clean", json={"targets": targets, "preview_id": key})

    def test_only_confirmed_files_and_single_use(self):
        a = self.output("A.mp3")
        left, right = self.preview(), self.preview()
        b = self.output("B.mp3")
        result = self.clean(left, "conversions").json["data"]
        self.assertEqual(result["deleted_outputs"], [{"category": "conversions", "name": a.name}])
        self.assertFalse(a.exists())
        self.assertFalse(ownership.receipt(a, "outputs").exists())
        self.assertEqual(self.clean(left, "conversions").status_code, 409)
        self.assertEqual(self.clean(right, "conversions").json["data"]["skipped_outputs"], 1)
        self.assertTrue(b.exists())

    def test_all_outputs_skip_replacements_modified_and_new_files(self):
        a = self.output("old.mp3")
        b = self.output("old.txt", "documents")
        c = self.output("old.srt", "media")
        key = self.preview()
        new = self.output("extra.wav")
        replacement = config.DATA_DIR / "replacement"
        replacement.write_bytes(a.read_bytes())
        replacement.replace(a)
        b.write_bytes(b"edited")
        result = self.clean(key, *config.CATEGORIES).json["data"]
        self.assertEqual(result["skipped_outputs"], 2)
        self.assertEqual(len(result["deleted_outputs"]), 1)
        self.assertFalse(c.exists())
        self.assertTrue(new.exists() and a.exists() and b.exists())

    def test_missing_expired_or_invalid_preview_never_deletes(self):
        path = self.output("guard.wav")
        for value in (None, {}, "missing"):
            self.assertEqual(self.clean(value, "conversions").status_code, 409)
        with patch.object(storage, "_PREVIEW_TTL", -1):
            key = self.preview()
        self.assertEqual(self.clean(key, "conversions").status_code, 409)
        self.assertTrue(path.exists())

    def convert(self, raw, encoding="auto"):
        return self.client.post("/api/text/convert-encoding", data={
            "file": (io.BytesIO(raw), "input.txt"), "from": encoding, "to": "utf-8",
        })

    def test_unicode_signatures_and_actual_label(self):
        for codec in ("utf-8", "utf-8-sig", "utf-16", "utf-32"):
            with self.subTest(codec=codec):
                data = self.convert("中文测试".encode(codec)).json["data"]
                self.assertEqual(data["meta"][0]["value"].lower(), codec)
                self.assertEqual((config.OUTPUT_DIRS["documents"] / data["files"][0]["name"]).read_text("utf-8"), "中文测试")
        self.assertEqual(self.convert(b"\xff\xfeX").status_code, 400)
        sample = "中文".encode("utf-16-be")
        self.assertEqual(self.convert(sample, "utf-16").status_code, 400)
        self.assertEqual(self.convert(sample, "utf-16-be").status_code, 200)
        self.assertIn("你好", self.convert("你好".encode("big5")).json["error"])

    def test_shift_jis_disagreement_and_manual_retry(self):
        raw = "こんにちは".encode("shift_jis")
        response = self.convert(raw)
        self.assertEqual(response.json["code"], "ambiguous_encoding")
        self.assertIn("こんにちは", response.json["error"])
        self.assertFalse(list(config.OUTPUT_DIRS["documents"].iterdir()))
        data = self.convert(raw, "shift-jis").json["data"]
        self.assertEqual((config.OUTPUT_DIRS["documents"] / data["files"][0]["name"]).read_text("utf-8"), "こんにちは")
        srt = b"1\n00:00:00,000 --> 00:00:01,000\n" + raw
        for enc in ("auto", "shift_jis"):
            res = self.client.post("/api/media/subtitles/edit",
                                   data={"file": (io.BytesIO(srt), "ja.srt"), "encoding": enc})
            if enc == "auto":
                self.assertEqual(res.json["code"], "ambiguous_encoding")
            else:
                self.assertEqual(res.json["data"]["cues"][0]["text"], "こんにちは")

    def test_no_implicit_draft_writes_and_legacy_preserved(self):
        old = {"params.markdown": {"text": "legacy"}}
        (config.DATA_DIR / "preferences.json").write_text(json.dumps(old), encoding="utf-8")
        self.client.get("/")
        for tool in ("markdown", "qrcode"):
            route = "/api/preferences/params." + tool
            for method in (self.client.post, self.client.put):
                self.assertEqual(method(route, json={"value": {"text": "private"}}).status_code, 400)
        self.assertEqual(preferences.read(), old)
        route = "/api/preferences/params.markdown"
        self.assertEqual(self.client.put(route, json={"value": {"text": "new", "remember_text": "1"}}).status_code, 200)
        self.assertEqual(preferences.read()["params.markdown"]["text"], "new")
        version = preferences.read()["params.markdown"]["revision"]
        self.assertEqual(self.client.put(route, json={"value": {}, "revision": version}).status_code, 200)
        stale = self.client.put(route, json={"value": {"text": "old", "remember_text": "1"}, "revision": version})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(preferences.read()["params.markdown"], {})
        self.assertEqual(self.client.post("/api/tools/qrcode", json={"text": "private"}).status_code, 200)
        self.assertNotIn("private", config.HISTORY_FILE.read_text("utf-8"))
