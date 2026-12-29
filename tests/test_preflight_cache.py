"""Lifecycle tests for single-use conversion inputs, independent of FFmpeg."""
import io
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from werkzeug.datastructures import FileStorage

from toolbox import config, storage
from toolbox import preflight_cache as cache
from toolbox.helpers import ToolError


class ProbeCache(unittest.TestCase):
    def setUp(self):
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        root = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        ctx.enter_context(patch.object(config, "UPLOAD_DIR", root))
        ctx.enter_context(patch.object(storage, "_WORK_DIRS", {}))
        ctx.enter_context(patch.object(cache, "_entries", cache.OrderedDict()))
        ctx.enter_context(patch.object(cache, "_pending", {}))
        ctx.callback(storage._close_work_dirs)
        ctx.callback(cache.close)

    def create(self, payload=b"abc"):
        file = FileStorage(io.BytesIO(payload), filename="folder/试片.MKV")
        path = cache.save_upload(file)
        self.assertRegex(path.name, r"^preflight_[a-f0-9]{32}\.mkv$")
        return cache.put(path, file.filename, {"streams": [{"type": "audio"}]}), path

    def assert_expired(self, key):
        with self.assertRaises(ToolError) as result:
            cache.get(key)
        self.assertEqual((result.exception.status, result.exception.code), (410, "preflight_expired"))

    def test_only_one_request_can_claim_the_copy(self):
        key, path = self.create()
        filename, metadata = cache.get(key)
        self.assertEqual(filename, "试片.MKV")
        metadata["streams"].clear()
        gate = threading.Barrier(6)

        def claim(_):
            gate.wait(5)
            try:
                return cache.take(key)
            except ToolError as error:
                self.assertEqual(error.status, 410)

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = [r for r in pool.map(claim, range(6)) if r]
        self.assertEqual(results, [(filename, path, {"streams": [{"type": "audio"}]})])
        self.assertTrue(cache.discard(key))
        self.assertEqual(path.read_bytes(), b"abc")
        self.assert_expired(key)

    def test_expiry_without_followup_requests(self):
        with patch.object(cache, "TTL_SECONDS", .12):
            key, path = self.create()
            limit = time.monotonic() + 3
            while path.exists() and time.monotonic() < limit:
                time.sleep(.02)
            self.assertFalse(path.exists())
            self.assert_expired(key)

    def test_eviction_by_count_and_byte_budget(self):
        with patch.object(cache, "MAX_ENTRIES", 2), patch.object(cache, "MAX_BYTES", 8):
            a, first = self.create()
            b, second = self.create()
            cache.get(a)
            c, third = self.create()
            self.assert_expired(b)
            self.assertFalse(second.exists())
            self.assertTrue(first.exists() and third.exists())
            d, last = self.create(b"123456")
            self.assert_expired(a)
            self.assert_expired(c)
            self.assertTrue(last.exists())
            self.assertTrue(cache.discard(d))
            self.assertFalse(last.exists())

    def test_aborted_delete_keeps_budget_and_retries(self):
        with patch.object(cache, "MAX_ENTRIES", 1), patch.object(cache, "_RETRY_DELAYS", (.2, .3)):
            key, path = self.create()
            with patch.object(cache.output_guard, "delete_confirmed", return_value=False):
                self.assertFalse(cache.discard(key))
                self.assert_expired(key)
                with self.assertRaisesRegex(ToolError, "占用"):
                    self.create()
            deadline = time.monotonic() + 3
            while path.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse(path.exists())
            self.assertTrue(cache.discard(key))

    def test_changed_file_is_never_submitted_or_deleted(self):
        key, path = self.create()
        path.write_bytes(b"changed")
        self.assert_expired(key)
        self.assertFalse(cache.discard(key))
        cache.close()
        self.assertEqual(path.read_bytes(), b"changed")
        for invalid in (None, [], {}, str(path)):
            self.assert_expired(invalid)

    def test_failed_upload_has_no_residue(self):
        upload = FileStorage(io.BytesIO(b"partial"), filename="sample.mp4")
        with patch.object(upload, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            cache.save_upload(upload)
        self.assertEqual(list(config.UPLOAD_DIR.rglob("preflight_*")), [])
