"""Component ownership and cleanup tests. Never operate on the machine's data directory."""
import hashlib
import io
import os
import tempfile
import time
from subprocess import CompletedProcess
from types import SimpleNamespace
from zipfile import ZipFile
import unittest
from pathlib import Path
from unittest.mock import patch

from toolbox import capabilities, cleanup, components, config, model_manager as manager, ownership, subprocess_utils
from toolbox.helpers import ToolError


class Components(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        self.cache = root / "outside" / "Toolbox-Whisper"
        output = root / "output"
        for change in (
            patch.multiple(config, DATA_DIR=root, COMPONENTS_DIR=root / "components", LOG_DIR=root / "logs",
                           BIN_DIRS=[], WHISPER_CACHE_DIR=self.cache, TESSDATA_DIRS=[],
                           HISTORY_FILE=output / ".history.json", OUTPUT_DIR=output,
                           OUTPUT_DIRS={"test": output / "test"}),
            patch.object(manager, "_job", {}),
            patch.object(components, "_windows_dirs", return_value=[]),
            patch.object(components.shutil, "which", return_value=None),
            patch.dict(os.environ, PATH="", TESSDATA_PREFIX=""),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.addCleanup(capabilities.invalidate)

    def create(self, path, content=b"fixture"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_path_selection_is_used_by_real_runner_and_missing_does_not_fall_back(self):
        first = self.create(self.root / "first/ffmpeg.exe")
        other = self.create(self.root / "second/ffmpeg.exe")
        config.BIN_DIRS.extend([first.parent, other.parent])
        self.assertEqual(capabilities._which("ffmpeg"), str(first))
        with patch.object(capabilities, "_run_version", return_value="1"):
            components.select("ffmpeg", str(other.parent))
        with patch.object(subprocess_utils.subprocess, "run") as run:
            run.return_value.returncode = 0
            subprocess_utils.run(["ffmpeg", "-version"], 1)
            self.assertEqual(run.call_args.args[0][0], str(other))
        other.unlink()
        self.assertIsNone(capabilities._which("ffmpeg"))
        components.select("ffmpeg", "")
        self.assertEqual(capabilities._which("ffmpeg"), str(first))
        components.select("ffmpeg", "off")
        self.assertIsNone(capabilities._which("ffmpeg"))
        self.assertTrue(first.exists())

    def test_broken_auto_candidate_falls_back_and_pins_working_program(self):
        bad = self.create(self.root / "first/pandoc.exe")
        good = self.create(self.root / "second/pandoc.exe")
        config.BIN_DIRS.extend([bad.parent, good.parent])
        with patch.object(capabilities, "validated_version", side_effect=["", "3.14"]):
            item = capabilities._probe_program("Pandoc", "--version", "")
        self.assertEqual(item["path"], str(good))
        self.assertEqual(capabilities._which("pandoc"), str(good))
        self.assertFalse((self.root / "engine-paths.json").exists())

    def test_pandoc_auto_fallback_after_illegal_instruction(self):
        first = self.create(self.root / "first/pandoc.exe")
        second = self.create(self.root / "second/pandoc.exe")
        config.BIN_DIRS.extend([first.parent, second.parent])
        probes = []

        def answer(cmd, **kwargs):
            if cmd[1] == "--version":
                return CompletedProcess(cmd, 0, "pandoc 3.14", "")
            probes.append(Path(cmd[-1]))
            self.assertEqual(probes[-1].parent, Path(kwargs["cwd"]))
            self.assertEqual(probes[-1].read_bytes(), b"# Toolbox\n")
            if cmd[0] == str(first):
                return CompletedProcess(cmd, 0xC000001D, "", "")
            return CompletedProcess(cmd, 0, '<h1 id="toolbox">Toolbox</h1>', "")

        with patch.object(capabilities, "run", side_effect=answer):
            item = capabilities._probe_program("Pandoc", "--version", "")
        self.assertEqual(len(probes), 2)
        self.assertTrue(all(not f.parent.exists() for f in probes))
        self.assertEqual(item["version"], "3.14")
        self.assertEqual(capabilities._which("pandoc"), str(second))

    def test_pandoc_wrong_body_does_not_replace_preference_or_install(self):
        path = self.create(self.root / "bin/pandoc.exe")
        with patch.object(capabilities, "_run_version", return_value="3.14"), patch.object(
            capabilities, "run", return_value=CompletedProcess([], 0, "pandoc 3.14", "")
        ):
            with self.assertRaisesRegex(ToolError, "文档转换"):
                components.select("pandoc", str(path))
            self.assertFalse((self.root / "engine-paths.json").exists())
            archive = self.root / "candidate.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("bin/pandoc.exe", b"test")
            with self.assertRaisesRegex(ToolError, "未切换版本"):
                components.extract(SimpleNamespace(name="pandoc", part=archive), self.root/"stage", lambda: None)
            self.assertFalse(components.package_path("pandoc").exists())

    def test_pandoc_conversion_timeout_never_falls_back_from_manual_selection(self):
        bad = self.create(self.root / "bin/pandoc.exe")
        good = self.create(self.root / "other/pandoc.exe")
        config.BIN_DIRS.append(good.parent)
        with patch.object(components, "preferences", return_value={"pandoc": str(bad)}), patch.object(
            capabilities, "_run_version", return_value="3.14"
        ), patch.object(capabilities, "run", side_effect=ToolError("超时")) as run:
            item = capabilities._probe_program("Pandoc", "--version", "")
        self.assertEqual(run.call_count, 1)
        self.assertFalse(item["available"])
        self.assertIn("文档转换", item["hint"])
        self.assertEqual(item["path"], str(bad))

    def test_only_owned_model_copy_is_removed(self):
        target = self.create(self.cache / "base.pt")
        original = self.create(self.root / "base.pt")
        partial = self.create(manager._asset("base").part)
        with self.assertRaises(ToolError):
            manager.remove("base", False)
        with self.assertRaises(ToolError):
            manager.remove("base", True)
        ownership.record(target, "models", source="copy")
        preview = cleanup.scan()
        self.assertEqual(next(g["size"] for g in preview["groups"] if g["key"] == "models"), len(b"fixture"))
        self.assertEqual(cleanup.scan(["models"])["freed"], len(b"fixture"))
        self.assertFalse(target.exists())
        self.assertTrue(original.exists() and partial.exists())

    def test_modified_and_unregistered_files_survive(self):
        folder = components.package_path("pandoc")
        exe = self.create(folder / "pandoc.exe")
        ownership.record(folder, "components", name="pandoc")
        user = self.create(folder / "my-notes.txt")
        exe.write_bytes(b"new user version")
        self.assertTrue(cleanup.scan(["components"])["errors"])
        self.assertTrue(exe.exists() and user.exists())

    def test_reparse_or_shared_files_are_skipped(self):
        path = self.create(self.cache / "base.pt")
        ownership.record(path, "models")
        os.link(path, self.root / "external.pt")
        self.assertTrue(cleanup.scan(["models"])["errors"])
        self.assertTrue(path.exists())

    def test_busy_locked_and_retry(self):
        folder = components.package_path("ffmpeg")
        exe = self.create(folder / "ffmpeg.exe")
        ownership.record(folder, "components", name="ffmpeg")
        with components.using(), self.assertRaises(ToolError):
            manager.remove("ffmpeg", False)
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")), self.assertRaises(ToolError):
            manager.remove("ffmpeg", False)
        self.assertTrue(exe.exists())
        manager.remove("ffmpeg", False)
        self.assertFalse(exe.exists())

    def test_cleanup_requires_separate_output_consent_and_unchanged_preview(self):
        tracked = self.create(config.OUTPUT_DIRS["test"] / "done.txt")
        other = self.create(tracked.parent / "original.txt")
        ownership.record(tracked, "outputs")
        preview = cleanup.scan()
        with self.assertRaises(ValueError):
            cleanup.scan(["outputs"])
        later = self.create(tracked.parent / "later.txt")
        ownership.record(later, "outputs")
        self.assertTrue(cleanup.scan(["outputs"], True, preview["token"])["errors"])
        self.assertTrue(later.exists() and tracked.exists())
        cleanup.scan(["outputs"], True, cleanup.scan()["token"])
        self.assertFalse(tracked.exists() or later.exists())
        self.assertTrue(other.exists())

    def test_selective_cleanup(self):
        prefs = self.create(config.DATA_DIR / "preferences.json")
        logs = self.create(config.LOG_DIR / "desktop.log")
        history = self.create(config.HISTORY_FILE)
        unknown = self.create(config.LOG_DIR / "user.log")
        self.assertEqual(cleanup.scan()["freed"], 0)
        cleanup.scan(["settings", "history"])
        self.assertFalse(prefs.exists() or history.exists())
        self.assertTrue(logs.exists() and unknown.exists())
        cleanup.scan(["logs"])
        self.assertFalse(logs.exists())
        self.assertTrue(unknown.exists())

    def test_download_validation_and_old_version_fallback(self):
        spec = components.PACKAGES["ocr-eng"]
        content = b"language data"
        previous = config.COMPONENTS_DIR / "managed/ocr-eng-old"
        old = self.create(previous / "eng.traineddata")
        ownership.record(previous, "components", name="ocr-eng", version="old", digest="old")
        with patch.dict(spec, sha=hashlib.sha256(content).hexdigest(), size=len(content)):
            for payload, state in [(b"invalid", "error"), (content, "done")]:
                response = io.BytesIO(payload)
                response.status = 200
                response.headers = {"Content-Length": str(len(payload))}
                with patch.object(manager, "urlopen", return_value=response):
                    manager.start("ocr-eng", "download", None)
                    deadline = time.monotonic() + 5
                    while manager._busy() and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertEqual(manager._job["status"], state, manager._job)
                self.assertEqual(components.languages()["eng"], (components.package_path("ocr-eng") / old.name if state == "done" else old))
                self.assertTrue(old.exists())
                self.assertEqual(components.package_path("ocr-eng").exists(), state == "done")
            manager.remove("ocr-eng", False, "old")
            self.assertFalse(old.exists())
            self.assertTrue(components.languages()["eng"].exists())


if __name__ == "__main__":
    unittest.main()
