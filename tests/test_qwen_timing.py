"""Offline acceptance rules independent of Torch and the optional Qwen runtime."""
import hashlib
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import qwen_assets
from toolbox.qwen_audio import block_edges, choose_device, split_points
from scripts.qwen_trial import run_worker, verify
from qwen_timing_check import group_transcript, group_words
from toolbox.helpers import build_srt
from toolbox.subtitles import editable_srt


class QwenTiming(unittest.TestCase):
    def test_vad_always_preserves_the_original_timeline(self):
        for size in (1, 15999, 16000, 16001, 16000*11, 16000*21+1):
            for pauses in ([], [12, 9999, 13333, 25000, 130000]):
                edges = split_points(size, 16000, pauses)
                self.assertEqual(edges[0], 0)
                self.assertEqual(edges[-1], size)
                self.assertTrue(all(0 < b-a <= 16000 for a,b in zip(edges, edges[1:])))
        self.assertEqual(split_points(42000, 16000, [12400, 25200]), [0, 12400, 25200, 36667, 42000])

    def test_mismatched_lengths_refused(self):
        for edges in ([0, 1200, 1200], [0, 16001, 17000], [1, 100, 17000], [0, 10, 20, 17000]):
            with self.assertRaises(ValueError):
                block_edges(dict(blocks=[{}, {}], sample_edges=edges, chunk_seconds=1), 17000)

    def test_untrusted_time_merged_without_losing_characters(self):
        text = "One, 二！ Three."
        raw = [dict(word="One", start=.2, end=.7), dict(word="二", start=.7, end=.7),
               dict(word="Three", start=1.2, end=1.8)]
        cues, bad = group_words(text, raw, 0, 2)
        self.assertEqual(bad, 1)
        self.assertEqual("".join(c["text"] for c in cues), text)
        restored = editable_srt(build_srt(cues).encode(), "utf-8")
        self.assertEqual(len(restored), len(cues))
        self.assertEqual(restored[0]["start"], "00:00:00,200")
        self.assertEqual(restored[-1]["end"], "00:00:01,800")

    def test_unlocatable_words_never_become_full_block_captions(self):
        data = dict(pcm_hash="x", duration=5, blocks=[{"text": "hello"}], chunk_seconds=5)
        evidence = dict(pcm_hash="x", chunks=1, raw_words=[dict(word="hello", block=0, start=0, end=5)])
        grouped, skipped, _ = group_transcript(data, evidence)
        self.assertFalse(grouped)
        self.assertEqual(skipped[0]["block"], 0)
        evidence["raw_words"][0].update(word="different", end=1)
        self.assertTrue(group_transcript(data, evidence)[1])
        with self.assertRaises(ValueError):
            group_transcript(data, dict(evidence, pcm_hash="unrelated"))

    def test_device_respects_opt_in_and_free_memory(self):
        torch = Mock()
        torch.cuda.is_available.return_value = True
        torch.cuda.mem_get_info.return_value = (1024**3, 8*1024**3)
        self.assertEqual(choose_device("cuda", torch), "cpu")
        torch.cuda.mem_get_info.return_value = (6*1024**3, 8*1024**3)
        self.assertEqual(choose_device("cpu", torch), "cpu")
        self.assertEqual(choose_device("cuda", torch), "cuda")


    def test_driver_failure_and_worker_fallback(self):
        torch = Mock()
        torch.cuda.mem_get_info.side_effect = RuntimeError("no driver")
        self.assertEqual(choose_device("cuda", torch), "cpu")
        cmd = ["python", "trial.py", "--device", "cuda"]
        failure = subprocess.CalledProcessError(35, cmd)
        with patch("subprocess.run", side_effect=[failure, None]) as execute:
            run_worker(cmd, "cuda", 8)
            self.assertEqual(execute.call_count, 2)
            execute.assert_called_with(cmd + ["--device", "cpu"], check=True, timeout=8)
        for exc in (subprocess.TimeoutExpired(cmd, 8), subprocess.CalledProcessError(1, cmd), KeyboardInterrupt()):
            with patch("subprocess.run", side_effect=exc) as execute:
                with self.assertRaises(type(exc)):
                    run_worker(cmd, "cuda", 8)
                self.assertEqual(execute.call_count, 1)

    def test_diagnostic_rejects_out_of_range_end(self):
        ref = dict(blocks=[dict(text="")], pcm_hash="a", duration=1, sample_edges=[0, 16001], chunk_seconds=2)
        with self.assertRaises(ValueError):
            group_transcript(ref, dict(pcm_hash="a", chunks=1, raw_words=[]))


class WeightManagement(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "input"
        self.source.mkdir()
        data = b"trial sample"
        self.name = "model.safetensors"
        self.original = self.source/self.name
        self.original.write_bytes(data)
        spec = dict(revision="a"*40, source="offline", files={
            self.name: dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        })
        patched = patch.dict(qwen_assets.SPEC, asr=spec)
        patched.start()
        self.addCleanup(patched.stop)

    def test_import_never_overwrites_or_removes_source(self):
        folder = qwen_assets.install(self.root, "asr", self.source)
        with self.assertRaises(ValueError):
            qwen_assets.install(self.root, "asr", self.source)
        qwen_assets.remove(self.root, "asr")
        self.assertFalse(folder.exists())
        self.assertEqual(self.original.read_bytes(), b"trial sample")

    def test_short_temp_name_expansion_is_not_a_link(self):
        folder = self.root / "RUNNER~1" / "input"
        folder.mkdir(parents=True)
        (folder / self.name).write_bytes(self.original.read_bytes())
        # Some Windows volumes disable 8.3 creation. Simulate only the expanded
        # spelling and leave the real directory and file checks in place.
        with patch.object(Path, "resolve", return_value=self.root / "Runner Admin" / "input"):
            verify(folder, "asr")

    def test_reparse_parent_is_rejected_before_weight_validation(self):
        original = Path.lstat

        def inspect(path):
            if path == self.root:
                return Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        with patch.object(Path, "lstat", inspect), self.assertRaises(ValueError):
            verify(self.source, "asr")

    def test_replaced_or_extra_files_block_removal(self):
        folder = qwen_assets.install(self.root, "asr", self.source)
        extra = folder / "personal.txt"
        extra.write_bytes(b"keep")
        with self.assertRaises(ValueError):
            qwen_assets.remove(self.root, "asr")
        self.assertEqual(extra.read_bytes(), b"keep")
        extra.unlink()
        (folder / self.name).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            qwen_assets.remove(self.root, "asr")
        self.assertTrue((folder / qwen_assets.RECEIPT).exists())

    def test_worker_verifies_non_weight_files_too(self):
        metadata = self.source / "config.json"
        metadata.write_bytes(b"abc")
        qwen_assets.SPEC["asr"]["files"]["config.json"] = dict(size=3, sha256=hashlib.sha256(b"abc").hexdigest())
        verify(self.source, "asr")
        metadata.write_bytes(b"def")
        with self.assertRaises(ValueError):
            verify(self.source, "asr")

    def test_bad_source_does_not_publish(self):
        self.original.write_bytes(b"broken bytes")
        with self.assertRaises(ValueError):
            qwen_assets.install(self.root, "asr", self.source)
        self.assertFalse(qwen_assets.target(self.root, "asr").exists())
