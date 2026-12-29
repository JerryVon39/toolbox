"""Startup probes must never replace existing data, including on concurrent launch."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import launcher


class StartupProbeTests(unittest.TestCase):
    def test_concurrent_probes_preserve_existing_files(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "用户数据"
            launcher._ensure_writable_dir(data)
            sentinel = data / ".write-test"
            sentinel.write_bytes(b"existing")
            both_open = Barrier(2)
            create = tempfile.NamedTemporaryFile

            def overlap(**kwargs):
                handle = create(**kwargs)
                try:
                    both_open.wait(timeout=10)
                    self.assertEqual(len(list(data.glob(".toolbox-probe-*"))), 2)
                    both_open.wait(timeout=10)
                    return handle
                except BaseException:
                    handle.close()
                    raise

            with (
                patch.object(launcher.tempfile, "NamedTemporaryFile", side_effect=overlap),
                ThreadPoolExecutor(max_workers=2) as workers,
            ):
                list(workers.map(launcher._ensure_writable_dir, [data, data]))
            self.assertEqual(list(data.iterdir()), [sentinel])
            self.assertEqual(sentinel.read_bytes(), b"existing")

    def test_read_only_directory_reports_path_and_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            with (
                patch.object(launcher.tempfile, "NamedTemporaryFile", side_effect=PermissionError("denied")),
                self.assertRaisesRegex(OSError, "数据目录不可写") as result,
            ):
                launcher._ensure_writable_dir(data)
            self.assertIn(str(data), str(result.exception))
            self.assertIsInstance(result.exception.__cause__, PermissionError)
            self.assertEqual(list(data.iterdir()), [])
