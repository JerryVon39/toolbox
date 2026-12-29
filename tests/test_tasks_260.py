"""Lifecycle invariants for the 2.6 task registry and speech backends."""
import threading
import unittest
from unittest.mock import Mock, patch

from toolbox import create_app, jobs, media_tasks, whisper_service, fast_speech, speech_segments
from toolbox.blueprints import transcribe
from toolbox.helpers import ToolError


class Tasks(unittest.TestCase):
    def setUp(self):
        isolated = patch.object(jobs, "_tasks", {})
        isolated.start()
        self.addCleanup(isolated.stop)
        self.client = create_app({"TESTING": True}).test_client()

    def job(self, name):
        return jobs.create(name, {"tool": "transcribe", "filename": name + ".wav", "stage": "queued",
                                  "params": {"language": "zh", "segmentation": "pauses"}})

    def test_summary_order_metadata_and_payload_boundary(self):
        self.job("first")
        self.job("last")
        jobs.update("first", status="done", result={"text": "private words", "segments": [{"end": 10}]})
        response = self.client.get("/api/tasks")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn(b"private words", response.data)
        items = response.json["data"]["items"]
        self.assertEqual([row["task_id"] for row in items], ["last", "first"])
        self.assertEqual(items[0]["params"]["segmentation"], "pauses")
        self.assertNotIn("result", items[1])

    def test_failure_does_not_disappear_on_poll(self):
        self.job("failed")
        jobs.update("failed", status="error", error="录音读取失败")
        for _ in range(2):
            response = self.client.get("/api/transcribe/failed")
            self.assertEqual(response.status_code, 500)
            self.assertEqual(response.json["error"], "录音读取失败")
        self.assertEqual(jobs.summaries()[0]["error"], "录音读取失败")

    def test_fifo_and_cancellation_scope(self):
        self.job("first")
        jobs.create("other", {"kind": "media", "tool": "video-gif"})
        self.job("second")
        self.assertFalse(jobs.speech_turn("second"))
        self.assertEqual(self.client.delete("/api/transcribe/other").status_code, 404)
        self.assertEqual(self.client.delete("/api/transcribe/missing").status_code, 404)
        self.assertEqual(jobs.get("other")["status"], "processing")
        jobs.update("first", status="done")
        self.assertTrue(jobs.speech_turn("second"))

    def run_worker(self):
        transcribe._run_transcription(task_id="test", upload_path=Mock(), model_name="base",
                                      language=None, filename="fixture.wav", duration=15)

    def test_queued_cancellation_never_infers(self):
        self.job("first")
        self.job("test")
        with patch.object(whisper_service, "transcribe_file") as infer, \
                patch.object(transcribe.storage, "remove_quietly") as cleanup:
            for _ in range(2):
                self.assertEqual(self.client.delete("/api/transcribe/test").json["data"]["status"], "cancelling")
            self.run_worker()
            cleanup.assert_called_once()
            infer.assert_not_called()
            self.assertEqual(self.client.get("/api/transcribe/test").json["data"]["status"], "cancelled")

    def test_cancel_during_loading_wins_over_result_or_error(self):
        for failure in (True, False):
            self.job("test")
            def load(*args, **kwargs):
                kwargs["stage_callback"]("loading_model")
                self.client.delete("/api/transcribe/test")
                if failure:
                    raise ToolError("加载失败")
                return {"segments": [], "text": "not published"}

            with patch.object(whisper_service, "transcribe_file", side_effect=load), \
                    patch.object(transcribe.storage, "publish_output") as publish, \
                    patch.object(transcribe.storage, "record_history") as history, \
                    patch.object(transcribe.storage, "remove_quietly"):
                self.run_worker()
                publish.assert_not_called()
                history.assert_not_called()
                self.assertEqual(jobs.get("test")["status"], "cancelled")

    def test_publication_rejects_late_cancellation(self):
        self.job("test")
        media_tasks.begin_publish("test")
        self.assertEqual(self.client.delete("/api/transcribe/test").json["data"]["status"], "publishing")
        jobs.update("test", status="done")
        self.assertEqual(self.client.delete("/api/transcribe/test").json["data"]["status"], "done")

    def test_cuda_cancellation_does_not_start_fallback(self):
        cancelled = threading.Event()
        def check():
            if cancelled.is_set():
                raise media_tasks.Cancelled()
        def worker(*args, **kwargs):
            cancelled.set()
            return Mock(returncode=1)
        with patch.object(fast_speech, "validate"), patch.object(fast_speech, "location"), \
                patch.object(fast_speech.ownership, "lookup", return_value={"files": {}}), \
                patch.object(fast_speech.ownership, "inspect", return_value=([], [])), \
                patch.object(fast_speech, "worker", side_effect=worker) as run:
            stages = []
            with self.assertRaises(media_tasks.Cancelled):
                fast_speech.transcribe("x", "en", "cuda", stages.append, check=check)
            self.assertEqual(run.call_count, 1)
            self.assertNotIn("cpu_fallback", stages)

    def test_measured_progress_uses_audio_boundary(self):
        audio = Mock()
        audio.__len__ = Mock(return_value=9 * speech_segments.RATE)
        audio.__getitem__ = Mock()
        progress = []
        with patch.object(speech_segments, "_active_frames", return_value=[*range(200), *range(250, 450)]), \
                patch.object(speech_segments, "_boundary", return_value=76800):
            speech_segments.recognize(audio, lambda chunk: {"text": "a"}, None, True, progress=progress.append)
        self.assertEqual(progress, [4.8])
