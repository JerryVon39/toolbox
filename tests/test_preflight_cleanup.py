"""Only disposable preflight files from a released Toolbox lease can be reclaimed."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from toolbox import config, preflight_cleanup


def name():
    return "preflight_" + uuid4().hex + ".mkv"


class PreflightRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.root = self.data / "uploads/.toolbox-work"
        self.root.mkdir(parents=True)
        scope = patch.object(config, "UPLOAD_DIR", self.root.parent)
        scope.start()
        self.addCleanup(scope.stop)

    def session(self, key=None, marker=b"\0"):
        directory = self.root / (key or uuid4().hex)
        directory.mkdir()
        if marker is not None:
            (directory / ".lease").write_bytes(marker)
        return directory

    def test_only_exact_preflight_names(self):
        folder = self.session()
        remove = folder / name()
        remove.write_bytes(b"probe")
        keep = [folder / candidate for candidate in (
            "upload_untouched.mov", "preflight_123.mkv", name() + ".part",
            "preflight_" + uuid4().hex + ".MOV", "desktop-upload-" + uuid4().hex + ".ready",
        )]
        keep += [self.root / name(), self.root.parent / name(), self.session("unrelated") / name(),
                 self.session(marker=None) / name(), self.session(marker=b"x") / name()]
        for path in keep:
            path.write_bytes(b"keep")
        self.assertEqual(preflight_cleanup.startup(), 1)
        self.assertFalse(remove.exists())
        self.assertEqual(preflight_cleanup.startup(), 0)
        for path in keep:
            self.assertEqual(path.read_bytes(), b"keep")

    def test_shared_source_and_shared_lease_are_preserved(self):
        first, second = self.session(), self.session()
        for folder in (first, second):
            (folder / name()).write_bytes(b"shared")
        os.link(next(first.glob("*.mkv")), self.data / "other.mkv")
        os.link(second / ".lease", self.data / "other.lease")
        self.assertEqual(preflight_cleanup.startup(), 0)
        self.assertEqual(len(list(self.root.glob("*/*.mkv"))), 2)

    def test_live_backend_then_force_exit(self):
        # A real second process owns the lock. Kill just this test child so
        # Python's exit handlers cannot remove its private work directory.
        script = """
import sys
sys.path.insert(0, sys.argv[1])
from toolbox import storage
path = storage.temporary_upload_path(sys.argv[2])
path.write_bytes(b'live')
print(path.parent.name, flush=True)
sys.stdin.read()
"""
        filename = name()
        root = Path(__file__).resolve().parents[1]
        with subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", script, str(root), filename],
            cwd=root, env=dict(os.environ, TOOLBOX_DATA_DIR=str(self.data)),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as child:
            try:
                path = self.root / child.stdout.readline().strip() / filename
                self.assertEqual(path.read_bytes(), b"live")
                self.assertEqual(preflight_cleanup.startup(), 0)
                self.assertEqual(path.read_bytes(), b"live")
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=10)
        self.assertTrue(path.exists())
        self.assertEqual(preflight_cleanup.startup(), 1)
        self.assertFalse(path.exists())
