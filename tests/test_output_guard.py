"""Storage previews must not authorize removing changes made after confirmation."""

import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from toolbox import output_guard as guard


class OutputGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "输出 成果.txt"
        self.path.write_bytes(b"old")
        self.expected = guard.fingerprint(self.path)
        self.assertIsNotNone(self.expected[4])

    def test_unmodified_and_already_removed(self):
        self.assertTrue(guard.delete_confirmed(self.path, self.expected))
        self.assertFalse(self.path.exists())
        self.assertFalse(guard.delete_confirmed(self.path, self.expected))

    def test_same_size_edit_with_restored_mtime(self):
        time.sleep(0.03)
        self.path.write_bytes(b"new")
        os.utime(self.path, ns=(self.path.stat().st_atime_ns, self.expected[3]))
        actual = guard.fingerprint(self.path)
        self.assertEqual(self.expected[:4], actual[:4])
        self.assertNotEqual(self.expected[4], actual[4])
        self.assertFalse(guard.delete_confirmed(self.path, self.expected))
        self.assertEqual(self.path.read_bytes(), b"new")

    def test_replaced_and_unknown_change_time(self):
        other = self.path.with_name("other")
        other.write_bytes(b"old")
        other.replace(self.path)
        self.assertFalse(guard.delete_confirmed(self.path, self.expected))
        self.assertFalse(guard.delete_confirmed(self.path, (*guard.fingerprint(self.path)[:4], None)))
        self.assertTrue(self.path.exists())

    def test_shared_file(self):
        os.link(self.path, self.path.with_name("alias"))
        shared = guard.fingerprint(self.path)
        self.assertEqual(shared[2], 3)
        self.assertFalse(guard.delete_confirmed(self.path, shared))
        self.assertFalse(guard.delete_confirmed(self.path, self.expected))
        self.assertTrue(self.path.exists())

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_busy_and_read_only_are_counted_and_preserved(self):
        with self.path.open("rb") as stream:
            self.assertEqual(guard.fingerprint(self.path)[2], 3)
            self.assertFalse(guard.delete_confirmed(self.path, self.expected))
            self.assertEqual(stream.read(), b"old")
        self.path.chmod(stat.S_IREAD)
        self.addCleanup(self.path.chmod, stat.S_IWRITE)
        readonly = guard.fingerprint(self.path)
        self.assertEqual(readonly[2], 3)
        self.assertFalse(guard.delete_confirmed(self.path, readonly))

    @unittest.skipUnless(os.name == "nt", "Windows file disposition")
    def test_no_path_delete_fallback(self):
        with patch.object(guard, "_read", return_value=False):
            self.assertEqual(guard.fingerprint(self.path), (*self.expected[:4], None))
            self.assertFalse(guard.delete_confirmed(self.path, self.expected))
        with patch.object(guard, "_dispose", return_value=False):
            self.assertFalse(guard.delete_confirmed(self.path, self.expected))
        self.assertTrue(self.path.exists())
