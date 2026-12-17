"""No downloads or native runtime required."""
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from toolbox import cleanup, config, fast_speech as fast, model_manager, ownership, whisper_service
from toolbox.helpers import ToolError


class AcceleratedSpeech(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.root = root
        fake = {key: dict(sha256="a" * 64, filename=key + ".zip", size=50, unpacked=100)
                for key in (fast.RUNTIME, fast.MODEL)}
        for update in (patch.multiple(config, DATA_DIR=root, COMPONENTS_DIR=root / "components",
                                      MODELS_DIR=root / "models"), patch.object(fast, "ASSETS", fake)):
            update.start()
            self.addCleanup(update.stop)

    def install(self, name):
        path = fast.location(name)
        path.mkdir(parents=True)
        (path / "fixture").write_bytes(b"created")
        ownership.record(path, fast.group(name), name=name, digest=fast.ASSETS[name]["sha256"])

    def test_no_model_or_runtime_is_fetched_implicitly(self):
        with patch.object(model_manager, "urlopen") as network, patch.object(fast, "worker") as worker:
            for key in [None, fast.MODEL]:
                if key:
                    self.install(key)
                self.assertFalse(model_manager.catalog()["fast_ready"])
                with self.assertRaises(ToolError):
                    whisper_service.transcribe_file("x.wav", fast.MODEL)
            network.assert_not_called()
            worker.assert_not_called()

    def test_resume_across_wheels_and_reject_modified_payload(self):
        pieces = tuple(dict(size=4, url=f"https://example.org/{i}", sha256=hashlib.sha256(b).hexdigest())
                       for i, b in enumerate((b"1234", b"5678", b"abcd")))
        asset = model_manager.Asset(fast.RUNTIME, self.root / "runtime", "", "", 12, pieces=pieces)
        asset.part.write_bytes(b"123456")
        first, second = io.BytesIO(b"78"), io.BytesIO(b"abcd")
        first.status, first.headers = 206, {"Content-Range": "bytes 2-3/4"}
        second.status, second.headers = 200, {"Content-Length": "4"}
        with patch.object(model_manager, "urlopen", side_effect=[first, TimeoutError(), second]) as network, patch.object(
            model_manager._stop, "wait"
        ), patch.object(
            model_manager, "_job", {}
        ):
            model_manager._download(asset)
            self.assertEqual(network.call_args_list[0].args[0].get_header("Range"), "bytes=2-")
            self.assertEqual(network.call_count, 3)
            self.assertEqual(network.call_args.args[0].full_url, pieces[2]["url"])
            self.assertIsNone(network.call_args.args[0].get_header("Range"))
            self.assertEqual(model_manager._job["file_index"], 3)
        self.assertTrue(model_manager._verify_partial(asset))
        for invalid in (b"12345678abcd!", b"12345678abc", b"1234xxxxabcd"):
            asset.part.write_bytes(invalid)
            self.assertFalse(model_manager._verify_partial(asset))

    def test_cuda_retries_cpu_exactly_once(self):
        for key in fast.ASSETS:
            self.install(key)
        stages = []
        success = SimpleNamespace(returncode=0, stdout=json.dumps({"device": "cpu", "text": "speech"}))
        with patch.object(fast, "worker", side_effect=[SimpleNamespace(returncode=1), success]) as run:
            result = whisper_service.transcribe_file("x.wav", fast.MODEL, stage_callback=stages.append, device="cuda")
        self.assertTrue(result["fallback"])
        self.assertEqual([call.args[3] for call in run.call_args_list], ["cuda", "cpu"])
        self.assertIn("cpu_fallback", stages)
        with self.assertRaises(ToolError):
            fast.validate("other")

    def test_original_runtime_cleanup_retains_accelerated_backend(self):
        self.install(fast.RUNTIME)
        self.install(fast.MODEL)
        old = config.COMPONENTS_DIR / "whisper-old"
        old.mkdir()
        (old / "fixture").write_bytes(b"original")
        ownership.record(old, "runtime", name="whisper-runtime")
        result = cleanup.scan(["runtime"], original_only=True)
        self.assertEqual(result["freed"], len(b"original"))
        self.assertTrue(fast.ready())
        self.assertFalse(old.exists())
        model_manager.remove(fast.MODEL, False)
        self.assertFalse(fast.ready())
        self.assertTrue(fast.installed(fast.RUNTIME))

    def test_replaced_runtime_cannot_launch(self):
        for key in fast.ASSETS:
            self.install(key)
        (fast.location(fast.RUNTIME) / "fixture").write_bytes(b"changed externally")
        with patch.object(fast, "worker") as worker, self.assertRaises(ToolError):
            fast.transcribe("x.wav", None, "cpu", Mock())
        worker.assert_not_called()

    def test_custom_library_path_is_scoped_to_gpu_worker(self):
        path = self.root / "cuda"
        path.mkdir()
        (path / "cublas64_12.dll").write_bytes(b"fixture")
        fast.components.select("cuda", str(path))
        with patch.dict(os.environ, TOOLBOX_CUDA_DIR="other"), patch.object(fast, "run") as run:
            fast.worker("rt", device="cuda")
            self.assertEqual(run.call_args.kwargs["env"]["TOOLBOX_CUDA_DIR"], str(path) + os.pathsep + "other")
            self.assertEqual(os.environ["TOOLBOX_CUDA_DIR"], "other")
            fast.worker("rt", device="cpu")
            self.assertIsNone(run.call_args.kwargs["env"])


if __name__ == "__main__":
    unittest.main()
